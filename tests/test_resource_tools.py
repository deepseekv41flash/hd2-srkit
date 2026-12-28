"""End-to-end dependency queries from raw TOCs, edited JSON and persistent snapshots."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from make_mesh_sample import PACKAGE_NAME, sample_package
from test_workspace_edits import run_cli
from srkit.workspace import unpack


class ResourceQueries(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / "source"
        self.source.mkdir()
        self.ws = self.folder / "workspace"
        self.index = self.folder / "索引 #1.sqlite"
        self.resources = self.ws / PACKAGE_NAME / "resources"
        self.unit = self.resources / "unit_0000000000001002"
        self.mat = self.resources / "material_0000000000001003" / "resource.json"
        for suffix, payload in zip(("", ".gpu_resources", ".stream"), sample_package().to_bytes()):
            if payload:
                (self.source / (PACKAGE_NAME + suffix)).write_bytes(payload)
        unpack(self.source, self.ws)

    def query(self, *args, status=0):
        code, stdout, stderr = run_cli(*args, "--json")
        self.assertEqual(code, status, stderr or stdout)
        report = json.loads(stdout)
        self.assertEqual(report["ok"], status == 0)
        return report

    def test_infer_unit_follow_once_and_keep_three_slots(self):
        result = self.query("unit", "dependencies", self.unit / "resource.json")
        self.assertEqual(result["root"], "unit:0x0000000000001002")
        by_slot = {e["slot"]: e["sections"] for e in result["edges"] if e["field"] == "material"}
        self.assertEqual([by_slot[s][0]["section"] for s in (119, 120, 121)], [0, 1, 2])
        self.assertEqual(sum(e["depth"] == 2 for e in result["edges"]), 3)
        tex = "texture:0xABCDEF0123456789"
        self.assertIn(tex, result["unresolved"])
        self.assertEqual(result["nodes"][tex]["file_id"], str(0xABCDEF0123456789))
        direct = self.query("unit", "dependencies", self.source, "--id", 4098, "--direct")
        self.assertNotIn(tex, direct["nodes"])
        self.assertTrue(all(e["depth"] == 1 for e in direct["edges"]))

    def test_missing_and_duplicate_bindings_preserve_usage_diagnostics(self):
        path = self.unit / "resource.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["materials"][0]["slot_id"] = 120
        path.write_text(json.dumps(data), encoding="utf-8")
        result = self.query("unit", "dependencies", self.unit)
        self.assertEqual(result["scan"]["slot_issues"], 2)
        self.assertEqual([(i["slot"], i["bindings"], i["sections"][0]["section"])
                          for i in result["slot_issues"]], [(119, 0, 0), (120, 2, 1)])

    def test_reverse_without_definition_and_direct_switch(self):
        args = ("resource", "references", self.source, "--type", "texture", "--id", "ABCDEF0123456789")
        result = self.query(*args)
        self.assertEqual([e["depth"] for e in result["edges"]], [1, 2, 2, 2])
        self.assertEqual(self.query(*args, "--direct")["edges"], result["edges"][:1])
        self.assertEqual(self.query(*args, "--limit", 4)["truncated"], False)
        part = self.query(*args, "--limit", 3, status=1)
        self.assertTrue(part["truncated"])
        self.assertEqual(len(part["edges"]), 3)
        empty = self.query("resource", "references", self.ws, "--type", "texture", "--id", "0x1003")
        self.assertFalse(empty["edges"])

    def test_snapshot_never_refreshed_implicitly(self):
        self.query("resource", "index", self.ws, "-o", self.index)
        before = self.index.read_bytes()
        args = ("--type", "texture", "--id", "0x1001")
        data = json.loads(self.mat.read_text(encoding="utf-8"))
        for item in data["textures"]:
            item["id"] = 0x1001
        self.mat.write_text(json.dumps(data), encoding="utf-8")
        updated = self.query("resource", "references", self.ws, *args)
        self.assertEqual(updated["shared_textures"][0]["bindings"], 2)
        self.assertFalse(self.query("resource", "references", self.index, *args)["edges"])
        self.query("resource", "index", self.ws, "-o", self.index, status=2)
        self.query("resource", "references", self.index, *args, "--package", PACKAGE_NAME, status=2)
        self.assertEqual(self.index.read_bytes(), before)

    def test_ambiguous_sources_and_condensed_view(self):
        args = ("unit", "dependencies", self.source, "--id", "0x1002",
                "--include", self.ws, "--include", self.ws)
        full = self.query(*args)
        self.assertIn(full["root"], full["ambiguous"])
        self.assertEqual(full["nodes"][full["root"]]["definition_count"], 2)
        brief = self.query(*args, "--summary")
        self.assertEqual(len(full["edges"]), 2 * len(brief["edges"]))
        self.assertTrue(all(e["occurrences"] == 2 for e in brief["edges"]))
        self.assertEqual(brief["edge_instances"], len(full["edges"]))

    def test_incomplete_scan_and_bad_input(self):
        self.mat.write_text("{}", encoding="utf-8")
        partial = self.query("resource", "index", self.ws, "-o", self.index, status=1)
        self.assertEqual(partial["scan"]["failed"], 1)
        report = self.query("unit", "dependencies", self.index, "--id", 4098, status=1)
        self.assertFalse(report["scan_complete"])
        self.assertIn("material:0x0000000000001003", report["unresolved"])
        for arg in ((), ("--id", "-1"), ("--id", str(1 << 64)), ("--id", "0x1"),
                    ("--id", 4098, "--limit", 0)):
            self.query("unit", "dependencies", self.ws, *arg, status=2)
        invalid = self.folder / "other.sqlite"
        db = sqlite3.connect(invalid)
        db.execute("CREATE TABLE metadata (report TEXT)")
        db.close()
        self.query("unit", "dependencies", invalid, "--id", 4098, status=2)
