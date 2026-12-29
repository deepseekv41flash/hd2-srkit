"""Bounded, read-only inspection of embedded HD2 Havok 20190100 tagfiles."""

from __future__ import annotations

import math
import struct
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field

from ..errors import CodecError

__all__ = ["inspect_tagfile"]

# Only walk known containers. The TYPE extras are opaque and never drive reads.
_SECTIONS = {
    "TAG0": ({"SDKV", "DATA", "TYPE", "INDX"}, set()),
    "TYPE": ({"TST1", "TNA1", "FST1", "TBDY"}, {"TPTR", "THSH", "TPAD"}),
    "INDX": ({"ITEM", "PTCH"}, set()),
}
_INDEX_ONLY = {
    "hkaiPlaneVolume", "hkGeometry", "hknpCompoundShape", "hknpLodShape",
    "hknpCompressedMeshShape",
}
_ROOT_TYPES = {
    "hknpSphereShape": ("sphere", 1, 1),
    "hknpCapsuleShape": ("capsule", 2, 2),
    "hknpBoxShape": ("box", 5, 8),
    "hknpConvexShape": ("convex", 0, None),
}


class _Unsupported(Exception):
    """A structural variant for which no layout can be asserted."""


def _check(ok: bool, message: str) -> None:
    if not ok:
        raise CodecError(f"Havok: {message}")


def _sections(blob, start, end, report):
    parts = {}
    unknown = []

    def walk(parent, pos, stop):
        required, optional = _SECTIONS[parent]
        seen = set()
        while pos < stop:
            _check(stop - pos >= 8, f"truncated {parent} child header at {pos}")
            word, raw = struct.unpack_from(">I4s", blob, pos)
            name = raw.decode("ascii", "replace")
            size, flags = word & 0x3FFFFFFF, word >> 30
            _check(8 <= size <= stop - pos, f"{parent}/{name} outside parent at {pos}")
            _check(name not in seen, f"duplicate {parent}/{name} at {pos}")
            if len(report["sections"]) >= 64:
                raise _Unsupported("too many sections")
            seen.add(name)
            report["sections"].append({
                "parent": parent, "name": name, "offset": pos, "size": size, "flags": flags,
            })
            if name not in required | optional or flags != int(name not in _SECTIONS):
                unknown.append(f"{parent}/{name} flags={flags}")
            elif name in _SECTIONS:
                walk(name, pos + 8, pos + size)
            else:
                parts[name] = blob[pos + 8:pos + size]
            pos += size
        if required - seen:
            unknown.append(f"{parent} missing {sorted(required - seen)}")

    walk("TAG0", start + 8, end)
    if "SDKV" in parts:
        _check(len(parts["SDKV"]) == 8, "invalid SDKV length")
        report["sdk_version"] = bytes(parts["SDKV"]).decode("ascii", "replace")
    if unknown:
        raise _Unsupported(", ".join(unknown))
    if report["sdk_version"] != "20190100":
        raise _Unsupported("unrecognized SDK version")
    return parts


class _Packed:
    """Havok unsigned packed integers, restricted to the observed 32-bit forms."""

    def __init__(self, data):
        self.data = data
        self.pos = 0

    def number(self):
        _check(self.pos < len(self.data), "truncated packed integer")
        head = self.data[self.pos]
        self.pos += 1
        if head < 128:
            return head
        if head < 192:
            extra, mask = 1, 63
        elif head < 224:
            extra, mask = 2, 31
        elif head < 232:
            extra, mask = 3, 7
        elif head == 232:
            extra, mask = 4, 0
        else:
            raise _Unsupported("unknown packed integer prefix")
        self.pos += extra
        _check(self.pos <= len(self.data), "truncated packed integer")
        tail = self.data[self.pos - extra:self.pos]
        return ((head & mask) << (8 * extra)) | int.from_bytes(tail, "big")

    def index(self, table):
        value = self.number()
        _check(value < len(table), "invalid reflection table index")
        return value

    def finish(self):
        tail = self.data[self.pos:]
        _check(len(tail) <= 3 and not any(tail), "invalid reflection table padding")


