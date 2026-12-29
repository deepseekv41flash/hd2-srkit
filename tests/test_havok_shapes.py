"""Shape references, affine instance transforms and stored convex face data."""

from collections import Counter
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import unittest

from srkit.errors import CodecError
from srkit.resources.havok import inspect_tagfile
from srkit.resources.havok_shapes import read_shape_tree
from test_havok import _chunk, _pack, tagfile


def _fixture(*, triangle=False, layers=0, branching=False):
    """A synthetic LOD root sharing its convex leaf with a nested compound."""
    types, fields = [], []

    def define(name, size, *, parent=0, target=0, **members):
        tid = len(types)+1
        body = _pack(tid, parent, 8 | (2 if target else 0) | (32 if members else 0))
        if target:
            body += _pack(target)
        body += _pack(size, 4)
        if members:
            body += _pack(len(members))
            for key, (pos, kind) in members.items():
                fields.append(key)
                body += _pack(len(fields)-1, 0, pos, kind)
        types.append((name, body))
        return tid

    f32 = define("float", 4)
    u8 = define("hkUint8", 1)
    u16 = define("hkUint16", 2)
    i32 = define("hkInt32", 4)
    u32 = define("hkUint32", 4)
    vec = define("hkVector4", 16)
    transform = define("hkTransform", 64)
    enum = define("hkEnum", 1)
    real = define("hkReal", 4)
    shape = define("hknpShape", 56, type=(26, enum), convexRadius=(32, real))
    ptr = define("hkRefPtr", 8, target=shape)
    fixed = define("T[N]", 64, target=ptr)
    lod = define("hknpLodShape", 192, parent=shape, variants=(64, fixed))
    instance = define("hknpShapeInstance", 112, transform=(0, transform), scale=(64, vec),
                      shape=(80, ptr), isEmpty=(92, u8))
    element = define("hkFreeListArrayElement", 0, parent=instance)
    array = define("hkArray", 16, target=element)
    free = define("hkFreeListArray", 24, elements=(0, array), firstFree=(16, i32), numAllocated=(20, u32))
    compound = define("hknpCompoundShape", 288, parent=shape, instances=(64, free))
    face = define("hknpConvexHull::Face", 4, firstIndex=(0, u16), numIndices=(2, u8))
    point = define("hkFloat3", 12, x=(0, f32), y=(4, f32), z=(8, f32))
    vertices = define("hkRelArray32", 8, target=point)
    faces = define("hkRelArray32", 8, target=face)
    indices = define("hkRelArray32", 8, target=u8)
    hull = define("hknpConvexHull", 48, vertices=(0, vertices), faces=(16, faces), indices=(24, indices))
    leaf = define("hknpConvexShape", 112, parent=shape, hull=(60, hull))
    if triangle:
        leaf = define("hknpTriangleShape", 112, parent=leaf)
    names = _pack(len(types)+1)+b"".join(_pack(i, 0) for i in range(len(types)))
    metadata = (
        _chunk(b"TST1", ("\0".join(x[0] for x in types)+"\0").encode())
        + _chunk(b"TNA1", names) + _chunk(b"FST1", ("\0".join(fields)+"\0").encode())
        + _chunk(b"TBDY", b"".join(x[1] for x in types))
    )
    width = 2 if branching else 1
    data = bytearray(768 + 192*width*layers)
    items = bytearray(12)
    patches = bytearray()

    def item(tid, offset, count=1, *, array=False):
        items.extend(struct.pack("<III", (0x20000000 if array else 0x10000000) | tid, offset, count))

    def link(tid, offset, index):
        struct.pack_into("<I", data, offset, index)
        patches.extend(struct.pack("<III", tid, 1, offset))

    item(lod, 0)
    item(compound, 192)
    item(element, 480, array=True)
    item(leaf, 592)
    item(point, 704, 3 if triangle else 4, array=True)
    item(face, 752, 2, array=True)
    item(u8, 760, 8, array=True)
    data[26], data[192+26], data[592+26] = 19, 11, 4 if triangle else 0
    for slot in range(8):
        child = 8+slot % width if layers else (2 if slot in (0, 3) else 4)
        link(ptr, 64+8*slot, child)
    link(array, 192+64, 3)
    struct.pack_into("<iI", data, 192+80, -1, 1)
    # Stored W lanes are deliberately not affine.
    struct.pack_into("<20f", data, 480, 0, 1, 0, 2, -1, 0, 0, 3, 0, 0, 1, 4, 8, 9, 10, 5, 1, 1, 1, 1)
    link(ptr, 480+80, 4)
    link(vertices, 592+60, 5)
    link(faces, 592+76, 6)
    link(indices, 592+84, 7)
    struct.pack_into("<12f", data, 704, 0, 0, 0, 3, 0, 0, 3, 2, 0, 0, 2, 0)
    struct.pack_into("<HBBHBB", data, 752, 0, 4, 127, 4, 4, 127)
    data[760:768] = bytes([0, 1, 2, 0, 2, 1, 0, 0] if triangle else [0, 1, 2, 3, 3, 2, 1, 0])
    # A small tag can encode a deep chain or a DAG with exponentially many paths.
    for layer in range(layers):
        for branch in range(width):
            pos = 768 + (layer*width+branch)*192
            item(lod, pos)
            data[pos+26] = 19
            for slot in range(8):
                target = 8+(layer+1)*width+slot % width if layer+1 < layers else 4
                link(ptr, pos+64+slot*8, target)
    index = _chunk(b"ITEM", items) + _chunk(b"PTCH", patches)
    chunks = (_chunk(b"SDKV", b"20190100") + _chunk(b"DATA", data)
              + _chunk(b"TYPE", metadata, container=True) + _chunk(b"INDX", index, container=True))
    return _chunk(b"TAG0", chunks, container=True)


