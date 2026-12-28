"""Pack local 8-bit image channels into an RGBA PNG. Pillow is optional."""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

from .errors import CodecError

__all__ = ["pack_channels", "register_channel_command"]

_PRESETS = {
    "advanced-normal": ("normal", "roughness", "gloss", "ao"),
    "advanced-color": ("base_color", "emissive"),
    "basic": ("metallic", "roughness", "gloss", "ao"),
    "basic-plus": ("metallic", "roughness", "gloss"),
    "custom": ("r", "g", "b", "a"),
}
_CHANNELS = "RGBA"
_MAX_PIXELS = 8192 * 8192


def _pillow():
    try:
        from PIL import Image
    except ImportError as exc:
        raise CodecError("pack-channels needs Pillow. Install it in the srkit Python "
                         "environment with python -m pip install Pillow.") from exc
    return Image


def _scalar(value):
    """A decimal byte, or FILE[:R|G|B|A]. Leave Windows drive letters intact."""
    spec = str(value)
    if spec.isascii() and spec.lstrip("-").isdigit():
        number = int(spec)
        if not 0 <= number <= 255:
            raise CodecError(f"{value}: expected a byte from 0 through 255")
        return number
    path, sep, channel = spec.rpartition(":")
    if sep and path and channel.upper() in tuple(_CHANNELS):
        return Path(path), channel.upper()
    return Path(spec), "R"


def _recipe(preset, directx, invert, sources):
    if preset not in _PRESETS:
        raise CodecError(f"unsupported channel preset: {preset}")
    invalid = sorted(sources.keys() - set(_PRESETS[preset]))
    if invalid:
        raise CodecError(f"{preset}: unused input(s): {', '.join(invalid)}")
    if directx and preset != "advanced-normal":
        raise CodecError("--directx applies only to the advanced-normal preset")
    if invert and preset != "custom":
        raise CodecError("--invert applies only to the custom preset")
    flips = {key.upper() for key in invert}
    if len(flips) != len(invert) or flips - set(_CHANNELS):
        raise CodecError("expected distinct --invert channels R G B A")

    def require(name):
        if name not in sources:
            raise CodecError(f"{preset} requires --{name.replace('_', '-')}")
        return sources[name]

    if preset == "custom":
        return [_scalar(require(key.lower())) for key in _CHANNELS], flips
    if preset == "advanced-color":
        rgb = [(Path(require("base_color")), c) for c in "RGB"]
        return rgb + [_scalar(sources.get("emissive", 0))], flips

    if ("roughness" in sources) == ("gloss" in sources):
        raise CodecError(f"{preset} requires exactly one of --roughness or --gloss")
    rough_slot = "A" if preset == "advanced-normal" else "G"
    if "gloss" in sources:
        flips.add(rough_slot)
    roughness = _scalar(sources.get("roughness", sources.get("gloss")))
    ao = _scalar(sources.get("ao", 255))
    if preset == "advanced-normal":
        if directx:
            flips.add("G")
        normal = Path(require("normal"))
        return [(normal, "R"), (normal, "G"), ao, roughness], flips
    return [_scalar(require("metallic")), roughness, ao, 255], flips


def _size(size):
    if (len(size) != 2 or any(type(x) is not int or x <= 0 for x in size)
            or size[0] * size[1] > _MAX_PIXELS):
        raise CodecError(f"expected positive width and height up to {_MAX_PIXELS} pixels")
    return tuple(size)


