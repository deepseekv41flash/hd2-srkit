"""Generate an offline, synthetic three-material equipment case for the mesh tutorial.

    python tests/make_mesh_sample.py sample

Only a test fixture. The dummy normal, UV, rig and material data are not game assets.
"""

import math
import struct
import sys
from pathlib import Path

from make_sample import PACKAGE_NAME, build_package
from srkit.util.ids import TYPE_TEXTURE, TYPE_UNIT


def case():
    vertices = []
    sections = [[], [], []]

    def prism(slot, x, y, z, w, d, h, cut, bevel=0.012, sides=0):
        # Four rings around a chamfered box or cylindrical fitting.
        faces = sections[slot]
        first = len(vertices)
        half = h / 2
        bevel = min(bevel, half * 0.75, w / 5, d / 5)
        for dz, inset in ((-half, bevel), (-half + bevel, 0),
                          (half - bevel, 0), (half, bevel)):
            a, b = w / 2 - inset, d / 2 - inset
            k = min(cut, a * .85, b * .85)
            if sides:
                points = [(a * math.cos(i * math.tau / sides),
                           b * math.sin(i * math.tau / sides)) for i in range(sides)]
            else:
                points = [(-a+k, -b), (a-k, -b), (a, -b+k), (a, b-k),
                          (a-k, b), (-a+k, b), (-a, b-k), (-a, -b+k)]
            vertices.extend((x+u, y+v, z+dz) for u, v in points)
        n = sides or 8
        for i in range(1, n - 1):
            faces.append((first, first+i+1, first+i))
            last = first + 3*n
            faces.append((last, last+i, last+i+1))
        for ring in range(3):
            base = first + ring*n
            for i in range(n):
                p, q = base+i, base+(i+1) % n
                faces.extend(((p, q, q+n), (p, q+n, p+n)))

    prism(0, 0, 0, .50, 2.48, 1.48, .89, .16, .045)
    prism(2, 0, 0, .91, 2.50, 1.50, .105, .15)
    prism(0, 0, 0, 1.055, 2.50, 1.50, .20, .15, .035)
    prism(2, 0, 0, 1.155, 1.25, .82, .035, .14)
    prism(0, 0, 0, 1.181, 1.12, .70, .045, .12)
    for i in range(-3, 4):
        prism(2, i*.122, 0, 1.206, .068, .38, .018, .021)
    for sign in (-1, 1):
        x = sign * 1.005
        for z in (.13, 1.10):
            prism(1, x, 0, z, .41, 1.61, .24, .094, .027)
        for y in (-.62, .62):
            prism(2, x, y, .61, .36, .36, .83, .07)
            prism(0, x, y, .60, .27, .40, .65, .064)
            prism(2, x, y, 1.228, .155, .155, .022, 0, sides=16)
            prism(1, x, y, 1.244, .10, .10, .026, 0, sides=6)
        for i in range(-2, 3):
            prism(0, 1.248 * sign, i*.184, .49, .095, .102, .69, .028)
        for latch in (-.57, .57):
            prism(2, latch, .754*sign, .84, .255, .104, .50, .04)
            prism(1, latch, .817*sign, .90, .173, .072, .30, .025)
            prism(0, latch, .85*sign, .966, .13, .047, .062, .014)
        prism(2, 0, .758*sign, .61, .68, .12, .32, .055)
        prism(1, 0, .861*sign, .64, .57, .13, .115, .046)
        for x in (-.27, .27):
            prism(0, x, .821*sign, .64, .115, .22, .19, .027)
    return vertices, sections


def sample_package():
    package = build_package()
    # Use one complete 4 x 4 BC1 mip so the DDS replacement example can run.
    texture = package.entries_of_type(TYPE_TEXTURE)[0]
    texture.toc_data[12:192] = struct.pack("<IIHH", 0, 8, 4, 4) + bytes(14 * 12)
    struct.pack_into("<I", texture.toc_data, 192 + 20, 8)
    texture.set_data(gpu=struct.pack("<HHI", 0xF800, 0x001F, 0x11EE11EE))
    entry = package.entries_of_type(TYPE_UNIT)[0]
    vertices, sections = case()
    # All three sections share the entire vertex range, as on retail assets.
    vb = b"".join(struct.pack("<3fI2f", x, y, z, 0, x, y) for x, y, z in vertices)
    ib = bytearray()
    toc = bytearray(entry.toc_data)
    stream = struct.unpack_from("<I", toc, 0x5C)[0] + 16
    mesh = struct.unpack_from("<I", toc, 0x64)[0] + 12
    tail = toc[struct.unpack_from("<I", toc, 0x70)[0]+16:]
    slot_ids = (0x77, 0x78, 0x79)
    toc = toc[:mesh + 128]
    struct.pack_into("<I", toc, mesh+104, 3)
    struct.pack_into("<II", toc, mesh+120, 3, 140)
    toc += struct.pack("<3I", *slot_ids)
    for i, faces in enumerate(sections):
        toc += struct.pack("<6I", i, 0, len(vertices), len(ib)//2, len(faces)*3, 0)
        for face in faces:
            ib += struct.pack("<3H", *face)
    struct.pack_into("<I", toc, 0x70, len(toc))
    toc += struct.pack("<4I3Q", 3, *slot_ids, 0x1003, 0x1003, 0x1003)
    toc += tail
    struct.pack_into("<I", toc, 0x60, len(toc)-8)
    struct.pack_into("<I", toc, stream+352, len(vertices))
    struct.pack_into("<I", toc, stream+392, len(ib)//2)
    struct.pack_into("<4I", toc, stream+416, 0, len(vb), len(vb), len(ib))
    entry.set_data(toc, vb+ib)
    return package


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    root = Path(sys.argv[1])
    root.mkdir(parents=True, exist_ok=False)
    for suffix, data in zip(("", ".gpu_resources", ".stream"), sample_package().to_bytes()):
        if data:
            (root / (PACKAGE_NAME + suffix)).write_bytes(data)
    print(f"Offline example archive written to {root}")
