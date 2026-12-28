"""Offline light editing against a two-light package."""

import json
import math
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from make_sample import PACKAGE_NAME, build_package
from selftest import build_light_list
from srkit import Repository, workspace
from srkit.errors import CodecError
from srkit.unit_tools import inspect_unit, set_light
from srkit.util.ids import TYPE_UNIT
from test_workspace_edits import run_cli


class LightEditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        source = root / "source"
        source.mkdir()
        self.ws, self.out = root / "ws", root / "out"
        single = build_light_list()
        double = struct.pack("<I", 2) + single[4:] + single[16:]
        with patch("selftest.build_light_list", return_value=double):
            package = build_package()
        self.original = next(e for e in package.entries if e.type_id == TYPE_UNIT)
        for suffix, data in zip(("", ".gpu_resources", ".stream"), package.to_bytes()):
            if data:
                (source / (PACKAGE_NAME + suffix)).write_bytes(data)
        workspace.unpack(source, self.ws, types=[TYPE_UNIT])
        self.unit = self.ws / PACKAGE_NAME / "resources" / "unit_0000000000001002"
        self.path = self.unit / "resource.json"
        self.before = self.path.read_bytes()

    def test_inspect_preview_apply_and_pack(self):
        code, stdout, stderr = run_cli("unit", "inspect", self.unit, "--json")
        self.assertEqual(code, 0, stderr)
        lights = json.loads(stdout)["lights"]
        self.assertEqual([item["index"] for item in lights], [0, 1])
        self.assertEqual(lights[1]["intensity"], 2)
        args = ("unit", "set-light", self.unit, "--index", 1, "--expect", 2,
                "--intensity", 0.1, "--json")
        code, stdout, stderr = run_cli(*args)
        self.assertEqual(code, 0, stderr)
        preview = json.loads(stdout)
        self.assertFalse(preview["applied"])
        self.assertEqual(preview["changed_fields"], ["/lights/1/intensity"])
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertFalse(list(self.unit.glob("*.bak")))
        code, stdout, stderr = run_cli(*args, "--apply")
        self.assertEqual(code, 0, stderr)
        result = json.loads(stdout)
        self.assertTrue(result["applied"])
        self.assertEqual(Path(result["backup"]).read_bytes(), self.before)
        self.assertEqual(result["after_hex"], struct.pack("<f", 0.1).hex())
        self.assertEqual(inspect_unit(self.path)["lights"][1]["intensity"],
                         struct.unpack("<f", struct.pack("<f", 0.1))[0])
        workspace.pack(self.ws, self.out)
        packed = Repository.open(self.out).load_package(PACKAGE_NAME).entries[0]
        expected = bytearray(self.original.toc_data)
        offset = struct.unpack_from("<I", expected, 0x38)[0] + 16 + 112 + 20
        self.assertEqual(result["toc_offset"], offset)
        struct.pack_into("<f", expected, offset, 0.1)
        self.assertEqual(packed.toc_data, expected)
        self.assertEqual(packed.gpu_data, self.original.gpu_data)
        self.assertEqual(packed.stream_data, self.original.stream_data)
        self.assertTrue(set_light(self.path, 1, 0.1, 0)["ok"])
        self.assertEqual(run_cli(*args, "--apply")[0], 1)

    def test_invalid_values_and_noop_never_write(self):
        for index, expected, intensity in (
            (-1, 2, 1), (2, 2, 1), (True, 2, 1), (0, 3, 1), (0, 2, 2.000000001),
            (0, 2, math.nan), (0, math.nan, 1), (0, 2, math.inf), (0, 2, 1e39),
            (0, 2, -1), (0, 2, True), (0, 2, 1e-60),
        ):
            with self.subTest(index=index, expected=expected, intensity=intensity):
                with self.assertRaises(CodecError):
                    set_light(self.unit, index, expected, intensity, apply=True)
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertFalse(list(self.unit.glob("*.bak")))

    def test_compare_signed_zero_bits(self):
        set_light(self.unit, 0, 2, 0.0, apply=True)
        with self.assertRaisesRegex(CodecError, "does not match"):
            set_light(self.unit, 0, -0.0, 1)


if __name__ == "__main__":
    unittest.main()