@dataclass
class _Type:
    name: str
    parent: int = 0
    target: int = 0
    size: int = 0
    fields: dict[str, tuple[int, int]] = field(default_factory=dict)


def _strings(data):
    try:
        values = bytes(data).rstrip(b"\xff").decode("ascii").split("\0")
    except UnicodeDecodeError as exc:
        raise _Unsupported("unknown reflection string encoding") from exc
    _check(values[-1] == "", "unterminated reflection string")
    if any(len(s) > 256 for s in values):
        raise _Unsupported("oversized type or field name")
    return values[:-1]


def _types(parts):
    if any(len(parts[k]) > 65536 for k in ("TST1", "TNA1", "FST1", "TBDY")):
        raise _Unsupported("oversized reflection table")
    strings = _strings(parts["TST1"])
    r = _Packed(parts["TNA1"])
    count = r.number()
    _check(1 < count <= len(r.data), "invalid TNA1 count")
    types = [_Type("")]
    for _ in range(1, count):
        types.append(_Type(strings[r.index(strings)]))
        for _ in range(r.number()):
            r.index(strings)  # Parameter name.
            r.number()  # Type index or literal template value.
    r.finish()

    fields = _strings(parts["FST1"])
    r = _Packed(parts["TBDY"])
    seen = set()
    # Entries can be out of order. Some unused names have no descriptor.
    while r.pos < len(r.data) and r.data[r.pos]:
        index = r.index(types)
        _check(index and index not in seen, "invalid or duplicate TBDY descriptor")
        seen.add(index)
        desc = types[index]
        desc.parent = r.index(types)
        flags = r.number()
        if flags & ~0x3F:
            raise _Unsupported("unknown TBDY flags")
        if flags & 1:
            r.number()  # format
        if flags & 2:
            desc.target = r.index(types)
        if flags & 4:
            r.number()  # version
        if flags & 8:
            desc.size = r.number()
            r.number()  # alignment and flags
        if flags & 16:
            r.number()  # additional type flags
        if flags & 32:
            for _ in range(r.number()):
                name = fields[r.index(fields)]
                if r.number() & 0x80:
                    r.number()  # member attributes
                _check(name not in desc.fields, "duplicate TBDY field")
                desc.fields[name] = (r.number(), r.index(types))
    r.finish()
    return types


@dataclass(frozen=True)
class _Item:
    type_id: int
    offset: int
    count: int
    flags: int


def _lineage(types, type_id):
    seen = set()
    while type_id:
        _check(type_id not in seen, "cyclic type hierarchy")
        if len(seen) >= 64:
            raise _Unsupported("excessively deep type hierarchy")
        seen.add(type_id)
        yield type_id
        type_id = types[type_id].parent


def _items(parts, types):
    raw, data = parts["ITEM"], parts["DATA"]
    _check(len(raw) >= 24 and len(raw) % 12 == 0, "invalid ITEM table size")
    if len(raw) // 12 > 65536:
        raise _Unsupported("oversized ITEM table")
    _check(not any(raw[:12]), "invalid ITEM null entry")
    items = [_Item(0, 0, 0, 0)]
    spans = []
    for word, pos, count in struct.iter_unpack("<III", raw[12:]):
        tid, flags = word & 0xFFFFFF, word >> 24
        _check(0 < tid < len(types) and count > 0, "invalid ITEM type or count")
        if flags not in (16, 32):
            raise _Unsupported("unknown ITEM flags")
        _check(flags != 16 or count == 1, "invalid object count")
        chain = list(_lineage(types, tid))
        stride = next((types[t].size for t in chain if types[t].size), None)
        if not stride:
            raise _Unsupported("missing ITEM type size")
        end = pos + count * stride
        _check(end <= len(data), f"ITEM {len(items)} outside DATA")
        spans.append((pos, end))
        items.append(_Item(tid, pos, count, flags))
    # ITEM order is reference order. Objects and arrays interleave in DATA.
    spans.sort()
    _check(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), "overlapping ITEM spans")
    _check(items[1].flags == 16 and items[1].offset == 0, "invalid root ITEM")
    return items, spans


