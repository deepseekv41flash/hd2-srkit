"""Section views over shared, non-contiguous and independently addressed GPU data."""

import json
import struct
import unittest

from selftest import build_mesh_info, build_stream_info, build_unit
from srkit.container.package import TocEntry
from srkit.errors import FormatError
from srkit.resources import decode_entry, encode_entry
from srkit.util.ids import NameTable, TYPE_UNIT


def two_stream_unit():
    # Keep the original 16-bit mesh, then add a 32-bit stream whose two
    # sections are stored in reverse order with a gap in the index buffer.
    toc, gpu = build_unit()
    stream_start = struct.unpack_from("<I", toc, 0x5C)[0]
    out = bytearray(toc[:stream_start])
    stream = build_stream_info()[16:]
    second = bytearray(stream)
    struct.pack_into("<I", second, 352, 6)
    struct.pack_into("<II", second, 392, 7, 1)
    struct.pack_into("<4I", second, 416, len(gpu), 144, len(gpu) + 144, 28)
    out += struct.pack("<6I", 2, 24, 24 + len(stream), 0, 0, 0) + stream + second
    vertices = b"".join(struct.pack("<3f12x", i, 0, 0) for i in range(10, 16))
    gpu += vertices + struct.pack("<7I", 2, 1, 0, 0xFFFFFFFF, 1, 0, 2)

    struct.pack_into("<I", out, 0x64, len(out))
    mesh = build_mesh_info()[12:]
    split = bytearray(mesh[:128])
    struct.pack_into("<I", split, 60, 1)  # stream_index
    struct.pack_into("<I", split, 104, 2)  # material count
    struct.pack_into("<II", split, 120, 2, 136)  # sections count and offset
    split += struct.pack("<2I", 0x77, 0x78)
    split += struct.pack("<6I", 1, 3, 3, 4, 3, 0)
    split += struct.pack("<6I", 0, 0, 3, 0, 3, 0)
    out += struct.pack("<5I", 2, 20, 20 + len(mesh), 0, 0) + mesh + split
    struct.pack_into("<I", out, 0x70, len(out))
    out += struct.pack("<3I2Q", 2, 0x77, 0x78, 1234, 5678)
    struct.pack_into("<I", out, 0x60, len(out))
    out += struct.pack("<Q", 1)
    return TocEntry(file_id=6, type_id=TYPE_UNIT, toc_data=out, gpu_data=bytearray(gpu))


def views(entry):
    decoded = decode_entry(entry, NameTable(), {"decode_vertices": True})
    return {p.name: p for p in decoded.payloads if p.view}


class UnitViewTests(unittest.TestCase):
    def setUp(self):
        self.entry = two_stream_unit()
        self.toc = self.entry.toc_data
        mesh = struct.unpack_from("<I", self.toc, 0x64)[0]
        self.split = mesh + struct.unpack_from("<I", self.toc, mesh + 8)[0]
        self.section = self.split + 136

    def test_sections_use_own_ranges_and_streams(self):
        payloads = views(self.entry)
        expected = {
            "mesh0": ([0, 1, 2], [0, 1, 2]),
            "mesh1_section0": ([13, 14, 15], [1, 0, 2]),
            "mesh1_section1": ([10, 11, 12], [2, 1, 0]),
        }
        self.assertEqual(len(payloads), 6)
        for name, (x, indices) in expected.items():
            vertices = json.loads(payloads[name + "_vertices.json"].data)
            self.assertEqual([v["position"][0] for v in vertices], x)
            self.assertEqual(json.loads(payloads[name + "_indices.json"].data), indices)
        note = payloads["mesh1_section0_vertices.json"].note
        for key in ("stream_index=1", "material_index=1", "material_slot_id=120",
                    "vertex_offset=3", "index_offset=4"):
            self.assertIn(key, note)

    def test_shared_vertices_and_empty_ranges(self):
        struct.pack_into("<I", self.toc, self.section + 4, 0)
        payloads = views(self.entry)
        self.assertEqual(payloads["mesh1_section0_vertices.json"].data,
                         payloads["mesh1_section1_vertices.json"].data)
        struct.pack_into("<3I", self.toc, self.section + 8, 0, 0, 0)
        payloads = views(self.entry)
        for kind in ("vertices", "indices"):
            self.assertEqual(json.loads(payloads[f"mesh1_section0_{kind}.json"].data), [])

    def test_roundtrip_does_not_require_section_views(self):
        names = NameTable()
        decoded = decode_entry(self.entry, names, {"decode_vertices": True})
        masters = {p.name: p.data for p in decoded.payloads if not p.view}
        packed = encode_entry(decoded.ir, masters, self.entry, names)
        self.assertEqual(packed, (self.entry.toc_data, self.entry.gpu_data, b""))

    def test_no_geometry_needs_no_stream(self):
        struct.pack_into("<I", self.toc, self.split + 60, 0xFFFFFFFF)
        with self.assertRaisesRegex(FormatError, "mesh1.*stream_index"):
            views(self.entry)
        for offset in (self.section, self.section + 24):
            struct.pack_into("<4I", self.toc, offset + 4, 0, 0, 0, 0)
        for count in (2, 0):
            with self.subTest(section_count=count):
                struct.pack_into("<I", self.toc, self.split + 120, count)
                self.assertEqual(set(views(self.entry)),
                                 {"mesh0_vertices.json", "mesh0_indices.json"})

    def test_external_geometry_has_sections_but_no_local_buffers(self):
        mesh = struct.unpack_from("<I", self.toc, 0x64)[0]
        struct.pack_into("<I", self.toc, 0x5C, 0)
        for offset in struct.unpack_from("<II", self.toc, mesh + 4):
            struct.pack_into("<I", self.toc, mesh + offset + 60, 0xFFFFFFFF)
        self.entry.gpu_data.clear()
        self.assertEqual(views(self.entry), {})

    def test_bad_ranges_do_not_export_partial_views(self):
        for offset, value, reason in (
            (self.split + 60, 2, "stream_index"),
            (self.section + 4, 4, "mesh1_section0.*vertex"),
            (self.section + 24 + 12, 5, "mesh1_section1.*index"),
        ):
            with self.subTest(reason=reason):
                original = self.toc[offset:offset + 4]
                struct.pack_into("<I", self.toc, offset, value)
                with self.assertRaisesRegex(FormatError, reason):
                    views(self.entry)
                self.toc[offset:offset + 4] = original
        self.entry.gpu_data.pop()
        with self.assertRaisesRegex(FormatError, "mesh1_section0.*index"):
            views(self.entry)

    def test_buffer_boundaries_apply_even_inside_gpu(self):
        first = struct.unpack_from("<I", self.toc, 0x5C)[0] + 24
        struct.pack_into("<I", self.toc, first + 420, 71)
        with self.assertRaisesRegex(FormatError, "mesh0.*vertex"):
            views(self.entry)
        struct.pack_into("<I", self.toc, first + 420, 80)
        struct.pack_into("<I", self.toc, first + 356, 20)
        with self.assertRaisesRegex(FormatError, "mesh0.*vertex_stride"):
            views(self.entry)
