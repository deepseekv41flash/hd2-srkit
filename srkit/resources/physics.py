"""Bounded Stingray Physics reader and exact-source, fixed-width edits."""

from __future__ import annotations

import json
import math
import struct
from hashlib import sha256

from ..errors import CodecError
from ..util.ids import TYPE_PHYSICS
from .base import BLOB_NAMES, DecodedResource, Payload, ResourceCodec, register
from .havok import inspect_tagfile
from .raw import raw_codec

__all__ = ["PhysicsCodec", "parse_physics", "codec", "mass_edit"]


def _u32(blob, offset):
    return struct.unpack_from("<I", blob, offset)[0]


def _hash(blob, offset):
    return f"0x{_u32(blob, offset):08X}"


def _ranges(blob, base, end, count_at, minimum):
    if count_at + 4 > end:
        raise CodecError(f"physics: missing count at {count_at:#x}")
    count = _u32(blob, count_at)
    table_end = count_at + 4 + 4 * count
    if table_end > end:
        raise CodecError(f"physics: truncated offset table at {count_at:#x}")
    start = None
    for i in range(count + 1):
        limit = end if i == count else base + _u32(blob, count_at + 4 + 4*i)
        if limit > end or limit < table_end or (i < count and limit % 16):
            raise CodecError(f"physics: invalid record offset {limit:#x}")
        if start is not None:
            if start + minimum > limit:
                raise CodecError(f"physics: short or overlapping record at {start:#x}")
            yield start, limit
        start = limit


def _shape(blob, r, stop):
    length, delta = struct.unpack_from("<II", blob, r + 0x88)
    if not length and not delta:
        return None
    start = r + delta
    if (delta != 0x90 or length < 0x28 or start + length > stop
            or blob[start:start+4] != b"SH  "
            or struct.unpack_from("<II", blob, start+8) != (0x20, length-0x20)):
        raise CodecError(f"physics: invalid SH range at R {r:#x}")
    info = inspect_tagfile(blob, start + 0x20, start + length)
    return dict(offset=start, size=length, tagfile=info)


def _extra_tags(blob, start, end, warnings):
    """Inventory standalone candidates in gaps. Never infer an R owner from proximity."""
    while (marker := blob.find(b"TAG0", start+4, end)) != -1:
        pos = marker - 4
        size = struct.unpack_from(">I", blob, pos)[0]
        if size >= 8 and pos + size <= end:
            try:
                item = inspect_tagfile(blob, pos, pos+size)
            except CodecError as exc:
                warnings.append(f"unlinked TAG0 at {pos:#x}: {exc}")
            else:
                yield item
                start = pos + size
                continue
        else:
            warnings.append(f"unbounded TAG0 candidate at {pos:#x}")
        start = marker


# Normalise just the candidate float before comparing the complete known template.
# This permits a previously edited, re-extracted resource but rejects new layouts.
_VEHICLES = {
    0xCC21C7FFD3EBEFB9: (0x120, 3000, "9a18bbd59cdbca37b7de3ec479e64004eed17fbe516c7240d25324c7d49ad812"),
    0x9B2140378640432E: (0x130, 2500, "f138bdb86715449364c76e598f1ae696736acc076044602cd211033684b5cbdc"),
    0x2D85BFE3D8717FE5: (0x120, 7500, "8c92eb08c18f43bed3bb5ab4496597e5a8267714c560a836eb572b800cc894ad"),
}


def _known_mass(blob, file_id, bodies):
    if file_id not in _VEHICLES or not bodies:
        return False
    offset, stock, fingerprint = _VEHICLES[file_id]
    body = bodies[0]
    if (body["mass_offset"] != offset or body["node_hash"] != "0x4A182741"
            or body["flags"] != 0x111 or (body["mass_candidate"] or 0) <= 0):
        return False
    original = blob[:offset] + struct.pack("<f", stock) + blob[offset+4:]
    return sha256(original).hexdigest() == fingerprint


