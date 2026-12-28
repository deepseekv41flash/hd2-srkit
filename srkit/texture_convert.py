"""Convert one 2D texture with DirectXTex. Never edit the source or reference."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

from .errors import CodecError, SrkitError
from .resources.texture import DDS_HEADER_SIZE, DXGI_FORMATS
from .util.binary import StreamError

__all__ = ["convert_texture", "register_convert"]

_FORMATS = {name: key for key, name in DXGI_FORMATS.items() if key and "TYPELESS" not in name}
_NO_ALPHA = ("BC4_", "BC5_", "BC6H_", "R8_", "R8G8_", "R32_")
_PNG = b"\x89PNG\r\n\x1a\n"


def _find_texconv(explicit):
    given = explicit or os.environ.get("SRKIT_TEXCONV")
    if given:
        found = shutil.which(str(given))
    else:
        root = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
                else Path(__file__).resolve().parents[1])
        local = [root / "deps" / "texconv.exe"]
        if getattr(sys, "frozen", False):
            local.append(root.parent / "deps" / "texconv.exe")
        found = next((str(p) for p in local if p.is_file()), None) or shutil.which("texconv")
    if not found:
        raise CodecError(f"DirectXTex texconv not found: {given or 'deps/texconv.exe or PATH'}. "
                         "Set --texconv PATH or SRKIT_TEXCONV.")
    return str(Path(found).resolve())


def _png_info(data):
    """Check framing and return the color metadata ranges ignored for raw channel input."""
    if not data.startswith(_PNG):
        raise CodecError("expected a PNG")
    pos = 8
    dimensions = None
    metadata = []
    pixels = False
    while pos + 12 <= len(data):
        n, tag = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + n
        if (end + 4 > len(data) or zlib.crc32(memoryview(data)[pos+4:end]) !=
                struct.unpack_from(">I", data, end)[0]):
            raise CodecError("invalid PNG chunk or CRC")
        if pos == 8:
            if tag != b"IHDR" or n != 13:
                raise CodecError("invalid PNG header")
            dimensions = struct.unpack_from(">II", data, pos + 8)
        if tag == b"acTL":
            raise CodecError("animated PNG not supported")
        if tag in (b"sRGB", b"gAMA", b"iCCP", b"cHRM"):
            metadata.append((pos, end + 4))
        if tag == b"IDAT" and n:
            pixels = True
        if tag == b"IEND" and pixels and not n:
            return dimensions, metadata
        pos = end + 4
    raise CodecError("missing PNG image data or end marker")


def _dds(data):
    from .surface_tools import _layout

    layout, _ = _layout(data)
    if layout[4] != 1:
        raise CodecError("only single-layer 2D DDS textures are supported")
    if layout[5] not in (0, 1, 3, 4):
        raise CodecError("premultiplied or unknown DDS alpha flags are unsupported")
    if layout[2] not in _FORMATS.values():
        raise CodecError("typeless DDS not supported")
    return layout


def _read_reference(reference):
    from .surface_tools import _load, _texture_layout

    path = Path(reference)
    if path.is_dir() or path.name == "resource.json":
        _, ir, payloads = _load(path, "texture")
        _texture_layout(ir, payloads)
        data = payloads["texture.dds"]
    elif path.suffix.lower() == ".dds":
        data = path.read_bytes()
    else:
        raise CodecError("reference must be a DX10 DDS or unpacked texture resource")
    return _dds(data), data[:DDS_HEADER_SIZE], hashlib.sha256(data).hexdigest()


def _run(exe, source, png, fmt, width, height, count, srgb_source):
    # Isolate texconv's filename handling and keep both input and output on
    # this private staging path. Never pass a user-controlled wildcard.
    target = source.with_name("out_" + source.stem + (".png" if png else ".dds"))
    cmd = [exe, "-nologo", "-nogpu", "-sepalpha", "-tgazeroalpha", "-l", "-px", "out_",
           "-w", str(width), "-h", str(height), "-m", str(count), "-f", fmt,
           "-ft", "png" if png else "dds"]
    if not png:
        cmd.append("-dx10")
    if png and srgb_source:
        cmd.append("-srgbo")
    if not png and fmt.endswith("_SRGB") and source.suffix != ".dds":
        cmd.append("-srgbi")
    try:
        proc = subprocess.run(cmd + ["--", source.name], cwd=source.parent, timeout=600,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise CodecError("texconv timed out after 600s") from exc
    if proc.returncode or not target.is_file():
        detail = proc.stdout.decode("utf-8", "replace")[-1200:].strip()
        raise CodecError(f"texconv failed ({proc.returncode}): {detail}")
    return target.read_bytes()


def _publish(path, data):
    digest = hashlib.sha256(data).hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("xb")
    try:
        with handle:
            handle.write(data)
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise CodecError("converted file readback failed")
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return digest


def convert_texture(source, output, *, format=None, width=None, height=None, mips=None,
                    reference=None, texconv=None):
    """Write a new DX10 DDS for a single image, or a top-level PNG preview."""
    source, output = Path(source), Path(output)
    suffix = source.suffix.lower()
    if suffix not in (".dds", ".png", ".tga") or output.suffix.lower() not in (".dds", ".png"):
        raise CodecError("expected PNG, TGA or DX10 DDS input and .dds or .png output")
    if output.is_symlink() or output.exists():
        raise CodecError(f"output already exists: {output}")
    png = output.suffix.lower() == ".png"
    if png and any(x is not None for x in (format, reference, mips)):
        raise CodecError("--format, --mips and --reference require a .dds output")
    if (width is None) != (height is None):
        raise CodecError("resizing requires both --width and --height")
    raw = source.read_bytes()
    src = None
    warnings = []
    if suffix == ".png":
        original, metadata = _png_info(raw)
        if metadata:
            # WIC can linearize sRGB-tagged masks. Use the target DXGI format
            # alone to pick the transfer function, leaving the original file intact.
            parts = []
            start = 0
            for begin, end in metadata:
                parts.append(memoryview(raw)[start:begin])
                start = end
            raw = b"".join([*parts, memoryview(raw)[start:]])
            del parts
            warnings.append("Ignored PNG color metadata to preserve input channel values.")
    elif suffix == ".tga":
        if len(raw) < 18:
            raise CodecError("invalid TGA header")
        original = struct.unpack_from("<HH", raw, 12)
    else:
        src = _dds(raw)
        original = src[:2]
    size = original if width is None else (width, height)
    if any(type(n) is not int or not 1 <= n <= 16384 for n in (*original, *size)):
        raise CodecError("width and height must be in 1..16384")
    width, height = size
    ref = reference_hash = None
    if reference is not None:
        ref, header, reference_hash = _read_reference(reference)
        if ref[:2] != size:
            raise CodecError(f"target dimensions {size} differ from reference {ref[:2]}. "
                             "Supply matching --width and --height to resize explicitly.")
    base = ref or src
    default = DXGI_FORMATS[base[2]] if base and not png else "R8G8B8A8_UNORM"
    fmt = format.upper() if format is not None else default
    if fmt not in _FORMATS:
        raise CodecError(f"unsupported DXGI format {fmt!r}. Choose from {', '.join(_FORMATS)}")
    full = max(width, height).bit_length()
    if mips is None:
        count = 1 if png else base[3] if ref or (src and size == original) else full
    elif mips == "full":
        count = full
    elif str(mips).isascii() and str(mips).isdigit():
        count = int(mips)
    else:
        raise CodecError("--mips must be full or a positive integer")
    if not 1 <= count <= full:
        raise CodecError(f"expected 1..{full} mip levels for {width} x {height}")
    expected = (width, height, _FORMATS[fmt], count, 1)
    if ref and expected != ref[:5]:
        raise CodecError("format or mip count differs from reference")
    exe = _find_texconv(texconv)
    srgb_source = bool(src and DXGI_FORMATS[src[2]].endswith("_SRGB"))
    with tempfile.TemporaryDirectory(prefix="srkit-tex-") as tmp:
        staged = Path(tmp) / ("input" + suffix)
        staged.write_bytes(raw)
        del raw
        data = _run(exe, staged, png, fmt, width, height, count, srgb_source)

    if png:
        if _png_info(data)[0] != size:
            raise CodecError("texconv returned unexpected PNG dimensions")
    else:
        actual = _dds(data)
        if actual[:5] != expected:
            raise CodecError(f"texconv returned unexpected DDS layout {actual[:5]}, expected {expected}")
        if ref:
            if ref[5] == 3 and actual[5] != 3 and not fmt.startswith(_NO_ALPHA):
                raise CodecError("opaque reference requires an opaque converted texture")
            # -sepalpha reports CUSTOM for non-opaque channel data. We never
            # premultiply. Preserve the original straight/custom/unspecified header.
            if ref[5] != actual[5]:
                warnings.append(f"Kept reference alpha mode {ref[5]} (texconv reported {actual[5]}).")
            data = header + data[DDS_HEADER_SIZE:]
            if _dds(data) != ref:
                raise CodecError("final DDS does not match reference")
        if fmt.startswith("BC1_"):
            warnings.append("BC1 has binary alpha. Transparent pixels can lose RGB data.")
        elif fmt.startswith(_NO_ALPHA):
            warnings.append(f"{fmt} does not store an alpha channel.")
    digest = _publish(output, data)
    return dict(ok=True, errors=[], warnings=warnings, file=str(output), sha256=digest,
                source_size=list(original), width=width, height=height, format="PNG" if png else fmt,
                mip_count=count, alpha_mode=None if png else _dds(data)[5],
                reference_sha256=reference_hash, texconv=exe)


def _command(args):
    try:
        report = convert_texture(args.input, args.output, format=args.format, width=args.width,
                                 height=args.height, reference=args.reference, mips=args.mips,
                                 texconv=args.texconv)
    except (SrkitError, StreamError, OSError, KeyError, IndexError, AttributeError, TypeError,
            ValueError, OverflowError, struct.error) as exc:
        report = dict(ok=False, errors=[str(exc)], warnings=[])
    print(json.dumps(report, indent=None if args.json else 2))
    return int(not report["ok"])


def register_convert(actions):
    cmd = actions.add_parser("convert", help="convert PNG/TGA/DX10 DDS using DirectXTex texconv")
    cmd.add_argument("input", help="single PNG, TGA or DX10 DDS")
    cmd.add_argument("-o", "--output", required=True, help="new DX10 .dds or preview .png")
    cmd.add_argument("--format", help="target DXGI name e.g. BC7_UNORM")
    cmd.add_argument("--mips", help="full or a positive count including the base level")
    cmd.add_argument("--width", type=int, help="explicit resize width, requires --height")
    cmd.add_argument("--height", type=int, help="explicit resize height, requires --width")
    cmd.add_argument("--reference", help="match a DX10 DDS or unpacked texture resource")
    cmd.add_argument("--texconv", help="DirectXTex executable (default SRKIT_TEXCONV, deps, PATH)")
    cmd.add_argument("--json", action="store_true", help="emit compact JSON")
    cmd.set_defaults(func=_command)
