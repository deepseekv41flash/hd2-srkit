"""Unit edit checks against the independent, padded fixture in selftest."""

import copy
import struct
import unittest

from selftest import build_unit
from srkit.container.package import TocEntry
from srkit.errors import CodecError
from srkit.resources import decode_entry, encode_entry
from srkit.resources.unit import OLD_UNIT_VERSION, validate_unit
from srkit.util.ids import TYPE_UNIT, NameTable


class UnitValidationTests(unittest.TestCase):
    def setUp(self):
        self.names = NameTable()
        self.entry = TocEntry(file_id=1, type_id=TYPE_UNIT)
        self.entry.set_data(*build_unit(), b"stream data")
        decoded = decode_entry(self.entry, self.names)
        self.ir = decoded.ir
        self.payloads = {p.name: p.data for p in decoded.payloads}

    def assert_rejected(self, ir, payloads, reason):
        report = validate_unit(ir, payloads)
        self.assertIn(reason, " ".join(report["errors"]))
        with self.assertRaises(CodecError) as caught:
            encode_entry(ir, payloads, self.entry, self.names)
        self.assertIn(reason, str(caught.exception))

    def test_valid_sizes_and_versions(self):
        # The fixture stores 72 bytes of vertices with 8 bytes of padding.
        self.assertEqual(validate_unit(self.ir, self.payloads), {"errors": [], "warnings": []})
        self.ir["version"] = OLD_UNIT_VERSION
        comp = self.ir["streams"][0]["components"][1]
        comp["format"] = 26  # old layout's packed normal
        self.assertFalse(validate_unit(self.ir, self.payloads)["errors"])
        self.ir["version"] = 1234
        self.assert_rejected(self.ir, self.payloads, "1234")
        comp["format"] = 30
        report = validate_unit(self.ir, self.payloads, allow_unknown_version=True)
        self.assertFalse(report["errors"])
        self.assertIn("1234", " ".join(report["warnings"]))

    def test_rejects_bad_tables_before_encoding(self):
        stream = ("streams", 0)
        mesh = ("meshes", 0)
        section = mesh + ("sections", 0)
        for path, value, reason in (
            (stream + ("vertex_stride",), 28, "vertex_stride"),
            (stream + ("num_components_declared",), 4, "num_components_declared"),
            (stream + ("components", 0, "format"), 999, "format"),
            (stream + ("components", 0, "size"), 18, "size"),
            (stream + ("vertex_buffer", "offset"), 48, "gpu.bin"),
            (stream + ("vertex_buffer", "size"), 73, "vertex_buffer.size"),
            (stream + ("index_buffer", "type"), 1, "index_size"),
            (stream + ("index_buffer", "offset"), 10, "overlap"),
            (stream + ("index_buffer", "size"), 4, "index_buffer.size"),
            (mesh + ("transform_index",), 2, "transform_index"),
            (mesh + ("stream_index",), 1, "stream_index"),
            (mesh + ("material_offset",), 129, "material_offset"),
            (section + ("material_index",), 1, "material_index"),
            (section + ("vertex_offset",), 1, "num_vertices"),
            (section + ("num_indices",), 4, "num_indices"),
            (section + ("num_vertices",), -1, "num_vertices"),
            (section + ("num_indices",), 2.1, "num_indices"),
            (("materials", 0, "slot_id"), 1 << 32, "slot_id"),
            (("materials", 0, "material_id"), "bad", "material_id"),
            (("lights", 0, "color"), [1, 2], "color"),
            (("section_offsets", "light_list"), 16, "section_offsets"),
            (("section_offsets", "ending"), 0xFFFFFFFF, "section_offsets"),
            (stream + ("section_offset",), 0xFFFFFFFF, "section_offset"),
            (mesh + ("section_offset",), 0xFFFFFFFF, "section_offset"),
        ):
            with self.subTest(path=path):
                ir = copy.deepcopy(self.ir)
                node = ir
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = value
                self.assert_rejected(ir, self.payloads, reason)

    def test_missing_and_truncated_masters_never_use_the_original_entry(self):
        for name in self.payloads:
            with self.subTest(name=name):
                blobs = dict(self.payloads)
                data = blobs.pop(name)
                self.assert_rejected(self.ir, blobs, name)
                blobs[name] = data[:-1]
                self.assert_rejected(self.ir, blobs, name)

    def test_same_length_opaque_change_is_preserved_with_warning(self):
        name = "opaque_lod_group_list.bin"
        self.payloads[name] = b"x" + self.payloads[name][1:]
        warnings = []
        toc, gpu, stream = encode_entry(self.ir, self.payloads, self.entry, self.names,
                                        warnings=warnings)
        expected = bytearray(self.entry.toc_data)
        expected[self.ir["section_offsets"]["lod_group_list"]] = ord("x")
        self.assertEqual((toc, gpu, stream), (expected, self.entry.gpu_data, self.entry.stream_data))
        self.assertIn(name, " ".join(warnings))

    def test_material_warnings_do_not_block_encoding(self):
        self.ir["materials"].append(dict(self.ir["materials"][0]))
        self.ir["meshes"][0]["material_slot_ids"][0] = 0xAD
        report = validate_unit(self.ir, self.payloads)
        self.assertFalse(report["errors"])
        self.assertIn("duplicate", " ".join(report["warnings"]))
        self.assertIn("absent", " ".join(report["warnings"]))

    def test_legacy_views_and_missing_optional_metadata(self):
        for key in ("derived_views", "toc_size", "unreversed2_size", "toc_tail_size"):
            self.ir.pop(key)
        self.ir["streams"][0].pop("num_components_declared")
        self.ir["customization"] = {"piece_type": "legacy view"}
        report = validate_unit(self.ir, self.payloads)
        self.assertFalse(report["errors"], report)
        self.assertIn("customization", " ".join(report["warnings"]))
        self.ir["transforms"][0]["scale"][0] = 7
        self.assert_rejected(self.ir, self.payloads, "read-only view")

    def test_customization_cannot_read_following_section_or_be_written_as_json(self):
        # Reuse a 112-byte opaque range and make an oversized string at its end.
        toc = self.entry.toc_data
        start = self.ir["section_offsets"]["bone_info"]
        struct.pack_into("<I", toc, 0x58, 0)
        struct.pack_into("<I", toc, 0x4C, start)
        struct.pack_into("<I", toc, start + 24, 500)
        decoded = decode_entry(self.entry, self.names)
        self.assertLessEqual(len(decoded.ir["customization"]["body_type"]), 112 - 28)
        self.assertTrue(decoded.ir["derived_views"]["customization"]["read_only"])
        decoded.ir["customization"]["slot"] = "ignored edit"
        self.assert_rejected(decoded.ir, {p.name: p.data for p in decoded.payloads},
                             "customization is a read-only view")

    def test_retail_no_stream_sentinel(self):
        self.ir["streams"] = []
        del self.ir["section_offsets"]["stream_info"]
        self.ir["gpu_size"] = 0
        del self.payloads["gpu.bin"]
        mesh = self.ir["meshes"][0]
        mesh["stream_index"] = 0xFFFFFFFF
        self.assertFalse(validate_unit(self.ir, self.payloads)["errors"])
        mesh["stream_index"] = 0
        self.assert_rejected(self.ir, self.payloads, "stream_index")