def parse_physics(blob: bytes, file_id: int) -> dict:
    """All offsets in the returned layout are absolute within the TOC blob."""
    blob = bytes(blob)
    if (len(blob) < 0x68 or struct.unpack_from("<QQI", blob) != (TYPE_PHYSICS, file_id, len(blob))
            or struct.unpack_from("<QQ", blob, 0x38) != (file_id, file_id)):
        raise CodecError("physics: invalid type, embedded FileID or TOC length")
    pr, ar, end = struct.unpack_from("<4sII", blob, 0x48)
    if pr != b"PR  " or ar != 0x60 or not 0x68 <= end <= len(blob) or blob[ar:ar+4] != b"AR  ":
        raise CodecError("physics: unsupported PR / AR directory")
    bodies, unlinked, warnings = [], [], []
    cursor = ar
    linked = children_count = 0
    known_body_layout = True
    for i, (b, stop) in enumerate(_ranges(blob, ar, end, ar+4, 0x3C)):
        if blob[b+0x14:b+0x30] != b"\xff" * 28:
            known_body_layout = False
            warnings.append(f"B[{i}] has an unrecognised reserved block")
        mass = struct.unpack_from("<f", blob, b+0x10)[0]
        if not math.isfinite(mass):
            warnings.append(f"B[{i}] has a non-finite mass candidate")
            mass = None
        children = []
        for j, (r, limit) in enumerate(_ranges(blob, b, stop, b+0x38, 0x90)):
            sh = _shape(blob, r, limit)
            if sh:
                if sh["tagfile"]["status"] != "parsed":
                    warnings.append(f"B[{i}].R[{j}] has an unsupported Havok layout")
                unlinked.extend(_extra_tags(blob, cursor, sh["offset"], warnings))
                cursor = sh["offset"] + sh["size"]
                linked += 1
            children.append(dict(index=j, offset=r, end=limit, flags=_u32(blob, r),
                                 material_hash=_hash(blob, r+4), group_hash=_hash(blob, r+8),
                                 node_hash=_hash(blob, r+12), sh=sh,
                                 shape=sh["tagfile"]["primitive"] if sh else None))
        children_count += len(children)
        bodies.append(dict(index=i, offset=b, end=stop, node_hash=_hash(blob, b+8),
                           flags=_u32(blob, b+12), mass_candidate=mass, mass_offset=b+0x10,
                           children=children))
    unlinked.extend(_extra_tags(blob, cursor, len(blob), warnings))
    if any(tag["status"] != "parsed" for tag in unlinked):
        warnings.append("Unsupported unlinked Havok layout")
    return dict(file_id=str(file_id), size=len(blob), ar_offset=ar, ar_end=end,
                known_body_layout=known_body_layout,
                bodies=bodies, unlinked_tagfiles=unlinked, warnings=warnings,
                mass_editable=_known_mass(blob, file_id, bodies),
                counts=dict(bodies=len(bodies), children=children_count, sh=linked,
                            tagfiles=linked+len(unlinked), unlinked=len(unlinked)))


def _as_float(value):
    if type(value) not in (int, float) or not 0 < value <= float.fromhex("0x1.fffffep127"):
        raise CodecError("physics: mass must be a finite positive float32")
    bits = struct.pack("<f", value)
    if not struct.unpack("<f", bits)[0]:
        raise CodecError("physics: mass underflows float32")
    return bits


def mass_edit(toc, layout, *, body, offset, expect, mass, sha256_hex):
    if not layout["mass_editable"]:
        raise CodecError("physics: mass editing requires a verified vehicle template")
    if type(body) is not int or body != 0 or type(offset) is not int or offset != layout["bodies"][0]["mass_offset"]:
        raise CodecError("physics: body or mass offset mismatch")
    if sha256(toc).hexdigest() != sha256_hex:
        raise CodecError("physics: stale TOC SHA-256")
    if toc[offset:offset+4] != _as_float(expect):
        raise CodecError("physics: expected mass does not match")
    value = _as_float(mass)
    if toc[offset:offset+4] == value:
        raise CodecError("physics: unchanged mass at float32 precision")
    return toc[:offset] + value + toc[offset+4:]


def _metadata(blobs):
    return {name: dict(size=len(b), sha256=sha256(b).hexdigest()) for name, b in zip(BLOB_NAMES, blobs)}


