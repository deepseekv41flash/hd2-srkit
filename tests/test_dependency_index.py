"""Dependency indexing from synthetic TOCs, raw payloads and editable workspaces."""

import json
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from make_sample import PACKAGE_NAME, build_package
from selftest import PARENT_MATERIAL
from test_unit_views import two_stream_unit

from srkit import dependency_index, workspace
from srkit.container.bundle import write_bundle_set
from srkit.container.unit_refs import rewrite_unit
from srkit.errors import FormatError
from srkit.util.ids import DSAR_MAGIC, TYPE_MATERIAL, TYPE_TEXTURE, TYPE_UNIT


# FileIDs above SQLite's signed integer range must also remain distinct by type.
SHARED = 0xABCDEF0123456789
SECOND = "0ba626afa44a3aa3"


class DependencyIndexTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.ws = self.root / "workspace"
        self.resources = self.ws / PACKAGE_NAME / "resources"
        self.unit = self.resources / "unit_0000000000001002" / "resource.json"
        self.material = self.resources / f"material_{SHARED:016X}" / "resource.json"

        self.pkg = build_package()
        self.pkg.entries_of_type(TYPE_MATERIAL)[0].file_id = SHARED
        self.pkg.entries_of_type(TYPE_TEXTURE)[0].file_id = SHARED
        # Reuse 0x77 across meshes, with sections in reverse order in mesh 1.
        split = two_stream_unit()
        toc = split.toc_data
        base, = struct.unpack_from("<I", toc, 0x64)
        second, = struct.unpack_from("<I", toc, base + 8)
        struct.pack_into("<i", toc, base + second + 56, -1)
        toc = rewrite_unit(toc, {1234: SHARED, 2: 0x1004})
        self.pkg.entries_of_type(TYPE_UNIT)[0].set_data(toc, split.gpu_data)
        self.write_package(PACKAGE_NAME)

    def write_package(self, name):
        for suffix, blob in zip(("", ".gpu_resources", ".stream"), self.pkg.to_bytes()):
            if blob:
                (self.archive / (name + suffix)).write_bytes(blob)

    def scan(self, source, *, failed=0, **kwargs):
        with closing(sqlite3.connect(":memory:")) as db:
            report = dependency_index.build(db, source, **kwargs)
            self.assertEqual(report["failed"], failed, report["errors"])
            self.assertEqual(json.loads(db.execute("SELECT report FROM metadata").fetchone()[0]),
                             report)
            objects = db.execute("""
                SELECT p.name, o.kind, o.fid FROM objects o JOIN packages p ON p.key=o.pkg
                ORDER BY p.name, o.kind, o.fid
            """).fetchall()
            # Compare full identities rather than the order of generated SQLite keys.
            rows = db.execute("""
                SELECT p.name, o.kind, o.fid, l.kind, l.fid, l.field, l.slot, l.uses
                FROM links l JOIN objects o ON l.owner=o.key JOIN packages p ON o.pkg=p.key
                ORDER BY p.name, o.kind, o.fid, l.kind, l.fid, l.field, l.slot
            """)
            links = [(*row, json.loads(uses) if uses is not None else None)
                     for *row, uses in rows]
            self.assertEqual(report["links"], len(links))
            self.assertEqual(sum(report["definitions"].values()), len(objects))
            return report, objects, links

    def test_toc_raw_and_editable_match_including_typed_ids_and_uses(self):
        workspace.unpack(self.archive, self.ws, include_gpu=False)
        raw = self.root / "raw"
        workspace.unpack(self.archive, raw, raw=True, include_gpu=False)
        # Invalid DSAR companions must never be decoded during indexing.
        for suffix in (".gpu_resources", ".stream"):
            (self.archive / (PACKAGE_NAME + suffix)).write_bytes(struct.pack("<I", DSAR_MAGIC))
        report, objects, links = self.scan(self.archive)
        self.assertEqual(report["definitions"],
                         {"bones": 1, "unit": 1, "material": 1, "texture": 1})
        self.assertEqual(objects, [(PACKAGE_NAME, kind, str(fid)) for kind, fid in (
            ("bones", 0x1004), ("material", SHARED), ("texture", SHARED), ("unit", 0x1002))])
        unit = (PACKAGE_NAME, "unit", str(0x1002))
        material = (PACKAGE_NAME, "material", str(SHARED))
        self.assertCountEqual(links, [
            (*unit, "bones", str(0x1004), "bones_ref", None, None),
            (*unit, "geometry_group", "3", "geometry_group_ref", None, None),
            (*unit, "state_machine", "5", "state_machine_ref", None, None),
            (*unit, "unknown", "1", "unk_ref1", None, None),
            (*unit, "unknown", "4", "unk_ref2", None, None),
            (*unit, "material", str(SHARED), "material", 0x77, [[0, 0, 0], [1, 1, -1]]),
            (*unit, "material", "5678", "material", 0x78, [[1, 0, -1]]),
            (*material, "material_template", str(PARENT_MATERIAL),
             "parent_material_id", None, None),
            (*material, "texture", str(SHARED), "texture", 0, None),
            (*material, "texture", str(0x1111222233334444), "texture", 1, None),
        ])
        for source in (raw, self.ws, self.ws / "manifest.json", self.resources,
                       self.resources.parent / "package.json", self.unit, self.archive / PACKAGE_NAME):
            with self.subTest(source=source):
                self.assertEqual(self.scan(source)[1:], (objects, links))

    def test_skip_unselected_packages_and_overlapping_folders(self):
        self.write_package(SECOND)
        workspace.unpack(self.archive, self.ws)
        (self.ws / SECOND / "package.json").unlink()
        report, _, _ = self.scan(self.ws, packages=[PACKAGE_NAME], include=[self.resources])
        self.assertEqual(report["packages"], 1)

    def test_ignore_unlisted_backups_and_require_selected_member(self):
        workspace.unpack(self.archive, self.ws)
        backup = self.resources / "backup"
        backup.mkdir()
        (backup / "resource.json").write_bytes(self.material.read_bytes())
        self.assertEqual(self.scan(self.unit)[1:], self.scan(self.archive)[1:])
        with self.assertRaisesRegex(FormatError, "unlisted"):
            self.scan(backup)
        self.material.unlink()
        self.scan(self.unit, failed=1)

    def test_include_same_package_through_another_path(self):
        report, objects, links = self.scan(self.archive, include=[self.archive / PACKAGE_NAME])
        self.assertEqual(report["packages"], 1)
        self.assertEqual((objects, links), self.scan(self.archive)[1:])

    def test_reject_non_integer_lods(self):
        workspace.unpack(self.archive, self.ws)
        item = json.loads(self.unit.read_text(encoding="utf-8"))
        for bad in (2.8, 1 << 31, True):
            item["meshes"][0]["lod_index"] = bad
            self.unit.write_text(json.dumps(item), encoding="utf-8")
            self.assertIn("lod_index", self.scan(self.ws, failed=1)[0]["errors"][0])

    def test_bundled_tocs_with_retail_manifest_are_not_treated_as_workspace(self):
        bundled = self.root / "bundled"
        write_bundle_set(bundled, {PACKAGE_NAME: (self.archive / PACKAGE_NAME).read_bytes()})
        (bundled / "manifest.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.scan(bundled)[1:], self.scan(self.archive)[1:])

    def test_rebuild_reads_edited_json_including_empty_slot_and_null_ids(self):
        workspace.unpack(self.archive, self.ws)
        original = self.scan(self.archive)
        unit = json.loads(self.unit.read_text(encoding="utf-8"))
        unit["header"]["bones_ref"] = "0"
        unit["materials"][1]["material_id"] = str(2**64 - 1)
        mesh = unit["meshes"][1]
        mesh["lod_index"] = 7
        mesh["sections"][0]["material_index"] = 0
        self.unit.write_text(json.dumps(unit), encoding="utf-8")
        material = json.loads(self.material.read_text(encoding="utf-8"))
        material["textures"][0].update(id="0")
        material["textures"][1].update(id="42", unknown=2**32 - 1)
        self.material.write_text(json.dumps(material), encoding="utf-8-sig")

        _, objects, links = self.scan(self.ws)
        self.assertEqual(objects, original[1])
        self.assertFalse(any(row[3] == "bones" for row in links))
        self.assertCountEqual([row[4:] for row in links if row[3] == "material"], [
            (str(SHARED), "material", 0x77, [[0, 0, 0], [1, 0, 7], [1, 1, 7]]),
            (str(2**64 - 1), "material", 0x78, []),
        ])
        self.assertEqual([row[4:] for row in links if row[3] == "texture"],
                         [("42", "texture", 2**32 - 1, None)])
        self.assertEqual(self.scan(self.archive), original)

    def test_package_filters_and_included_sources_preserve_owners(self):
        self.write_package(SECOND)
        workspace.unpack(self.archive, self.ws)
        all_report, objects, links = self.scan(self.archive)
        self.assertEqual(all_report["packages"], 2)
        self.assertEqual(len(objects), 8)
        for source in (self.archive, self.ws):
            with self.subTest(source=source):
                filtered, selected, refs = self.scan(source, packages=[SECOND, SECOND])
                self.assertEqual(filtered["packages"], 1)
                self.assertEqual(selected, [row for row in objects if row[0] == SECOND])
                self.assertEqual(refs, [row for row in links if row[0] == SECOND])
                with self.assertRaises(FormatError):
                    self.scan(source, packages=["missing"])
        combined, defs, refs = self.scan(self.archive, packages=[SECOND],
                                         include=[self.resources, self.resources])
        self.assertEqual(combined["packages"], 2)
        self.assertEqual((defs, refs), (objects, links))

    def test_missing_and_malformed_workspace_resources_do_not_hide_valid_entries(self):
        workspace.unpack(self.archive, self.ws)
        self.unit.unlink()
        self.material.write_text("{", encoding="utf-8")
        report, objects, links = self.scan(self.ws, failed=2)
        for path in (self.unit, self.material):
            self.assertTrue(any(path.parent.name in error for error in report["errors"]))
        self.assertEqual([row[1] for row in objects], ["bones", "texture"])
        self.assertEqual(links, [])

    def test_missing_raw_material_toc_keeps_unresolved_unit_edges(self):
        workspace.unpack(self.archive, self.ws, raw=True)
        self.material.with_name("toc.bin").unlink()
        report, objects, links = self.scan(self.ws, failed=1)
        self.assertIn(self.material.parent.name, report["errors"][0])
        self.assertEqual([row[1] for row in objects], ["bones", "texture", "unit"])
        self.assertEqual(links, [row for row in self.scan(self.archive)[2] if row[1] == "unit"])

    def test_invalid_workspace_identity_ids_and_indices_drop_whole_owner(self):
        workspace.unpack(self.archive, self.ws)
        pristine = self.unit.read_text(encoding="utf-8")
        for field, value in (("file_id", "123"), ("type_id", str(TYPE_TEXTURE)),
                             ("material_id", str(2**64)), ("material_id", True),
                             ("slot_id", 2**32), ("material_index", -1), ("material_index", 2)):
            with self.subTest(field=field, value=value):
                unit = json.loads(pristine)
                if field == "material_index":
                    unit["meshes"][1]["sections"][1][field] = value
                elif field in ("file_id", "type_id"):
                    unit[field] = value
                else:
                    unit["materials"][1][field] = value
                self.unit.write_text(json.dumps(unit), encoding="utf-8")
                report, objects, links = self.scan(self.ws, failed=1)
                self.assertIn(self.unit.parent.name, report["errors"][0])
                self.assertEqual([row[1] for row in objects], ["bones", "material", "texture"])
                self.assertEqual([row[1] for row in links], ["material"] * 3)

    def test_damaged_binary_tables_and_package_are_counted_without_partial_links(self):
        material = self.pkg.entries_of_type(TYPE_MATERIAL)[0]
        struct.pack_into("<I", material.toc_data, 64, 0xFFFFFFFF)
        unit = self.pkg.entries_of_type(TYPE_UNIT)[0]
        struct.pack_into("<I", unit.toc_data, 0x70, len(unit.toc_data) - 2)
        self.write_package(PACKAGE_NAME)
        (self.archive / SECOND).write_bytes((self.archive / PACKAGE_NAME).read_bytes()[:8])
        report, objects, links = self.scan(self.archive, failed=3)
        for location in ("unit_0000000000001002", f"material_{SHARED:016X}", SECOND):
            self.assertTrue(any(location in error for error in report["errors"]))
        self.assertEqual([row[1] for row in objects], ["bones", "texture"])
        self.assertEqual(links, [])