def _tree(b):
    return read_shape_tree(b, 0, len(b))


def _changed(pos, fmt, value):
    blob = bytearray(_fixture())
    struct.pack_into("<"+fmt, blob, blob.index(b"DATA")+4+pos, value)
    return blob


class HavokShapesTests(unittest.TestCase):
    def test_recursive_and_alias_references(self):
        blob = _fixture()
        original = inspect_tagfile(blob, 0, len(blob))
        root = read_shape_tree(b"xx"+blob+b"yy", 2, len(blob)+2)
        self.assertEqual((root["kind"], root["item"]), ("lod", 1))
        primary, shared = root["children"]
        self.assertEqual(primary["slots"], [0, 3])
        self.assertEqual(shared["slots"], [1, 2, 4, 5, 6, 7])
        self.assertEqual(primary["shape"]["kind"], "compound")
        edge, = primary["shape"]["children"]
        self.assertEqual(edge["matrix"], [0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 8, 9, 10, 1])
        leaf = shared["shape"]
        self.assertEqual(edge["shape"], leaf)
        self.assertEqual(leaf["vertices"][2], [3, 2, 0])
        self.assertEqual(leaf["triangles"], [[0, 1, 2], [0, 2, 3], [3, 2, 1], [3, 1, 0]])
        self.assertIsNone(original["primitive"])
        self.assertEqual(inspect_tagfile(blob, 0, len(blob)), original)
        json.dumps(root, allow_nan=False)

    def test_padded_triangle_faces(self):
        leaf = _tree(_fixture(triangle=True))["children"][1]["shape"]
        self.assertEqual(leaf["type_name"], "hknpTriangleShape")
        self.assertEqual(leaf["triangles"], [[0, 1, 2], [2, 1, 0]])

    def test_primitives_and_unknown_formats(self):
        for name in ("box", "sphere", "capsule"):
            sample = tagfile(name)
            node = _tree(sample)
            self.assertEqual(node["kind"], name)
            for key, value in inspect_tagfile(sample, 0, len(sample))["primitive"].items():
                self.assertEqual(node[key], value)
        for sample in (tagfile(compound=True), _fixture().replace(b"20190100", b"20260101")):
            self.assertEqual(_tree(sample)["kind"], "unsupported")
            self.assertTrue(_tree(sample)["reason"])
        root = _tree(_changed(480+64, "f", 2))
        self.assertEqual(root["children"][0]["shape"]["kind"], "unsupported")
        self.assertEqual(root["children"][1]["shape"]["kind"], "convex")

    def test_bounded_expansion(self):
        for blob in (_fixture(layers=33), _fixture(layers=12, branching=True)):
            with self.assertRaisesRegex(CodecError, "too large or deep"):
                _tree(blob)

    def test_bad_shapes(self):
        for off, fmt, value in [(64, "I", 1), (480+80, "I", 2), (480+92, "B", 1),
                                (480, "f", float("nan")), (480+48, "f", float("inf")),
                                (192+84, "I", 100), (752, "H", 1), (754, "B", 1),
                                (760, "B", 4), (763, "B", 1), (26, "B", 1), (704, "f", float("inf"))]:
            with self.subTest(offset=off), self.assertRaises(CodecError):
                _tree(_changed(off, fmt, value))

    @unittest.skipUnless(os.getenv("SRKIT_P2_HANDOFF"), "requires the local P2 sample set")
    def test_handoff_shape_tree(self):
        data = Path(os.environ["SRKIT_P2_HANDOFF"])/"data"
        with (data/"catalog.csv").open(encoding="utf-8-sig") as file:
            catalog = {r["sha256"]: r for r in csv.DictReader(file)}
        stats = Counter()

        def visit(shape):
            stats[shape["kind"]] += 1
            if shape["kind"] == "unsupported":
                self.assertEqual(shape["type_name"], "hknpCompressedMeshShape")
            for child in shape["children"]:
                visit(child["shape"])

        with (data/"physics_shapes.csv").open(encoding="utf-8-sig") as file, (data/"physics.bin").open("rb") as source:
            last = None
            for row in csv.DictReader(file):
                key = row["physics_sha256"]
                if key != last:
                    record = catalog[key]
                    source.seek(int(record["bin_offset"]))
                    blob = source.read(int(record["size"]))
                    self.assertEqual(sha256(blob).hexdigest(), key)
                    last = key
                start = int(row["tag_offset"], 16)
                tree = read_shape_tree(blob, start, start+int(row["tag_bytes"]))
                self.assertEqual(tree["type_name"], row["root_shape"])
                visit(tree)
        self.assertEqual(stats, dict(convex=18627, compound=4364, lod=917, box=4255,
                                     capsule=687, sphere=187, unsupported=1110))
