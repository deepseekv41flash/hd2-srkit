"""Optional offline joins to global materials, animation IDs and standalone Unit data."""

from __future__ import annotations

from hashlib import sha256
import math
from pathlib import Path
import struct

from .errors import CodecError
from .resources import havok
from .transform_tools import _nodes, _check_tree


def _require(test, label):
    if not test:
        raise CodecError("physics: " + label)


def _u32(blob, offset):
    _require(0 <= offset <= len(blob)-4, "offset outside reference data")
    return struct.unpack_from("<I", blob, offset)[0]


def _array(blob, start, count_at, limit, minimum):
    count = _u32(blob, count_at)
    end = count_at + 4 + 4*count
    _require(end <= limit, "truncated State Machine offset table")
    positions = [start + _u32(blob, count_at+4+4*i) for i in range(count)]
    for pos, stop in zip(positions, positions[1:]+[limit]):
        _require(end <= pos and pos+minimum <= stop, "invalid State Machine child range")
        yield pos, stop


def animation_references(blob):
    """Read the observed layer/state variant without editing the state machine."""
    top = _u32(blob, 8)
    _require(80 <= top <= len(blob)-4, "unsupported State Machine layers")
    ids, layers = {}, []
    for layer, limit in _array(blob, top, top, len(blob), 12):
        default = _u32(blob, layer+4)
        _require(default < _u32(blob, layer+8), "invalid State Machine default")
        states = []
        for state, end in _array(blob, layer, layer+8, limit, 144):
            count, delta = struct.unpack_from("<II", blob, state+12)
            _require(not count or (delta >= 144 and state+delta+8*count <= end),
                     "invalid State Machine animation range")
            animations = [str(struct.unpack_from("<Q", blob, state+delta+i*8)[0]) for i in range(count)]
            ids.update(dict.fromkeys(animations))
            states.append(dict(offset=state, animations=animations))
        layers.append(dict(offset=layer, default=default, states=states))
    return dict(layers=layers, animation_ids=list(ids), animation_count=len(ids))


def unit_tree(path, file_id, names=None):
    """An isolated .unit lacks the archive directory identity. Require an explicit binding."""
    return unit_tree_bytes(Path(path).read_bytes(), file_id, names)


def unit_tree_bytes(data, file_id, names=None):
    _require(type(file_id) is int and 0 < file_id < 1 << 64, "standalone Unit requires --unit-id")
    start = _u32(data, 0x34)
    _require(0x80 <= start <= len(data)-16, "invalid Unit transform offset")
    nodes = _nodes(data[start:], names)
    _check_tree(nodes)
    for node in nodes:
        node.update(parent_index=node["parent_bone"] if node["index"] else None,
                    world_position=node["matrix"][12:15], meshes=[],
                    name_hash_hex=f"0x{int(node['name_hash']):08X}")
    return dict(file_id=str(file_id), nodes=nodes, sha256=sha256(data).hexdigest(),
                matrix_consistent=True, node_count=len(nodes),
                warnings=["Standalone Unit identity supplied by caller. Check the package and version."])


def _material_table(blob):
    _require(len(blob) >= 120 and struct.unpack_from("<Q", blob)[0] == 0xF7A09F8BB35A1D49
             and _u32(blob, 16) == len(blob), "expected global Havok properties")
    base = _u32(blob, 40)
    pos = base + 32
    _require(base >= 0x50 and pos+8 <= len(blob) and blob[pos+4:pos+8] == b"TAG0",
             "invalid material TAG0 offset")
    length = struct.unpack_from(">I", blob, pos)[0]
    _require(length >= 8 and pos+length <= len(blob) and _u32(blob, base) == length+36,
             "invalid material TAG0 length")
    report = dict(sections=[])
    parts = havok._sections(memoryview(blob), pos, pos+length, report)
    types = havok._types(parts)
    items, _ = havok._items(parts, types)
    data = parts["DATA"]
    _require(len(items) >= 3 and _u32(data, 0) == 2, "missing materials array")
    array, desc = types[items[1].type_id], types[items[2].type_id]
    _require(array.name == "hkArray" and array.target == items[2].type_id and items[2].flags == 32
             and desc.name == "hknpMaterial" and desc.size == 80, "unsupported material layout")
    fields = {"name": 0, "flags": 12, "dynamicFriction": 18, "staticFriction": 20,
              "restitution": 22, "userData": 72}
    for field, expected in fields.items():
        offset, tid = desc.fields.get(field, (-1, 0))
        _require(offset == expected, "unexpected material member " + field)
        if expected in (18, 20, 22):
            _require(types[tid].name == "hkHalf16" and types[tid].size == 2, "unknown coefficient type")
    name_type = desc.fields["name"][1]
    # This table uses hkStringPtr patches, distinct from hknpShape object references.
    count = items[2].count
    _require(count <= 65536 and types[name_type].name == "hkStringPtr"
             and len(parts["PTCH"]) == 20 + 4*count, "invalid material patch count")
    slots = [items[2].offset + i*80 for i in range(count)]
    _require(list(struct.unpack(f"<{5+count}I", parts["PTCH"])) ==
             [items[1].type_id, 1, 0, name_type, count, *slots], "unexpected material patch table")
    materials = {}
    for i, start in enumerate(slots):
        name_id = _u32(data, start)
        _require(0 < name_id < len(items), "invalid material name")
        name = items[name_id]
        _require(types[name.type_id].name == "char" and name.flags == 32, "invalid material string type")
        raw = bytes(data[name.offset:name.offset+name.count])
        _require(raw.endswith(b"\0") and b"\0" not in raw[:-1], "invalid material string")
        key = f"0x{_u32(data, start+72):08X}"
        _require(key not in materials, "ambiguous material key " + key)
        values = {}
        for label, offset in (("dynamic_friction", 18), ("static_friction", 20), ("restitution", 22)):
            # hkHalf16 stores the high 16 bits of binary32, not IEEE binary16.
            value = struct.unpack("<f", b"\0\0" + data[start+offset:start+offset+2])[0]
            _require(math.isfinite(value), "invalid material coefficient")
            values[label] = value
        materials[key] = dict(index=i, name=raw[:-1].decode("utf8"), flags=_u32(data, start+12), **values)
    return materials


def read_materials(blob):
    try:
        return _material_table(blob)
    except (havok._Unsupported, UnicodeError, struct.error) as exc:
        raise CodecError(f"physics: unsupported global material table: {exc}") from exc
