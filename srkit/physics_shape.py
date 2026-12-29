"""Copy an existing cooked primitive between compatible slots of one Physics TOC."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import math
import struct

from .errors import CodecError

__all__ = ["transplant"]

# Indexed by the exact R discriminator. Compound children with high flag bits
# have no independently replaceable cooked shape.
_KINDS = ("sphere", "box", "capsule")
_SIZES = (0x9D0, 0xD7C, 0x9D8)
_DIMENSIONS = (1, 3, 2)
_TEMPLATES = {
    "sphere": "1ecc46db317377d32e55d3d5d1b3854ce566907c2ed294cf190369a6479863b6",
    "box": "66c3b2ad4ff78ecf652b77cd2d9409cc2becddd22429fa30b6926c8c4f9d7df2",
    "capsule": "af7d9819050946577573a72b8566ab8949017d1c77c93ae171b094edaa03a8b7",
}
_IDENTITY = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
_EPSILON = 1e-5


def _require(test, message):
    if not test:
        raise CodecError(f"physics transplant: {message}")


def _fingerprint(kind, sh):
    """Mask only observed variable fields. Covers the entire tag schema and index."""
    ranges = [(0x10, 0x18), (0x6C, 0x70), (0x78, 0x7A)]
    if kind == "box":
        ranges += [(0xBC, 0xC0), (0xCC, 0xD0), (0xDC, 0x150), (0x2C8, 0x2E8)]
        ranges += [(i, i+4) for i in range(0x15C, 0x1B0, 16)]
    else:
        ranges += [(0x60, 0x64), (0xB0, 0xBC if kind == "sphere" else 0xC8),
                   (0x118, 0x128), (0x130, 0x138)]
    masked = bytearray(sh)
    for start, end in ranges:
        masked[start:end] = bytes(end - start)
    return sha256(masked).hexdigest()


def _packed_vector(sh, offset):
    x, y, z, exponent = struct.unpack_from("<3hH", sh, offset)
    _require(0 < exponent < 0x7F80 and exponent % 128 == 0, "invalid packed exponent")
    step = math.ldexp(1.0, (exponent >> 7) - 127 + 16)
    return (x*step, y*step, z*step), step


def _check_cache(sh, kind, dims, center, axis, margin):
    """Cross-check caches without re-encoding Havok data or changing its keys."""
    box = kind == "box"
    scale = min(dims) + margin if box else dims[0]
    _require(sh[0x78:0x7A] == struct.pack("<f", scale * 0.33 * 1.00390625)[2:],
             "shape scale cache mismatch")
    base = 0x2C8 if box else 0x118
    com, resolution = _packed_vector(sh, base)
    inertia, step = _packed_vector(sh, base + 8)
    rotation = struct.unpack_from("<4H", sh, base + 16)
    mass, volume = struct.unpack_from("<ff", sh, base + 24)
    _require(0 < mass < math.inf and 0 < volume < math.inf
             and math.isclose(mass, volume * 1000, rel_tol=1e-5), "mass/volume mismatch")
    _require(min(inertia) > 0 and max(inertia) <= sum(inertia)/2 + step, "invalid inertia")
    _require(abs(math.hypot(*(x - 32768 for x in rotation)) - 30000) <= 2,
             "invalid packed inertia orientation")
    if box:
        # The convex radius rounds the box. Only bounds are established for its
        # baked mass properties, so do not substitute a cuboid inertia formula.
        outer = [x + margin for x in dims]
        _require(all(abs(a-b) <= d + resolution for a, b, d in zip(com, center, outer))
                 and 8*math.prod(dims)*0.99999 <= volume <= 8*math.prod(outer)*1.00001,
                 "box mass properties outside bounds")
        return
    _require(math.dist(com, center) <= math.sqrt(3)*resolution + 1e-6, "center of mass mismatch")
    r, length = dims[0], dims[1] if kind == "capsule" else 0.0
    cylinder = math.pi * r**2 * length * 1000
    caps = 4 * math.pi * r**3 * 1000 / 3
    _require(math.isclose(mass, cylinder + caps, rel_tol=1e-5), "primitive mass mismatch")
    axial = (0.5*cylinder + 0.4*caps) * r**2
    radial = (cylinder * (3*r**2 + length**2) / 12
              + caps * (0.4*r**2 + length**2/4 + 0.375*length*r))
    # The observed templates use a 1.5 multiplier and packed signed components.
    _require(all(abs(x - 1.5*(axial if a else radial)) <= 0.51*step
                 for x, a in zip(inertia, axis)), "primitive inertia mismatch")


@dataclass(frozen=True)
class _Slot:
    kind: str
    r: int
    context: tuple
    dimensions: tuple
    transform: tuple
    center: tuple
    axis: tuple
    sh: bytes


def _slot(toc, layout, body, child):
    _require(type(body) is int and 0 <= body < len(layout["bodies"]), "invalid body index")
    parent = layout["bodies"][body]
    _require(type(child) is int and child == 0 and len(parent["children"]) == 1,
             "requires a single direct child at index 0")
    row = parent["children"][0]
    b, r, end = parent["offset"], row["offset"], row["end"]
    _require(0 <= b and r == b + 0x40 and r + 0x90 <= end == parent["end"] <= len(toc)
             and struct.unpack_from("<II", toc, b+0x38) == (1, 0x40), "unexpected record bounds")
    _require(parent["flags"] in (0, 1) and toc[b+0x10:b+0x38] == bytes(4)+b"\xff"*28+bytes(8),
             "unsupported body flags, mass or reserved fields")
    tag = struct.unpack_from("<I", toc, r)[0]
    _require(tag < len(_KINDS) and row["sh"] and row["shape"], "unsupported direct primitive")
    kind, size, n = _KINDS[tag], _SIZES[tag], _DIMENSIONS[tag]
    start = r + 0x90
    _require(row["sh"]["offset"] == start and row["sh"]["size"] == size
             and end == ((start + size + 15) & ~15) and not any(toc[start+size:end]),
             "unexpected SH layout or trailing data")
    sh = toc[start:start+size]
    info, shape = row["sh"]["tagfile"], row["shape"]
    _require(info["status"] == "parsed" and info["sdk_version"] == "20190100"
             and info["root_type"] == f"hknp{kind.capitalize()}Shape" and shape["kind"] == kind
             and _fingerprint(kind, sh) == _TEMPLATES[kind], "unknown cooked SH template")
    _require(sh[0x6C:0x70] == toc[12:16], "embedded owner mismatch")
    _require(any(sh[16:24]) and toc.count(sh[16:24]) == toc.count(sh), "shared or external shape key")
    matrix = struct.unpack_from("<16f", toc, r + 0x10)
    _require(math.dist(matrix, _IDENTITY) <= _EPSILON, "non-identity child transform")
    dims = struct.unpack_from(f"<{n}f", toc, r+0x58)
    axis = struct.unpack_from("<3f", toc, r+0x60) if kind == "capsule" else (0, 0, 0)
    tail = 0x6C if kind == "capsule" else 0x58 + 4*n
    _require(not any(toc[r+0x50:r+0x58] + toc[r+tail:r+0x88])
             and all(0 < x < math.inf for x in dims), "invalid R geometry or tail")
    margin = 0.0
    if kind == "box":
        center = tuple(shape["center"])
        margin = shape["convex_radius"]
        _require(math.dist(dims, shape["half_extents"]) <= _EPSILON
                 and struct.unpack_from("<I", sh, 0xEC)[0] in (0x3F000008, 0x3F000018),
                 "box dimensions mismatch")
        for i, (c, d) in enumerate(zip(center, shape["half_extents"])):
            planes = [struct.unpack_from("<f", sh, 0x15C + i*32 + j*16)[0] for j in (0, 1)]
            _require(math.dist(planes, (-c-d, c-d)) <= _EPSILON, "box planes mismatch")
    else:
        _require(dims[0] == shape["radius"], "radius mismatch")
        if kind == "capsule":
            a, b_end = shape["a"], shape["b"]
            center = tuple((x+y)/2 for x, y in zip(a, b_end))
            _require(sorted(axis) == [0, 0, 1] and a != b_end
                     and math.dist([x-y for x, y in zip(a, b_end)], [d*dims[1] for d in axis]) <= _EPSILON,
                     "capsule axis or length mismatch")
        else:
            center = tuple(shape["center"])
    _check_cache(sh, kind, dims, center, axis, margin)
    # Only the B/R identifiers and node hashes may differ between these slots.
    context = (toc[b+4:b+8], toc[b+12:r], toc[r:r+12])
    return _Slot(kind, r, context, dims, matrix, center, axis, sh)


def transplant(toc, layout, body, child, donor_body, donor_child):
    """Return edited bytes and an audit report for two slots in the parsed source."""
    _require(layout["known_body_layout"] and not layout["warnings"], "unrecognised source layout")
    target = _slot(toc, layout, body, child)
    donor = _slot(toc, layout, donor_body, donor_child)
    _require(body != donor_body and target.kind == donor.kind, "requires distinct same-kind bodies")
    a, b = target.r, donor.r
    _require(target.context == donor.context, "body, material or group mismatch")
    _require(target.axis == donor.axis and math.dist(target.center, donor.center) <= _EPSILON
             and math.dist(target.transform, donor.transform) <= _EPSILON, "shape placement mismatch")
    _require(target.dimensions != donor.dimensions and target.sh[16:24] != donor.sh[16:24],
             "unchanged dimensions or shape key")

    out = bytearray(toc)
    ranges = []
    changed = 0
    for offset, size in ((0x58, 4*len(target.dimensions)), (0x90, len(target.sh))):
        dst, src = a + offset, b + offset
        before, after = toc[dst:dst+size], toc[src:src+size]
        changed += sum(x != y for x, y in zip(before, after))
        out[dst:dst+size] = after
        ranges.append(dict(offset=dst, donor_offset=src, size=size))
    return bytes(out), dict(body=body, child=child, donor_body=donor_body, donor_child=donor_child,
                            primitive=target.kind, target_geometry=list(target.dimensions),
                            donor_geometry=list(donor.dimensions), changed_bytes=changed,
                            copy_ranges=ranges)