def _pixel_hash(image):
    digest = hashlib.sha256()
    rows = max(1, 1048576 // image.width)
    for y in range(0, image.height, rows):
        digest.update(image.crop((0, y, image.width, min(y + rows, image.height))).tobytes())
    return digest.digest()


def _load_inputs(Image, recipe, size, preset):
    groups = {}
    planes = {}
    for dst, src in zip(_CHANNELS, recipe):
        if isinstance(src, tuple):
            groups.setdefault(src[0], []).append((dst, src[1]))
    for path, channels in groups.items():
        with path.open("rb") as handle:
            header = handle.read(25)
            if header.startswith(b"\x89PNG\r\n\x1a\n") and header[24:25] == b"\x10":
                raise CodecError(f"{path}: convert 16-bit PNG to 8-bit first")
            handle.seek(0)
            try:
                image = Image.open(handle, formats=("PNG", "TGA", "BMP", "JPEG"))
            except Image.DecompressionBombError as exc:
                raise CodecError(f"{path}: too many pixels") from exc
            with image:
                if size is None:
                    size = _size(image.size)
                if image.size != size:
                    raise CodecError(f"{path}: size {image.size} does not match {size}")
                if getattr(image, "n_frames", 1) != 1 or image.mode not in (
                        "1", "L", "LA", "P", "RGB", "RGBA"):
                    raise CodecError(f"{path}: expected a single 8-bit RGB or grayscale image")
                if (preset == "advanced-normal" and any(dst == "G" for dst, _ in channels)
                        and image.mode in ("1", "L", "LA")):
                    raise CodecError(f"{path}: normal map needs independent R and G channels")
                if ("A" not in image.getbands() and "transparency" not in image.info
                        and any(source == "A" for _, source in channels)):
                    raise CodecError(f"{path}: input has no alpha channel")
                # Do not composite, premultiply alpha, apply EXIF orientation or convert gamma.
                with image.convert("RGBA") as rgba:
                    for dst, source in channels:
                        planes[dst] = rgba.getchannel(source)
    if size is None:
        raise CodecError("--size WIDTH HEIGHT is required when all channels are constants")
    return planes, size


def _write_png(Image, output, packed):
    # Exclusive create protects pre-existing inputs and outputs, including a
    # competing process that created the file after our existence check.
    digest = _pixel_hash(packed)
    output.parent.mkdir(parents=True, exist_ok=True)
    handle = output.open("xb")
    try:
        with handle:
            packed.save(handle, format="PNG")
        with Image.open(output) as check:
            if check.mode != "RGBA" or check.size != packed.size or _pixel_hash(check) != digest:
                raise CodecError("PNG pixel readback failed")
    except Exception:
        output.unlink(missing_ok=True)
        raise
    return digest.hex()


def pack_channels(output, *, preset="custom", size=None, directx=False, invert=(), **sources):
    """Create a new straight-alpha PNG, preserving stored byte values by default."""
    output = Path(output)
    if output.suffix.lower() != ".png":
        raise CodecError("output must be a new .png file")
    if output.exists() or output.is_symlink():
        raise CodecError(f"output already exists: {output}")
    recipe, flips = _recipe(preset, directx, invert, sources)
    Image = _pillow()
    size = None if size is None else _size(size)
    planes, size = _load_inputs(Image, recipe, size, preset)
    mapping = {}
    for dst, src in zip(_CHANNELS, recipe):
        if isinstance(src, int):
            planes[dst] = Image.new("L", size, src)
            mapping[dst] = {"constant": src}
        else:
            mapping[dst] = {"path": str(src[0]), "channel": src[1]}
        mapping[dst]["inverted"] = dst in flips
        if dst in flips:
            planes[dst] = planes[dst].point(list(range(255, -1, -1)))
    with Image.merge("RGBA", [planes[c] for c in _CHANNELS]) as packed:
        planes.clear()
        pixel_hash = _write_png(Image, output, packed)
    return dict(ok=True, errors=[], warnings=[], file=str(output), preset=preset,
                width=size[0], height=size[1], mode="RGBA", channels=mapping,
                rgba_sha256=pixel_hash)


def _run(args):
    inputs = {key: getattr(args, key) for key in _INPUTS if getattr(args, key) is not None}
    try:
        report = pack_channels(args.output, preset=args.preset, size=args.size,
                               directx=args.directx, invert=args.invert, **inputs)
    except (CodecError, OSError, ValueError, OverflowError, SyntaxError, EOFError, struct.error) as exc:
        report = dict(ok=False, errors=[str(exc)], warnings=[])
    print(json.dumps(report, indent=None if args.json else 2))
    return int(not report["ok"])


_INPUTS = sorted(set().union(*_PRESETS.values()))


def register_channel_command(actions):
    command = actions.add_parser(
        "pack-channels", help="pack image channels into a new RGBA PNG (Pillow)",
        description="Use 8-bit PNG, TGA, BMP or JPEG. Scalar inputs are FILE[:R|G|B|A] "
                    "or 0..255. A bare scalar file uses R. No image resizing.",
    )
    command.add_argument("--preset", choices=tuple(_PRESETS), default="custom")
    command.add_argument("-o", "--output", required=True, help="new output PNG")
    command.add_argument("--size", nargs=2, type=int, metavar=("WIDTH", "HEIGHT"),
                         help="check size, required for constants-only packs")
    for name in _INPUTS:
        command.add_argument("--" + name.replace("_", "-"),
                             metavar="FILE" if name in ("normal", "base_color") else "SOURCE")
    command.add_argument("--directx", action="store_true", help="invert advanced-normal G")
    command.add_argument("--invert", nargs="+", type=str.upper, choices=tuple(_CHANNELS), default=(),
                         help="invert selected output channels for custom packs")
    command.add_argument("--json", action="store_true", help="emit compact JSON")
    command.set_defaults(func=_run)
