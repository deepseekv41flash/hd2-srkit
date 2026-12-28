"""Offline CLI and workspace regressions with a complete five-resource package."""

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from make_sample import PACKAGE_NAME, build_package
from srkit import Repository, cli, decode_entry, workspace
from srkit.util.ids import NameTable, TYPE_UNIT, type_extension, type_name


def run_cli(*args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = cli.main([str(arg) for arg in args])
    return code, stdout.getvalue(), stderr.getvalue()


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.source = root / "source"
        self.source.mkdir()
        self.ws, self.out = root / "ws", root / "out"
        for suffix, data in zip(("", ".gpu_resources", ".stream"), build_package().to_bytes()):
            if data:
                (self.source / (PACKAGE_NAME + suffix)).write_bytes(data)
        workspace.unpack(self.source, self.ws, decode_vertices=True)
        self.package = self.ws / PACKAGE_NAME
        self.unit = self.package / "resources" / "unit_0000000000001002"
        self.resource = self.unit / "resource.json"
        self.ir = json.loads(self.resource.read_text(encoding="utf-8"))

    def save(self):
        self.resource.write_text(json.dumps(self.ir), encoding="utf-8")

    def assert_original(self):
        for source in self.source.iterdir():
            self.assertEqual((self.out / source.name).read_bytes(), source.read_bytes())

    def test_unit_alias_and_listing(self):
        self.assertEqual(type_name(TYPE_UNIT), "unit")
        self.assertEqual(type_extension(TYPE_UNIT), ".unit")
        for names in (NameTable(), cli.load_names(None), NameTable(types={TYPE_UNIT: "custom"})):
            for spelling in ("unit", "mesh", names.type_name(TYPE_UNIT)):
                self.assertEqual(cli.parse_type_filter([spelling], names), [TYPE_UNIT])
        self.assertRegex(run_cli("codecs")[1], r"\bunit\s+0xE0A48D0BE9A7453F")
        for spelling in ("unit", "mesh"):
            code, stdout, _ = run_cli("list", self.source, "--type", spelling, "--json")
            self.assertEqual(code, 0)
            self.assertEqual([x["type"] for x in json.loads(stdout)], ["unit"])

    def test_pack_legacy_mesh_directory(self):
        package_json = self.package / "package.json"
        data = json.loads(package_json.read_text(encoding="utf-8"))
        item = next(x for x in data["entries"] if int(x["type_id"]) == TYPE_UNIT)
        item["type_name"] = self.ir["type_name"] = "mesh"
        item["resource_dir"] = item["resource_dir"].replace("unit_", "mesh_")
        self.ir.pop("derived_views", None)
        self.save()
        self.unit.rename(self.package / item["resource_dir"])
        package_json.write_text(json.dumps(data), encoding="utf-8")
        totals = workspace.pack(self.ws, self.out)
        self.assertEqual(totals["reencoded"], 5)
        self.assert_original()

    def pack(self, *args):
        code, stdout, stderr = run_cli("pack", self.ws, "-o", self.out, "--json", *args)
        report = json.loads(stdout)
        self.assertEqual(code, int(bool(report["errors"])), stderr)
        return report

    def assert_blocked(self, reason, *args):
        report = self.pack(*args)
        self.assertEqual(report["failed_packages"], 1)
        self.assertEqual(report["packages"], 0)
        self.assertEqual(report["copied"], 0)
        detail = report["details"][0]
        self.assertEqual(detail["file_id"], "0x0000000000001002")
        self.assertIn(reason, detail["error"])
        self.assertFalse(self.out.exists() and any(self.out.iterdir()))

    def test_missing_gpu_blocks_entire_package(self):
        (self.unit / "gpu.bin").unlink()
        self.assert_blocked("gpu.bin", "--compress", "--name", "example.patch_0")
        self.assertEqual(workspace.verify(self.ws).failed, 1)

    def test_bad_json_preserves_existing_output(self):
        self.resource.write_text("{", encoding="utf-8")
        self.assert_blocked("resource.json")
        self.out.mkdir()
        old = self.out / PACKAGE_NAME
        old.write_bytes(b"previous result")
        self.assertEqual(self.pack()["failed_packages"], 1)
        self.assertEqual(list(self.out.iterdir()), [old])
        self.assertEqual(old.read_bytes(), b"previous result")

    def test_missing_resource_requires_explicit_recovery(self):
        self.resource.unlink()
        self.assert_blocked("resource.json")
        self.assertEqual(workspace.verify(self.ws).failed, 1)
        recovered = self.pack("--allow-source-fallback")
        self.assertEqual(recovered["copied"], 1)
        self.assertEqual(recovered["errors"], 1)
        self.assertEqual(recovered["details"][0]["status"], "source_fallback")
        self.assert_original()

    def test_failed_recovery_cannot_save_empty_resource(self):
        self.resource.unlink()
        self.assert_blocked("resource.json", "--allow-source-fallback",
                            "--source", self.source / "absent")

    def test_missing_package_fails_verify_and_pack(self):
        (self.package / "package.json").unlink()
        self.assertFalse(workspace.verify(self.ws).ok)
        self.assertEqual(self.pack()["failed_packages"], 1)
        self.assertFalse(self.out.exists())

    def test_filtered_raw_without_gpu_fails(self):
        self.ws = self.ws.parent / "raw"
        workspace.unpack(self.source, self.ws, types=[TYPE_UNIT], raw=True, include_gpu=False)
        self.assert_blocked("gpu.bin")

    def test_write_failure_restores_existing_files(self):
        self.out.mkdir()
        previous = {p.name: b"old " + p.name.encode() for p in self.source.iterdir()}
        for name, data in previous.items():
            (self.out / name).write_bytes(data)
        replace = os.replace

        def fail_toc(src, dst):
            if Path(dst).name == PACKAGE_NAME and Path(src).suffix == ".new":
                raise OSError("simulated publication failure")
            return replace(src, dst)

        with patch("srkit.workspace.os.replace", side_effect=fail_toc):
            report = self.pack()
        self.assertEqual(report["failed_packages"], 1)
        self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()}, previous)

    def test_compressed_filtered_package_has_only_selected_entries(self):
        self.ws = self.ws.parent / "filtered"
        workspace.unpack(self.source, self.ws, types=[TYPE_UNIT])
        report = self.pack("--compress")
        self.assertEqual(report["entries"], 1)
        package = Repository.open(self.out).load_package(PACKAGE_NAME)
        self.assertEqual([e.file_id for e in package.entries], [0x1002])
        self.assertEqual(package.entries[0].gpu_data, (self.unit / "gpu.bin").read_bytes())

    def test_version_guard_uses_actual_version(self):
        self.ir["version"] = 10800439
        self.ir["version_supported"] = True
        self.save()
        self.assert_blocked("10800439")
        report = self.pack("--allow-unknown-version")
        self.assertEqual(report["packages"], 1)
        self.assertTrue(report["warnings"])

    def test_derived_transform_change_rejected_even_in_legacy_workspace(self):
        self.assertTrue(self.ir["derived_views"]["transforms"]["read_only"])
        self.ir["transforms"][0]["position"][1] += 5
        self.save()
        self.assert_blocked("transforms is a read-only view")
        self.ir.pop("derived_views")
        self.save()
        self.assert_blocked("transforms is a read-only view")

    def test_payload_modes_and_optional_view(self):
        modes = {p["name"]: p["mode"] for p in self.ir["payloads"]}
        self.assertEqual(modes["opaque_transform_info.bin"], "raw_binary")
        self.assertEqual(modes["mesh0_vertices.json"], "derived_view")
        view = self.unit / "mesh0_vertices.json"
        view.write_text("[]", encoding="utf-8")
        self.assert_blocked("read-only view")
        view.unlink()
        self.assertEqual(self.pack()["errors"], 0)
        self.assert_original()

    def unit_command(self, action, *args, ok=True):
        code, stdout, stderr = run_cli("unit", action, self.unit, "--json", *args)
        report = json.loads(stdout)
        self.assertEqual(code, 0 if ok else 1, (report, stderr))
        self.assertEqual(report["ok"], ok)
        return report

    def test_validate_rejects_corrupt_ir_and_gpu(self):
        self.assertEqual(self.unit_command("validate")["counts"]["meshes"], 1)
        self.ir["streams"][0]["vertex_stride"] += 1
        self.ir["meshes"][0]["sections"][0]["material_index"] = 1
        self.save()
        (self.unit / "gpu.bin").write_bytes(b"x")
        errors = self.unit_command("validate", ok=False)["errors"]
        for field in ("vertex_stride", "material_index", "gpu.bin"):
            self.assertIn(field, str(errors))
        self.assert_blocked("vertex_stride")

    def test_set_material_preview_apply_and_repack(self):
        original = self.resource.read_bytes()
        args = ("--slot", "0x77", "--expect", "0x1234", "--material", "0xffffffffffffffff")
        preview = self.unit_command("set-material", *args)
        self.assertFalse(preview["applied"])
        self.assertEqual(self.resource.read_bytes(), original)
        report = self.unit_command("set-material", *args, "--apply")
        self.assertTrue(report["applied"])
        self.assertEqual(Path(report["backup"]).read_bytes(), original)
        self.assertEqual(report["sha256_after"], preview["sha256_after"])
        self.unit_command("set-material", *args, "--apply", ok=False)
        self.assertEqual(self.pack()["errors"], 0)
        out = Repository.open(self.out).load_entry(PACKAGE_NAME, 0x1002, TYPE_UNIT)
        ir = decode_entry(out, NameTable()).ir
        self.assertEqual(ir["materials"][0]["material_id"], str(2**64 - 1))
        self.assertEqual(ir["meshes"], self.ir["meshes"])

    def test_raw_patch_guards_backup_and_readback(self):
        path = self.unit / "opaque_transform_info.bin"
        original = path.read_bytes()
        sha = hashlib.sha256(original).hexdigest()
        off = 16 + 9 * 4  # first transform's local position.x
        old, new = original[off:off + 4].hex(), "00002842"

        def patch(offset=off, expect=old, replace=new, digest=sha, apply=True, ok=False):
            return self.unit_command("patch-raw", "--section", "transform_info",
                                     "--offset", offset, "--expect", expect, "--replace", replace,
                                     "--sha256", digest, *(["--apply"] if apply else []), ok=ok)
        patch(offset=-1)
        patch(offset=len(original) - 1)
        patch(expect="deadbeef")
        patch(replace="00")
        patch(digest="0" * 64)
        preview = patch(apply=False, ok=True)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(list(self.unit.glob("*.bak")))
        result = patch(ok=True)
        self.assertEqual(preview["sha256_after"], result["sha256_after"])
        self.assertEqual(Path(result["backup"]).read_bytes(), original)
        self.assertEqual(self.pack()["errors"], 0)
        out = Repository.open(self.out).load_entry(PACKAGE_NAME, 0x1002, TYPE_UNIT)
        expected = Repository.open(self.source).load_entry(PACKAGE_NAME, 0x1002, TYPE_UNIT)
        offset = self.ir["section_offsets"]["transform_info"] + off
        expected.toc_data[offset:offset + 4] = bytes.fromhex(new)
        self.assertEqual(out.toc_data, expected.toc_data)
        self.assertEqual(out.gpu_data, expected.gpu_data)
        self.assertEqual(decode_entry(out, NameTable()).ir["transforms"][0]["position"][0], 42.0)
        self.assertTrue(self.unit_command("validate")["warnings"])
