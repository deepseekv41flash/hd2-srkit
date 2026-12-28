"""Read-only LOD reporting against real fixture layouts and edited workspace IR."""

import copy
import json
import shutil
import struct
import tempfile
import unittest
from pathlib import Path

from make_mesh_sample import sample_package
from test_unit_views import two_stream_unit
from test_workspace_edits import run_cli

from srkit import NameTable, decode_entry
from srkit.util.ids import TYPE_UNIT


class LodReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.unit = self.root / "unit"
        self.unit.mkdir()
        self.meta = self.unit / "resource.json"
        self.gpu = self.unit / "gpu.bin"
        self.fixture(two_stream_unit())

    def fixture(self, entry):
        self.ir = decode_entry(entry, NameTable()).ir
        self.gpu.write_bytes(entry.gpu_data)
        self.save()

    def save(self):
        self.meta.write_text(json.dumps(self.ir), encoding="utf-8")

    def report(self, *args, success=True):
        rc, stdout, stderr = run_cli("mesh", "lod-report", self.unit, "--json", *args)
        self.assertEqual(rc, 0 if success else 1, stdout + stderr)
        report = json.loads(stdout)
        self.assertEqual(report["ok"], success)
        return report

    def test_bounds_actual_references_and_out_of_order_lods(self):
        self.ir["meshes"][0]["lod_index"] = 8
        self.save()
        original = {p: p.read_bytes() for p in self.unit.iterdir()}
        data = self.report()
        self.assertEqual(original, {p: p.read_bytes() for p in self.unit.iterdir()})
        self.assertTrue(data["geometry_complete"])
        self.assertEqual(data["levels"][0], {"lod_index": 0, "mesh_indices": [1]})
        self.assertEqual(data["transitions"][0]["reasons"], ["lod_gap"])
        self.assertEqual(data["meshes"][0]["bounds"]["size"], [2, 4, 6])
        split = data["meshes"][1]
        self.assertEqual(split["triangles"], 2)
        self.assertEqual(split["vertices"], 6)
        self.assertEqual(split["uv_layers"], 1)
        self.assertEqual(split["bounds"], {"min": [10, 0, 0], "max": [15, 0, 0], "size": [5, 0, 0]})
        self.assertEqual([s["bounds"]["min"][0] for s in split["sections"]], [13, 10])
        self.assertEqual(split["slot_order"], [0x78, 0x77])
        self.assertTrue(data["slots"][0]["section_index_varies"])

    def test_repeated_and_negative_levels_do_not_infer_pairings(self):
        result = self.report()
        self.assertEqual(result["levels"][0]["mesh_indices"], [0, 1])
        self.assertTrue(result["warnings"])
        self.ir["meshes"][1]["lod_index"] = -1
        self.save()
        result = self.report()
        self.assertFalse(result["transitions"])
        self.assertEqual(result["levels"][0]["lod_index"], -1)

    def test_transition_flags_and_derived_fields(self):
        mesh = self.ir["meshes"][1]
        mesh["lod_index"] = 1
        # Leave the old derived slot hint intact to verify use of the source mapping.
        mesh["sections"][1]["material_index"] = 1
        self.ir["streams"][1]["components"][2]["type"] = 7
        self.save()
        data = self.report()
        self.assertEqual(data["meshes"][1]["slot_order"], [0x78, 0x78])
        self.assertEqual(data["meshes"][1]["uv_layers"], 0)
        transition = data["transitions"][0]
        self.assertEqual(transition["added_slots"], [0x78])
        self.assertEqual(transition["dropped_slots"], [0x77])
        self.assertEqual(set(transition["reasons"]), {"disjoint_slots", "triangle_count_increase",
                                                     "uv_count_change"})

    def test_compacted_case_and_shared_vertices(self):
        self.fixture(sample_package().entries_of_type(TYPE_UNIT)[0])
        mesh = self.report()["meshes"][0]
        self.assertEqual(mesh["vertices"], 2080)
        self.assertEqual(mesh["triangles"], 3912)
        self.assertEqual([s["vertices"] for s in mesh["sections"]], [800, 416, 864])
        self.ir["meshes"][0]["sections"].append(copy.deepcopy(self.ir["meshes"][0]["sections"][0]))
        self.save()
        self.assertEqual(self.report()["meshes"][0]["vertices"], 2080)

    def test_section_order_is_compared_by_slot(self):
        first = self.ir["meshes"][1]
        second = copy.deepcopy(first)
        second["lod_index"] = 1
        second["sections"].reverse()
        self.ir["meshes"] = [first, second]
        self.save()
        data = self.report()
        self.assertEqual(data["transitions"][0]["reasons"], ["slot_reordered"])
        self.assertTrue(all(s["section_index_varies"] for s in data["slots"]))

    def test_missing_and_external_geometry_report_metadata(self):
        self.gpu.unlink()
        report = self.report()
        self.assertFalse(report["geometry_complete"])
        self.assertIsNone(report["meshes"][0]["vertices"])
        self.assertEqual(report["meshes"][0]["triangles"], 1)
        self.assertIn("metadata only", str(report["warnings"]))
        self.ir["streams"] = []
        for m in self.ir["meshes"]:
            m["stream_index"] = 0xFFFFFFFF
        self.save()
        report = self.report()
        self.assertIn("external", str(report["warnings"]))
        self.assertIsNone(report["meshes"][0]["uv_layers"])
        self.assertIsNone(report["meshes"][0]["bounds"])

    def test_reject_partial_and_out_of_range_buffers(self):
        raw = self.gpu.read_bytes()
        self.gpu.write_bytes(raw[:-1])
        self.assertIn("gpu.bin", str(self.report(success=False)["errors"]))
        self.gpu.write_bytes(raw[:80] + b"\xff\xff" + raw[82:])
        self.assertIn("index outside", str(self.report(success=False)["errors"]))
        self.gpu.write_bytes(struct.pack("<f", float("nan")) + raw[4:])
        self.assertIn("non-finite", str(self.report(success=False)["errors"]))
        self.ir["meshes"][0]["sections"][0]["index_offset"] = 1
        self.save()
        self.assertIn("range outside", str(self.report(success=False)["errors"]))

    def test_reference_geometry_changes_and_padding(self):
        baseline = self.root / "original"
        shutil.copytree(self.unit, baseline)
        args = ("--reference", baseline / "resource.json")
        # Vertex padding and the gap between index intervals are not geometry.
        edited = bytearray(self.gpu.read_bytes())
        edited[74] ^= 1
        edited[96 + 144 + 12] ^= 1
        self.gpu.write_bytes(edited)
        self.assertEqual(self.report(*args)["comparison"]["changed_meshes"], [])
        struct.pack_into("<f", edited, 24, 1.25)
        self.gpu.write_bytes(edited)
        report = self.report(*args)
        self.assertEqual(report["comparison"]["changed_meshes"],
                         [{"mesh_index": 0, "changed_fields": ["geometry_sha256"]}])
        self.ir["materials"][0]["material_id"] = "999"
        self.save()
        self.assertTrue(self.report(*args)["comparison"]["slots_changed"])
        self.ir["file_id"] = "333"
        self.save()
        self.assertIn("FileID differs", str(self.report(*args, success=False)["errors"]))