def apply_edit(toc, layout, edit):
    if not layout["known_body_layout"] or not isinstance(edit, dict):
        raise CodecError("physics: unsupported body layout or invalid edit")
    if edit.get("op") == "resize" and set(edit) == {"op", "sha256_hex", "body", "child", "radius", "length"}:
        from ..physics_resize import resize
        if sha256(toc).hexdigest() != edit["sha256_hex"]:
            raise CodecError("physics: stale TOC SHA-256")
        return resize(toc, layout, **{k: edit[k] for k in ("body", "child", "radius", "length")})
    if edit.get("op") == "vehicle" and set(edit) == {"op", "sha256_hex", "field", "slot", "offset", "expect", "value"}:
        from ..physics_vehicle import set_vehicle
        if sha256(toc).hexdigest() != edit["sha256_hex"]:
            raise CodecError("physics: stale TOC SHA-256")
        return set_vehicle(toc, layout, **{k: edit[k] for k in ("field", "slot", "offset", "expect", "value")})
    if edit.get("op") == "forge" and set(edit) == {"op", "recipe", "sha256_hex"}:
        from ..physics_forge import forge
        if sha256(toc).hexdigest() != edit["sha256_hex"]:
            raise CodecError("physics: stale TOC SHA-256")
        return forge(toc, layout, edit["recipe"])
    if edit.get("op") == "mass" and set(edit) == {"op", "body", "offset", "expect", "mass", "sha256_hex"}:
        params = {k: v for k, v in edit.items() if k != "op"}
        new = mass_edit(toc, layout, **params)
        pos = edit["offset"]
        return new, dict(body=edit["body"], offset=pos, before=struct.unpack_from("<f", toc, pos)[0],
                         after=struct.unpack_from("<f", new, pos)[0],
                         changed_bytes=sum(a != b for a, b in zip(toc[pos:pos+4], new[pos:pos+4])))
    if (edit.get("op") == "transplant" and
            set(edit) == {"op", "body", "child", "donor_body", "donor_child", "sha256_hex"}):
        from ..physics_shape import transplant
        if sha256(toc).hexdigest() != edit["sha256_hex"]:
            raise CodecError("physics: stale TOC SHA-256")
        return transplant(toc, layout, edit["body"], edit["child"], edit["donor_body"], edit["donor_child"])
    raise CodecError("physics: unsupported edit fields")


def _canonical(data):
    try:
        return json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))
    except (ValueError, TypeError) as exc:
        raise CodecError("physics: invalid JSON metadata") from exc


class PhysicsCodec(ResourceCodec):
    name = "physics"
    type_ids = (TYPE_PHYSICS,)
    handles = BLOB_NAMES

    def decode(self, entry, names, options=None):
        blobs = tuple(bytes(getattr(entry, kind+"_data")) for kind in BLOB_NAMES)
        toc = blobs[0]
        if toc[0x48:0x4C] != b"PR  ":
            decoded = raw_codec().decode(entry, names)
            decoded.ir["note"] = "physics: unknown envelope retained as raw"
            return decoded
        layout = parse_physics(toc, entry.file_id)
        if not layout["known_body_layout"]:
            decoded = raw_codec().decode(entry, names)
            decoded.ir["note"] = "physics: unknown B layout retained as raw"
            return decoded
        ir = self.base_ir(entry, self.name)
        ir.update(version=1, blobs=_metadata(blobs), layout=layout, edits=[])
        return DecodedResource(ir, [Payload(kind+".bin", data, note="Physics source, edit via srkit physics")
                                    for kind, data in zip(BLOB_NAMES, blobs) if data])

    def encode(self, ir, payloads, entry, names):
        base = self.base_ir(entry, self.name)
        if (entry.type_id != TYPE_PHYSICS or any(ir.get(k) != v for k, v in base.items())
                or type(ir.get("version")) is not int or ir["version"] != 1
                or set(ir) - set(base) - {"version", "blobs", "layout", "edits", "payloads", "source"}):
            raise CodecError("physics: resource identity, version or fields changed")
        blobs = tuple(bytes(payloads.get(name+".bin", b"")) for name in BLOB_NAMES)
        if (set(payloads) - {name+".bin" for name in BLOB_NAMES}
                or _canonical(ir.get("blobs")) != _canonical(_metadata(blobs))):
            raise CodecError("physics: missing or changed source blob")
        toc, gpu, stream = blobs
        layout = parse_physics(toc, entry.file_id)
        if _canonical(layout) != _canonical(ir.get("layout")):
            raise CodecError("physics: layout is derived and read-only")
        edits = ir.get("edits")
        if not isinstance(edits, list):
            raise CodecError("physics: expected a list of edits")
        for edit in edits:
            toc, _ = apply_edit(toc, layout, edit)
            layout = parse_physics(toc, entry.file_id)
        return toc, gpu, stream


codec = register(PhysicsCodec())
