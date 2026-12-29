"""Create a synthetic Unit and Physics example, with no retail assets."""
from pathlib import Path
import struct
import sys
from unittest.mock import patch

from make_mesh_sample import sample_package
from make_sample import PACKAGE_NAME
from srkit import TocEntry, workspace
from srkit.util.hashing import murmur32_hash
from srkit.util.ids import TYPE_PHYSICS, TYPE_UNIT, TYPE_STATE_MACHINE
from test_havok import tagfile


def transforms():
    points = [(0, 0, 0), (-.92, -.66, .74), (.92, -.66, .74), (0, .54, .88)]
    identity = [1, 0, 0, 0, 1, 0, 0, 0, 1]
    out = bytearray(struct.pack("<I12x", len(points)))
    for point in points:
        out += struct.pack("<16f", *identity, *point, 1, 1, 1, 0)
    for point in points:
        out += struct.pack("<16f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, *point, 1)
    for i in range(len(points)):
        out += struct.pack("<HH", int(i != 0), 0)
    for name in ("StingrayEntityRoot", "left", "right", "hinge"):
        out += struct.pack("<I", murmur32_hash(name))
    return out


def physics_toc(fid=0x1002, extra=False):
    data = bytearray(0x80)
    struct.pack_into("<QQ4sI", data, 0x38, fid, fid, b"PR  ", 0x60)
    struct.pack_into("<4sI", data, 0x60, b"AR  ", 3)
    for i, (kind, name, tag) in enumerate((("box", "left", 1), ("capsule", "right", 2), ("sphere", "hinge", 0))):
        b = len(data)
        struct.pack_into("<I", data, 0x68+4*i, b-0x60)
        data += bytes(0x40+0x90)
        struct.pack_into("<IIf", data, b+8, murmur32_hash("StingrayEntityRoot"), 0x111, 3000.0)
        data[b+0x14:b+0x30] = b"\xff"*28
        struct.pack_into("<II", data, b+0x38, 1, 0x40)
        r = b+0x40
        struct.pack_into("<4I", data, r, tag, 0x1234, 0x5678, murmur32_hash(name))
        struct.pack_into("<16f", data, r+16, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        shape = tagfile(kind)
        struct.pack_into("<2I", data, r+0x88, len(shape)+32, 0x90)
        data += struct.pack("<4s4xII16x", b"SH  ", 32, len(shape)) + shape
        data += bytes(-len(data) % 16)
    struct.pack_into("<II", data, 0x50, len(data), len(data)+16)
    data += b"MR  " + bytes(12) + b"VR  " + bytes(8)
    if extra:
        data += tagfile()
    struct.pack_into("<QQI", data, 0, TYPE_PHYSICS, fid, len(data))
    return bytes(data)


def fixture():
    with patch("selftest.build_transform_info", side_effect=transforms):
        package = sample_package()
    physics = package.entries_of_type(TYPE_PHYSICS)[0]
    physics.file_id = 0x1002
    physics.set_data(physics_toc())
    unit = package.entries_of_type(TYPE_UNIT)[0]
    struct.pack_into("<Q", unit.toc_data, 8, 0x1004)
    struct.pack_into("<Q", unit.toc_data, 32, 0x1006)
    package.add_entry(TocEntry(type_id=TYPE_STATE_MACHINE, file_id=0x1006, toc_data=bytearray(b"demo")))
    return package


def write_fixture(root, package):
    source = root / "source"
    source.mkdir(parents=True)
    for suffix, blob in zip(("", ".gpu_resources", ".stream"), package.to_bytes()):
        if blob:
            (source / (PACKAGE_NAME + suffix)).write_bytes(blob)
    result = workspace.unpack(source, root/"ws")
    if result["errors"]:
        raise RuntimeError(result)
    return root/"ws"/PACKAGE_NAME/"resources"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python tests/make_physics_demo.py NEW_DIR")
    output = Path(sys.argv[1])
    output.mkdir(parents=True)
    print(write_fixture(output, fixture()))
