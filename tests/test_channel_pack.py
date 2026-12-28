"""Channel recipes are checked against expected bytes using a synthetic two-pixel image."""

import argparse
import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from srkit.channel_pack import pack_channels, register_channel_command
from srkit.errors import CodecError

try:
    from PIL import Image
except ImportError:
    Image = None


def run(*args):
    parser = argparse.ArgumentParser()
    register_channel_command(parser.add_subparsers())
    ns = parser.parse_args(["pack-channels", *map(str, args), "--json"])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = ns.func(ns)
    return code, json.loads(buf.getvalue())


class OptionalDependencyTests(unittest.TestCase):
    def test_missing_pillow_does_not_prevent_parsing(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {"PIL": None}):
            path = Path(tmp) / "out.png"
            rc, result = run("--r", 0, "--g", 1, "--b", 2, "--a", 3, "--size", 1, 1, "-o", path)
            self.assertEqual(rc, 1)
            self.assertIn("Pillow", result["errors"][0])
            self.assertFalse(path.exists())


@unittest.skipUnless(Image, "channel packing needs Pillow")
class ChannelPackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rgba = self.root / "normal map.png"
        self.gray = self.root / "scalar.png"
        self.out = self.root / "out.png"
        self.values = bytes([1, 2, 3, 0, 251, 252, 253, 254])
        Image.frombytes("RGBA", (2, 1), self.values).save(self.rgba)
        Image.frombytes("L", (2, 1), bytes([70, 72])).save(self.gray)

    def packed(self, expected, *args):
        rc, report = run(*args, "-o", self.out)
        self.assertEqual(rc, 0, report)
        self.assertTrue(report["ok"])
        self.assertEqual(report["rgba_sha256"], hashlib.sha256(bytes(expected)).hexdigest())
        with Image.open(self.out) as result:
            self.assertEqual(result.size, (2, 1))
            self.assertEqual(result.mode, "RGBA")
            self.assertEqual(result.tobytes(), bytes(expected))
        return report

    def test_advanced_normal_directx_and_gloss(self):
        result = self.packed([1, 253, 70, 255, 251, 3, 72, 1], "--preset", "advanced-normal",
                             "--directx", "--normal", self.rgba, "--ao", self.gray,
                             "--gloss", str(self.rgba) + ":A")
        self.assertTrue(result["channels"]["G"]["inverted"])
        self.assertTrue(result["channels"]["A"]["inverted"])

    def test_advanced_normal_opengl_default_ao(self):
        self.packed([1, 2, 255, 70, 251, 252, 255, 72], "--preset", "advanced-normal",
                    "--normal", self.rgba, "--roughness", self.gray)

    def test_advanced_color_keeps_rgb_under_zero_alpha(self):
        self.packed([1, 2, 3, 0, 251, 252, 253, 0], "--preset", "advanced-color",
                    "--base-color", self.rgba)

    def test_advanced_color_mask_override(self):
        self.packed([1, 2, 3, 70, 251, 252, 253, 72], "--preset", "advanced-color",
                    "--base-color", self.rgba, "--emissive", self.gray)

    def test_basic(self):
        self.packed([3, 50, 70, 255, 253, 50, 72, 255], "--preset", "basic", "--metallic",
                    str(self.rgba) + ":b", "--roughness", 50, "--ao", self.gray)

    def test_basic_plus(self):
        self.packed([100, 185, 255, 255, 100, 183, 255, 255], "--preset", "basic-plus",
                    "--metallic", 100, "--gloss", self.gray)

    def test_custom_constants_and_swizzle(self):
        self.packed([2, 255, 3, 0, 252, 1, 3, 0], "--r", str(self.rgba) + ":g", "--g",
                    str(self.rgba) + ":A", "--b", 3, "--a", 0, "--invert", "g")

    def test_custom_constants_only(self):
        self.packed([0, 1, 2, 3] * 2, "--r", 0, "--g", 1, "--b", 2, "--a", 3, "--size", 2, 1)

    def test_malformed_requests_do_not_create_output(self):
        bad = self.root / "bad.png"
        bad.write_bytes(b"broken")
        high_depth = self.root / "16.png"
        Image.new("I;16", (2, 1)).save(high_depth)
        trials = [
            ("--preset", "basic", "--metallic", 255, "--roughness", 256, "--size", 2, 1),
            ("--preset", "basic", "--metallic", self.rgba, "--roughness", 33, "--gloss", 2),
            ("--preset", "basic", "--metallic", self.rgba),
            ("--preset", "basic-plus", "--metallic", self.rgba, "--roughness", 33, "--ao", 0),
            ("--preset", "advanced-color", "--base-color", self.rgba, "--directx"),
            ("--preset", "advanced-color", "--base-color", self.rgba, "--size", 2, 2),
            ("--preset", "advanced-color", "--base-color", bad),
            ("--preset", "advanced-color", "--base-color", high_depth),
            ("--preset", "advanced-normal", "--normal", self.gray, "--roughness", 0),
            ("--r", 1, "--g", 2, "--b", 3, "--a", 4),
            ("--r", 1, "--g", 2, "--b", 3, "--a", 4, "--size", -2, 1),
            ("--r", 1, "--g", 2, "--b", 3, "--a", 4, "--size", 999999, 999999),
            ("--r", self.rgba, "--g", 2, "--b", 3, "--a", str(self.gray) + ":A"),
        ]
        for args in trials:
            with self.subTest(args=args):
                rc, report = run(*args, "-o", self.out)
                self.assertEqual(rc, 1)
                self.assertFalse(report["ok"])
                self.assertTrue(report["errors"])
                self.assertFalse(self.out.exists())

    def test_cross_input_size_mismatch_rejected(self):
        Image.new("L", (1, 2)).save(self.gray)
        with self.assertRaisesRegex(CodecError, "size"):
            pack_channels(self.out, preset="advanced-color", base_color=self.rgba, emissive=self.gray)
        self.assertFalse(self.out.exists())

    def test_no_overwrite_and_cleanup_on_io_failure(self):
        original = self.rgba.read_bytes()
        with self.assertRaisesRegex(CodecError, "already exists"):
            pack_channels(self.rgba, preset="advanced-color", base_color=self.rgba)
        self.assertEqual(original, self.rgba.read_bytes())
        with patch.object(Image.Image, "save", side_effect=OSError("failed to write")):
            with self.assertRaises(OSError):
                pack_channels(self.out, preset="advanced-color", base_color=self.rgba)
        self.assertFalse(self.out.exists())
