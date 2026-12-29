"""Checked material and same-layout DDS edits in an unpacked workspace."""

from __future__ import annotations

import json
import struct
from pathlib import Path

from .container.package import TocEntry
from .errors import CodecError, SrkitError
from .material_variables import describe_variables, plan_change
from .resources import decode_entry, encode_entry
from .resources.texture import DDS_HEADER_SIZE, TextureCodec, dxgi_block_size
from .unit_tools import _finish, _json_bytes, _replace, _sha
from .util.binary import StreamError
from .util.ids import NameTable, TYPE_MATERIAL, TYPE_TEXTURE
from .workspace import RESOURCE_FILE, _read_resource

__all__ = ["inspect_material", "set_variable", "set_texture", "inspect_texture", "replace_dds",
           "register_surface_commands"]

_DDS = "texture.dds"
_BPP = {10: 8, 11: 8, 28: 4, 29: 4, 41: 4, 49: 2, 61: 1, 87: 4}


def _load(resource, kind):
    path = Path(resource)
    if path.is_dir():
        path /= RESOURCE_FILE
    if path.name != RESOURCE_FILE or path.is_symlink():
        raise CodecError("expected a workspace resource directory or resource.json")
    ir, payloads = _read_resource(str(path), str(path.parent))
    type_id = {"material": TYPE_MATERIAL, "texture": TYPE_TEXTURE}[kind]
    if ir.get("format") != f"srkit/{kind}" or int(ir["type_id"]) != type_id:
        raise CodecError(f"{path}: expected an unpacked srkit/{kind}")
    for meta in ir["payloads"]:
        if not meta.get("view") and len(payloads[meta["name"]]) != int(meta["size"]):
            raise CodecError(f"{meta['name']}: size changed since unpack")
    if kind == "material":
        if len(payloads["values.bin"]) != int(ir["variable_data_size"]):
            raise CodecError("inconsistent shader data size")
        if len(payloads.get("tail.bin", b"")) != int(ir["leftover_bytes"]):
            raise CodecError("inconsistent material tail size")
        for blob in ir.get("preserved_blobs", []):
            if len(payloads[f"blob.{blob['name']}.bin"]) != int(blob["size"]):
                raise CodecError("inconsistent material companion size")
    return path, ir, payloads


def _checked(ir, payloads):
    """Verify the binary resource survives a fresh decode + encode."""
    entry = TocEntry(file_id=int(ir["file_id"]), type_id=int(ir["type_id"]))
    names = NameTable()
    blobs = encode_entry(ir, payloads, entry, names)
    entry.set_data(*blobs)
    decoded = decode_entry(entry, names)
    masters = {p.name: p.data for p in decoded.payloads if not p.view}
    blank = TocEntry(file_id=entry.file_id, type_id=entry.type_id)
    if encode_entry(decoded.ir, masters, blank, names) != blobs:
        raise CodecError("resource bytes changed on readback")
    return blobs, decoded


def inspect_material(resource, *, names=None) -> dict:
    path, ir, payloads = _load(resource, "material")
    _, decoded = _checked(ir, payloads)
    variables = describe_variables(ir, decoded.ir, payloads["values.bin"], names)
    warnings = [f"shader_variables[{v['index']}]: {v['reason']}"
                for v in variables if not v["editable"]]
    if any("name_conflict" in v for v in variables):
        warnings.append("Shader variable names differ between the hashlist and workspace.")
    return {
        "ok": True, "path": str(path), "file_id": ir["file_id"],
        "parent_material_id": ir["parent_material_id"],
        "parent_material_template": ir.get("parent_material_template", ""),
        "textures": [
            {"index": i, "slot": t["unknown"], "texture_id": t["id"], "name": t.get("name", "")}
            for i, t in enumerate(ir["textures"])
        ],
        "shader_variable_count": len(ir["shader_variables"]),
        "shader_variables": variables,
        "errors": [], "warnings": warnings,
    }


