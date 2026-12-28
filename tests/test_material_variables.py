"""Offline shader edits against an independently packed material fixture."""

import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from make_sample import PACKAGE_NAME, build_package
from test_workspace_edits import run_cli
from srkit import Repository, workspace
from srkit.errors import CodecError
from srkit.surface_tools import inspect_material, set_variable
from srkit.util.ids import TYPE_MATERIAL


class VariableTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ws = self.root / "ws"
        package = build_package()
        self.entry = package.entries_of_type(TYPE_MATERIAL)[0]
        self.entry.set_data(gpu=b"GPU data", stream=b"stream data")
        src = self.root / "input"
        src.mkdir()
        for suffix, data in zip(("", ".gpu_resources", ".stream"), package.to_bytes()):
            (src / (PACKAGE_NAME + suffix)).write_bytes(data)
        workspace.unpack(src, self.ws)
        self.mat = self.ws / PACKAGE_NAME / "resources" / "material_0000000000001003"
        self.path = self.mat / "resource.json"
        self.ir = json.loads(self.path.read_bytes())
        self.variables = self.ir["shader_variables"]
        self.blob = self.mat / "values.bin"
        self.original = self.path.read_bytes()

    def cli(self, *args, success=True):
        code, stdout, stderr = run_cli("material", "set-variable", self.mat, *args, "--json")
        self.assertEqual(code, 0 if success else 1, stdout + stderr)
        report = json.loads(stdout)
        self.assertEqual(report["ok"], success)
        return report

    def verify(self, expected):
        out = self.root / "out"
        self.assertTrue(workspace.pack(self.ws, out)["ok"])
        entry = Repository.open(out).load_entry(PACKAGE_NAME, self.entry.file_id, TYPE_MATERIAL)
        self.assertEqual(expected, entry.toc_data)
        self.assertEqual(entry.gpu_data, self.entry.gpu_data)
        self.assertEqual(entry.stream_data, self.entry.stream_data)

    def test_component_preview_apply_and_pack(self):
        args = ("--index", 1, "--component", 2, "--expect", .75, "--value", .1)
        preview = self.cli(*args)
        self.assertEqual(preview["toc_offset"], 244)
        self.assertFalse(preview["applied"])
        self.assertEqual(preview["changed_fields"], ["/shader_variables/1/values/2"])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(list(self.mat.glob("*.bak")))
        blob = self.blob.read_bytes()
        applied = self.cli(*args, "--apply")
        self.assertEqual(Path(applied["backup"]).read_bytes(), self.original)
        self.assertEqual(applied["sha256_after"], preview["sha256_after"])
        self.assertEqual(self.blob.read_bytes(), blob)
        self.cli(*args, "--apply", success=False)
        actual = inspect_material(self.mat)["shader_variables"][1]
        self.assertEqual(actual["values"], applied["values_after"])
        self.assertEqual(actual["values"][2], struct.unpack("<f", struct.pack("<f", .1))[0])
        expected = bytearray(self.entry.toc_data)
        struct.pack_into("<f", expected, 244, .1)
        self.verify(expected)

    def test_hashlist_name_and_hex_id(self):
        key = self.variables[1]["id"]
        (self.root / "shadervariables.txt").write_text(f"Color {key:08X}\n", encoding="utf8")
        code, data, _ = run_cli("material", "inspect", self.mat, "--json", "--hashlists", self.root)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(data)["shader_variables"][1]["name"], "Color")
        self.cli("--name", "Color", "--hashlists", self.root, "--expect", .25, .5, .75, 1,
                 "--value", .2, .3, .4, 1, "--apply")
        self.cli("--id", hex(key), "--component", 1, "--expect", .3, "--value", -.25, "--apply")
        expected = bytearray(self.entry.toc_data)
        struct.pack_into("<4f", expected, 236, .2, -.25, .4, 1)
        self.verify(expected)

    def test_revert_and_signed_zero(self):
        self.cli("--index", 0, "--expect", 1.5, "--value", "-0", "--apply")
        self.cli("--index", 0, "--expect", 0, "--value", 1.5, "--apply", success=False)
        self.cli("--index", 0, "--expect", "-0", "--value", 1.5, "--apply")
        self.verify(self.entry.toc_data)

    def test_invalid_or_unrepresentable_inputs(self):
        for kwargs in (dict(index=-1), dict(index=3), dict(name=""), dict(var_id=2**32),
                       dict(index=0, component=1), dict(index=0, name="bad"), {}):
            with self.assertRaises(CodecError):
                set_variable(self.mat, [1.5], [2], **kwargs, apply=True)
        for values in ([], [1, 2], [float("inf")], [float("nan")], [1e40], [1e-50], [1.5]):
            with self.assertRaises(CodecError):
                set_variable(self.mat, [1.5], values, index=0, apply=True)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_duplicate_name_or_id(self):
        key = self.variables[1]["id"]
        for row in self.variables[:2]:
            row.update(name="Color", id=key)
        self.path.write_text(json.dumps(self.ir), encoding="utf8")
        for kwargs in (dict(name="Color"), dict(var_id=key)):
            with self.assertRaisesRegex(CodecError, "exactly one"):
                set_variable(self.mat, [1.5], [2], **kwargs)
        self.assertTrue(set_variable(self.mat, [1.5], [2], index=0)["ok"])

    def test_invalid_layout_and_stale_snapshot(self):
        for i, edits in ((0, {"offset": 16}), (0, {"class": 12}), (0, {"elements": 2}),
                         (0, {"element_stride": 16}), (0, {"values_hex": "00000000"}),
                         (0, {"values": [1.5, 4]}), (1, {"offset": 0})):
            data = json.loads(self.original)
            data["shader_variables"][i].update(edits)
            self.path.write_text(json.dumps(data), encoding="utf8")
            self.assertFalse(inspect_material(self.mat)["shader_variables"][0]["editable"])
            with self.assertRaises(CodecError):
                set_variable(self.mat, [1.5], [2], index=0, apply=True)
        self.assertFalse(list(self.mat.glob("*.bak")))

    def test_inspect_uses_encoded_values(self):
        self.blob.write_bytes(struct.pack("<f", 3.5) + self.blob.read_bytes()[4:])
        row = inspect_material(self.mat)["shader_variables"][0]
        self.assertEqual(row["values"], [3.5])
        self.assertFalse(row["editable"])
        with self.assertRaisesRegex(CodecError, "snapshot"):
            set_variable(self.mat, [3.5], [1.5], index=0, apply=True)

    def test_companion_change_aborts_edit(self):
        from srkit.surface_tools import _checked

        def change(*args):
            result = _checked(*args)
            self.blob.write_bytes(bytes(48))
            return result

        with patch("srkit.surface_tools._checked", side_effect=change):
            with self.assertRaisesRegex(CodecError, "changed during"):
                set_variable(self.mat, [1.5], [2], index=0, apply=True)
        self.assertEqual(self.path.read_bytes(), self.original)
