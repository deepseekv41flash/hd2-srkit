"""Synthetic, self-describing Havok chunks. No extracted game bytes."""

import json
import struct
import unittest

from srkit.errors import CodecError
from srkit.resources.havok import inspect_tagfile


def _chunk(tag, data, *, container=False):
    flags = 0 if container else 1 << 30
    return struct.pack(">I4s", flags | (len(data) + 8), tag) + data


def _pack(*values):
    result = bytearray()
    for value in values:
        if value < 128:
            result.append(value)
        elif value < 16384:
            result.extend(struct.pack(">H", value | 0x8000))
        else:
            result.extend(b"\xe8" + struct.pack(">I", value))
    return bytes(result)


def tagfile(kind="sphere", radius=0.5, points=None, *, compound=False):
    """Small test-only fixture with a real member chain and a relocated vertex array."""
    code = {"sphere": 1, "capsule": 2, "box": 5}[kind]
    if points is None:
        points = [[0, 0, 0]]
        if kind == "capsule":
            points.append([0, 0, 1])
        if kind == "box":
            points = [[-1 if i & 1 else 1, -2 if i & 2 else 2, -3 if i & 4 else 3]
                      for i in range(8)]

    names = [
        f"hknp{kind.capitalize()}Shape", "hknpConvexShape", "hknpShape", "hknpConvexHull",
        "hkRelArray32", "hkFloat3", "float", "hkEnum", "hkReal", "hkTransformf",
        "hknpSphereShape" if kind != "sphere" else "hknpCapsuleShape",
    ]
    if compound:
        names.extend(["hknpCompoundShape", "hkRefPtr"])
    size = 176 if kind == "box" else 112
    type_names = _pack(len(names) + 1) + b"".join(_pack(i, 0) for i in range(len(names)))
    bodies = b"".join([
        _pack(1, 2, 0x29, 7, size, 8, int(kind == "box")),
        _pack(7, 0x22, 112, 10) if kind == "box" else b"",
        _pack(2, 3, 0x29, 7, 112, 8, 1, 2, 0x22, 60, 4),
        _pack(3, 0, 0x29, 7, 56, 8, 2, 0, 0x22, 26, 8, 1, 0x20, 32, 9),
        _pack(4, 0, 0x29, 7, 48, 4, 1, 3, 0x20, 0, 5),
        _pack(5, 0, 0x0B, 8, 6, 8, 4),
        _pack(6, 0, 0x29, 7, 12, 4, 3, 4, 0x20, 0, 7, 5, 0x20, 4, 7, 6, 0x20, 8, 7),
        _pack(7, 0, 9, 0x174605, 4, 4),
        _pack(8, 0, 9, 0x2004, 1, 1),
        _pack(9, 7, 0),
        _pack(10, 0, 8, 64, 16),
    ])
    if compound:
        bodies += _pack(12, 0, 8, 16, 8, 13, 0, 10, 3, 8, 8)
    type_data = b"".join([
        _chunk(b"TST1", ("\0".join(names) + "\0").encode() + b"\xff"),
        _chunk(b"TNA1", type_names),
        _chunk(b"FST1", b"type\0convexRadius\0hull\0vertices\0x\0y\0z\0obb\0"),
        _chunk(b"TBDY", bodies),
    ])
    data = bytearray(size)
    data[26] = code
    struct.pack_into("<f", data, 32, radius)
    struct.pack_into("<I", data, 60, 2)
    if kind == "box":
        struct.pack_into("<16f", data, 112, 1, 0, 0, 1, 0, 1, 0, 2, 0, 0, 1, 3, 0, 0, 0, 0)
    data += b"".join(struct.pack("<3f", *v) for v in points)
    items = bytes(12) + struct.pack("<6I", 0x10000001, 0, 1, 0x20000006, size, len(points))
    patches = struct.pack("<III", 5, 1, 60)
    if compound:
        # ITEM[1] only owns a reference, with ITEM[3] physically before ITEM[2].
        data = struct.pack("<4I", 3, 0, 0, 0) + data
        items = bytes(12) + struct.pack("<9I", 0x1000000C, 0, 1, 0x20000006, size + 16,
                                       len(points), 0x10000001, 16, 1)
        patches = struct.pack("<6I", 13, 1, 0, 5, 1, 76)
    index = _chunk(b"ITEM", items) + _chunk(b"PTCH", patches)
    root = _chunk(b"SDKV", b"20190100") + _chunk(b"DATA", data)
    root += _chunk(b"TYPE", type_data, container=True) + _chunk(b"INDX", index, container=True)
    return _chunk(b"TAG0", root, container=True)


def _inspect(blob):
    return inspect_tagfile(blob, 0, len(blob))


