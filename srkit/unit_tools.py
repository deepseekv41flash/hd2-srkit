"""Preview and apply bounded edits to one unpacked srkit/unit resource."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import tempfile
from pathlib import Path

from .container.package import TocEntry
from .errors import CodecError, SrkitError
from .resources import decode_entry, encode_entry
from .resources.unit import UnitHeader, validate_unit
from .util.binary import StreamError
from .util.ids import NameTable, TYPE_UNIT
from .workspace import RESOURCE_FILE, _read_resource

__all__ = ["inspect_unit", "patch_raw", "set_light", "set_material"]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load(resource):
    path = Path(resource)
    if path.is_dir():
        path /= RESOURCE_FILE
    if path.name != RESOURCE_FILE or path.is_symlink():
        raise CodecError("expected a workspace resource directory or resource.json")
    ir, payloads = _read_resource(str(path), str(path.parent))
    if ir.get("format") != "srkit/unit" or int(ir.get("type_id", 0)) != TYPE_UNIT:
        raise CodecError(f"{path}: expected an unpacked srkit/unit")
    return path, ir, payloads


def _encode(ir, payloads, warnings):
    return encode_entry(ir, payloads, TocEntry(file_id=int(ir["file_id"]), type_id=TYPE_UNIT),
                        NameTable(), warnings=warnings)


def _readback(ir, blobs):
    entry = TocEntry(file_id=int(ir["file_id"]), type_id=TYPE_UNIT)
    entry.set_data(*blobs)
    decoded = decode_entry(entry, NameTable())
    masters = {p.name: p.data for p in decoded.payloads if not p.view}
    if _encode(decoded.ir, masters, []) != blobs:
        raise CodecError("unit bytes changed on readback")
    return decoded.ir, masters


def inspect_unit(resource) -> dict:
    """Validate input, then check that the encoded unit can be read back exactly."""
    path, ir, payloads = _load(resource)
    result = validate_unit(ir, payloads)
    result.update(ok=False, path=str(path), file_id=ir.get("file_id"), version=ir.get("version"))
    if result["errors"]:
        return result
    blobs = _encode(ir, payloads, [])
    decoded, _ = _readback(ir, blobs)
    result.update(
        ok=True,
        sizes=dict(zip(("toc", "gpu", "stream"), map(len, blobs))),
        counts={k: len(decoded.get(k, [])) for k in ("streams", "meshes", "lights", "transforms")},
        lights=[{"index": i, "name_hash": light["name_hash"], "type": light["type"],
                 "bone_index": light["bone_index"], "color": light["color"],
                 "intensity": light["intensity"]}
                for i, light in enumerate(decoded["lights"])],
        materials=[{"slot_id": m["slot_id"], "material_id": m["material_id"]}
                   for m in decoded["materials"]],
        opaque_sections=decoded["opaque_sections"],
    )
    return result


def _replace(path: Path, original: bytes, edited: bytes) -> Path:
    """Back up only the target file, then publish with a same-directory replace."""
    if path.is_symlink() or path.read_bytes() != original:
        raise CodecError(f"{path}: target changed, reload before applying")
    backup = path.with_name(f"{path.name}.{_sha(original)[:16]}.bak")
    if not backup.exists():
        with backup.open("xb") as handle:
            handle.write(original)
    if backup.is_symlink() or backup.read_bytes() != original:
        raise CodecError(f"could not verify backup {backup}")
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(handle.name)
    try:
        with handle:
            handle.write(edited)
        if temp.read_bytes() != edited or path.read_bytes() != original:
            raise CodecError("file changed during edit; refusing to replace it")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    if path.read_bytes() != edited:
        raise CodecError(f"readback failed; original saved at {backup}")
    return backup


def _finish(path, original, edited, before, after, offset, old, new, field, warnings, apply):
    toc, gpu, stream = before
    if old == new or original == edited:
        raise CodecError("no change requested")
    if toc[offset:offset + len(old)] != old:
        raise CodecError("original value missing at the expected TOC offset")
    expected = toc[:offset] + new + toc[offset + len(old):]
    if after != (expected, gpu, stream):
        raise CodecError("unexpected changes outside the requested TOC field")
    result = {
        "ok": True, "errors": [], "warnings": warnings, "applied": apply,
        "file": str(path), "changed_fields": [field], "toc_offset": offset,
        "before_hex": old.hex(), "after_hex": new.hex(),
        "changed_bytes": sum(a != b for a, b in zip(old, new)),
        "size_before": len(original), "size_after": len(edited),
        "sha256_before": _sha(original), "sha256_after": _sha(edited),
    }
    if apply:
        result["backup"] = str(_replace(path, original, edited))
    return result


def patch_raw(resource, section: str, offset: int, expected: bytes, replacement: bytes,
              sha256: str, *, apply: bool = False) -> dict:
    """Change an exact byte range in an existing opaque section. No semantic inference."""
    path, ir, payloads = _load(resource)
    name = f"opaque_{section}.bin"
    if section not in ir["opaque_sections"] or name not in payloads:
        raise CodecError(f"unknown or missing opaque section: {section}")
    original = payloads[name]
    if _sha(original) != sha256.lower():
        raise CodecError(f"{name}: SHA-256 mismatch")
    if not expected or len(expected) != len(replacement):
        raise CodecError("expected and replacement bytes must have the same nonzero length")
    end = offset + len(expected)
    if offset < 0 or end > len(original):
        raise CodecError(f"{name}: range outside section")
    if original[offset:end] != expected:
        raise CodecError(f"{name}: expected bytes differ at offset {offset}")
    before = _encode(ir, payloads, [])
    payloads[name] = edited = original[:offset] + replacement + original[end:]
    warnings = []
    after = _encode(ir, payloads, warnings)
    decoded, masters = _readback(ir, after)
    if masters.get(name) != edited or section not in decoded["section_offsets"]:
        raise CodecError("opaque section could not be verified on readback")
    warnings.append("Only the raw byte range was checked. Internal semantics are unverified.")
    return _finish(path.parent / name, original, edited, before, after,
                   decoded["section_offsets"][section] + offset, expected, replacement,
                   f"{name}[{offset}:{end}]", warnings, apply)


def _load_json_edit(resource):
    path, ir, payloads = _load(resource)
    original = path.read_bytes()
    if json.loads(original) != ir:
        raise CodecError("resource.json changed during read")
    return path, ir, payloads, original


def _json_bytes(ir, original):
    newline = "\r\n" if b"\r\n" in original else "\n"
    return (json.dumps(ir, indent=1, ensure_ascii=False) + "\n").replace("\n", newline).encode()


def _intensity_bits(value):
    if type(value) not in (int, float) or not 0 <= value <= float.fromhex("0x1.fffffep127"):
        raise CodecError("light intensity must be a finite, non-negative float32")
    bits = struct.pack("<f", value)
    if value and not struct.unpack("<f", bits)[0]:
        raise CodecError("light intensity underflows float32")
    return bits


def set_light(resource, index: int, expected: float, intensity: float, *, apply=False) -> dict:
    """Change one light's intensity, comparing and reporting stored float32 values."""
    path, ir, payloads, original = _load_json_edit(resource)
    if type(index) is not int or not 0 <= index < len(ir.get("lights", [])):
        raise CodecError(f"light index {index!r} out of range")
    light = ir["lights"][index]
    old, new = _intensity_bits(expected), _intensity_bits(intensity)
    if _intensity_bits(light["intensity"]) != old:
        raise CodecError(f"light {index}: expected intensity does not match")
    before = _encode(ir, payloads, [])
    # LightList has a 16-byte header. Each 112-byte Light begins with
    # name_hash, bone_index and three color floats, then intensity.
    offset = UnitHeader.parse(before[0]).light_list_offset + 16 + 112 * index + 20
    light["intensity"] = struct.unpack("<f", new)[0]
    edited = _json_bytes(ir, original)
    warnings = []
    after = _encode(ir, payloads, warnings)
    decoded, _ = _readback(ir, after)
    if _intensity_bits(decoded["lights"][index]["intensity"]) != new:
        raise CodecError("light intensity readback failed")
    result = _finish(path, original, edited, before, after, offset, old, new,
                     f"/lights/{index}/intensity", warnings, apply)
    result.update(intensity_before=struct.unpack("<f", old)[0], intensity_after=light["intensity"])
    return result


