"""Synthetic conversion guards, plus local DirectXTex when explicitly configured."""

import contextlib
import hashlib
import io
import json
import os
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from make_mesh_sample import sample_package
from make_sample import PACKAGE_NAME
from selftest import build_dds_header
from srkit import cli, workspace
from srkit.errors import CodecError
from srkit.surface_tools import _layout, replace_dds
from srkit.texture_convert import convert_texture


def png(size=4, pixel=b"\x10\x50\x78\x00", *, srgb=False):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    pixels = zlib.compress((b"\0" + pixel * size) * size)
    metadata = chunk(b"sRGB", b"\0") if srgb else b""
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + metadata
            + chunk(b"IDAT", pixels) + chunk(b"IEND", b""))


def dds(alpha=0, layers=1):
    return build_dds_header(array_size=layers)[:144] + struct.pack("<I", alpha) + bytes(8 * layers)


def command(*args):
    with contextlib.redirect_stdout(io.StringIO()) as buf:
        code = cli.main(["texture", "convert", *map(str, args), "--json"])
    return code, json.loads(buf.getvalue())


class ConversionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "通道 01.png"
        self.src.write_bytes(png())
        self.out = self.root / "new.dds"
        self.ref = self.root / "original.dds"
        self.ref.write_bytes(dds())

    def test_reference_preserves_header_and_hash(self):
        for alpha in (0, 1, 4):
            with self.subTest(alpha=alpha), patch("srkit.texture_convert._run",
                                                  return_value=dds(4)[:148] + b"12345678"):
                self.ref.write_bytes(dds(alpha))
                dest = self.root / str(alpha) / "new.dds"
                with patch("srkit.texture_convert._find_texconv", return_value="texconv"):
                    code, report = command(self.src, "-o", dest, "--reference", self.ref)
                self.assertEqual(code, 0, report)
                self.assertEqual(report["reference_sha256"], hashlib.sha256(dds(alpha)).hexdigest())
                self.assertEqual(report["sha256"], hashlib.sha256(dest.read_bytes()).hexdigest())
                self.assertEqual(dest.read_bytes(), dds(alpha)[:148] + b"12345678")
                self.assertEqual(self.src.read_bytes(), png())
                self.assertEqual(self.ref.read_bytes(), dds(alpha))

    def test_guards_before_launch(self):
        with patch("srkit.texture_convert._find_texconv") as find:
            for args in ({"width": 4}, {"width": 0, "height": 4}, {"mips": "0"}, {"mips": "4"},
                         {"mips": "bad"}, {"format": "BC1_TYPELESS"}, {"reference": self.ref, "mips": 2},
                         {"reference": self.ref, "width": 8, "height": 8},
                         {"reference": self.ref, "format": "BC7_UNORM"}):
                with self.subTest(args=args), self.assertRaises(CodecError):
                    convert_texture(self.src, self.out, **args)
            self.src.write_bytes(png(8))
            with self.assertRaisesRegex(CodecError, "resize explicitly"):
                convert_texture(self.src, self.out, reference=self.ref)
            with self.assertRaisesRegex(CodecError, "require a .dds"):
                convert_texture(self.ref, self.root / "view.png", mips=1)
            with self.assertRaisesRegex(CodecError, "already exists"):
                convert_texture(self.src, self.ref)
            self.assertEqual(self.ref.read_bytes(), dds())
            self.assertFalse(self.out.exists())
            find.assert_not_called()

    def test_reject_unsafe_or_malformed_inputs(self):
        for bad in (dds(2), dds(5), dds(layers=2), dds()[:-1], b"DDS " + bytes(144)):
            self.ref.write_bytes(bad)
            with self.assertRaises(CodecError):
                convert_texture(self.ref, self.out)
            with self.assertRaises(CodecError):
                convert_texture(self.src, self.out, reference=self.ref)
        self.src.write_bytes(png()[:-1] + b"\x00")
        with self.assertRaisesRegex(CodecError, "CRC"):
            convert_texture(self.src, self.out)
        self.assertFalse(self.out.exists())

    def test_validates_converter_output_before_publishing(self):
        self.ref.write_bytes(dds(3))
        with patch("srkit.texture_convert._find_texconv", return_value="texconv"):
            for data in (dds(4), dds(3)[:-1], build_dds_header(width=8) + bytes(16)):
                with patch("srkit.texture_convert._run", return_value=data), self.assertRaises(CodecError):
                    convert_texture(self.src, self.out, reference=self.ref)
                self.assertFalse(self.out.exists())
            dest = self.root / "view.png"
            with patch("srkit.texture_convert._run", return_value=png(8)), self.assertRaises(CodecError):
                convert_texture(self.ref, dest)
            self.assertFalse(dest.exists())

    def test_errors_are_json(self):
        code, report = command(self.src, "-o", self.out, "--texconv", self.root / "missing.exe")
        self.assertEqual(code, 1)
        self.assertIn("not found", report["errors"][0])
        self.assertFalse(self.out.exists())
        with patch("srkit.texture_convert._find_texconv", return_value="texconv"), \
                patch("subprocess.run") as process:
            process.return_value.returncode = 1
            process.return_value.stdout = b"fake conversion failure"
            code, report = command(self.src, "-o", self.out)
            self.assertEqual(code, 1)
            self.assertIn("fake conversion failure", report["errors"][0])
            cmd = process.call_args.args[0]
            for flag in ("-nogpu", "-sepalpha", "-dx10"):
                self.assertIn(flag, cmd)
            self.assertFalse(self.out.exists())

    @unittest.skipUnless(os.getenv("SRKIT_TEXCONV"), "requires local DirectXTex")
    def test_real_transparent_pixels_and_mips(self):
        self.src.write_bytes(png(srgb=True))
        tga = self.root / "test.tga"
        tga.write_bytes(b"\0\0\x02" + bytes(9) + struct.pack("<HHBB", 4, 4, 32, 40)
                        + b"\x78\x50\x10\0" * 16)
        for src in (self.src, tga):
            out = src.with_name(src.name + ".dds")
            report = convert_texture(src, out, mips="full")
            self.assertEqual(report["mip_count"], 3)
            self.assertEqual(out.read_bytes()[148:], b"\x10\x50\x78\0" * (16 + 4 + 1))
        self.assertEqual(self.src.read_bytes(), png(srgb=True))

    @unittest.skipUnless(os.getenv("SRKIT_TEXCONV"), "requires local DirectXTex")
    def test_real_compression_resize_and_preview(self):
        code, report = command(self.src, "-o", self.out, "--format", "BC7_UNORM",
                               "--width", 8, "--height", 8, "--mips", 2)
        self.assertEqual(code, 0, report)
        self.assertEqual(_layout(self.out.read_bytes())[0][:4], (8, 8, 98, 2))
        preview = self.root / "view.png"
        self.assertEqual(convert_texture(self.out, preview)["format"], "PNG")
        self.assertEqual(struct.unpack_from(">II", preview.read_bytes(), 16), (8, 8))
        restored = self.root / "restored.dds"
        convert_texture(preview, restored, mips=1)
        for actual, expected in zip(restored.read_bytes()[148:152], (16, 80, 120, 0)):
            self.assertLessEqual(abs(actual - expected), 3)

    @unittest.skipUnless(os.getenv("SRKIT_TEXCONV"), "requires local DirectXTex")
    def test_real_resource_reference_passes_replace_dry_run(self):
        package = self.root / "archive"
        package.mkdir()
        for suffix, data in zip(("", ".gpu_resources", ".stream"), sample_package().to_bytes()):
            if data:
                (package / (PACKAGE_NAME + suffix)).write_bytes(data)
        workspace.unpack(package, self.root / "ws")
        texture = self.root / "ws" / PACKAGE_NAME / "resources" / "texture_0000000000001001"
        self.src.write_bytes(png(pixel=b"\x11\x22\x33\xff"))
        report = convert_texture(self.src, self.out, reference=texture)
        self.assertEqual(report["format"], "BC1_UNORM")
        check = replace_dds(texture, self.out, report["reference_sha256"])
        self.assertTrue(check["ok"])
        self.assertFalse(check["applied"])
        self.assertEqual(check["sha256_after"], report["sha256"])