def _patches(parts, types, items, spans):
    raw, data = parts["PTCH"], parts["DATA"]
    if len(raw) > 1024 * 1024:
        raise _Unsupported("oversized PTCH table")
    pos = 0
    patches = {}
    starts = [lo for lo, _ in spans]
    while pos < len(raw):
        _check(len(raw) - pos >= 8, "truncated PTCH group")
        tid, count = struct.unpack_from("<II", raw, pos)
        pos += 8
        _check(0 < tid < len(types) and count <= (len(raw) - pos) // 4, "invalid PTCH group")
        desc = types[tid]
        widths = {"hkArray": 16, "hkRelArray32": 8, "hkRefPtr": 8}
        if desc.size != widths.get(desc.name):
            raise _Unsupported("unknown PTCH type or width")
        for _ in range(count):
            slot = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            owner = bisect_right(starts, slot) - 1
            _check(owner >= 0 and slot + desc.size <= spans[owner][1]
                   and not slot % 4 and slot not in patches, "invalid PTCH offset")
            index = struct.unpack_from("<I", data, slot)[0]
            _check(0 < index < len(items), "invalid PTCH reference")
            item = items[index]
            expected = 16 if desc.name == "hkRefPtr" else 32
            _check(item.flags == expected and desc.target in _lineage(types, item.type_id),
                   "PTCH target type mismatch")
            patches[slot] = (tid, index)
    return patches


def _geometry(data, types, items, patches, report, item_index=1, *, triangles=False):
    """Decode geometry at an ITEM's DATA offset, retaining global patch positions."""
    base = items[item_index].offset
    root = types[items[item_index].type_id]
    triangle = triangles and root.name == "hknpTriangleShape"
    if root.name in _INDEX_ONLY:
        return
    if root.name not in _ROOT_TYPES and not triangle:
        raise _Unsupported(f"unknown root object {root.name}")

    def require(condition):
        if not condition:
            raise _Unsupported(f"unrecognized {root.name} layout")

    def member(owner, name, offset, type_name, size):
        actual, tid = owner.fields.get(name, (None, 0))
        desc = types[tid]
        require(actual == offset and desc.name == type_name and offset + size <= owner.size)
        require(next((types[t].size for t in _lineage(types, tid) if types[t].size), None) == size)
        return tid

    kind, code, expected_count = ("triangle", 4, 3) if triangle else _ROOT_TYPES[root.name]
    convex = root if kind == "convex" else types[root.parent]
    shape = types[convex.parent]
    require(root.size == (176 if kind == "box" else 112))
    require(convex.name == "hknpConvexShape" and convex.size == 112)
    require(shape.name == "hknpShape" and shape.size == 56)
    member(shape, "type", 26, "hkEnum", 1)
    member(shape, "convexRadius", 32, "hkReal", 4)
    hull = types[member(convex, "hull", 60, "hknpConvexHull", 48)]
    array_id = member(hull, "vertices", 0, "hkRelArray32", 8)
    point = types[types[array_id].target]
    require(point.name == "hkFloat3" and point.size == 12)
    for i, axis in enumerate("xyz"):
        member(point, axis, i * 4, "float", 4)

    _check(data[base+26] == code, "shape discriminator mismatch")
    radius = struct.unpack_from("<f", data, base+32)[0]
    _check(math.isfinite(radius) and radius >= 0 and (kind in ("convex", "triangle") or radius > 0),
           "invalid convex radius")
    patch_type, item_id = patches.get(base+60, (None, None))
    _check(patch_type == array_id, "missing or mismatched hull.vertices patch")
    item = items[item_id]
    _check(item.type_id == types[array_id].target, "invalid vertex ITEM type")
    _check(expected_count is None or item.count == expected_count, "invalid hull vertex count")
    if item.count > 4096:
        raise _Unsupported("oversized convex hull")
    vertices = [list(v) for v in struct.iter_unpack(
        "<3f", data[item.offset:item.offset + 12 * item.count]
    )]
    _check(all(math.isfinite(x) for v in vertices for x in v), "non-finite hull vertex")
    report["hull"] = {
        "vertex_item": item_id, "vertex_count": item.count, "convex_radius": radius,
        "min": [min(axis) for axis in zip(*vertices)],
        "max": [max(axis) for axis in zip(*vertices)],
    }
    if kind == "sphere":
        report["primitive"] = {"kind": kind, "center": vertices[0], "radius": radius}
    elif kind == "capsule":
        report["primitive"] = {
            "kind": kind, "a": vertices[0], "b": vertices[1], "radius": radius,
        }
    elif kind == "box":
        member(root, "obb", 112, "hkTransformf", 64)
        obb = list(struct.iter_unpack("<4f", data[base+112:base+176]))
        axes = [list(column[:3]) for column in obb[:3]]
        half = [column[3] for column in obb[:3]]
        center = list(obb[3][:3])
        _check(all(math.isfinite(x) for column in obb for x in column), "non-finite obb")
        _check(all(x >= 0 for x in half), "negative box extent")
        for i, axis in enumerate(axes):
            for j in range(i + 1):
                dot = sum(a * b for a, b in zip(axis, axes[j]))
                _check(abs(dot - int(i == j)) < 1e-4, "invalid box axes")
        for i, vertex in enumerate(vertices):
            predicted = [
                center[c] + sum((-1 if (i >> k) & 1 else 1) * half[k] * axes[k][c]
                                for k in range(3))
                for c in range(3)
            ]
            _check(all(math.isclose(x, y, rel_tol=1e-5, abs_tol=1e-5)
                       for x, y in zip(predicted, vertex)), "obb and hull vertices disagree")
        report["primitive"] = {
            "kind": kind, "center": center, "axes": axes, "half_extents": half,
            "convex_radius": radius, "vertices": vertices,
        }
    return vertices


def _tag_tables(blob, start, end, report):
    _check(0 <= start <= end <= len(blob) and end - start >= 8, "invalid TAG0 bounds")
    word, magic = struct.unpack_from(">I4s", blob, start)
    _check(magic == b"TAG0" and word == end - start, f"invalid TAG0 header at {start}")
    parts = _sections(memoryview(blob), start, end, report)
    types = _types(parts)
    items, spans = _items(parts, types)
    patches = _patches(parts, types, items, spans)
    return parts["DATA"], types, items, patches


def inspect_tagfile(blob: bytes, start: int, end: int) -> dict:
    """Inspect exactly one tagfile in blob[start:end], starting at its BE size word.

    Section offsets refer to the original blob. The caller locates tagfiles in
    the enclosing resource. This function never scans for magic or reads adjacent
    bytes. Geometry, when present, belongs to the root object in shape space.
    """
    report = {
        "offset": start, "size": end - start, "sdk_version": None, "sections": [],
        "status": "unsupported", "root_type": None, "type_count": 0, "item_count": 0,
        "object_counts": {}, "patch_count": 0, "hull": None, "primitive": None,
    }
    try:
        data, types, items, patches = _tag_tables(blob, start, end, report)
        report.update(
            type_count=len(types) - 1, item_count=len(items) - 1,
            patch_count=len(patches), root_type=types[items[1].type_id].name,
            object_counts=dict(Counter(types[i.type_id].name for i in items if i.flags == 16)),
        )
        _geometry(data, types, items, patches, report)
        report["status"] = "parsed"
    except _Unsupported as exc:
        report["reason"] = str(exc)
    return report