def set_material(resource, slot: int, expected: int, material: int, *, apply=False) -> dict:
    """Change one unambiguous material FileID. Keep the slot and mesh bindings intact."""
    path, ir, payloads, original = _load_json_edit(resource)
    before = _encode(ir, payloads, [])
    matches = [i for i, m in enumerate(ir["materials"]) if int(m["slot_id"]) == slot]
    if len(matches) != 1:
        raise CodecError(f"expected exactly one entry for slot {slot}, found {len(matches)}")
    index = matches[0]
    item = ir["materials"][index]
    if int(item["material_id"]) != expected:
        raise CodecError(f"slot {slot}: expected material ID does not match")
    item["material_id"] = str(material)
    item["material_name"] = ""  # the previous display name is no longer applicable
    edited = _json_bytes(ir, original)
    warnings = []
    after = _encode(ir, payloads, warnings)
    decoded, _ = _readback(ir, after)
    if decoded["materials"][index]["material_id"] != str(material):
        raise CodecError("material ID readback failed")
    offset = UnitHeader.parse(before[0]).materials_offset + 4 + 4 * len(ir["materials"])
    warnings.append("Target material availability was not checked against a game archive.")
    return _finish(path, original, edited, before, after, offset + index * 8,
                   struct.pack("<Q", expected), struct.pack("<Q", material),
                   f"/materials/{index}/material_id", warnings, apply)


def run_unit(args) -> int:
    try:
        if args.action in ("validate", "inspect"):
            report = inspect_unit(args.resource)
        elif args.action == "set-light":
            report = set_light(args.resource, args.index, args.expect, args.intensity,
                               apply=args.apply)
        elif args.action == "patch-raw":
            report = patch_raw(args.resource, args.section, args.offset, bytes.fromhex(args.expect),
                               bytes.fromhex(args.replace), args.sha256, apply=args.apply)
        else:
            report = set_material(args.resource, args.slot, args.expect, args.material,
                                  apply=args.apply)
    except (SrkitError, StreamError, OSError, KeyError, IndexError, AttributeError, TypeError,
            ValueError, OverflowError, struct.error) as error:
        report = {"ok": False, "errors": [str(error)], "warnings": []}
    print(json.dumps(report, indent=None if args.json else 2))
    return int(not report["ok"])
