"""Read Unit transform trees and preview bounded local translation edits."""

from __future__ import annotations

import json
import math
import re
import struct

from .errors import CodecError, SrkitError
from .resources.unit import UnitHeader, _parse_transform_view, validate_unit
from .transform_physics import physics_links
from .unit_tools import _encode, _load, _readback, _replace, _sha
from .util.binary import StreamError
from .util.hashing import murmur32_hash
from .util.ids import NameTable

__all__ = ["list_transforms", "set_position", "register_transform_commands"]

_MASTER = "opaque_transform_info.bin"
_IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
_XYZ = struct.Struct("<3f")


def _xyz(values):
    if (not isinstance(values, (tuple, list)) or len(values) != 3
            or any(type(v) not in (float, int) for v in values)):
        raise CodecError("position requires three finite float32 values")
    try:
        raw = _XYZ.pack(*values)
    except (struct.error, OverflowError) as exc:
        raise CodecError("position exceeds float32 range") from exc
    for original, stored in zip(values, _XYZ.unpack(raw)):
        if not math.isfinite(stored) or (original and stored == 0):
            raise CodecError("position cannot be represented as a finite float32")
    return raw


def _nodes(blob, names):
    count = int.from_bytes(blob[:4], "little")
    if count < 1 or count > 100000 or len(blob) < 16 + count * 136:
        raise CodecError("missing, empty or truncated transform table")
    nodes = _parse_transform_view(blob, 0, names or NameTable())
    if len(nodes) != count:
        raise CodecError("could not decode transform table")
    for node in nodes:
        for field in ("position", "rotation", "scale", "matrix"):
            if not all(map(math.isfinite, node[field])):
                raise CodecError(f"node {node['index']}: non-finite {field}")
    return nodes


def _project(vector, parent):
    # Translations occupy [12:15]. Vectors multiply matrices on the left.
    return [sum(vector[k] * parent[4*k + axis] for k in range(3)) for axis in range(3)]


def _check_tree(nodes):
    """Check the stored world matrix against the local TRS and stored parent."""
    for i, node in enumerate(nodes):
        parent = node["parent_bone"]
        if (i == 0 and parent != 0) or (i > 0 and parent >= i):
            raise CodecError(f"node {i}: unsupported parent index {parent}")
        if node["increment"] != int(i != 0):
            raise CodecError(f"node {i}: unsupported hierarchy increment")
        matrix = nodes[parent]["matrix"] if i else _IDENTITY
        predicted = []
        for row, scale in enumerate(node["scale"]):
            basis = node["rotation"][3*row:3*row + 3]
            predicted.extend(v * scale for v in _project(basis, matrix))
            predicted.append(0.0)
        position = _project(node["position"], matrix)
        predicted.extend(v + matrix[12+j] for j, v in enumerate(position))
        predicted.append(1.0)
        for k, (want, got) in enumerate(zip(predicted, node["matrix"])):
            if not math.isclose(want, got, abs_tol=2e-5, rel_tol=2e-5):
                raise CodecError(f"node {i}: stored matrix[{k}] disagrees with local transform and parent")


def _index(nodes, index):
    if type(index) is not int or not 0 <= index < len(nodes):
        raise CodecError(f"transform index {index!r} out of range")
    return nodes[index]


def _hash(value):
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
        raise CodecError("expected a 32-bit node name hash")
    return value


