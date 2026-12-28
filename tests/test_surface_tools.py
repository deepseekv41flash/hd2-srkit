"""Offline tests for guarded material slot and DDS writes."""

import contextlib
import io
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from make_sample import PACKAGE_NAME, build_package
from selftest import build_dds_header
from srkit import Repository, cli, workspace
from srkit.errors import CodecError
from srkit.surface_tools import inspect_material, inspect_texture, replace_dds, set_texture
from srkit.util.ids import TYPE_MATERIAL, TYPE_TEXTURE


class SurfaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws, self.out = self.root / "ws", self.root / "out"
        self.package = build_package()
        self.entry = self.package.entries_of_type(TYPE_TEXTURE)[0]
        self.mat = self.package.entries_of_type(TYPE_MATERIAL)[0]
        self.mat.set_data(gpu=b"preserved GPU", stream=b"preserved stream")
        self.pixels = bytes(range(24))  # BC1 8x4 + 4x2
        self.header = build_dds_header(width=8, mips=2)
        toc = bytes(self.entry.toc_data[:192]) + self.header + b"extra"
        self.entry.set_data(toc, self.pixels[-8:], self.pixels)
        self.candidate = self.root / "new.dds"
        self.candidate.write_bytes(self.header + self.pixels[::-1])
        resources = self.ws / PACKAGE_NAME / "resources"
        self.texture = resources / "texture_0000000000001001"
        self.material = resources / "material_0000000000001003"
        self.dds, self.gpu = self.texture / "texture.dds", self.texture / "gpu.bin"

    def unpack(self):
        source = self.root / "source"
        source.mkdir()
        for suffix, data in zip(("", ".gpu_resources", ".stream"), self.package.to_bytes()):
            if data:
                (source / (PACKAGE_NAME + suffix)).write_bytes(data)
        workspace.unpack(source, self.ws)
        self.sha = inspect_texture(self.texture)["sha256"]

    def packed(self, entry):
        self.assertTrue(workspace.pack(self.ws, self.out)["ok"])
        return Repository.open(self.out).load_entry(PACKAGE_NAME, entry.file_id, entry.type_id)

    def test_slot_only_and_companions(self):
        self.unpack()
        target = inspect_material(self.material)["textures"][1]
        args = self.material, target["slot"], int(target["texture_id"]), 0x1001
        path = self.material / "resource.json"
        source = path.read_bytes()
        self.assertFalse(set_texture(*args)["applied"])
        self.assertEqual(path.read_bytes(), source)
        applied = set_texture(*args, apply=True)
        self.assertEqual(Path(applied["backup"]).read_bytes(), source)
        expected = bytearray(self.mat.toc_data)
        struct.pack_into("<Q", expected, 136 + 2 * 4 + 8, 0x1001)
        result = self.packed(self.mat)
        self.assertEqual(result.toc_data, expected)
        self.assertEqual(result.gpu_data, self.mat.gpu_data)
        self.assertEqual(result.stream_data, self.mat.stream_data)
        with self.assertRaisesRegex(CodecError, "expected texture ID"):
            set_texture(*args, apply=True)

    def test_ambiguous_slot_and_overflow(self):
        self.unpack()
        path = self.material / "resource.json"
        ir = json.loads(path.read_bytes())
        ir["textures"][1]["unknown"] = 0
        path.write_text(json.dumps(ir), encoding="utf-8")
        with self.assertRaisesRegex(CodecError, "exactly one"):
            set_texture(path, 0, 0, 1, apply=True)
        with self.assertRaisesRegex(CodecError, "uint64"):
            set_texture(path, 0, 0, 2**64)

    def test_mirrored_stream_replacement(self):
        self.unpack()
        args = self.texture, self.candidate, self.sha
        preview = replace_dds(*args)
        self.assertEqual(preview["changed_files"], ["texture.dds", "gpu.bin"])
        self.assertFalse(preview["applied"])
        self.assertEqual(self.dds.read_bytes(), self.header + self.pixels)
        self.assertEqual(self.gpu.read_bytes(), self.pixels[-8:])
        report = replace_dds(*args, apply=True)
        self.assertEqual(report["sha256_after"], inspect_texture(self.texture)["sha256"])
        self.assertEqual(Path(report["backups"]["gpu.bin"]).read_bytes(), self.pixels[-8:])
        actual = self.packed(self.entry)
        self.assertEqual(actual.toc_data, self.entry.toc_data)
        self.assertEqual(actual.gpu_data, self.pixels[::-1][-8:])
        self.assertEqual(actual.stream_data, self.pixels[::-1])
        with self.assertRaisesRegex(CodecError, "SHA-256"):
            replace_dds(*args, apply=True)

    def test_gpu_only_and_input_header_metadata(self):
        self.entry.set_data(gpu=self.pixels, stream=b"")
        self.unpack()
        data = bytearray(self.candidate.read_bytes())
        data[45] = 1  # reserved header field, original wins
        self.candidate.write_bytes(data)
        report = replace_dds(self.texture, self.candidate, self.sha, apply=True)
        self.assertTrue(report["warnings"])
        self.assertEqual(report["changed_files"], ["texture.dds"])
        result = self.packed(self.entry)
        self.assertEqual(result.toc_data, self.entry.toc_data)
        self.assertEqual(result.gpu_data, self.pixels[::-1])
        self.assertFalse(result.stream_data)

    def test_reject_ambiguous_mirror(self):
        self.unpack()
        self.gpu.write_bytes(b"x" * 8)
        self.assertFalse(inspect_texture(self.texture)["replaceable"])
        with self.assertRaisesRegex(CodecError, "complete trailing mips"):
            replace_dds(self.texture, self.candidate, self.sha, apply=True)
        self.assertEqual(self.dds.read_bytes(), self.header + self.pixels)

    def test_reject_incompatible_layout(self):
        self.unpack()
        for data in (build_dds_header(width=8, dxgi=72, mips=2) + self.pixels,
                     build_dds_header(height=8, mips=2) + self.pixels,
                     self.header + b"truncated", b"not a DDS"):
            self.candidate.write_bytes(data)
            with self.assertRaises(CodecError):
                replace_dds(self.texture, self.candidate, self.sha, apply=True)
        self.assertEqual(self.dds.read_bytes(), self.header + self.pixels)
        self.assertFalse(list(self.texture.glob("*.bak")))

    def test_rollback_on_second_write_failure(self):
        self.unpack()
        replace = os.replace

        def fail_gpu(src, dst):
            if Path(dst) == self.gpu:
                raise OSError("simulated failure")
            replace(src, dst)

        with patch("srkit.unit_tools.os.replace", side_effect=fail_gpu):
            with self.assertRaisesRegex(OSError, "simulated"):
                replace_dds(self.texture, self.candidate, self.sha, apply=True)
        self.assertEqual(self.dds.read_bytes(), self.header + self.pixels)
        self.assertEqual(self.gpu.read_bytes(), self.pixels[-8:])

    def test_commands_return_json(self):
        self.unpack()
        for args, ok in (
            (["material", "inspect", self.material], True),
            (["material", "set-texture", self.material, "--slot", "0", "--expect",
              "0xabcdef0123456789", "--texture", "1"], True),
            (["texture", "inspect", self.texture], True),
            (["texture", "replace-dds", self.texture, "--dds", self.candidate,
              "--sha256", "incorrect"], False),
        ):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                code = cli.main([str(x) for x in args + ["--json"]])
            self.assertEqual(code, int(not ok))
            self.assertEqual(json.loads(output.getvalue())["ok"], ok)
