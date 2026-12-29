"""CLI and publication of a minimal, independently editable HD2 variant."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import tempfile

from . import workspace as ws
from .container.repo import Repository
from .errors import SrkitError, ValidationError
from .util.binary import StreamError
from .variant import (DEFAULT_PACKAGE, SCHEMA, check_external, create_plan, graph, hashes,
                      hex_id, identity)
from .variant_ids import IdPool
from .variant_source import _plain, read_source
from .variant_workspace import package_from_entries, validate_package_name, write_workspace


def _number(text, bits=64):
    if not re.fullmatch(r"(?:0[xX][0-9a-fA-F]{1,16}|[0-9]{1,20})", text):
        raise ValidationError(f"expected a decimal or 0x-prefixed number, got {text!r}")
    value = int(text, 16 if text.lower().startswith("0x") else 10)
    if value >= 1 << bits or (bits == 64 and value == 0):
        raise ValidationError(f"invalid uint{bits} value {text!r}")
    return value


def _destination(path):
    target = Path(path).absolute()
    if os.path.lexists(target):
        raise ValidationError(f"output already exists: {target}")
    target = target.resolve()
    for parent in target.parents:
        if any((parent / filename).is_file() for filename in (ws.MANIFEST_NAME, ws.RESOURCE_FILE)):
            raise ValidationError(f"use a new output outside source workspaces: {parent}")
    return target


@contextmanager
def _stage(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".srkit-variant-") as folder:
        path = Path(folder) / "new"
        path.mkdir()
        yield path
        if os.path.lexists(target):
            raise ValidationError(f"output appeared during processing: {target}")
        path.rename(target)


def _resource_path(plan, row):
    return f"{plan['package']}/resources/{row['type']}_{_number(row['id']):016X}"


def _digest(data, expected, label):
    value = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    actual = sha256(value.encode("utf-8")).hexdigest()
    if expected is not None and actual != expected.lower():
        raise ValidationError(f"{label} changed since preview, inspect it again before writing")
    return actual


def _materialize(plan, entries, target, names):
    if plan["shader_names"]:
        # Preserve prior annotations, including any differences from a new
        # hashlist. material inspect will report conflicting name hints.
        stored = {int(key): label for key, label in plan["shader_names"].items()}
        names = replace(names, shader_variables={**names.shader_variables, **stored})
    with _stage(target) as folder:
        paths = write_workspace(folder, plan["package"], entries, names)
        if paths != {r["resource"]: r["directory"] for r in plan["resources"]}:
            raise ValidationError("unexpected variant workspace paths")
        sidecar = folder / "variant.json"
        ws._write_json(sidecar, plan)
        manifest = ws._read_json(folder / ws.MANIFEST_NAME)
        manifest["source"]["kind"] = "variant"
        manifest["variant_sha256"] = sha256(sidecar.read_bytes()).hexdigest()
        package_file = folder / plan["package"] / ws.PACKAGE_FILE
        manifest["variant_package_sha256"] = sha256(package_file.read_bytes()).hexdigest()
        ws._write_json(folder / ws.MANIFEST_NAME, manifest)


def _create(args, names):
    if args.apply and not args.output:
        raise ValidationError("--apply requires -o NEW_WORKSPACE")
    target = _destination(args.output) if args.output else None
    plan, entries, pool = create_plan(
        args.kind, args.source, names=names, namespace=args.namespace, package=args.name,
        slots=[_number(x, 32) for x in getattr(args, "slot", ())],
        expected=_number(args.expect) if hasattr(args, "expect") else None,
        material=getattr(args, "material", None),
        textures=[(_number(slot, 32), path) for slot, path in getattr(args, "texture", ())],
        new_id=_number(args.new_id) if args.new_id is not None else None,
        texture_ids=[(_number(slot, 32), _number(fid)) for slot, fid in getattr(args, "new_texture", ())],
        indexes=args.index)
    checks = check_external(plan, pool, args.index, args.require_resolved)
    for row in plan["resources"]:
        row["directory"] = _resource_path(plan, row)
    digest = _digest(plan, args.expect_plan, "variant plan")
    if args.apply:
        _materialize(plan, entries, target, names)
    return dict(plan=plan, plan_sha256=digest, applied=args.apply,
                workspace=str(target) if target else None, **checks)


def _load_plan(folder):
    manifest = ws._read_json(_plain(folder / ws.MANIFEST_NAME))
    sidecar = _plain(folder / "variant.json")
    raw = sidecar.read_bytes()
    if manifest.get("variant_sha256") != sha256(raw).hexdigest():
        raise ValidationError("variant.json changed or missing its creation checksum")
    plan = json.loads(raw)
    if plan.get("format") != SCHEMA or manifest.get("format") != ws.WORKSPACE_FORMAT:
        raise ValidationError("unsupported variant or workspace format")
    package = plan["package"]
    validate_package_name(package)
    packages = manifest["packages"]
    if len(packages) != 1 or (packages[0]["name"], packages[0]["directory"]) != (package, package):
        raise ValidationError("expected exactly the planned package")
    raw = _plain(_plain(folder / package) / ws.PACKAGE_FILE).read_bytes()
    if manifest.get("variant_package_sha256") != sha256(raw).hexdigest():
        raise ValidationError("package.json changed after variant creation")
    meta = json.loads(raw)
    if meta["name"] != package or len(meta["entries"]) != len(plan["resources"]):
        raise ValidationError("package contents differ from the minimal variant")
    return plan


def _audit(folder, names, indexes):
    """Use only the original typed allowlist. Never discover extra files to pack."""
    plan = _load_plan(folder)
    entries, changed, original_ids = [], [], set()
    for row in plan["resources"]:
        if row["type"] not in ("unit", "material", "texture"):
            raise ValidationError("unsupported variant resource")
        directory = _resource_path(plan, row)
        if row["directory"] != directory:
            raise ValidationError("variant resource directory changed")
        entry = read_source(folder / directory, row["type"], names)
        if (identity(entry) != row["resource"] or hex_id(entry.file_id) != row["id"]
                or entry.source_package != plan["package"]):
            raise ValidationError("variant resource identity changed")
        if [str(getattr(entry, f"unknown{i}")) for i in range(1, 5)] != row["entry_metadata"]:
            raise ValidationError("variant entry metadata changed")
        original = _number(row["original_id"])
        original_ids.add(original)
        if row["type"] == "unit":
            if entry.file_id != original or row["role"] != "override":
                raise ValidationError("expected the original Unit ID")
        elif row["role"] != "clone":
            raise ValidationError("only the target Unit may be overridden")
        current = hashes(entry)
        if current != row["initial_sha256"]:
            changed.append(dict(resource=row["resource"], sha256=current))
        entries.append(entry)

    current = graph(entries)
    if not entries or current != plan["dependencies"] or identity(entries[0]) != plan["root"]:
        raise ValidationError("dependency graph changed, rebuild the variant with the intended slots")
    included = current["included"]
    reached = {plan["root"]}
    for link in current["links"]:
        if link["scope"] == "included" and link["source"] in reached:
            reached.add(link["target"])
    if len(reached) != len(included) or reached != set(included):
        raise ValidationError("duplicate or unreferenced entry in variant")
    for item in current["external"] + current["metadata"]:
        original_ids.add(_number(item.split(":")[1]))
    pool = IdPool(original_ids, indexes)
    for row in plan["resources"]:
        if row["role"] == "clone":
            pool.allocate(row["type"], row["allocation_key"], explicit=_number(row["id"]))
    return plan, entries, changed, pool


def _publish(entries, target, name, compress, chunk_size=0x10000):
    package = package_from_entries(name, entries)
    with _stage(target) as stage:
        files = ws._save(package, stage, compress=compress, chunk_size=chunk_size)
        copy = Repository.open(stage).load_package(name)
        if copy.stream_repairs or len(copy.entries) != len(entries):
            raise ValidationError("variant readback: unexpected stream repair or entry count")
        for expected, actual in zip(package.ordered_entries(), copy.entries):
            if (identity(expected) != identity(actual)
                    or any(getattr(expected, k) != getattr(actual, k)
                           for k in ("entry_index", "unknown1", "unknown2", "unknown3", "unknown4"))
                    or hashes(expected) != hashes(actual)):
                raise ValidationError(f"variant readback failed for {identity(expected)}")
        files = [dict(name=path.name, size=path.stat().st_size, sha256=sha256(path.read_bytes()).hexdigest())
                 for path in map(Path, files)]
    return dict(output=str(target), package=name, verified=True, compressed=compress,
                entry_count=len(entries), files=files)


def pack_as_workspace(folder, out_dir, names, packages, output_name, compress, chunk_size):
    """Keep the normal pack API compatible without accepting unchecked entries."""
    plan, entries, _, _ = _audit(_plain(Path(folder).absolute()), names, ())
    if packages and plan["package"] not in packages:
        raise ValidationError("no matching packages in variant workspace")
    patch = _publish(entries, _destination(out_dir), output_name or plan["package"],
                     compress, chunk_size)
    return dict(ok=True, packages=1, entries=len(entries), reencoded=len(entries), copied=0,
                skipped=0, failed_packages=0, errors=0, details=[], patch=patch,
                warnings=["Variant checked locally. Use variant pack --index for archive checks."])


def _inspect(args, names):
    folder = _plain(Path(args.workspace).absolute())
    plan, entries, changed, pool = _audit(folder, names, args.index)
    checks = check_external(plan, pool, args.index, args.require_resolved)
    report = dict(plan=plan, changed=changed, workspace=str(folder),
                  current_scope=pool.scope, **checks)
    report["state_sha256"] = _digest([plan, changed], getattr(args, "expect_state", None),
                                     "variant workspace")
    if args.action == "pack":
        report["patch"] = _publish(entries, _destination(args.output),
                                   args.name or plan["package"], args.compress)
    return report


def _run(args):
    from .cli import load_names
    try:
        names = load_names(args)
        result = (_create if args.action in ("create", "clone") else _inspect)(args, names)
        result.update(ok=True, errors=[])
    except (SrkitError, OSError, sqlite3.Error, StreamError, KeyError, IndexError, TypeError,
            AttributeError, ValueError, OverflowError, struct.error, RecursionError) as exc:
        result = dict(ok=False, errors=[str(exc)], warnings=[])
    print(json.dumps(result, allow_nan=False, indent=None if args.json else 2))
    return 0 if result["ok"] else 1


def _common(cmd):
    cmd.add_argument("--index", action="append", default=[], help="collision/dependency snapshot (repeatable)")
    cmd.add_argument("--require-resolved", action="store_true",
                     help="reject typed external IDs absent from the supplied snapshots")
    cmd.add_argument("--hashlists", help="optional directory of resource and variable names")
    cmd.add_argument("--json", action="store_true")
    cmd.set_defaults(func=_run)


def _creation(cmd, kind):
    _common(cmd)
    cmd.set_defaults(kind=kind)
    cmd.add_argument("source", help=f"unpacked {kind} directory or resource.json")
    cmd.add_argument("-o", "--output", help="new variant workspace, required with --apply")
    cmd.add_argument("--namespace", help="stable, distinct project/skin name for generated IDs")
    cmd.add_argument("--new-material" if kind == "unit" else "--new-id", dest="new_id",
                     help="explicit nonzero FileID instead of generation")
    cmd.add_argument("--name", default=DEFAULT_PACKAGE, help="package name, default %(default)s")
    cmd.add_argument("--apply", action="store_true", help="write a fresh workspace after checks")
    cmd.add_argument("--expect-plan", help="require the plan_sha256 returned by preview")
    if kind != "texture":
        cmd.add_argument("--texture", nargs=2, action="append", default=[], metavar=("SLOT", "SOURCE"),
                         help="clone this texture binding, use - for same package (repeatable)")
        cmd.add_argument("--new-texture", nargs=2, action="append", default=[], metavar=("SLOT", "ID"),
                         help="explicit FileID for a selected texture (repeatable)")


def register_clone(actions, kind):
    _creation(actions.add_parser("clone", help=f"clone an isolated {kind} to a new workspace"), kind)


def register_variant_commands(sub):
    group = sub.add_parser("variant", help="create, inspect or pack an isolated material variant")
    actions = group.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create", help="clone a material and redirect selected Unit slots")
    _creation(create, "unit")
    create.add_argument("--slot", required=True, action="append", help="Unit slot key (repeatable)")
    create.add_argument("--expect", required=True, help="current material FileID for all selected slots")
    create.add_argument("--material", help="material source, default resolve in same package")
    inspect = actions.add_parser("inspect", help="verify planned resources and dependency bindings")
    pack = actions.add_parser("pack", help="write and read back just the planned entries")
    for cmd in (inspect, pack):
        _common(cmd)
        cmd.add_argument("workspace")
    pack.add_argument("-o", "--output", required=True, help="new patch output directory")
    pack.add_argument("--name", help="override output package filename")
    pack.add_argument("--compress", action="store_true", help="use DSAR compression")
    pack.add_argument("--expect-state", help="require state_sha256 from variant inspect")
