"""Template-based vertex encoding for a replacement mesh section.

All offsets and data types come from the destination stream. The caller handles
index buffers, source-vertex mapping within each section, and mesh validation.
"""

from __future__ import annotations

import math
import struct

from .errors import CodecError, ValidationError
from .geometry import _vectors
from .mesh_io import _decode, _layout, _pack_change
from .resources.unit import (
    NEW_UNIT_VERSION, OLD_UNIT_VERSION, component_format_name, component_size,
)

__all__ = ["encode_vertices"]


def _attributes(stream, version):
    """Locate only channels with understood storage, ignoring descriptive labels."""
    if version not in (OLD_UNIT_VERSION, NEW_UNIT_VERSION):
        raise ValidationError(f"unsupported Unit version {version}")
    if not isinstance(stream, dict) or type(stream.get("vertex_stride")) is not int:
        raise ValidationError("expected a destination stream with integer vertex_stride")
    offsets = {}
    cursor = 0
    for item in stream["components"]:
        kind, fmt = item["type"], item["format"]
        if type(kind) is not int or type(fmt) is not int:
            raise ValidationError("expected integer component type and format")
        offsets.setdefault(kind, []).append((cursor, component_format_name(fmt, version)))
        cursor += component_size(fmt, version)
    return offsets


def _single(attributes, kind, label):
    items = attributes.get(kind, [])
    if len(items) != 1:
        raise ValidationError(f"expected a single {label} component")
    return items[0]


def _edit_weights(data, stride, attributes, rows):
    """Adjust only existing influences. Do not interpret an unknown remap table."""
    if all(row is None for row in rows):
        return
    off, fmt = _single(attributes, 7, "bone weight")
    _, idx_fmt = _single(attributes, 6, "bone index")
    if fmt not in ("vec4_half", "vec4_float") or idx_fmt != "vec4_uint8":
        raise ValidationError("weight edits require vec4_half or vec4_float weights "
                              "and vec4_uint8 bone indices")
    codec = struct.Struct("<4e" if fmt == "vec4_half" else "<4f")
    tolerance = 0.001 if fmt == "vec4_half" else 1e-6
    for i, row in enumerate(rows):
        if row is None:
            continue
        if (not isinstance(row, list) or len(row) != 4
                or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in row)
                or abs(sum(row) - 1) > 1e-6):
            raise ValidationError(f"weights[{i}] must contain four weights in [0,1] summing to 1")
        start = i * stride + off
        old = codec.unpack_from(data, start)
        if any(not 0 <= v <= 1 for v in old) or abs(sum(old) - 1) > tolerance:
            raise ValidationError(f"weights[{i}] has invalid template weights")
        if any(v > 0 and prev == 0 for v, prev in zip(row, old)):
            raise ValidationError(f"weights[{i}] cannot activate a previously unused bone index")
        codec.pack_into(data, start, *row)
        actual = codec.unpack_from(data, start)
        if abs(sum(actual) - 1) > tolerance or any(v > 0 and stored == 0
                                                   for v, stored in zip(row, actual)):
            raise ValidationError(f"weights[{i}] lost precision in GPU storage")


def _cross(a, b):
    return (a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0])


def _unit(v, description):
    length = math.hypot(*v)
    if not length or not math.isfinite(length):
        raise ValidationError(f"undefined {description} after GPU storage conversion")
    return tuple(x / length for x in v)


def _oct20(normal):
    # Inverse of resources.unit.decode_packed_oct_normal. Bits 20..31 are opaque.
    x, y, z = normal
    scale = abs(x) + abs(y) + abs(z)
    x, y = x / scale, y / scale
    if z < 0:
        x, y = ((1 - abs(y)) * (-1 if x < 0 else 1),
                (1 - abs(x)) * (-1 if y < 0 else 1))
    return round((x + 1) * 511.5) | (round((y + 1) * 511.5) << 10)


def _direction_writer(data, attributes, kind, label):
    off, fmt = _single(attributes, kind, label)
    if kind == 1 and fmt == "unk_normal":
        word = struct.Struct("<I")

        def write(base, value):
            old, = word.unpack_from(data, base + off)
            word.pack_into(data, base + off, (old & 0xFFF00000) | _oct20(value))
        return write
    # A normal's fourth channel is untouched. A tangent's fourth could encode
    # handedness, so only accept layouts with a separate three-vector pair.
    if fmt not in ("vec3_float", "vec3_half") and not (
            kind == 1 and fmt in ("vec4_float", "vec4_half")):
        raise ValidationError(f"unsupported {label} format for recomputation: {fmt}")
    codec = struct.Struct("<3e" if fmt.endswith("half") else "<3f")
    return lambda base, value: codec.pack_into(data, base + off, *value)


