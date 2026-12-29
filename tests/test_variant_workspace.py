"""Independent staging and byte-level validation of compact variant workspaces."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from make_mesh_sample import PACKAGE_NAME, sample_package
from srkit import NameTable, Repository, workspace
from srkit.errors import CodecError, SrkitError, ValidationError
from srkit.surface_tools import inspect_texture, replace_dds, set_texture
from srkit.util.ids import TYPE_MATERIAL, TYPE_TEXTURE, TYPE_UNIT
from srkit.variant_workspace import package_from_entries, validate_package_name, write_workspace


NAME = PACKAGE_NAME + ".patch_0"


class VariantWorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws = self.root / "workspace"
        self.out = self.root / "out"
        self.names = NameTable()
        self.src = sample_package()
        self.mat = self.src.entries_of_type(TYPE_MATERIAL)[0]
        self.tex = self.src.entries_of_type(TYPE_TEXTURE)[0]
        self.unit = self.src.entries_of_type(TYPE_UNIT)[0]

    def write(self, *entries):
        return write_workspace(self.ws, NAME, list(entries), self.names)

    def test_compact_offsets_typed_ids_and_metadata_without_source_path(self):
        self.mat.file_id = self.unit.file_id
        extra = replace(self.tex, file_id=2**64 - 1)
        extra.set_data(gpu=b"mirrored", stream=b"mirrored")
        entries = [self.tex, self.unit, extra, self.mat]
        for item in entries:
            item.unknown1 = 12345
            item.entry_index_known = True
            item.entry_index = 77
            item.toc_data_offset = item.gpu_resource_offset = item.stream_offset = 1_000_000
            item.declared_toc_size = item.declared_gpu_size = item.declared_stream_size = 1_000_000
        before = deepcopy(entries)
        paths = self.write(*entries)
        self.assertEqual(entries, before)
        self.assertEqual(paths["texture:0xFFFFFFFFFFFFFFFF"],
                         NAME + "/resources/texture_FFFFFFFFFFFFFFFF")
        self.assertEqual(len(paths), 4)
        manifest = json.loads((self.ws / "manifest.json").read_bytes())
        self.assertEqual(manifest["source"], {"kind": "generated"})
        self.assertEqual(manifest["packages"], [
            {"name": NAME, "directory": NAME, "entries": 4, "unpacked": 4}])
        meta = json.loads((self.ws / NAME / "package.json").read_bytes())
        self.assertEqual(meta["companions"], {"gpu": True, "stream": True})
        self.assertEqual([t["num_files"] for t in meta["types"]], [2, 1, 1])
        self.assertEqual([e["entry_index"] for e in meta["entries"]], [1, 2, 3, 4])
        for item in meta["entries"]:
            resource = json.loads((self.ws / NAME / item["resource_dir"] / "resource.json").read_bytes())
            self.assertEqual(resource["source"], dict(package=NAME, file_id=item["file_id"],
                                                      type_id=item["type_id"]))
            for key in ("gpu_resource_offset", "toc_data_offset", "stream_offset",
                        "declared_toc_size", "declared_gpu_size", "declared_stream_size"):
                self.assertLess(item[key], 1_000_000)
        self.assertTrue(workspace.pack(self.ws, self.out)["ok"])
        self.assertLess(sum(p.stat().st_size for p in self.out.iterdir()), 200_000)
        packed = Repository.open(self.out).load_package(NAME)
        for item in before:
            result = packed.entry(item.file_id, item.type_id)
            self.assertEqual((result.toc_data, result.gpu_data, result.stream_data, result.unknown1),
                             (item.toc_data, item.gpu_data, item.stream_data, item.unknown1))
        self.assertEqual(workspace.verify(self.ws, source=self.out).identical, 4)

    def test_generated_resources_accept_existing_surface_edits(self):
        self.tex.file_id = 2**64 - 1
        self.mat.file_id = 0xF000000000001234
        paths = self.write(self.tex, self.mat)
        material = self.ws / paths["material:0xF000000000001234"]
        texture = self.ws / paths["texture:0xFFFFFFFFFFFFFFFF"]
        set_texture(material, 0, 0xABCDEF0123456789, self.tex.file_id, apply=True)
        before = inspect_texture(texture)
        dds = self.root / "edit.dds"
        dds.write_bytes((texture / "texture.dds").read_bytes()[:148] + bytes(8))
        replace_dds(texture, dds, before["sha256"], apply=True)
        self.assertTrue(workspace.pack(self.ws, self.out, compress=True)["ok"])
        packed = Repository.open(self.out).load_package(NAME)
        self.assertEqual(len(packed.entries), 2)
        self.assertEqual(packed.entry(self.tex.file_id, TYPE_TEXTURE).gpu_data, bytes(8))
        self.assertNotEqual(self.tex.gpu_data, bytes(8))
        self.assertEqual(packed.entry(self.mat.file_id, TYPE_MATERIAL).toc_data[144:152], b"\xff" * 8)
        self.assertNotEqual(self.mat.toc_data[144:152], b"\xff" * 8)

    def test_material_only_no_companions_and_no_fallback(self):
        self.ws.mkdir()
        paths = self.write(self.mat)
        meta = json.loads((self.ws / NAME / "package.json").read_bytes())
        self.assertEqual(meta["companions"], {"gpu": False, "stream": False})
        self.assertEqual(len(meta["types"]), 1)
        self.assertTrue(workspace.pack(self.ws, self.out)["ok"])
        self.assertEqual(list(self.out.iterdir()), [self.out / NAME])
        (self.ws / next(iter(paths.values())) / "values.bin").unlink()
        failed = workspace.pack(self.ws, self.root / "failed", allow_source_fallback=True)
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["copied"], 0)

    def test_package_constructor_copies_mutable_blobs(self):
        self.mat.set_data(gpu=b"x", stream=b"y")
        before = deepcopy(self.mat)
        pkg = package_from_entries(NAME, [self.mat])
        for data in (pkg.entries[0].toc_data, pkg.entries[0].gpu_data, pkg.entries[0].stream_data):
            data[0] ^= 1
        pkg.to_bytes()
        self.assertEqual(self.mat, before)

    def test_reject_bad_entries_without_creating_workspace(self):
        for entries in ([], [self.mat, deepcopy(self.mat)], [self.src.entries[-1]],
                        [replace(self.tex, file_id=0)], [replace(self.mat, file_id=2**64)]):
            with self.assertRaises(SrkitError):
                self.write(*entries)
            self.assertFalse(self.ws.exists())

    def test_reject_unsafe_or_invisible_names(self):
        for name in ("", ".", "..", "../out", "a/b", "a\\b", "name:ads", "end. ", "a.stream",
                     "item.GPU_RESOURCES", "bundles.nxa", "bundle_database.data", "manifest.json",
                     "variant.json", "CON", "NuL.patch_0", "COM1", "lpt9.txt"):
            with self.subTest(name=name), self.assertRaises(CodecError):
                validate_package_name(name)

    def test_nonempty_stage_untouched(self):
        self.ws.mkdir()
        keep = self.ws / "keep"
        keep.write_bytes(b"untouched")
        with self.assertRaises(CodecError):
            self.write(self.mat)
        self.assertEqual(keep.read_bytes(), b"untouched")
        self.assertEqual(list(self.ws.iterdir()), [keep])

    def test_decode_failure_never_accepted_as_raw(self):
        self.mat.set_data(toc=b"short")
        with self.assertRaisesRegex(CodecError, "cannot decode"):
            self.write(self.mat)

    def test_stream_repairs_cannot_silently_drop_data(self):
        self.unit.set_data(stream=b"discarded by Unit stream-size repair")
        with self.assertRaisesRegex(ValidationError, "stream_data"):
            self.write(self.unit)

    def test_fails_when_repacked_bytes_change(self):
        pack = workspace.pack

        def tamper(folder, output, **options):
            result = pack(folder, output, **options)
            gpu = output / (NAME + ".gpu_resources")
            data = bytearray(gpu.read_bytes())
            data[0] ^= 1
            gpu.write_bytes(data)
            return result

        with patch.object(workspace, "pack", side_effect=tamper), self.assertRaisesRegex(
                ValidationError, "gpu_data"):
            self.write(self.tex)
