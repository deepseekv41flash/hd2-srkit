"""Experimental fixed-layout sphere and capsule edits with mass cache readback."""

from __future__ import annotations

import math
import struct

from .errors import CodecError
from .physics_shape import _slot
from .resources.physics import parse_physics


def _check(ok, reason):
    if not ok:
        raise CodecError("physics resize: " + reason)


def _dimension(value):
    _check(type(value) in (int, float) and 0 < value <= 10000, "expected positive bounded dimensions")
    stored = struct.unpack("<f", struct.pack("<f", value))[0]
    _check(stored > 0, "dimension underflows float32")
    return stored


def _cache(radius, length, axis):
    cylinder = math.pi * radius**2 * length
    caps = math.pi * radius**3 * 4/3
    volume = cylinder + caps
    axial = (cylinder / 2 + 0.4*caps)*radius**2
    radial = (cylinder*(radius**2/4+length**2/12)
              + caps*(0.4*radius**2 + length**2/4 + 0.375*length*radius))
    values = [1500*(axial if a else radial) for a in axis]
    power = math.frexp(max(values))[1]-15
    quantized = [round(math.ldexp(x, -power)) for x in values]
    if max(quantized) > 32767:
        power += 1
        quantized = [round(math.ldexp(x, -power)) for x in values]
    _check(-111 < power < 144 and min(quantized) > 0, "inertia outside packed representation")
    return struct.pack("<3hH", *quantized, (power+111) << 7), volume


def resize(toc, layout, *, body, child, radius, length=None):
    _check(layout["known_body_layout"] and not layout["warnings"], "unknown body layout")
    slot = _slot(toc, layout, body, child)
    _check(slot.kind in ("sphere", "capsule"), "expected a sphere or capsule")
    _check(toc.count(slot.sh[16:24]) == 1, "shared shape key")
    radius = _dimension(radius)
    size = (radius,)
    if slot.kind == "capsule":
        size += (_dimension(length) if length is not None else slot.dimensions[1],)
    else:
        _check(length is None, "length only applies to a capsule")
    _check(size != slot.dimensions, "unchanged dimensions at float32 precision")
    _check(all(0.5*old <= new <= 2*old for old, new in zip(slot.dimensions, size)),
           "dimensions must stay within half to twice the current values per edit")
    buf = bytearray(toc)
    ranges = []

    def write(offset, data):
        _check(0 <= offset <= len(buf)-len(data), "invalid edit range")
        ranges.append(dict(offset=offset, size=len(data)))
        buf[offset:offset+len(data)] = data

    start = slot.r+0x90
    height = size[1] if len(size) == 2 else 0.0
    write(slot.r+0x58, struct.pack(f"<{len(size)}f", *size))
    write(start+0x60, struct.pack("<f", radius))
    write(start+0x78, struct.pack("<f", radius * 0.33 * 1.00390625)[2:])
    if height and height != slot.dimensions[1]:
        ends = [c + sign*a*height/2 for sign in (1, -1) for c, a in zip(slot.center, slot.axis)]
        write(start+0xB0, struct.pack("<6f", *ends))
    packed, volume = _cache(radius, height, slot.axis)
    write(start+0x120, packed)
    write(start+0x130, struct.pack("<ff", volume*1000, volume))
    result = bytes(buf)
    after = _slot(result, parse_physics(result, int(layout["file_id"])), body, child)
    _check(after.dimensions == size and math.dist(slot.center, after.center) <= 1e-5
           and slot.axis == after.axis and slot.context == after.context, "shape changed unexpectedly")
    changed = sum(a != b for a, b in zip(toc, result))
    _check(changed == sum(toc[j] != result[j] for r in ranges
                          for j in range(r["offset"], r["offset"]+r["size"])), "unexpected byte changes")
    return result, dict(body=body, child=child, kind=slot.kind, before=list(slot.dimensions),
                        after=list(size), volume=volume, changed_bytes=changed, ranges=ranges,
                        warnings=["Experimental resize retains the original SH key. "
                                  "Cache identity and runtime behaviour are unverified."])