def set_variable(resource, expected, value, *, name=None, var_id=None, index=None,
                 component=None, names=None, apply=False) -> dict:
    """Patch a JSON overlay, verifying its effective TOC bytes and all companions."""
    path, ir, payloads = _load(resource, "material")
    original = path.read_bytes()
    if json.loads(original) != ir:
        raise CodecError("resource.json changed during read")
    before, decoded = _checked(ir, payloads)
    rows = describe_variables(ir, decoded.ir, payloads["values.bin"], names)
    row, updated, delta, old, new = plan_change(
        rows, expected, value, name=name, var_id=var_id, index=index, component=component)
    i = row["index"]
    # Leave values_hex tied to the original values.bin bytes. The codec uses
    # that snapshot to distinguish an intentional JSON overlay from a no-op.
    ir["shader_variables"][i]["values"] = updated
    edited = _json_bytes(ir, original)
    after, check = _checked(json.loads(edited), payloads)
    if check.ir["shader_variables"][i]["values_hex"] != struct.pack(f"<{len(updated)}f", *updated).hex():
        raise CodecError("shader variable readback failed")
    if apply and _load(resource, "material")[2] != payloads:
        raise CodecError("material payloads changed during edit")
    base = 0x88 + 12 * len(ir["textures"]) + 20 * len(rows)
    field = f"/shader_variables/{i}/values"
    if component is not None:
        field += f"/{component}"
    warnings = ["All users of this material ID see the change. Check sharing and shader semantics."]
    result = _finish(path, original, edited, before, after, base + row["offset"] + delta,
                     old, new, field, warnings, apply)
    result.update(file_id=ir["file_id"], index=i, id=row["id"], name=row["name"],
                  component=component, values_before=row["values"], values_after=updated)
    return result


def set_texture(resource, slot: int, expected: int, texture: int, *, apply=False) -> dict:
    """Use the stored uint32 slot key, never guess usage from the texture order."""
    path, ir, payloads = _load(resource, "material")
    original = path.read_bytes()
    if json.loads(original) != ir:
        raise CodecError("resource.json changed during read")
    if not 0 <= texture < 1 << 64:
        raise CodecError("new texture ID must be a uint64")
    textures = ir["textures"]
    matches = [i for i, item in enumerate(textures) if int(item["unknown"]) == slot]
    if len(matches) != 1:
        raise CodecError(f"expected exactly one texture slot {slot}, found {len(matches)}")
    i = matches[0]
    if int(textures[i]["id"]) != expected:
        raise CodecError(f"slot {slot}: expected texture ID does not match")
    before, _ = _checked(ir, payloads)
    textures[i].update(id=str(texture), name="")
    newline = "\r\n" if b"\r\n" in original else "\n"
    edited = (json.dumps(ir, indent=1, ensure_ascii=False) + "\n").replace("\n", newline).encode()
    after, decoded = _checked(ir, payloads)
    if decoded.ir["textures"][i]["id"] != str(texture):
        raise CodecError("texture reference readback failed")
    offset = 0x88 + 4 * len(textures) + 8 * i
    warnings = ["Target texture availability and shader compatibility were not checked."]
    return _finish(path, original, edited, before, after, offset, struct.pack("<Q", expected),
                   struct.pack("<Q", texture), f"/textures/{i}/id", warnings, apply)


