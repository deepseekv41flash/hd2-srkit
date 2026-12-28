"""Slot remaps are confined to the unit and mesh slot arrays."""

import struct
import unittest

from selftest import build_unit
from srkit.container.empty_unit import EmptyUnitTemplate, sanitize_empty_unit
from srkit.container.unit_refs import rewrite, rewrite_unit
from srkit.errors import FormatError
from srkit.resources.unit import OLD_UNIT_VERSION, UnitHeader
from srkit.util.ids import TYPE_UNIT


class UnitSlotRemapTests(unittest.TestCase):
    def test_only_slots_change_even_when_values_collide(self):
        toc, _ = build_unit()
        header = UnitHeader.parse(toc)
        mesh = header.mesh_info_offset + 12
        table = header.materials_offset
        for old in (0, 1, 3, 128, table, 0x1234, 0x5555):
            with self.subTest(old=old):
                data = bytearray(toc)
                for offset in (mesh + 128, table + 4, mesh + 8, 0x74):
                    struct.pack_into("<I", data, offset, old)
                expected = data.copy()
                for offset in (mesh + 128, table + 4):
                    struct.pack_into("<I", expected, offset, 0xABCD)
                self.assertEqual(rewrite(TYPE_UNIT, data, slot_remap={old: 0xABCD}), expected)

    def test_mesh_slots_without_materials_or_ending(self):
        toc, gpu = build_unit(include_materials=False, include_ending=False)
        expected = bytearray(sanitize_empty_unit(toc))
        mesh = UnitHeader.parse(toc).mesh_info_offset + 12
        struct.pack_into("<I", expected, mesh + 128, 7)
        template = EmptyUnitTemplate.from_parts("empty", toc, gpu)
        entry = template.clone_for(123, slot_id_remap={0x77: 7, 0: 1})
        self.assertEqual(entry.toc_data, expected)
        self.assertEqual(entry.gpu_data, gpu)

    def test_multiple_meshes_and_slots_with_file_id_remap(self):
        # Two meshes with two slots each. The section's material index is
        # deliberately the same number as a slot, as are the two FileIDs.
        header = UnitHeader(version=OLD_UNIT_VERSION, mesh_info_offset=128)
        mesh = bytes(104) + struct.pack("<IIQII", 2, 128, 0, 1, 136)
        mesh += struct.pack("<II6I", 1, 2, 1, 0, 3, 0, 3, 0)
        meshes = struct.pack("<5I", 2, 20, 20 + len(mesh), 1, 2) + mesh * 2
        header.materials_offset = 128 + len(meshes)
        toc = header.to_bytes() + meshes + struct.pack("<IIIQQ", 2, 1, 2, 1, 2)
        expected = bytearray(toc)
        for start in (128 + 20 + 128, 128 + 20 + len(mesh) + 128, header.materials_offset + 4):
            struct.pack_into("<II", expected, start, 2, 3)
        struct.pack_into("<Q", expected, header.materials_offset + 12, 2)
        self.assertEqual(rewrite_unit(toc, {1: 2}, {1: 2, 2: 3}), expected)

    def test_materials_only(self):
        header = UnitHeader(materials_offset=128).to_bytes()
        toc = header + struct.pack("<IIQ", 1, 1, 1)
        expected = header + struct.pack("<IIQ", 1, 2, 1)
        self.assertEqual(rewrite_unit(toc, slot_remap={1: 2}), expected)

    def test_invalid_layout_cannot_return_partially_remapped_unit(self):
        toc, _ = build_unit()
        with self.assertRaises(FormatError):
            rewrite_unit(toc[:64], slot_remap={0x77: 9})
        header = UnitHeader.parse(toc)
        table = header.mesh_info_offset
        mesh = table + 12
        for field, value in (
            (0x2C, 123), (0x70, 4), (0x64, header.materials_offset),
            (header.materials_offset, 0xFFFFFFFF), (table, 0xFFFFFFFF),
            (table + 4, 0), (mesh + 104, 2), (mesh + 108, 4), (mesh + 124, 128),
        ):
            with self.subTest(field=field):
                data = bytearray(toc)
                struct.pack_into("<I", data, field, value)
                with self.assertRaises(FormatError):
                    rewrite_unit(data, slot_remap={0x77: 9})


if __name__ == "__main__":
    unittest.main()
