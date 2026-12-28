"""Cross-check the CLI against original byte offsets, independently of mesh export."""

import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

from make_sample import PACKAGE_NAME, build_package
from make_mesh_sample import sample_package
from test_unit_views import two_stream_unit
from test_workspace_edits import run_cli
from srkit import Repository, workspace
from srkit.errors import CodecError
from srkit.mesh_io import WorkspaceMesh
from srkit.util.ids import TYPE_UNIT


class MeshTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ws = self.root / "ws"
        self.unit = self.ws / PACKAGE_NAME / "resources" / "unit_0000000000001002"
        self.edit = self.root / "edit.json"
        self.gpu = self.unit / "gpu.bin"
        self.meta = self.unit / "resource.json"
        self.pkg = build_package()
        self.entry = self.pkg.entries_of_type(TYPE_UNIT)[0]
        # Nondegenerate geometry, including signed zero.
        for i, vertex in enumerate(((-0., 0., 0.), (1., 0., 0.), (0., 1., 0.))):
            struct.pack_into("<3f", self.entry.gpu_data, i * 24, *vertex)

    def unpack(self):
        self.original = bytes(self.entry.gpu_data)
        # Package parsing treats nonzero Unit stream sizes as stale metadata.
        # Use the original Unit's empty stream, as in a retail archive.
        source = self.root / "source"
        source.mkdir()
        for suffix, data in zip(("", ".gpu_resources", ".stream"), self.pkg.to_bytes()):
            if data:
                (source / (PACKAGE_NAME + suffix)).write_bytes(data)
        workspace.unpack(source, self.ws, decode_vertices=True)
        self.ir = json.loads(self.meta.read_bytes())

    def check(self, *args, success=True):
        rc, stdout, stderr = run_cli("mesh", *args, "--json")
        self.assertEqual(rc, 0 if success else 1, stdout + stderr)
        report = json.loads(stdout)
        self.assertEqual(report["ok"], success)
        return report

    def packed(self, expected):
        out = self.root / "packed"
        self.assertTrue(workspace.pack(self.ws, out)["ok"])
        entry = Repository.open(out).load_entry(PACKAGE_NAME, 0x1002, TYPE_UNIT)
        self.assertEqual(self.entry.toc_data, entry.toc_data)
        self.assertEqual(self.entry.stream_data, entry.stream_data)
        self.assertEqual(expected, entry.gpu_data)

    def export(self, index=0):
        self.check("export", self.unit, "--mesh", index, "-o", self.edit)
        return json.loads(self.edit.read_bytes())

    def test_edit_position_and_uv_and_repack(self):
        self.unpack()
        before = self.check("inspect", self.unit)["meshes"][0]
        self.assertEqual(before["mesh_index"], 0)
        doc = self.export()
        section = doc["sections"][0]
        self.assertEqual(section["uv_layers"][0][1], [0.5, 0.75])
        self.assertEqual(self.check("import", self.unit, self.edit)["changed_bytes"], 0)
        section["positions"][1][0] = 1.125
        section["uv_layers"][0][1][1] = 0.875
        self.edit.write_text(json.dumps(doc))
        preview = self.check("validate", self.edit, "--reference", self.unit)
        self.assertEqual(preview["changed_components"], {"positions": 1, "uvs": 1})
        self.assertFalse(preview["applied"])
        self.assertEqual(self.gpu.read_bytes(), self.original)
        applied = self.check("import", self.unit, self.edit, "--apply")
        self.assertEqual(applied["sha256_after"], preview["sha256_after"])
        self.assertEqual(Path(applied["backup"]).read_bytes(), self.original)
        expected = bytearray(self.original)
        struct.pack_into("<f", expected, 24, 1.125)
        struct.pack_into("<f", expected, 24 + 20, 0.125)
        self.packed(expected)
        stale = self.check("import", self.unit, self.edit, "--apply", success=False)
        self.assertIn("source_sha256", str(stale["errors"]))
        self.assertEqual(self.gpu.read_bytes(), expected)

    def test_anchors_transform_and_no_clobber(self):
        self.unpack()
        self.export()
        self.check("export", self.unit, "-o", self.edit, success=False)
        pins = self.root / "pins.json"
        pins.write_text('[{"section_index":0,"vertex_index":0,"tolerance":0}]')
        base = ["transform", self.unit, "--mesh", 0, "--anchors", pins, "--apply"]
        self.check(*base, "--translate", 0, 0, 1, success=False)
        self.check(*base, "--scale", 1, 0, 1, success=False)
        self.assertEqual(self.gpu.read_bytes(), self.original)
        report = self.check(*base, "--scale", 2, 1, 1)
        self.assertEqual(report["max_displacement"], 1)
        expected = bytearray(self.original)
        struct.pack_into("<f", expected, 24, 2)
        self.packed(expected)

    def test_reject_incompatible_edits(self):
        self.unpack()
        doc = self.export()
        original = self.edit.read_bytes()
        for key, bad in (("triangles", [[1, 0, 2]]), ("material_slot_id", 12),
                         ("positions", [[1, 0, 0]] * 3), ("normals", []),
                         ("uv_layers", []), ("triangles", [[-1, 0, 1]])):
            doc = json.loads(original)
            doc["sections"][0][key] = bad
            self.edit.write_text(json.dumps(doc))
            self.check("import", self.unit, self.edit, "--apply", success=False)
        self.assertFalse(list(self.unit.glob("*.bak")))
        self.assertEqual(self.gpu.read_bytes(), self.original)

    def test_half_storage_precision_and_nonzero_position_offset(self):
        toc = self.entry.toc_data
        offset = struct.unpack_from("<I", toc, 0x5C)[0] + 16 + 8
        # 4 bytes color, 8 position (preserve W), 4 UV, 8 other bytes
        for i, pair in enumerate(((5, 4), (0, 35), (4, 33), (6, 22))):
            struct.pack_into("<IIIQ", toc, offset + 20*i, *pair, 0, 0)
        struct.pack_into("<Q", toc, offset - 8 + 328, 4)
        for i, v in enumerate(((0, 0, 0), (1, 0, 0), (1, 1, 0))):
            struct.pack_into("<4e2e", self.entry.gpu_data, i*24 + 4, *v, 7, 0.5, 0.25)
        self.unpack()
        doc = self.export()
        section = doc["sections"][0]
        section["positions"][2] = [1, 1e-9, 0]
        self.edit.write_text(json.dumps(doc))
        report = self.check("import", self.unit, self.edit, "--apply", success=False)
        self.assertIn("precision", str(report["errors"]))
        self.assertEqual(self.gpu.read_bytes(), self.original)
        section["positions"][2] = [1.125, 1, 0]
        section["uv_layers"][0][2] = [0.25, 0.625]
        self.edit.write_text(json.dumps(doc))
        self.check("import", self.unit, self.edit, "--apply")
        expected = bytearray(self.original)
        struct.pack_into("<e", expected, 52, 1.125)
        struct.pack_into("<2e", expected, 60, 0.25, 0.375)
        self.packed(expected)

    def split(self):
        entry = two_stream_unit()
        self.entry.set_data(entry.toc_data, entry.gpu_data)
        for i in (2, 5):
            struct.pack_into("<f", self.entry.gpu_data, 96 + i*24 + 4, 1)
        self.unpack()

    def test_multiple_streams_and_section_offsets(self):
        self.split()
        doc = self.export(1)
        section = doc["sections"][0]
        self.assertEqual(section["positions"][0][0], 13)
        section["positions"][0][0] = 13.5
        self.edit.write_text(json.dumps(doc))
        self.check("import", self.unit, self.edit, "--apply")
        expected = bytearray(self.original)
        struct.pack_into("<f", expected, 96 + 3*24, 13.5)
        self.packed(expected)

    def test_reject_conflicting_shared_vertices(self):
        self.split()
        self.ir["meshes"][1]["sections"][0]["vertex_offset"] = 0
        self.meta.write_text(json.dumps(self.ir))
        doc = self.export(1)
        doc["sections"][1]["positions"][0][2] = 0.25
        self.edit.write_text(json.dumps(doc))
        report = self.check("import", self.unit, self.edit, "--apply", success=False)
        self.assertIn("shared", str(report["errors"]))
        self.assertEqual(self.gpu.read_bytes(), self.original)

    def test_reject_unknown_and_out_of_range(self):
        self.unpack()
        self.check("validate", self.unit, "--mesh", -1, success=False)
        self.gpu.write_bytes(self.original[:80] + b"\xff\xff" + self.original[82:])
        self.check("export", self.unit, "-o", self.edit, success=False)
        self.assertFalse(self.edit.exists())
        self.ir["version"] = 999
        self.meta.write_text(json.dumps(self.ir))
        self.check("transform", self.unit, "--mesh", 0, "--apply", success=False)

    def test_16bit_index_edit(self):
        self.unpack()
        args = ["set-triangle", self.unit, "--mesh", 0, "--section", 0, "--triangle", 0,
                "--expect", 0, 1, 2, "--apply", "--indices"]
        self.check(*args, 0, 2, 3, success=False)
        self.check(*args, 0, 0, 2, success=False)
        self.check(*args, 0, 2, 1)
        expected = bytearray(self.original)
        struct.pack_into("<3H", expected, 80, 0, 2, 1)
        self.packed(expected)

    def test_32bit_index_edit(self):
        self.split()
        report = self.check("set-triangle", self.unit, "--mesh", 1, "--section", 0,
                            "--triangle", 0, "--expect", 1, 0, 2, "--indices", 0, 1, 2, "--apply")
        self.assertEqual(report["gpu_offset"], 96 + 144 + 16)
        expected = bytearray(self.original)
        struct.pack_into("<3I", expected, report["gpu_offset"], 0, 1, 2)
        self.packed(expected)

    def test_concurrent_update_rejected(self):
        self.unpack()
        doc = self.export()
        original = WorkspaceMesh.open(self.unit, 0)
        doc["sections"][0]["positions"][2][2] = 0.5
        self.ir["lights"][0]["intensity"] = 0.5
        self.meta.write_text(json.dumps(self.ir))
        with self.assertRaisesRegex(CodecError, "changed during"):
            original.edit(doc, apply=True)
        self.assertEqual(self.gpu.read_bytes(), self.original)

    @unittest.skipUnless(os.environ.get("SRKIT_TEST_BLENDER") == "1", "Blender opt-in")
    def test_case_blender_to_pack(self):
        self.pkg = sample_package()
        self.entry = self.pkg.entries_of_type(TYPE_UNIT)[0]
        self.unpack()
        doc = self.export()
        self.assertEqual(len(doc["sections"]), 3)
        # Every section declares [0, 2080), but each uses its own subset.
        self.assertEqual(sum(len(s["positions"]) for s in doc["sections"]), 2080)
        doc["sections"][0]["positions"][0][0] += 0.125
        doc["sections"][0]["uv_layers"][0][0][1] = 0.25
        self.edit.write_text(json.dumps(doc))
        blend = self.root / "case.blend"
        self.check("export", self.edit, "-o", blend)
        self.check("import", self.unit, blend, "--apply")
        expected = bytearray(self.original)
        struct.pack_into("<f", expected, 0, struct.unpack_from("<f", expected, 0)[0] + 0.125)
        struct.pack_into("<f", expected, 20, 0.75)
        self.packed(expected)
