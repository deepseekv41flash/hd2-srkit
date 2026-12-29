"""Physics inspection, guarded workspace edits and CLI entry points."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import struct

from .container.package import TocEntry
from .errors import CodecError, SrkitError
from .resources import decode_entry, encode_entry
from .resources.physics import apply_edit, parse_physics
from .transform_physics import match_nodes
from .transform_tools import list_transforms
from .unit_tools import _json_bytes, _replace
from .util.binary import StreamError
from .util.ids import NameTable, TYPE_PHYSICS
from .workspace import RESOURCE_FILE, _read_resource


def resource_path(resource):
    path = Path(resource)
    if path.is_dir():
        path /= RESOURCE_FILE
    if path.name != RESOURCE_FILE or path.is_symlink():
        raise CodecError("expected a workspace resource directory or resource.json")
    return path


@dataclass
class PhysicsResource:
    path: Path
    original: bytes
    ir: dict
    payloads: dict
    blobs: tuple
    layout: dict

    @classmethod
    def open(cls, resource, *, unit_id=None):
        path = resource_path(resource)
        original = path.read_bytes()
        ir, payloads = _read_resource(str(path), str(path.parent))
        if path.read_bytes() != original:
            raise CodecError("resource.json changed during read")
        if ir.get("format") not in ("srkit/physics", "srkit/raw") or int(ir.get("type_id", 0)) != TYPE_PHYSICS:
            raise CodecError("expected an unpacked Physics or raw Physics resource")
        fid = int(ir["file_id"])
        if unit_id is not None and unit_id != fid:
            raise CodecError("Physics and Unit FileIDs differ")
        entry = TocEntry(file_id=fid, type_id=TYPE_PHYSICS)
        blobs = encode_entry(ir, payloads, entry, NameTable())
        return cls(path, original, ir, payloads, blobs, parse_physics(blobs[0], fid))

    @property
    def digest(self):
        return sha256(self.blobs[0]).hexdigest()

    def links(self, tree):
        if self.layout["file_id"] != tree["file_id"]:
            raise CodecError("Physics and Unit FileIDs differ")
        return match_nodes(self.layout, tree["nodes"])


def inspect_physics(resource, *, unit=None):
    source = PhysicsResource.open(resource)
    view = source.layout
    warnings = list(view["warnings"])
    raw = source.ir["format"] == "srkit/raw"
    if raw:
        warnings.append("Legacy raw workspace. Unpack with the Physics codec to enable edits.")
    if view["unlinked_tagfiles"]:
        warnings.append("Unlinked TAG0 objects are inventoried without assigning them to a body.")
    report = dict(ok=True, errors=[], file=str(source.path), format=source.ir["format"],
                  source=source.ir.get("source"), file_id=view["file_id"], type_id=str(TYPE_PHYSICS),
                  toc_sha256=source.digest, source_sha256=sha256(source.payloads["toc.bin"]).hexdigest(),
                  edits=source.ir.get("edits", []), counts=view["counts"], layout=view,
                  can_set_mass=view["mass_editable"] and not raw, warnings=warnings)
    if unit is not None:
        tree = list_transforms(unit)
        report["links"] = source.links(tree)
        warnings.extend(tree["warnings"])
        warnings.append("Hash matches suggest node references. In-game binding is unverified.")
    return report


def edit_physics(resource, edit, *, apply=False):
    source = PhysicsResource.open(resource)
    if source.ir["format"] != "srkit/physics":
        raise CodecError("physics: unpack again without --raw before editing")
    toc, diff = apply_edit(source.blobs[0], source.layout, edit)
    expected = (toc, *source.blobs[1:])
    ir = dict(source.ir, edits=[*source.ir["edits"], edit])
    encoded = _json_bytes(ir, source.original)
    entry = TocEntry(file_id=int(ir["file_id"]), type_id=TYPE_PHYSICS)
    if encode_entry(json.loads(encoded), source.payloads, entry, NameTable()) != expected:
        raise CodecError("physics: edit replay differs from planned bytes")
    entry.set_data(*expected)
    decoded = decode_entry(entry, NameTable())
    fresh = {p.name: p.data for p in decoded.payloads}
    if decoded.ir["format"] != "srkit/physics" or encode_entry(decoded.ir, fresh, entry, NameTable()) != expected:
        raise CodecError("physics: edited resource failed lossless readback")
    result = dict(ok=True, errors=[], file=str(source.path), applied=False, op=edit["op"],
                  before_sha256=source.digest, toc_sha256=sha256(toc).hexdigest(), change=diff,
                  warnings=["Offline byte checks only. Runtime behaviour has not been tested."])
    if apply:
        if PhysicsResource.open(resource).payloads != source.payloads:
            raise CodecError("physics: source changed during edit")
        result.update(applied=True, backup=str(_replace(source.path, source.original, encoded)))
    return result


def _dispatch(args):
    if args.action == "inspect":
        return inspect_physics(args.resource, unit=args.unit)
    if args.action == "pack":
        from .physics_pack import pack_physics
        return pack_physics(args.resource, args.unit, args.output, args.name, bones=args.bones,
                            state_machine=args.state_machine, expect_plan=args.expect_plan, apply=args.apply)
    if args.action == "preview":
        from .mesh_io import WorkspaceMesh
        from .physics_blender import export_physics
        from .cli import load_names
        tree = list_transforms(args.unit, names=load_names(args))
        source = PhysicsResource.open(args.resource, unit_id=int(tree["file_id"]))
        geometry = None if args.mesh is None else WorkspaceMesh.open(args.unit, args.mesh).document
        return export_physics(source.layout, tree, args.output, blender=args.blender, geometry=geometry)
    edit = dict(body=args.body, sha256_hex=args.sha256.lower())
    if args.action == "set-mass":
        edit.update(op="mass", offset=args.offset, expect=args.expect, mass=args.mass)
    else:
        edit.update(op="transplant", child=args.child, donor_body=args.donor_body, donor_child=args.donor_child)
    return edit_physics(args.resource, edit, apply=args.apply)


def _run(args):
    try:
        result = _dispatch(args)
        output = json.dumps(result, indent=None if args.json else 2, allow_nan=False)
    except (SrkitError, StreamError, OSError, KeyError, IndexError, AttributeError, TypeError,
            ValueError, OverflowError, struct.error) as exc:
        result = dict(ok=False, errors=[str(exc)], warnings=[], applied=False)
        output = json.dumps(result)
    print(output)
    return int(not result["ok"])


def register_physics_commands(sub):
    group = sub.add_parser("physics", help="inspect Physics, edit verified fields and check same-ID resources")
    actions = group.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("inspect", help="inspect effective bytes, B/R records, shapes and Havok tags")
    mass = actions.add_parser("set-mass", help="edit a verified vehicle mass candidate")
    shape = actions.add_parser("transplant", help="copy a compatible baked shape within the same Physics")
    view = actions.add_parser("preview", help="export a Blender diagnostic scene or PNG")
    pack = actions.add_parser("pack", help="plan or build a same-ID Unit and Physics package")
    for command in (inspect, mass, shape, view, pack):
        command.add_argument("resource", help="unpacked Physics directory or resource.json")
        command.add_argument("--json", action="store_true", help="compact JSON")
        command.set_defaults(func=_run)
    for command in (inspect, view, pack):
        command.add_argument("--unit", required=command is not inspect, help="same-ID Unit resource")
    for command in (mass, shape, pack):
        command.add_argument("--apply", action="store_true", help="write after validation, default preview only")
    for command in (mass, shape):
        command.add_argument("--body", type=int, required=True)
        command.add_argument("--sha256", required=True, help="current toc_sha256 from physics inspect")
    mass.add_argument("--offset", type=lambda v: int(v, 0), required=True)
    mass.add_argument("--expect", type=float, required=True)
    mass.add_argument("--mass", type=float, required=True)
    for option in ("--child", "--donor-body", "--donor-child"):
        shape.add_argument(option, type=int, required=True)
    view.add_argument("--mesh", type=int)
    view.add_argument("--blender")
    view.add_argument("--hashlists")
    view.add_argument("-o", "--output", required=True, help="new .blend or .png")
    pack.add_argument("--bones")
    pack.add_argument("--state-machine")
    pack.add_argument("--name", required=True, help="output package filename")
    pack.add_argument("-o", "--output", required=True, help="new output directory")
    pack.add_argument("--expect-plan", help="plan_sha256 from preview, required for --apply")