def list_transforms(resource, *, index=None, name=None, name_hash=None, names=None, physics=None):
    """List authoritative transform bytes, including stale-snapshot workspaces."""
    path, ir, payloads = _load(resource)
    report = validate_unit(ir, payloads)
    if report["errors"]:
        raise CodecError("; ".join(report["errors"]))
    original = payloads.get(_MASTER, b"")
    nodes = _nodes(original, names)
    if physics is not None:
        report["physics"] = physics_links(physics, int(ir["file_id"]), nodes)
        report["warnings"].append("Physics links are hash matches across the full Unit, "
                                  "including nodes outside the filter. In-game binding is unverified.")
    consistent = True
    try:
        _check_tree(nodes)
    except CodecError as error:
        consistent = False
        report["warnings"].append(f"{error}. Position editing is disabled.")
    if sum(v is not None for v in (index, name, name_hash)) > 1:
        raise CodecError("choose a single node filter")
    if name is not None:
        name_hash = murmur32_hash(name)
    if name_hash is not None:
        _hash(name_hash)
    if index is not None:
        _index(nodes, index)
    children = [[] for node in nodes]
    meshes = [[] for node in nodes]
    for i, node in enumerate(nodes):
        if i and node["parent_bone"] < len(nodes):
            children[node["parent_bone"]].append(i)
    for i, mesh in enumerate(ir["meshes"]):
        meshes[int(mesh["transform_index"])].append(i)
    matches = []
    for i, node in enumerate(nodes):
        value = int(node["name_hash"])
        if (index is not None and index != i) or (name_hash is not None and name_hash != value):
            continue
        node.update(children=children[i], meshes=meshes[i], name_hash_hex=f"0x{value:08X}",
                    parent_index=None if i == 0 and not node["parent_bone"] else node["parent_bone"])
        if consistent:
            node["world_position"] = node["matrix"][12:15]
        matches.append(node)
    report.update(ok=True, file_id=ir["file_id"], file=str(path.parent / _MASTER),
                  sha256=_sha(original), matrix_consistent=consistent,
                  node_count=len(nodes), match_count=len(matches), nodes=matches)
    return report


def set_position(resource, index, expected, position, *, expect_hash=None, sha256=None, apply=False):
    """Change one local position and shift all affected world translations."""
    path, ir, payloads = _load(resource)
    original = payloads.get(_MASTER, b"")
    digest = _sha(original)
    if sha256 is not None and (not isinstance(sha256, str) or sha256.lower() != digest):
        raise CodecError(f"{_MASTER}: SHA-256 mismatch")
    nodes = _nodes(original, None)
    target = _index(nodes, index)
    if expect_hash is not None and _hash(expect_hash) != int(target["name_hash"]):
        raise CodecError(f"node {index}: expected name hash does not match")
    _check_tree(nodes)
    local = 16 + 64 * index + 36
    old, new = _xyz(expected), _xyz(position)
    if original[local:local + 12] != old:
        raise CodecError(f"node {index}: expected position does not match")
    start, end = _XYZ.unpack(old), _XYZ.unpack(new)
    if start == end:
        raise CodecError("no change after float32 conversion")

    # A pure translation leaves every basis unchanged. Apply the same world
    # delta once to each descendant, retaining original rounding on other axes.
    parent = nodes[target["parent_bone"]]["matrix"] if index else _IDENTITY
    shift = _project([b - a for a, b in zip(start, end)], parent)
    patches = [(local, new, f"/transforms/{index}/position")]
    affected = {index}
    for i in range(index, len(nodes)):
        node = nodes[i]
        if i != index and node["parent_bone"] not in affected:
            continue
        affected.add(i)
        offset = 16 + 64 * len(nodes) + 64 * i + 48
        world = node["matrix"][12:15]
        moved = _xyz([v + d if d else v for v, d in zip(world, shift)])
        if original[offset:offset+12] == moved:
            raise CodecError(f"node {i}: movement lost in world matrix at float32 precision")
        patches.append((offset, moved, f"/transforms/{i}/matrix/12:15"))

    before = _encode(ir, payloads, [])
    toc_start = UnitHeader.parse(before[0]).transform_info_offset
    if not toc_start or before[0][toc_start:toc_start + len(original)] != original:
        raise CodecError("could not locate transform table in encoded TOC")
    edited = bytearray(original)
    expected_toc = bytearray(before[0])
    ranges = []
    for offset, raw, field in patches:
        absolute = toc_start + offset
        edited[offset:offset+12] = raw
        expected_toc[absolute:absolute+12] = raw
        ranges.append({"field": field, "offset": offset, "toc_offset": absolute,
                       "before_hex": original[offset:offset+12].hex(), "after_hex": raw.hex()})
    payloads[_MASTER] = replacement = bytes(edited)
    warnings = []
    after = _encode(ir, payloads, warnings)
    if after != (expected_toc, before[1], before[2]):
        raise CodecError("unexpected changes outside transform position fields")
    _, masters = _readback(ir, after)
    if masters.get(_MASTER) != replacement:
        raise CodecError("transform table readback failed")
    updated = _nodes(masters[_MASTER], None)
    _check_tree(updated)
    warnings.append("resource.json transforms remain the original snapshot. Reread with transform list. "
                    "Skinning, animations, bounds and physics were not updated.")
    file = path.parent / _MASTER
    report = {
        "ok": True, "errors": [], "warnings": warnings, "applied": apply,
        "file": str(file), "file_id": ir["file_id"], "index": index,
        "name_hash": target["name_hash"], "position_before": list(start), "position_after": list(end),
        "world_before": target["matrix"][12:15], "world_after": updated[index]["matrix"][12:15],
        "affected_indices": sorted(affected), "ranges": ranges,
        "changed_fields": [record["field"] for record in ranges],
        "changed_bytes": sum(a != b for a, b in zip(original, replacement)),
        "sha256_before": digest, "sha256_after": _sha(replacement),
    }
    if apply:
        report["backup"] = str(_replace(file, original, replacement))
    return report