class HavokTests(unittest.TestCase):
    def test_nonzero_offset_and_indexed_sphere(self):
        sample = tagfile(points=[[2, 3, 4]])
        prefix = b"TAG0Bogus"
        blob = bytearray(prefix + sample + sample)
        before = bytes(blob)
        info = inspect_tagfile(blob, len(prefix), len(prefix) + len(sample))
        self.assertEqual(bytes(blob), before)
        self.assertEqual(info["offset"], len(prefix))
        self.assertEqual(info["size"], len(sample))
        self.assertEqual(info["sdk_version"], "20190100")
        self.assertEqual(info["sections"][0]["offset"], len(prefix) + 8)
        self.assertEqual(info["root_type"], "hknpSphereShape")
        # A capsule name also exists in TST1 but has no object.
        self.assertIn(b"hknpCapsuleShape", sample)
        self.assertEqual(info["object_counts"], {"hknpSphereShape": 1})
        self.assertEqual(info["primitive"], {"kind": "sphere", "center": [2, 3, 4], "radius": 0.5})
        self.assertEqual((info["item_count"], info["type_count"], info["patch_count"]), (2, 11, 1))
        json.dumps(info, allow_nan=False)

    def test_capsule_and_relocated_points(self):
        raw = bytearray(tagfile("capsule", 0.25, [[1, 2, 3], [5, 6, 7]]))
        # Move the vertex array into a later part of DATA, leaving padding.
        begin = raw.index(b"DATA") + 4
        raw[begin + 112:begin + 112] = bytes(8)
        struct.pack_into(">I", raw, 0, len(raw))
        struct.pack_into(">I", raw, begin - 8, (1 << 30) + 8 + 112 + 8 + 24)
        struct.pack_into("<I", raw, raw.index(b"ITEM") + 4 + 28, 120)
        info = _inspect(raw)
        self.assertEqual(info["primitive"], {
            "kind": "capsule", "a": [1, 2, 3], "b": [5, 6, 7], "radius": 0.25,
        })
        self.assertEqual(info["hull"]["min"], [1, 2, 3])
        self.assertEqual(info["hull"]["max"], [5, 6, 7])
        degenerate = _inspect(tagfile("capsule", points=[[1, 2, 3]] * 2))
        self.assertEqual(degenerate["primitive"]["kind"], "capsule")

    def test_oriented_box_cross_checks_vertices(self):
        points = [[10 - (-2 if i & 2 else 2), 20 + (-1 if i & 1 else 1), -3 if i & 4 else 3]
                  for i in range(8)]
        blob = bytearray(tagfile("box", points=points))
        pos = blob.index(b"DATA") + 4 + 112
        struct.pack_into("<16f", blob, pos, 0, 1, 0, 1, -1, 0, 0, 2, 0, 0, 1, 3, 10, 20, 0, 0)
        box = _inspect(blob)["primitive"]
        self.assertEqual(box["kind"], "box")
        self.assertEqual(box["center"], [10, 20, 0])
        self.assertEqual(box["axes"], [[0, 1, 0], [-1, 0, 0], [0, 0, 1]])
        self.assertEqual(box["half_extents"], [1, 2, 3])
        self.assertEqual(box["vertices"], points)
        self.assertEqual(box["convex_radius"], 0.5)
        struct.pack_into("<f", blob, pos + 64, 10)
        with self.assertRaisesRegex(CodecError, "vertices disagree"):
            _inspect(blob)

    def test_unknown_layout_keeps_offsets_without_geometry(self):
        src = tagfile()
        for before, after in [(b"20190100", b"20990100"), (b"TBDY", b"TBXY"),
                              (b"convexRadius", b"convexRadius".upper())]:
            with self.subTest(after=after):
                info = _inspect(src.replace(before, after))
                self.assertEqual(info["status"], "unsupported")
                self.assertIsNone(info["primitive"])
                self.assertTrue(info["reason"])
                self.assertTrue(info["sections"])
        other = _inspect(src.replace(b"hknpSphereShape", b"hkOtherRootType"))
        self.assertEqual(other["root_type"], "hkOtherRootType")
        self.assertEqual(other["status"], "unsupported")
        self.assertIsNone(other["primitive"])

    def test_ignores_non_root_shape_names(self):
        info = _inspect(tagfile(compound=True))
        self.assertEqual(info["root_type"], "hknpCompoundShape")
        self.assertEqual(info["status"], "parsed")
        self.assertEqual(info["object_counts"], {"hknpCompoundShape": 1, "hknpSphereShape": 1})
        self.assertIsNone(info["primitive"])
        self.assertIsNone(info["hull"])

    def test_outer_and_nested_boundaries(self):
        raw = tagfile()
        for left, right in [(-1, len(raw)), (0, len(raw) - 1), (0, len(raw) + 1), (1, 4)]:
            with self.subTest(bounds=(left, right)), self.assertRaises(CodecError):
                inspect_tagfile(raw, left, right)
        for name, size in [(b"TAG0", 8), (b"TYPE", 7), (b"ITEM", 0), (b"TST1", len(raw))]:
            damaged = bytearray(raw)
            struct.pack_into(">I", damaged, damaged.index(name) - 4, size)
            with self.subTest(name=name), self.assertRaises(CodecError):
                _inspect(damaged)
        with self.assertRaisesRegex(CodecError, "duplicate"):
            _inspect(raw.replace(b"FST1", b"TST1"))

    def test_bad_references_sizes_and_nonfinite_values(self):
        for name, field, fmt, value in [
            (b"TNA1", 1, "B", 120), (b"TBDY", 1, "B", 1),
            (b"ITEM", 0, "I", 1), (b"ITEM", 12, "I", 0x1000007F),
            (b"ITEM", 28, "I", 1), (b"ITEM", 32, "I", 0xFFFFFFFF),
            (b"PTCH", 4, "I", 0xFFFFFFFF), (b"PTCH", 8, "I", 0xFFFFFFFC),
            (b"DATA", 26, "B", 2), (b"DATA", 60, "I", 0), (b"DATA", 60, "I", 1),
            (b"DATA", 32, "f", float("inf")), (b"DATA", 112, "f", float("nan")),
        ]:
            raw = bytearray(tagfile())
            struct.pack_into("<" + fmt, raw, raw.index(name) + 4 + field, value)
            with self.subTest(name=name, field=field, value=value), self.assertRaises(CodecError):
                _inspect(raw)
        with self.assertRaisesRegex(CodecError, "vertex count"):
            _inspect(tagfile("capsule", points=[[1, 2, 3]]))


if __name__ == "__main__":
    unittest.main()
