"""Synthetic Physics entries with two baked primitives and independent node IDs."""

from hashlib import sha256
import math
import os
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

from srkit import physics_shape
from srkit.errors import CodecError
from srkit.resources.physics import apply_edit, parse_physics
from srkit.util.ids import TYPE_PHYSICS
from test_havok import tagfile


FILE_ID = 0x0123456789ABCDEF
KINDS = ("sphere", "box", "capsule")


def packed(values):
    exponent = math.frexp(max(values))[1] - 15
    return struct.pack("<3hH", *(round(x/2**exponent) for x in values), (exponent+111) << 7)


def body(kind, index, dimension):
    tag = KINDS.index(kind)
    size = (0x9D0, 0xD7C, 0x9D8)[tag]
    radius = 0.015 if kind == "box" else dimension
    dims = (dimension,)
    points = None
    if kind == "capsule":
        points = [[0, 0, 0.5], [0, 0, -0.5]]
        dims = (radius, 1, 0, 0, 1)
    if kind == "box":
        dims = (dimension, 2, 3)
        points = [[-x if i & (1 << j) else x for j, x in enumerate(dims)] for i in range(8)]

    # Extend the synthetic DATA section to carry a packed cache. The genuine
    # template digests are never approved for these artificial structures.
    blob = tagfile(kind, radius=radius, points=points)
    data_size = struct.unpack_from(">I", blob, 24)[0] & 0x3FFFFFFF
    extra = size - 32 - len(blob)
    sh = bytearray(32) + blob[:24+data_size] + bytes(extra) + blob[24+data_size:]
    struct.pack_into("<4sIII8sI", sh, 0, b"SH  ", 0, 32, size-32, f"SHKEY00{index}".encode(), tag)
    struct.pack_into(">I", sh, 32, size-32)
    struct.pack_into(">I", sh, 32+24, 0x40000000 | (data_size+extra))
    struct.pack_into("<I", sh, 0x6C, FILE_ID >> 32)
    scale = dimension + radius if kind == "box" else radius
    sh[0x78:0x7A] = struct.pack("<f", scale * 0.33 * 1.00390625)[2:]
    if kind == "box":
        struct.pack_into("<f", sh, 0xBC, dimension)
        struct.pack_into("<I", sh, 0xEC, 0x3F000008)
        for i, d in enumerate(dims):
            for j in (0, 16):
                struct.pack_into("<f", sh, 0x15C + i*32 + j, -d)
        volume = math.prod(2*x+0.02 for x in dims)
        inertia = [volume*2000]*3
        cache = 0x2C8
    else:
        length = 1 if kind == "capsule" else 0
        v1, v2 = math.pi * radius**2 * length, 4*math.pi * radius**3/3
        volume = v1 + v2
        perp = (v1*(radius**2/4 + length**2/12) +
                v2*(0.4*radius**2 + 0.25*length**2 + 0.375*length*radius))
        inertia = [perp*1500, perp*1500, radius**2*(v1/2 + 0.4*v2)*1500]
        cache = 0x118
    sh[cache:cache+8] = packed([0, 0, 0])
    sh[cache+8:cache+16] = packed(inertia)
    struct.pack_into("<4H", sh, cache+16, 32768, 32768, 32768, 62768)
    struct.pack_into("<ff", sh, cache+24, volume*1000, volume)

    row = bytearray(0x40 + 0x90)
    struct.pack_into("<4I", row, 0, 900+index, 42, 100+index, 1)
    row[0x14:0x30] = b"\xff"*28
    struct.pack_into("<6I", row, 0x38, 1, 0x40, tag, 68, 45, 100+index)
    struct.pack_into("<16f", row, 0x50, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
    struct.pack_into(f"<{len(dims)}f", row, 0x98, *dims)
    struct.pack_into("<2I", row, 0xC8, size, 0x90)
    return row + sh + bytes(-size % 16)


def fixture(kind, donor_kind=None):
    first = body(kind, 0, 0.25)
    second = body(donor_kind or kind, 1, 0.5)
    buf = bytearray(0x70) + first + second
    struct.pack_into("<QQI", buf, 0, TYPE_PHYSICS, FILE_ID, len(buf))
    struct.pack_into("<QQ4sII", buf, 0x38, FILE_ID, FILE_ID, b"PR  ", 0x60, len(buf))
    struct.pack_into("<4s3I", buf, 0x60, b"AR  ", 2, 16, 16+len(first))
    return bytes(buf)


class TransplantTests(unittest.TestCase):
    def allow_synthetic_templates(self, toc):
        profiles = {}
        for record in parse_physics(toc, FILE_ID)["bodies"]:
            row = record["children"][0]
            kind = row["shape"]["kind"]
            start = row["sh"]["offset"]
            profile = physics_shape._fingerprint(kind, toc[start:start+row["sh"]["size"]])
            self.assertEqual(profiles.setdefault(kind, profile), profile)
        mock = patch.dict(physics_shape._TEMPLATES, profiles)
        mock.start()
        self.addCleanup(mock.stop)

    def test_roundtrip_and_allowed_windows(self):
        for kind, width in (("sphere", 4), ("capsule", 8), ("box", 12)):
            with self.subTest(kind=kind):
                toc = fixture(kind)
                self.allow_synthetic_templates(toc)
                layout = parse_physics(toc, FILE_ID)
                edit = dict(op="transplant", body=0, child=0, donor_body=1, donor_child=0,
                            sha256_hex=sha256(toc).hexdigest())
                updated, report = apply_edit(toc, layout, edit)
                first, second = (b["children"][0] for b in layout["bodies"])
                target = first["offset"]
                donor = second["offset"]
                expected = bytearray(toc)
                for delta, count in ((0x58, width), (0x90, first["sh"]["size"])):
                    expected[target+delta:target+delta+count] = toc[donor+delta:donor+delta+count]
                self.assertEqual(updated, expected)
                self.assertEqual(report["changed_bytes"], sum(a != b for a, b in zip(toc, updated)))
                self.assertEqual(report["primitive"], kind)
                new_layout = parse_physics(updated, FILE_ID)
                self.assertEqual(new_layout["bodies"][0]["children"][0]["shape"], second["shape"])
                with self.assertRaisesRegex(CodecError, "stale"):
                    apply_edit(updated, new_layout, edit)

    def test_unknown_schema_and_indices(self):
        toc = fixture("sphere")
        layout = parse_physics(toc, FILE_ID)
        with self.assertRaisesRegex(CodecError, "unknown cooked SH"):
            physics_shape.transplant(toc, layout, 0, 0, 1, 0)
        self.allow_synthetic_templates(toc)
        for args in [(-1, 0, 1, 0), (False, 0, 1, 0), (0, True, 1, 0),
                     (0, 0, 2, 0), (0, 0, 1, -1), (0, 0, 0, 0)]:
            with self.subTest(args=args), self.assertRaises(CodecError):
                physics_shape.transplant(toc, layout, *args)

    def test_mixed_primitives(self):
        toc = fixture("sphere", "capsule")
        self.allow_synthetic_templates(toc)
        with self.assertRaisesRegex(CodecError, "same-kind"):
            physics_shape.transplant(toc, parse_physics(toc, FILE_ID), 0, 0, 1, 0)

    def test_rejects_inconsistent_geometry_or_cache(self):
        for kind, delta, fmt, value, reason in [
            ("sphere", 0x58, "f", 2, "radius"),
            ("sphere", 4, "I", 3, "material"),
            ("sphere", 0x40, "f", 0.01, "transform"),
            ("sphere", 0x90+0x6C, "I", 42, "owner"),
            ("sphere", 0x90+0x78, "H", 0, "scale"),
            ("sphere", 0x90+0x130, "f", math.nan, "mass/volume"),
            ("sphere", 0x90+0x120, "h", 1, "inertia"),
            ("sphere", 0x90+0x128, "I", 33, "unknown cooked"),
            ("capsule", 0x60, "f", 1, "axis"),
            ("box", 0x90+0x15C, "f", 6, "planes"),
            ("box", 0x90+0x2D8, "H", 6, "orientation"),
            ("box", 0x90+0xD7C, "I", 42, "trailing"),
        ]:
            with self.subTest(kind=kind, reason=reason):
                source = fixture(kind)
                self.allow_synthetic_templates(source)
                changed = bytearray(source)
                r = parse_physics(source, FILE_ID)["bodies"][1]["children"][0]["offset"]
                struct.pack_into("<" + fmt, changed, r+delta, value)
                toc = bytes(changed)
                with self.assertRaisesRegex(CodecError, reason):
                    physics_shape.transplant(toc, parse_physics(toc, FILE_ID), 0, 0, 1, 0)

    @unittest.skipUnless(os.getenv("SRKIT_PHYSICS_SWEEP"), "requires local historical Physics TOCs")
    def test_historical_profiles(self):
        root = Path(os.environ["SRKIT_PHYSICS_SWEEP"])
        cases = [
            ("2D85BFE3D8717FE5", 9, 10, 66,
             "b2590e5a58dac8e2266f32eccaeb64cbbfbc9c38affc576210ec3a4caaaa18ad"),
            ("0AB7B92B131C228C", 45, 48, 13,
             "dec3284349d26c2f19eebcc1ddd7867638dc57960cad8246f7ff7c8bca269adf"),
        ]
        for file_id, body_index, donor, delta, expected in cases:
            with self.subTest(file_id=file_id):
                path, = (root / file_id).glob("physics_*.toc.bin")
                toc = path.read_bytes()
                layout = parse_physics(toc, int(file_id, 16))
                out, report = physics_shape.transplant(toc, layout, body_index, 0, donor, 0)
                after = parse_physics(out, int(file_id, 16))
                self.assertEqual(sha256(out).hexdigest(), expected)
                self.assertEqual(report["changed_bytes"], delta)
                self.assertEqual(after["bodies"][body_index]["children"][0]["shape"],
                                 layout["bodies"][donor]["children"][0]["shape"])