def _run(args):
    try:
        if args.action == "list":
            from .cli import load_names
            result = list_transforms(args.resource, index=args.index, name=args.name,
                                     name_hash=args.name_hash, names=load_names(args), physics=args.physics)
        else:
            result = set_position(args.resource, args.index, args.expect, args.position,
                                  expect_hash=args.expect_hash, sha256=args.sha256, apply=args.apply)
    except (SrkitError, StreamError, OSError, KeyError, IndexError, AttributeError, TypeError,
            ValueError, OverflowError, struct.error) as error:
        result = {"ok": False, "errors": [str(error)], "warnings": [], "applied": False}
    print(json.dumps(result, indent=None if args.json else 2, allow_nan=False))
    return int(not result["ok"])


def register_transform_commands(sub):
    transform = sub.add_parser("transform", help="inspect Unit nodes and move attachment positions")
    actions = transform.add_subparsers(dest="action", required=True)
    show = actions.add_parser("list", help="list local transforms, hierarchy and stored matrices")
    edit = actions.add_parser("set-position", help="preview or apply one local translation with descendants")
    for command in (show, edit):
        command.add_argument("resource", help="unpacked Unit directory or resource.json")
        command.add_argument("--json", action="store_true", help="compact JSON")
        command.set_defaults(func=_run)
    select = show.add_mutually_exclusive_group()
    select.add_argument("--index", type=int)
    select.add_argument("--name", help="exact case-sensitive node name, hashed locally")
    select.add_argument("--hash", type=lambda v: int(v, 0), dest="name_hash")
    show.add_argument("--hashlists", help="optional bone name dictionary directory")
    show.add_argument("--physics", help="compare all node hashes with a same-ID unpacked raw Physics")
    # argparse otherwise treats negative exponents such as -1.2e-7 as options.
    edit._negative_number_matcher = re.compile(r"^-(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?$")
    edit.add_argument("--index", type=int, required=True)
    edit.add_argument("--expect-hash", type=lambda v: int(v, 0), help="expected 32-bit name hash")
    edit.add_argument("--sha256", help="expected transform section SHA-256")
    for flag in ("--expect", "--position"):
        edit.add_argument(flag, nargs=3, type=float, metavar=("X", "Y", "Z"), required=True)
    edit.add_argument("--apply", action="store_true", help="back up and update the transform section")
