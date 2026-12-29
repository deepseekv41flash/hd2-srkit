"""Synthetic hierarchy with a scaled, rotated ancestor and two equal name hashes."""

import json
import math
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from make_sample import build_package, PACKAGE_NAME
from srkit import Repository, workspace
from srkit.errors import CodecError
from srkit.transform_tools import list_transforms, set_position
from srkit.util.hashing import murmur32_hash
from srkit.util.ids import TYPE_PHYSICS, TYPE_UNIT
from test_workspace_edits import run_cli


def transforms():
    out = bytearray(struct.pack("<I", 5) + b"X" * 12)
    ident = (1, 0, 0, 0, 1, 0, 0, 0, 1)
    turn = (0, 1, 0, -1, 0, 0, 0, 0, 1)
    for i, position in enumerate(((0, 0), (4, 5), (1, 2), (1, 0), (0, 0))):
        out += struct.pack("<9f", *(turn if i == 1 else ident))
        out += struct.pack("<3f", *position, 0)
        scale = (2, 3, 1) if i == 1 else (1, 1, 1)
        out += struct.pack("<3f", *scale) + b"ABCD"
    for i, world in enumerate(((0, 0), (4, 5), (-2, 7), (-2, 9), (4, 5))):
        basis = (0, 2, 0, 0, -3, 0, 0, 0) if i else (1, 0, 0, 0, 0, 1, 0, 0)
        out += struct.pack("<16f", *basis, 0, 0, 1, 0, *world, 0, 1)
    for i, parent in enumerate((0, 0, 1, 2, 1)):
        out += struct.pack("<HH", int(i != 0), parent)
    for name in ("StingrayEntityRoot", "pivot", "attach_muzzle", "part", "part"):
        out += struct.pack("<I", murmur32_hash(name))
    return bytes(out)


def physics_toc():
    # One B with an R for a unique, ambiguous, missing and absent name.
    buf = bytearray(0x300)
    struct.pack_into("<QQI", buf, 0, TYPE_PHYSICS, 0x1002, len(buf))
    struct.pack_into("<QQ4sII", buf, 0x38, 0x1002, 0x1002, b"PR  ", 0x60, len(buf))
    struct.pack_into("<4sII", buf, 0x60, b"AR  ", 1, 0x10)
    struct.pack_into("<I", buf, 0x78, murmur32_hash("StingrayEntityRoot"))
    struct.pack_into("<5I", buf, 0xA8, 4, 0x50, 0xE0, 0x170, 0x200)
    for i, key in enumerate(("attach_muzzle", "part", "missing", "")):
        struct.pack_into("<I", buf, 0xCC + 0x90*i, murmur32_hash(key))
    return buf


class TransformTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.ws, self.out = base / "ws", base / "out"
        source = base / "source"
        source.mkdir()
        with patch("selftest.build_transform_info", side_effect=transforms):
            pkg = build_package()
        physics = pkg.entries_of_type(TYPE_PHYSICS)[0]
        physics.file_id = 0x1002
        physics.set_data(toc=physics_toc())
        self.original = pkg.entries_of_type(TYPE_UNIT)[0]
        for suffix, blob in zip(("", ".gpu_resources", ".stream"), pkg.to_bytes()):
            if blob:
                (source / (PACKAGE_NAME + suffix)).write_bytes(blob)
        workspace.unpack(source, self.ws, types=[TYPE_UNIT, TYPE_PHYSICS])
        resources = self.ws / PACKAGE_NAME / "resources"
        self.unit = resources / "unit_0000000000001002"
        self.physics = resources / "physics_0000000000001002"
        self.table = self.unit / "opaque_transform_info.bin"
        self.before = self.table.read_bytes()

    def test_tree_filters_and_duplicate_hashes(self):
        view = list_transforms(self.unit)
        self.assertTrue(view["matrix_consistent"])
        self.assertIsNone(view["nodes"][0]["parent_index"])
        self.assertEqual(view["nodes"][1]["children"], [2, 4])
        node = list_transforms(self.unit, name="attach_muzzle")["nodes"][0]
        self.assertEqual(node["index"], 2)
        self.assertEqual(node["parent_index"], 1)
        self.assertEqual(node["world_position"], [-2, 7, 0])
        matches = list_transforms(self.unit, name_hash=murmur32_hash("part"))["nodes"]
        self.assertEqual([n["index"] for n in matches], [3, 4])
        self.assertEqual(list_transforms(self.unit, name="absent")["match_count"], 0)
        for options in ({"index": -1}, {"index": 5}, {"name_hash": 2**32}, {"name": "x", "index": 0}):
            with self.assertRaises(CodecError):
                list_transforms(self.unit, **options)

    def test_cli_preview_pack_and_readback(self):
        path = self.unit / "resource.json"
        snapshot = path.read_bytes()
        code, stdout, stderr = run_cli("transform", "list", path, "--name", "attach_muzzle",
                                       "--physics", self.physics, "--json")
        self.assertEqual(code, 0, stderr)
        listing = json.loads(stdout)
        self.assertEqual(listing["match_count"], 1)
        self.assertEqual(listing["physics"]["counts"], {"unique": 2, "missing": 1, "ambiguous": 1, "zero": 1})
        args = ("transform", "set-position", self.unit, "--index", 2, "--expect", 1, 2, 0,
                "--expect-hash", listing["nodes"][0]["name_hash_hex"], "--sha256", listing["sha256"],
                "--position", 2, 1, 0, "--json")
        code, stdout, stderr = run_cli(*args)
        self.assertEqual(code, 0, stderr)
        report = json.loads(stdout)
        self.assertFalse(report["applied"])
        self.assertFalse(list(self.unit.glob("*.bak")))
        self.assertEqual(self.table.read_bytes(), self.before)
        self.assertEqual(report["affected_indices"], [2, 3])
        self.assertEqual(report["world_after"], [1, 9, 0])
        code, stdout, stderr = run_cli(*args, "--apply")
        self.assertEqual(code, 0, stderr)
        result = json.loads(stdout)
        self.assertTrue(result["applied"])
        self.assertEqual(Path(result["backup"]).read_bytes(), self.before)
        self.assertEqual(path.read_bytes(), snapshot)
        self.assertEqual(list_transforms(path)["nodes"][3]["world_position"], [1, 11, 0])
        self.assertEqual(list_transforms(path)["nodes"][3]["position"], [1, 0, 0])
        self.assertEqual(run_cli(*args, "--apply")[0], 1)
        workspace.pack(self.ws, self.out)
        repo = Repository.open(self.out)
        entry = repo.load_entry(PACKAGE_NAME, 0x1002, TYPE_UNIT)
        expected = bytearray(self.original.toc_data)
        t = struct.unpack_from("<I", expected, 0x34)[0]
        struct.pack_into("<3f", expected, t+16+2*64+36, 2, 1, 0)
        struct.pack_into("<3f", expected, t+16+7*64+48, 1, 9, 0)
        struct.pack_into("<3f", expected, t+16+8*64+48, 1, 11, 0)
        self.assertEqual(entry.toc_data, expected)
        self.assertEqual(entry.gpu_data, self.original.gpu_data)
        self.assertEqual(entry.stream_data, self.original.stream_data)
        self.assertEqual(repo.load_entry(PACKAGE_NAME, 0x1002, TYPE_PHYSICS).toc_data, physics_toc())

    def test_root_and_negative_exponent(self):
        code, stdout, stderr = run_cli("transform", "set-position", self.unit, "--index", 0,
                                       "--expect", 0, 0, 0, "--position", "-1e-05", 0, 0, "--json")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["affected_indices"], list(range(5)))

    def test_stale_inputs_bounds_nonfinite_and_noops(self):
        for kwargs in ({"sha256": "stale"}, {"expect_hash": 0}, {"expect_hash": True}):
            with self.assertRaises(CodecError):
                set_position(self.unit, 2, [1, 2, 0], [0, 0, 0], apply=True, **kwargs)
        for bad in ([1, 2], [True, 0, 0], [1 + 1e-10, 2, 0], [math.nan, 0, 0],
                    [math.inf, 0, 0], [1e-60, 0, 0], [1e40, 0, 0], [3e38, 0, 0]):
            with self.assertRaises(CodecError):
                set_position(self.unit, 2, [1, 2, 0], bad, apply=True)
        for index in (False, -1, 5, 2):
            with self.assertRaises(CodecError):
                set_position(self.unit, index, [1, 2, -0.0], [1, 0, 0], apply=True)
        self.assertEqual(self.table.read_bytes(), self.before)
        self.assertFalse(list(self.unit.glob("*.bak")))

    def test_inconsistent_tree_is_read_only(self):
        for offset, bits in ((16+64*5+48, 0x3F800000), (16+64*10+4, 2), (16+64*10+6, 4)):
            buf = bytearray(self.before)
            struct.pack_into("<I", buf, offset, bits)
            self.table.write_bytes(buf)
            self.assertFalse(list_transforms(self.unit)["matrix_consistent"])
            with self.assertRaises(CodecError):
                set_position(self.unit, 2, [1, 2, 0], [1, 3, 0], apply=True)
            self.assertEqual(self.table.read_bytes(), buf)
        self.assertFalse(list(self.unit.glob("*.bak")))

    def test_reject_truncated_or_nonfinite_table(self):
        for offset, value in ((0, 0xFFFFFFFF), (16+3*64+36, 0x7FC00000)):
            buf = bytearray(self.before)
            struct.pack_into("<I", buf, offset, value)
            self.table.write_bytes(buf)
            with self.assertRaises(CodecError):
                list_transforms(self.unit)

    def test_physics_links_and_empty_table(self):
        links = list_transforms(self.unit, physics=self.physics)["physics"]
        self.assertEqual(links["node_indices_by_hash"][f"0x{murmur32_hash('part'):08X}"], [3, 4])
        self.assertEqual(links["references"][1]["toc_offset"], 0xCC)
        buf = physics_toc()
        struct.pack_into("<I", buf, 0x64, 0)
        (self.physics / "toc.bin").write_bytes(buf)
        self.assertEqual(list_transforms(self.unit, physics=self.physics)["physics"]["references"], [])

    def test_reject_malformed_offsets_and_mismatched_physics(self):
        for offset, value in ((0, 0), (8, 0), (0x10, 0), (0x38, 0), (0x48, 0),
                              (0x50, 0xFFFFFFFF), (0x64, 0xFFFFFFFF), (0x68, 0),
                              (0xA8, 0xFFFFFFFF), (0xAC, 1), (0xB0, 0x50), (0xB4, 0xFFFFFFF0)):
            buf = physics_toc()
            struct.pack_into("<I", buf, offset, value)
            (self.physics / "toc.bin").write_bytes(buf)
            with self.assertRaises(CodecError):
                list_transforms(self.unit, physics=self.physics)
        (self.physics / "toc.bin").write_bytes(physics_toc())
        path = self.physics / "resource.json"
        data = json.loads(path.read_bytes())
        path.write_text(json.dumps(dict(data, file_id="77")), encoding="utf8")
        with self.assertRaisesRegex(CodecError, "FileIDs differ"):
            list_transforms(self.unit, physics=self.physics)
        with self.assertRaisesRegex(CodecError, "raw Physics"):
            list_transforms(self.unit, physics=self.unit)
        self.assertEqual(self.table.read_bytes(), self.before)


if __name__ == "__main__":
    unittest.main()
