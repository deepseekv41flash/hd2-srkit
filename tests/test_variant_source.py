"""Variant inputs are typed, complete, effective workspace resources."""
import hashlib
import json
from pathlib import Path
import shutil
import struct
import tempfile
import unittest

from make_mesh_sample import PACKAGE_NAME, sample_package
from selftest import build_dds_header
from srkit import workspace
from srkit.errors import SrkitError
from srkit.surface_tools import replace_dds, set_texture, set_variable
from srkit.unit_tools import set_material
from srkit.util.ids import NameTable, TYPE_MATERIAL, TYPE_TEXTURE, TYPE_UNIT
from srkit.variant_source import read_source, reserved_ids, sibling


class VariantSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ws = self.root / "ws"
        self.pkg = self.ws / PACKAGE_NAME
        self.res = self.pkg / "resources"
        self.unit = self.res / "unit_0000000000001002"
        self.mat = self.res / "material_0000000000001003"
        self.tex = self.res / "texture_0000000000001001"
        self.names = NameTable()
        self.src = self.root / "archive"
        self.src.mkdir()
        pkg = sample_package()
        self.original_unit = pkg.entries_of_type(TYPE_UNIT)[0]
        self.original_mat = pkg.entries_of_type(TYPE_MATERIAL)[0]
        self.original_mat.set_data(gpu=b"gpu blob", stream=b"material stream")
        self.original_mat.unknown1 = 2**64 - 1
        self.original_tex = pkg.entries_of_type(TYPE_TEXTURE)[0]
        self.header = build_dds_header(width=8, mips=2)
        self.pixels = bytes(range(24))
        self.original_tex.set_data(self.original_tex.toc_data[:192] + self.header,
                                   self.pixels[-8:], self.pixels)
        for suffix, data in zip(("", ".gpu_resources", ".stream"), pkg.to_bytes()):
            if data:
                (self.src / (PACKAGE_NAME + suffix)).write_bytes(data)
        workspace.unpack(self.src, self.ws, decode_vertices=True)

    def read(self, directory, kind):
        return read_source(directory, kind, self.names)

    @staticmethod
    def edit(path, change):
        data = json.loads(path.read_bytes())
        change(data)
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_preserve_all_blobs_and_entry_metadata(self):
        initial = {p: p.read_bytes() for p in self.ws.rglob("*") if p.is_file()}
        for folder, kind, expected in ((self.unit, "unit", self.original_unit),
                                       (self.mat, "material", self.original_mat),
                                       (self.tex, "texture", self.original_tex)):
            for arg in (folder, folder / "resource.json"):
                actual = self.read(arg, kind)
                self.assertEqual(actual.source_package, PACKAGE_NAME)
                for attr in ("type_id", "file_id", "toc_data", "stream_data", "gpu_data", "unknown1"):
                    self.assertEqual(getattr(actual, attr), getattr(expected, attr))
        self.assertEqual(initial, {p: p.read_bytes() for p in self.ws.rglob("*") if p.is_file()})

    def test_use_current_workspace_edits(self):
        set_material(self.unit, 119, 0x1003, 0x2003, apply=True)
        set_texture(self.mat, 0, 0xABCDEF0123456789, 0x1001, apply=True)
        set_variable(self.mat, [0.75], [0.25], index=1, component=2, apply=True)
        candidate = self.root / "new.dds"
        candidate.write_bytes(self.header + self.pixels[::-1])
        sha = hashlib.sha256((self.tex / "texture.dds").read_bytes()).hexdigest()
        replace_dds(self.tex, candidate, sha, apply=True)
        tex = self.read(self.tex, "texture")
        self.assertEqual(tex.stream_data, self.pixels[::-1])
        self.assertEqual(tex.gpu_data, self.pixels[::-1][-8:])
        material = self.read(self.mat, "material")
        self.assertEqual(struct.unpack_from("<Q", material.toc_data, 144)[0], 0x1001)
        self.assertEqual(struct.unpack_from("<f", material.toc_data, 244)[0], 0.25)
        unit = self.read(self.unit, "unit")
        materials = struct.unpack_from("<I", unit.toc_data, 0x70)[0]
        self.assertEqual(struct.unpack_from("<Q", unit.toc_data, materials+16)[0], 0x2003)

    def test_membership_and_typed_resolution(self):
        backup = self.res / "backup"
        shutil.copytree(self.mat, backup)
        self.assertEqual(sibling(self.unit / "resource.json", "material", 0x1003), self.mat)
        with self.assertRaisesRegex(SrkitError, "unlisted"):
            self.read(backup, "material")
        with self.assertRaises(SrkitError):
            sibling(backup, "unit", 0x1002)
        with self.assertRaisesRegex(SrkitError, "found 0"):
            sibling(self.unit, "texture", 0x1003)

        def duplicate(meta):
            record = next(e for e in meta["entries"] if int(e["file_id"]) == 0x1003)
            meta["entries"].append(dict(record, resource_dir="resources/backup"))

        self.edit(self.pkg / "package.json", duplicate)
        with self.assertRaisesRegex(SrkitError, "found 2"):
            sibling(self.unit, "material", 0x1003)
        with self.assertRaisesRegex(SrkitError, "ambiguous"):
            self.read(self.mat, "material")

    def test_collect_registered_ids_across_sources_and_packages(self):
        other = self.root / "other"
        workspace.unpack(self.src, other)
        second = other / "second"
        second.mkdir()
        package = json.loads((self.pkg / "package.json").read_bytes())
        package["name"] = "second"
        package["entries"][0]["file_id"] = str(2**64-1)
        (second / "package.json").write_text(json.dumps(package), encoding="utf-8")
        self.edit(other / "manifest.json",
                  lambda m: m["packages"].append(dict(name="second", directory="second")))
        other_mat = other / self.mat.relative_to(self.ws)
        self.assertEqual(reserved_ids([self.unit, self.tex, self.mat / "resource.json", other_mat]),
                         set(range(0x1001, 0x1006)) | {2**64-1})
        self.edit(other / "manifest.json", lambda m: m["packages"][1].update(directory="../ws"))
        with self.assertRaises(SrkitError):
            reserved_ids([other_mat])

    def test_standalone_resources_without_manifests(self):
        folder = self.root / "isolated" / "resources"
        shutil.copytree(self.res, folder)
        self.assertEqual(sibling(folder / self.unit.name, "material", 0x1003), folder / self.mat.name)
        self.assertEqual(self.read(folder / self.mat.name, "material").gpu_data, b"gpu blob")
        self.assertEqual(reserved_ids([folder / self.tex.name]), set(range(0x1001, 0x1006)))
        self.edit(folder / self.mat.name / "resource.json", lambda ir: ir["source"].update(package="other"))
        with self.assertRaisesRegex(SrkitError, "found 0"):
            sibling(folder / self.unit.name, "material", 0x1003)

    def test_nested_backup_is_not_a_standalone_resource(self):
        backup = self.res / "old" / self.mat.name
        shutil.copytree(self.mat, backup)
        with self.assertRaisesRegex(SrkitError, "registered"):
            self.read(backup, "material")

    def test_check_identity_and_payload_paths(self):
        path = self.mat / "resource.json"
        source = path.read_bytes()
        for change in (lambda r: r.update(file_id="1"),
                       lambda r: r.update(format="srkit/raw"),
                       lambda r: r.update(type_id=True),
                       lambda r: r["source"].update(package="elsewhere"),
                       lambda r: r["source"].update(file_id="0"),
                       lambda r: r["payloads"][0].update(name="../package.json"),
                       lambda r: r["payloads"].append(r["payloads"][0]),
                       lambda r: r.update(variable_data_size=2**32-1),
                       lambda r: r["shader_variables"][0]["values"].append(1),
                       lambda r: r["raw_header"].update(undat3=""),
                       lambda r: r["textures"][0].update(id=2.8)):
            path.write_bytes(source)
            self.edit(path, change)
            with self.assertRaises(SrkitError):
                self.read(self.mat, "material")
        path.write_bytes(source)
        self.edit(self.pkg / "package.json",
                  lambda m: m["entries"][0].update(resource_dir="../not-a-resource"))
        with self.assertRaises(SrkitError):
            self.read(self.unit, "unit")

    def test_bad_mirror_missing_master_and_truncated_companion(self):
        (self.tex / "gpu.bin").write_bytes(b"x" * 8)
        with self.assertRaisesRegex(SrkitError, "trailing mips"):
            self.read(self.tex, "texture")
        (self.mat / "blob.gpu.bin").write_bytes(b"x")
        with self.assertRaisesRegex(SrkitError, "size changed"):
            self.read(self.mat, "material")
        (self.unit / "gpu.bin").unlink()
        with self.assertRaisesRegex(SrkitError, "gpu.bin"):
            self.read(self.unit, "unit")

    def test_check_views_when_present_but_allow_deletion(self):
        metadata = json.loads((self.unit / "resource.json").read_bytes())
        view = self.unit / next(p["name"] for p in metadata["payloads"] if p["view"])
        view.write_bytes(b"modified")
        with self.assertRaisesRegex(SrkitError, "view changed"):
            self.read(self.unit, "unit")
        view.unlink()
        self.assertEqual(self.read(self.unit, "unit").gpu_data, self.original_unit.gpu_data)

    def test_reject_linked_payload(self):
        master = self.mat / "values.bin"
        moved = self.root / "elsewhere.bin"
        master.rename(moved)
        try:
            master.symlink_to(moved)
        except OSError:
            self.skipTest("creating a symlink is not permitted on this host")
        with self.assertRaisesRegex(SrkitError, "link or junction"):
            self.read(self.mat, "material")
