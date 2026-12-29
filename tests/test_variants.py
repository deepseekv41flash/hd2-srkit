"""User-facing variant workflow, from an unpacked sample to a minimal patch."""
import hashlib
import json
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch

from make_mesh_sample import PACKAGE_NAME, sample_package
from test_workspace_edits import run_cli
from srkit import Repository, workspace
from srkit.errors import ValidationError
from srkit.util.ids import TYPE_UNIT, TYPE_MATERIAL, TYPE_TEXTURE
from srkit.surface_tools import set_texture
from srkit.variant import DEFAULT_PACKAGE


def fingerprint(folder):
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


class VariantTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.input = self.root / "input"
        self.input.mkdir()
        self.ws = self.root / "workspace"
        self.out = self.root / "独立 变体"
        self.pack = self.root / "patch"
        self.index = self.root / "case.sqlite"
        self.case = sample_package()
        self.original = self.case.entries_of_type(TYPE_UNIT)[0]
        for suffix, data in zip(("", ".gpu_resources", ".stream"), self.case.to_bytes()):
            if data:
                (self.input / (PACKAGE_NAME + suffix)).write_bytes(data)
        workspace.unpack(self.input, self.ws)
        src = self.ws / PACKAGE_NAME / "resources"
        self.unit = src / "unit_0000000000001002"
        self.mat = src / "material_0000000000001003"
        self.tex = src / "texture_0000000000001001"
        # Both slots reference one texture. Only requested slots should change.
        set_texture(self.mat, 0, 0xABCDEF0123456789, 0x1001, apply=True)
        set_texture(self.mat, 1, 0x1111222233334444, 0x1001, apply=True)
        self.base = ["variant", "create", self.unit, "--slot", 119, "--expect", "0x1003"]
        self.project = self.base + ["--namespace", "test.blue", "-o", self.out]

    def cli(self, *args, fail=False):
        code, out, err = run_cli(*args, "--json")
        self.assertEqual(code, 1 if fail else 0, err or out)
        response = json.loads(out)
        self.assertEqual(response["ok"], not fail, out)
        return response

    def create(self, *args):
        return self.cli(*self.project, *args, "--apply")["plan"]

    def test_preview_stable_ordered_mapping_and_original_intact(self):
        before = fingerprint(self.ws)
        preview = self.cli(*self.project, "--slot", "0x79", "--texture", 0, "-")
        self.assertFalse(preview["applied"])
        self.assertFalse(self.out.exists())
        created = self.create("--texture", 0, self.tex, "--slot", 121)
        self.assertEqual(preview["plan"], created)
        self.assertEqual(created, json.loads((self.out / "variant.json").read_text(encoding="utf-8")))
        self.assertEqual([r["role"] for r in created["resources"]], ["override", "clone", "clone"])
        self.assertEqual([r["slot"] for r in created["remaps"]], [119, 121, 0])
        graph = created["dependencies"]
        self.assertIn("material:0x0000000000001003", graph["external"])
        self.assertIn("texture:0x0000000000001001", graph["external"])
        self.assertEqual(len(graph["included"]), 3)
        self.assertEqual(fingerprint(self.ws), before)
        self.assertEqual(self.cli("variant", "inspect", self.out)["changed"], [])

    def test_scoped_only_and_edited_clones_survive_compressed_pack(self):
        before = fingerprint(self.ws)
        plan = self.create("--texture", 0, "-", "--new-material", "0xFFFFFFFFFFFFFFF1",
                           "--new-texture", 0, "0xFFFFFFFFFFFFFFF2")
        unit, mat, tex = (self.out / r["directory"] for r in plan["resources"])
        mid, tid = (int(r["id"], 16) for r in plan["resources"][1:])
        self.cli("material", "set-variable", mat, "--index", 1, "--component", 2,
                 "--expect", 0.75, "--value", 0.125, "--apply")
        dds = (tex / "texture.dds").read_bytes()
        replacement = self.root / "replacement.dds"
        replacement.write_bytes(dds[:-8] + bytes(8))
        self.cli("texture", "replace-dds", tex, "--dds", replacement, "--sha256",
                 hashlib.sha256(dds).hexdigest(), "--apply")
        self.assertEqual(len(self.cli("variant", "inspect", self.out)["changed"]), 2)
        result = self.cli("variant", "pack", self.out, "-o", self.pack, "--compress",
                          "--name", "test.patch_3")
        pkg = Repository.open(self.pack).load_package("test.patch_3")
        self.assertTrue(result["patch"]["verified"])
        self.assertEqual({(e.file_id, e.type_id) for e in pkg.entries},
                         {(0x1002, TYPE_UNIT), (mid, TYPE_MATERIAL), (tid, TYPE_TEXTURE)})
        # Independent check against the original raw table offsets, no decoder.
        u = pkg.entry(0x1002, TYPE_UNIT)
        expected = bytearray(self.original.toc_data)
        base, = struct.unpack_from("<I", expected, 0x70)
        struct.pack_into("<Q", expected, base + 16, mid)
        self.assertEqual(u.toc_data, expected)
        self.assertEqual(u.gpu_data, self.original.gpu_data)
        self.assertEqual(u.stream_data, self.original.stream_data)
        m = pkg.entry(mid, TYPE_MATERIAL)
        self.assertEqual(struct.unpack_from("<QQ", m.toc_data, 144), (tid, 0x1001))
        self.assertEqual(struct.unpack_from("<f", m.toc_data, 244)[0], 0.125)
        self.assertEqual(pkg.entry(tid, TYPE_TEXTURE).gpu_data, bytes(8))
        self.assertEqual(fingerprint(self.ws), before)
        self.assertTrue(unit.is_dir())

    def test_reuse_texture_for_two_selected_slots(self):
        plan = self.create("--texture", 1, "-", "--texture", 0, "-", "--new-texture", 1, "0x700A")
        self.assertEqual(len(plan["resources"]), 3)
        self.assertEqual({r["after"] for r in plan["remaps"][1:]}, {"0x000000000000700A"})
        self.assertNotIn("texture:0x0000000000001001", plan["dependencies"]["external"])

    def test_minimal_color_only_and_missing_external_policy(self):
        self.cli("resource", "index", self.ws, "-o", self.index)
        self.cli(*self.project, "--index", self.index, "--require-resolved", "--apply", fail=True)
        self.assertFalse(self.out.exists())
        response = self.cli(*self.project, "--index", self.index, "--apply")
        self.assertTrue(response["external_checked"])
        self.assertEqual(response["external_counts"]["texture:0x0000000000001001"], 1)
        self.assertEqual(response["external_counts"]["bones:0x0000000000000002"], 0)
        self.assertEqual(len(response["plan"]["resources"]), 2)
        self.cli("variant", "pack", self.out, "-o", self.pack, "--index", self.index,
                 "--require-resolved", fail=True)
        self.assertFalse(self.pack.exists())
        patch_info = self.cli("variant", "pack", self.out, "-o", self.pack)["patch"]
        self.assertEqual(patch_info["entry_count"], 2)
        self.assertEqual({x["name"] for x in patch_info["files"]},
                         {DEFAULT_PACKAGE, DEFAULT_PACKAGE + ".gpu_resources"})

    def test_standalone_clones_and_reproducible_explicit_ids(self):
        for kind, src in (("texture", self.tex), ("material", self.mat)):
            out = self.root / kind
            args = [kind, "clone", src, "--new-id", "0x7000", "-o", out]
            result = self.cli(*args, "--apply")
            plan = result["plan"]
            self.assertEqual(plan["root"], kind + ":0x0000000000007000")
            self.assertEqual(len(plan["resources"]), 1)
            row = plan["resources"][0]
            self.assertEqual(row["initial_sha256"], row["source_sha256"])
            self.cli("variant", "pack", out, "-o", self.pack / kind)
            self.assertEqual(self.cli(*args, fail=True)["ok"], False)

    def test_single_material_with_selected_texture(self):
        plan = self.cli("material", "clone", self.mat, "--texture", 0, self.tex, "--namespace",
                        "blue", "--apply", "-o", self.out)["plan"]
        self.assertEqual([r["type"] for r in plan["resources"]], ["material", "texture"])
        self.assertEqual(len(plan["remaps"]), 1)
        self.cli("variant", "inspect", self.out)

    def test_cross_workspace_sources_and_reproducible_key(self):
        other = self.root / "other"
        shutil.copytree(self.ws, other)
        mat = other / self.mat.relative_to(self.ws)
        tex = other / self.tex.relative_to(self.ws)
        first = self.cli(*self.project, "--material", mat, "--texture", 0, tex)["plan"]
        reversed_args = self.base.copy()
        reversed_args[4] = 121
        second = self.cli(*reversed_args, "--namespace", "test.blue", "--texture", 0, "-")["plan"]
        self.assertNotEqual(first["resources"][1]["id"], second["resources"][1]["id"])
        for row in first["resources"][1:]:
            generated = self.cli("resource", "new-id", "--type", row["type"],
                                 "--key", row["allocation_key"])
            self.assertEqual(generated["id"], row["id"])

    def test_collision_in_later_snapshot_prevents_pack(self):
        self.create()
        self.cli("resource", "index", self.out, "-o", self.index)
        result = self.cli("variant", "pack", self.out, "-o", self.pack, "--index", self.index, fail=True)
        self.assertIn("collision", result["errors"][0])
        self.assertFalse(self.pack.exists())

    def test_reject_inconsistent_arguments_and_ids_without_writing(self):
        for extra in (("--slot", 119), ("--slot", -1), ("--slot", 7), ("--texture", 0, self.mat),
                      ("--texture", 2, "-"), ("--texture", 1, "-", "--texture", 1, "-"),
                      ("--new-texture", 1, 999), ("--new-material", "0x1004"),
                      ("--new-material", 0), ("--new-material", 1 << 64),
                      ("--new-material", 2), ("--new-material", 777, "--texture", 1, "-",
                      "--new-texture", 1, 777), ("--name", "../unsafe"),
                      ("--texture", 0, "-", "--texture", 1, "-",
                       "--new-texture", 0, 333, "--new-texture", 1, 555)):
            with self.subTest(extra=extra):
                self.cli(*self.project, *extra, "--apply", fail=True)
                self.assertFalse(self.out.exists())
        self.cli(*self.base, "--namespace", "blue", "--apply", fail=True)
        self.cli(*self.base, fail=True)
        self.cli(*self.project, "--expect", 111, "--apply", fail=True)

    def test_clone_retains_shader_name_without_hashlists(self):
        path = self.mat / "resource.json"
        data = json.loads(path.read_bytes())
        data["shader_variables"][1]["name"] = "CaseTint"
        path.write_text(json.dumps(data), encoding="utf-8")
        empty = self.root / "no-hashlists"
        empty.mkdir()
        plan = self.create("--hashlists", empty)
        clone = self.out / plan["resources"][1]["directory"]
        result = self.cli("material", "set-variable", clone, "--hashlists", empty,
                          "--name", "CaseTint", "--component", 2,
                          "--expect", .75, "--value", .5, "--apply")
        self.assertEqual(result["index"], 1)
        self.assertEqual(json.loads(path.read_bytes()), data)

    def test_guard_preview_and_audit_across_edits(self):
        preview = self.cli(*self.project)
        self.cli("material", "set-variable", self.mat, "--index", 1, "--component", 2,
                 "--expect", .75, "--value", .5, "--apply")
        self.cli(*self.project, "--expect-plan", preview["plan_sha256"], "--apply", fail=True)
        self.assertFalse(self.out.exists())
        preview = self.cli(*self.project)
        plan = self.create("--expect-plan", preview["plan_sha256"])
        state = self.cli("variant", "inspect", self.out)["state_sha256"]
        self.cli("material", "set-variable", self.out / plan["resources"][1]["directory"],
                 "--index", 1, "--component", 2, "--expect", .5, "--value", .25, "--apply")
        args = ("variant", "pack", self.out, "-o", self.pack, "--expect-state")
        self.cli(*args, state, fail=True)
        self.assertFalse(self.pack.exists())
        self.cli(*args, self.cli("variant", "inspect", self.out)["state_sha256"])

    def test_generic_pack_observes_variant_rules_and_package_metadata(self):
        self.create()
        normal = self.cli("pack", self.out, "-o", self.pack)
        self.assertTrue(normal["patch"]["verified"])
        meta = self.out / DEFAULT_PACKAGE / "package.json"
        data = json.loads(meta.read_bytes())
        data["entries"][0]["unknown4"] = 65261
        meta.write_text(json.dumps(data), encoding="utf-8")
        other = self.root / "other"
        self.cli("variant", "pack", self.out, "-o", other, fail=True)
        code, stdout, _ = run_cli("pack", self.out, "-o", other, "--json")
        self.assertEqual(code, 2)
        self.assertFalse(json.loads(stdout)["ok"])
        self.assertFalse(other.exists())

    def test_unselected_unresolved_reference_prevents_id_reuse(self):
        set_texture(self.mat, 1, 0x1001, 0xABCDEF0123456789, apply=True)
        err = self.cli("texture", "clone", self.tex, "--new-id", "0xABCDEF0123456789", fail=True)
        self.assertIn("collision", err["errors"][0])

    def test_reject_wrong_texture_file_id(self):
        set_texture(self.mat, 1, 0x1001, 0x3001, apply=True)
        self.cli(*self.project, "--texture", 1, self.tex, "--apply", fail=True)
        self.assertFalse(self.out.exists())

    def test_reject_reverting_binding_after_creation(self):
        plan = self.create("--texture", 0, "-")
        mat = self.out / plan["resources"][1]["directory"]
        set_texture(mat, 0, int(plan["resources"][2]["id"], 16), 0x1001, apply=True)
        state = fingerprint(self.out)
        self.cli("variant", "inspect", self.out, fail=True)
        self.cli("variant", "pack", self.out, "-o", self.pack, fail=True)
        code, stdout, _ = run_cli("pack", self.out, "-o", self.pack, "--json")
        self.assertEqual(code, 2)
        self.assertIn("dependency graph", stdout)
        self.assertEqual(fingerprint(self.out), state)
        self.assertFalse(self.pack.exists())

    def test_reject_manifest_tampering_and_surplus_or_missing_entries(self):
        self.create()
        pkg = self.out / DEFAULT_PACKAGE / "package.json"
        source = pkg.read_bytes()
        for extra in (True, False):
            meta = json.loads(source)
            entries = meta["entries"]
            if extra:
                entries.append(entries[-1])
            else:
                entries.pop()
            pkg.write_text(json.dumps(meta), encoding="utf-8")
            self.cli("variant", "pack", self.out, "-o", self.pack, fail=True)
        pkg.write_bytes(source)
        (self.out / "variant.json").write_text("{}", encoding="utf-8")
        self.cli("variant", "pack", self.out, "-o", self.pack, fail=True)
        self.assertFalse(self.pack.exists())

    def test_failures_publish_nothing_and_existing_destinations_survive(self):
        with patch("srkit.variant_tools.write_workspace", side_effect=ValidationError("failed staging")):
            self.cli(*self.project, "--apply", fail=True)
        self.assertFalse(self.out.exists())
        self.cli(*self.base, "--namespace", "case", "-o", self.ws / "nested", "--apply", fail=True)
        self.assertFalse((self.ws / "nested").exists())
        self.create()
        with patch("srkit.variant_tools.Repository.open", side_effect=ValidationError("bad readback")):
            self.cli("variant", "pack", self.out, "-o", self.pack, fail=True)
        self.assertFalse(self.pack.exists())
        self.pack.mkdir()
        (self.pack / "keep").write_bytes(b"keep")
        self.cli("variant", "pack", self.out, "-o", self.pack, fail=True)
        self.assertEqual(list(self.pack.iterdir()), [self.pack / "keep"])
        self.assertEqual((self.pack / "keep").read_bytes(), b"keep")