def _shade(data, stride, fields, attributes, triangles, tangent_space):
    """Use quantized positions and native (unflipped) GPU UV coordinates."""
    count = len(data) // stride
    write_normal = _direction_writer(data, attributes, 1, "normal")
    if tangent_space:
        if len(fields) < 2:
            raise ValidationError("tangent-space requires a UV layer")
        write_tangent = _direction_writer(data, attributes, 2, "tangent")
        write_bitangent = _direction_writer(data, attributes, 3, "bitangent")
        tangents = [[0., 0., 0.] for _ in range(count)]
        signs = [0] * count
    normals = [[0., 0., 0.] for _ in range(count)]

    def read(field):
        off, codec = field
        return [codec.unpack_from(data, i * stride + off) for i in range(count)]

    positions = read(fields[0])
    if tangent_space:
        uv = read(fields[1])
    if not isinstance(triangles, list) or not triangles:
        raise ValidationError("shading requires a non-empty triangle list")
    for j, face in enumerate(triangles):
        if (not isinstance(face, list) or len(face) != 3
                or any(type(i) is not int or not 0 <= i < count for i in face)):
            raise ValidationError(f"invalid indices at triangles[{j}]")
        a, b, c = face
        p, q, r = positions[a], positions[b], positions[c]
        edge1 = tuple(x - y for x, y in zip(q, p))
        edge2 = tuple(x - y for x, y in zip(r, p))
        n = _cross(edge1, edge2)
        area2 = math.hypot(*n)
        if not area2:
            raise ValidationError(f"degenerate triangle {j} after GPU storage conversion")
        if tangent_space:
            du1, dv1 = uv[b][0] - uv[a][0], uv[b][1] - uv[a][1]
            du2, dv2 = uv[c][0] - uv[a][0], uv[c][1] - uv[a][1]
            det = du1 * dv2 - du2 * dv1
            if not det:
                raise ValidationError(f"degenerate UVs on triangle {j} after GPU storage conversion")
            sign = 1 if det > 0 else -1
            t = _unit([(x * dv2 - y * dv1) * sign for x, y in zip(edge1, edge2)],
                      f"tangent on triangle {j}")
        for i in face:
            for axis in range(3):
                normals[i][axis] += n[axis]
            if tangent_space:
                if signs[i] and signs[i] != sign:
                    raise ValidationError(f"split vertex {i} at mirrored UV seam before rebuilding")
                signs[i] = sign
                for axis in range(3):
                    tangents[i][axis] += area2 * t[axis]
    for i in range(count):
        n = _unit(normals[i], f"normal at vertex {i}")
        write_normal(i * stride, n)
        if tangent_space:
            # Orthogonalize against the area-weighted normal before applying handedness.
            b = _unit(_cross(n, tangents[i]), f"bitangent at vertex {i}")
            write_tangent(i * stride, _cross(b, n))
            write_bitangent(i * stride, [signs[i] * x for x in b])


def encode_vertices(stream, version, section, templates, *, shading="preserve") -> bytes:
    """Encode replacement vertices from individual source records in target order.

    Position xyz and every UV layer use mesh-v1 coordinates. Unchanged components
    retain exact bytes, including non-roundtrippable flipped V values. Optional
    weights are local to the source rig. Shading is recomputed only on request.
    """
    try:
        if shading not in ("preserve", "normals", "tangent-space"):
            raise ValidationError(f"unknown shading mode {shading!r}")
        attributes = _attributes(stream, version)
        fields = _layout(stream, version)
        stride = stream["vertex_stride"]
        positions, layers = section["positions"], section["uv_layers"]
        _vectors(positions, 3, "positions")
        count = len(positions)
        if not count or not isinstance(templates, (list, tuple)) or len(templates) != count:
            raise ValidationError("expected one template per vertex in a non-empty section")
        for i, raw in enumerate(templates):
            if not isinstance(raw, (bytes, bytearray)) or len(raw) != stride:
                raise ValidationError(f"templates[{i}] must contain exactly {stride} bytes")
        if not isinstance(layers, list) or len(layers) != len(fields) - 1:
            raise ValidationError(f"expected {len(fields) - 1} UV layers")
        for j, layer in enumerate(layers):
            _vectors(layer, 2, f"uv_layers[{j}]")
            if len(layer) != count:
                raise ValidationError(f"uv_layers[{j}] must contain {count} UV pairs")
        data = bytearray().join(templates)
        for j, (field, values) in enumerate(zip(fields, [positions, *layers])):
            for i, target in enumerate(values):
                base = i * stride
                original = _decode(data, base, field, j > 0)
                if original != target:
                    packed = _pack_change(data, base, field, original, target, j > 0)
                    start = base + field[0]
                    data[start:start+len(packed)] = packed
        if "weights" in section:
            rows = section["weights"]
            if not isinstance(rows, list) or len(rows) != count:
                raise ValidationError(f"weights must contain {count} rows")
            _edit_weights(data, stride, attributes, rows)
        if shading != "preserve":
            _shade(data, stride, fields, attributes, section["triangles"],
                   shading == "tangent-space")
        return bytes(data)
    except (KeyError, TypeError, ValueError, OverflowError, CodecError, struct.error) as exc:
        raise ValidationError(f"cannot encode replacement vertices: {exc}") from exc
