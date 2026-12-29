"""Offline vertex codec tests. Fixtures have no dependencies on game files."""

from copy import deepcopy
import math
import struct
import unittest

from srkit.errors import ValidationError
from srkit.mesh_io import _decode, _layout
from srkit.rebuild_vertices import encode_vertices
from srkit.resources.unit import NEW_UNIT_VERSION, OLD_UNIT_VERSION, decode_packed_oct_normal

NEW, OLD = NEW_UNIT_VERSION, OLD_UNIT_VERSION


def stream(stride, *pairs):
    return {"vertex_stride": stride,
            "components": [{"type": k, "format": f, "format_name": "unused"} for k, f in pairs]}


def triangle():
    return {"positions": [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
            "triangles": [[0, 1, 2]], "uv_layers": []}


class TemplateTests(unittest.TestCase):
    def test_reordered_templates_preserve_unknowns_color_rig_fourth_component_and_raw_v(self):
        # V is too small for 1 - V to retain its precision as float32.
        fmt = struct.Struct("<I4e3B2f4B2eI")
        st = stream(fmt.size, (5, 4), (0, 35), (76, 27), (4, 1), (6, 28), (4, 33), (7, 0))
        raw = [fmt.pack(i, 5, 6, 7, -8, 91, 92, 93, 0., 1e-10, i, 3, 5, 7, 1, 1, 0x3f800000)
               for i in (1, 2, 1)]
        before = deepcopy(raw)
        doc = triangle()
        doc["uv_layers"] = [[[1, 1], [2, 1], [3, 1]], [[1, .25], [1, .5], [1, .75]]]
        result = encode_vertices(st, NEW, doc, raw)
        self.assertEqual(raw, before)
        for i, record in enumerate(raw):
            expected = bytearray(record)
            struct.pack_into("<3e", expected, 4, *doc["positions"][i])
            struct.pack_into("<f", expected, 15, i+1)
            struct.pack_into("<e", expected, 29, .75 - .25*i)
            self.assertEqual(result[i*fmt.size:(i+1)*fmt.size], expected)

    def test_noop_preserves_raw_signs_and_float_uv(self):
        st = stream(20, (0, 2), (4, 1))
        record = struct.pack("<3f2f", -0., 0., -0., -0., 1e-10)
        section = {"positions": [[0, 0, 0]], "uv_layers": [[[0, 1]]]}
        self.assertEqual(encode_vertices(st, NEW, section, [record]), record)

    def test_legacy_half_position_layer_roundtrip(self):
        st = stream(14, (0, 30), (1, 26), (4, 29))
        doc = triangle()
        doc["uv_layers"] = [[[1, .5], [.125, 1], [-.25, 2]]]
        refs = [struct.pack("<3eI2e", 0, 0, 0, 0xDEF00000, 1, 1)] * 3
        data = encode_vertices(st, OLD, doc, refs, shading="normals")
        fields = _layout(st, OLD)
        for i in range(3):
            self.assertEqual(_decode(data, 14*i, fields[0], False), doc["positions"][i])
            self.assertEqual(_decode(data, 14*i, fields[1], True), doc["uv_layers"][0][i])
            value, = struct.unpack_from("<I", data, 14*i+6)
            self.assertEqual(value >> 20, 0xDEF)
            self.assertGreater(decode_packed_oct_normal(value)[2], .99999)

    def test_shape_errors_are_validation_errors(self):
        st = stream(12, (0, 2))
        for target in (stream(12, (0, 7)), stream(12, (5, 2)), stream(13, (0, 2)),
                       stream(12, (0, 1)), stream(24, (0, 2), (0, 2)), {},
                       stream(16, (0, 2), (4, 0))):
            with self.subTest(target=target), self.assertRaises(ValidationError):
                encode_vertices(target, NEW, triangle(), [bytes(12)]*3)
        for records in ([], [bytes(12)], [bytes(12), bytes(11), bytes(13)], [None]*3):
            with self.subTest(records=records), self.assertRaises(ValidationError):
                encode_vertices(st, NEW, triangle(), records)
        for version in (NEW + 1, 0):
            with self.assertRaises(ValidationError):
                encode_vertices(st, version, triangle(), [bytes(12)]*3)
        with self.assertRaisesRegex(ValidationError, "UV layers"):
            encode_vertices(stream(16, (0, 2), (4, 33)), NEW, triangle(), [bytes(16)]*3)
        with self.assertRaisesRegex(ValidationError, "unknown shading"):
            encode_vertices(st, NEW, triangle(), [bytes(12)]*3, shading="auto")

    def test_bad_coordinates_rejected_before_return(self):
        st = stream(6, (0, 34))
        for v in (math.nan, math.inf, 99999, 10**500, True, "0"):
            doc = triangle()
            doc["positions"][1][0] = v
            with self.subTest(v=v), self.assertRaises(ValidationError):
                encode_vertices(st, NEW, doc, [bytes(6)]*3)
        with self.assertRaisesRegex(ValidationError, "non-finite"):
            encode_vertices(st, NEW, triangle(), [struct.pack("<3e", 0., 0., math.inf)]*3)


class ShadingTests(unittest.TestCase):
    def test_lower_hemisphere_and_reserved_bits(self):
        st = stream(16, (1, 30), (0, 2))
        doc = triangle()
        doc.update(positions=[[0, 0, 0], [1, 0, 1], [0, 1, 1]], triangles=[[0, 2, 1]])
        source = [struct.pack("<I3f", h << 20, 0, 0, 0) for h in (0, 7, 0xFFF)]
        data = encode_vertices(st, NEW, doc, source, shading="normals")
        for i, h in enumerate((0, 7, 0xFFF)):
            value, = struct.unpack_from("<I", data, i * 16)
            self.assertEqual(value >> 20, h)
            for x, d in zip(decode_packed_oct_normal(value), (1, 1, -1)):
                self.assertAlmostEqual(x, d/math.sqrt(3), delta=.004)

    def test_area_weighted_normals_preserve_w(self):
        st = stream(28, (0, 2), (1, 3))
        doc = triangle()
        doc["positions"].append([0, 0, 2])
        doc["triangles"].append([0, 2, 3])
        data = encode_vertices(st, NEW, doc, [bytes(24) + b"WXYZ"]*4, shading="normals")
        for i in (0, 2):
            x, y, z, w = struct.unpack_from("<3f4s", data, i*28+12)
            self.assertAlmostEqual(x, 2/math.sqrt(5))
            self.assertAlmostEqual(y, 0)
            self.assertAlmostEqual(z, 1/math.sqrt(5))
            self.assertEqual(w, b"WXYZ")

    def test_explicit_tangent_basis_uses_native_uv_orientation(self):
        st = stream(40, (0, 2), (4, 33), (1, 34), (2, 34), (3, 34), (18, 34))
        for y in (0, 2):
            doc = triangle()
            doc["uv_layers"] = [[[0, 1], [1, 1], [0, y]]]
            data = encode_vertices(st, NEW, doc, [b"\0" * 34 + b"opaque"]*3,
                                   shading="tangent-space")
            for i in range(3):
                self.assertEqual(struct.unpack_from("<9e6s", data, i*40+16),
                                 (0, 0, 1, 1, 0, 0, 0, 1-y, 0, b"opaque"))

    def test_reject_mirrored_seams_and_degenerate_uvs(self):
        st = stream(52, (0, 2), (4, 33), (1, 2), (2, 2), (3, 2))
        doc = triangle()
        doc["positions"].append([1, 1, 0])
        doc["triangles"].append([1, 3, 2])
        for point, message in (([0, 0], "mirrored UV"), ([1, 0], "degenerate UV")):
            doc["uv_layers"] = [[[0, 0], [1, 0], [0, 1], point]]
            with self.assertRaisesRegex(ValidationError, message):
                encode_vertices(st, NEW, doc, [bytes(52)]*4, shading="tangent-space")

    def test_reject_ambiguous_or_unsupported_shading(self):
        for st in (stream(12, (0, 2)), stream(16, (0, 2), (1, 29)),
                   stream(20, (0, 2), (1, 30), (1, 30))):
            with self.assertRaises(ValidationError):
                encode_vertices(st, NEW, triangle(), [bytes(st["vertex_stride"])]*3, shading="normals")
        st = stream(10, (0, 34), (1, 30))
        with self.assertRaisesRegex(ValidationError, "UV layer"):
            encode_vertices(st, NEW, triangle(), [bytes(10)]*3, shading="tangent-space")
        for faces in ([], [[0, 1, 3]], [[0, 1, -1]], [[0, 1, True]],
                      [[0, 1, 2], [2, 1, 0]]):
            with self.subTest(faces=faces), self.assertRaises(ValidationError):
                encode_vertices(st, NEW, dict(triangle(), triangles=faces),
                                [bytes(10)]*3, shading="normals")
        doc = triangle()
        doc["positions"][1][0] = 1e-10
        with self.assertRaisesRegex(ValidationError, "degenerate triangle"):
            encode_vertices(st, NEW, doc, [bytes(10)]*3, shading="normals")


class WeightTests(unittest.TestCase):
    def test_existing_lanes_only_preserve_indices_and_null_rows(self):
        for fmt, num in ((35, "e"), (3, "f")):
            record = struct.Struct(f"<3f4B4{num}")
            st = stream(record.size, (0, 2), (6, 28), (7, fmt))
            doc = dict(triangle(), weights=[[.25, .75, 0, 0], None, [1, 0, 0, 0]])
            raw = [record.pack(*xyz, 11, 22, 33, 44, .5, .5, 0, 0) for xyz in doc["positions"]]
            data = encode_vertices(st, NEW, doc, raw)
            for i, weights in enumerate(doc["weights"]):
                self.assertEqual(record.unpack_from(data, i * record.size),
                                 (*doc["positions"][i], 11, 22, 33, 44,
                                  *(weights or [.5, .5, 0, 0])))

    def test_invalid_weights_and_precision_rejected(self):
        st = stream(24, (0, 2), (7, 35), (6, 28))
        source = [struct.pack("<3f4e4B", 0, 0, 0, .5, .5, 0, 0, 1, 2, 0, 0)]*3
        for row in ([1], [-1, 2, 0, 0], [.5, 0, .5, 0], [.5, .1, 0, 0], [True, 0, 0, 0],
                    [math.nan, .1, .9, 0], [1e-10, 1-1e-10, 0, 0]):
            with self.subTest(row=row), self.assertRaises(ValidationError):
                encode_vertices(st, NEW, dict(triangle(), weights=[row, None, None]), source)
        with self.assertRaisesRegex(ValidationError, "invalid template"):
            encode_vertices(st, NEW, dict(triangle(), weights=[[1, 0, 0, 0]]*3), [bytes(24)]*3)
        with self.assertRaisesRegex(ValidationError, "3 rows"):
            encode_vertices(st, NEW, dict(triangle(), weights=[None]), source)

    def test_scalar_weights_preserved_only(self):
        st = stream(20, (0, 2), (7, 0), (6, 28))
        raw = [struct.pack("<4f4B", *p, 1, 5, 0, 0, 0) for p in triangle()["positions"]]
        doc = dict(triangle(), weights=[None]*3)
        self.assertEqual(encode_vertices(st, NEW, doc, raw), b"".join(raw))
        doc["weights"][0] = [1, 0, 0, 0]
        with self.assertRaisesRegex(ValidationError, "weight edits require"):
            encode_vertices(st, NEW, doc, raw)


if __name__ == "__main__":
    unittest.main()