def _layout(dds):
    header = dds[:DDS_HEADER_SIZE]
    info = TextureCodec._describe_dds(header)
    if not info["valid"] or not info["dx10"]:
        raise CodecError("expected a DX10 DDS")
    size, = struct.unpack_from("<I", header, 4)
    pf_size, flags = struct.unpack_from("<II", header, 76)
    dimension, misc, layers, alpha = struct.unpack_from("<IIII", header, 132)
    caps2, = struct.unpack_from("<I", header, 112)
    if size != 124 or pf_size != 32 or not flags & 4:
        raise CodecError("invalid DX10 DDS header")
    w, h = info["width"], info["height"]
    mips = max(info["mip_count"], 1)
    if (not w or not h or not layers or mips > max(w, h).bit_length()
            or dimension != 3 or misc or caps2 or info["depth"] > 1):
        raise CodecError("expected a 2D DDS or array with a valid mip count")
    fmt = info["dxgi_format"]
    block = dxgi_block_size(fmt)
    if not block and fmt not in _BPP:
        raise CodecError(f"unsupported DXGI format {fmt}")
    if not block and info["pitch_or_linear_size"] not in (0, w * _BPP[fmt]):
        raise CodecError("only tightly packed uncompressed DDS textures are supported")
    sizes = []
    for level in range(mips):
        width, height = max(1, w >> level), max(1, h >> level)
        if block:
            sizes.append(((width + 3) // 4) * ((height + 3) // 4) * block)
        else:
            sizes.append(width * height * _BPP[fmt])
    expected = sum(sizes) * layers
    if len(dds) != DDS_HEADER_SIZE + expected:
        raise CodecError(f"DDS layout expects {expected} pixel bytes, got {len(dds)-DDS_HEADER_SIZE}")
    return (w, h, fmt, mips, layers, alpha), sizes


def _texture_layout(ir, payloads):
    """Some retail stream entries duplicate whole trailing mip levels in the GPU blob."""
    dds = payloads[_DDS]
    place = ir["data_placement"]
    if place not in ("stream", "gpu"):
        raise CodecError("TOC-only textures cannot be replaced")
    if dds[:DDS_HEADER_SIZE].hex() != ir["dds_header_hex"]:
        raise CodecError("workspace DDS header differs from the unpacked header")
    pixels = len(dds) - DDS_HEADER_SIZE
    if pixels != int(ir["pixel_data_size"]) or pixels != int(ir[f"{place}_size"]):
        raise CodecError("inconsistent pixel data size")
    if len(payloads.get("toc_tail.bin", b"")) != int(ir["trailing_toc_bytes"]):
        raise CodecError("inconsistent texture TOC tail size")
    layout, levels = _layout(dds)
    companion = payloads.get("gpu.bin", b"")
    if (payloads.get("stream.bin") or (place == "gpu" and (ir["stream_size"] or companion))
            or (place == "stream" and len(companion) != int(ir["gpu_size"]))):
        raise CodecError("inconsistent texture companion layout")
    if companion:
        tails = {sum(levels[i:]) for i in range(len(levels))}
        if layout[4] != 1 or len(companion) not in tails or not dds.endswith(companion):
            raise CodecError("GPU companion is not a verified copy of complete trailing mips")
    return layout, len(companion)


def inspect_texture(resource) -> dict:
    path, ir, payloads = _load(resource, "texture")
    dds = payloads[_DDS]
    report = {
        "ok": True, "path": str(path), "file_id": ir["file_id"],
        "data_placement": ir["data_placement"], "sha256": _sha(dds),
        "dds": TextureCodec._describe_dds(dds[:DDS_HEADER_SIZE]),
        "size": len(dds), "replaceable": False, "errors": [], "warnings": [],
    }
    try:
        _, mirror = _texture_layout(ir, payloads)
        _checked(ir, payloads)
        report.update(replaceable=True, gpu_mirror_bytes=mirror)
    except CodecError as error:
        report["warnings"].append(str(error))
    return report


def replace_dds(resource, dds, sha256: str, *, apply=False) -> dict:
    """Preserve the original DDS header, all TOC metadata and storage placement."""
    path, ir, payloads = _load(resource, "texture")
    original = payloads[_DDS]
    if _sha(original) != sha256.lower():
        raise CodecError("texture.dds: SHA-256 mismatch")
    layout, mirror = _texture_layout(ir, payloads)
    candidate = Path(dds).read_bytes()
    if _layout(candidate)[0] != layout:
        raise CodecError("DDS dimensions, format, mip count, array size or alpha mode changed")
    pixels = candidate[DDS_HEADER_SIZE:]
    edited = original[:DDS_HEADER_SIZE] + pixels
    if original == edited:
        raise CodecError("no pixel change requested")
    before, _ = _checked(ir, payloads)
    updated = {**payloads, _DDS: edited}
    if mirror:
        updated["gpu.bin"] = pixels[-mirror:]
    after, decoded = _checked(ir, updated)
    expected_gpu = pixels if ir["data_placement"] == "gpu" else updated.get("gpu.bin", b"")
    expected_stream = pixels if ir["data_placement"] == "stream" else b""
    if (after != (before[0], expected_gpu, expected_stream)
            or decoded.payload(_DDS).data != edited):
        raise CodecError("unexpected texture readback or TOC change")
    changes = [name for name in (_DDS, "gpu.bin") if updated.get(name) != payloads.get(name)]
    report = {
        "ok": True, "errors": [], "warnings": [], "applied": apply,
        "file": str(path.parent / _DDS), "changed_files": changes,
        "data_placement": ir["data_placement"], "gpu_mirror_bytes": mirror,
        "size_before": len(original), "size_after": len(edited),
        "sha256_before": _sha(original), "sha256_after": _sha(edited),
    }
    if edited != candidate:
        report["warnings"].append("Kept the original DDS header. Only pixel data was copied.")
    if apply:
        backups = {}
        try:
            for name in changes:
                backups[name] = str(_replace(path.parent / name, payloads[name], updated[name]))
        except (SrkitError, OSError):
            for name in reversed(backups):
                _replace(path.parent / name, updated[name], payloads[name])
            raise
        report["backups"] = backups
    return report


def _run(args):
    try:
        if args.action == "set-variable":
            from .cli import load_names
            report = set_variable(args.resource, args.expect, args.value, name=args.name,
                                  var_id=args.id, index=args.index, component=args.component,
                                  names=load_names(args), apply=args.apply)
        elif args.action == "set-texture":
            report = set_texture(args.resource, args.slot, args.expect, args.texture, apply=args.apply)
        elif args.action == "replace-dds":
            report = replace_dds(args.resource, args.dds, args.sha256, apply=args.apply)
        elif args.command == "material":
            from .cli import load_names
            report = inspect_material(args.resource, names=load_names(args))
        else:
            report = inspect_texture(args.resource)
    except (SrkitError, StreamError, OSError, KeyError, IndexError, AttributeError, TypeError,
            ValueError, OverflowError, struct.error) as error:
        report = {"ok": False, "errors": [str(error)], "warnings": []}
    print(json.dumps(report, indent=None if args.json else 2))
    return int(not report["ok"])


def register_surface_commands(sub):
    from .variant_tools import register_clone
    for kind, edit, label in (
        ("material", "set-texture", "material variables and texture references"),
        ("texture", "replace-dds", "same-layout DX10 DDS pixels"),
    ):
        group = sub.add_parser(kind, help=f"inspect and edit {label} in a workspace")
        actions = group.add_subparsers(dest="action", required=True)
        register_clone(actions, kind)
        inspect = actions.add_parser("inspect", help=f"inspect {label}")
        modify = actions.add_parser(edit, help="preview a texture reference change" if kind == "material"
                                    else f"preview changes to {label}")
        for action in (inspect, modify):
            action.add_argument("resource", help=f"{kind} resource directory or resource.json")
            action.add_argument("--json", action="store_true", help="emit compact JSON")
            action.set_defaults(func=_run)
        modify.add_argument("--apply", action="store_true", help="back up and update workspace files")
        if kind == "material":
            variable = actions.add_parser("set-variable", help="preview a float32 scalar or vector edit")
            variable.add_argument("resource", help="material resource directory or resource.json")
            selector = variable.add_mutually_exclusive_group(required=True)
            selector.add_argument("--name", help="exact shader variable name")
            selector.add_argument("--id", type=lambda s: int(s, 0), help="variable ID (decimal or 0x...)")
            selector.add_argument("--index", type=int, help="zero-based shader variable index")
            variable.add_argument("--component", type=int, help="zero-based vector component")
            variable.add_argument("--expect", nargs="+", type=float, required=True, help="current values")
            variable.add_argument("--value", nargs="+", type=float, required=True, help="new values")
            variable.add_argument("--apply", action="store_true", help="back up and replace resource.json")
            variable.add_argument("--json", action="store_true", help="emit compact JSON")
            variable.set_defaults(func=_run)
            for action in (inspect, variable):
                action.add_argument("--hashlists", help="directory containing shadervariables.txt")
            for flag, meaning in (("slot", "uint32 slot key (textures[].unknown)"),
                                  ("expect", "current texture FileID"), ("texture", "new texture FileID")):
                modify.add_argument("--" + flag, type=lambda s: int(s, 0), required=True, help=meaning)
        else:
            from .channel_pack import register_channel_command
            from .texture_convert import register_convert
            register_channel_command(actions)
            register_convert(actions)
            modify.add_argument("--dds", required=True, help="replacement DX10 DDS file")
            modify.add_argument("--sha256", required=True, help="current texture.dds SHA-256 from inspect")
