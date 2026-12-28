"""Geometry/constraint regressions independent of Blender or the game."""

import copy
import json
import math
import unittest

from srkit.geometry import validate_mesh


def square():
    return {
        "format": "srkit/mesh-v1", "file_id": "18446744073709551615",
        "mesh_index": 1, "source_sha256": "ab" * 32,
        "sections": [{
            "section_index": 5, "material_slot_id": 119,
            "positions": [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]],
            "triangles": [[0, 1, 2], [0, 2, 3]],
            "uv_layers": [[[0, 0], [1, 0], [1, 1], [0, 1]]],
        }],
    }


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.reference = square()
        self.mesh = copy.deepcopy(self.reference)
        self.section = self.mesh["sections"][0]

    def rejects(self, message, **kwargs):
        report = validate_mesh(self.mesh, self.reference, **kwargs)
        self.assertFalse(report["ok"], report)
        self.assertIn(message, " ".join(report["errors"]))
        json.dumps(report, allow_nan=False)

    def test_bounds_edge_counts_and_valid_edits(self):
        self.section["positions"][0] = [-1, 0, 0]
        self.section["uv_layers"][0][0] = [-2, 3]  # wrapping is allowed
        report = validate_mesh(self.mesh, self.reference, max_displacement=1)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["max_displacement"], 1)
        self.assertEqual(report["bounds"]["min"], [-1, 0, 0])
        self.assertEqual(report["bounds"]["size"], [2, 1, 0])
        self.assertEqual(report["reference_bounds"]["size"], [1, 1, 0])
        self.assertEqual(report["counts"], {"vertices": 4, "triangles": 2, "sections": 1})
        self.assertEqual(report["sections"][0]["boundary_edges"], 4)
        self.assertEqual(report["sections"][0]["non_manifold_edges"], 0)
        self.assertEqual(self.reference, square())
        self.rejects("max_displacement", max_displacement=0.99)

    def test_non_manifold_is_advisory(self):
        self.section["triangles"].append([0, 1, 2])
        report = validate_mesh(self.mesh)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["sections"][0]["non_manifold_edges"], 1)
        self.assertIn("non_manifold_edges", " ".join(report["warnings"]))

    def test_degeneracy_compared_by_triangle_identity_not_total(self):
        self.reference["sections"][0]["positions"][1] = [0.5, 0.5, 0]
        report = validate_mesh(self.reference, self.reference)
        self.assertTrue(report["ok"], report)
        self.assertIn("pre-existing", " ".join(report["warnings"]))
        self.assertFalse(validate_mesh(self.reference)["ok"])
        self.section["positions"][3] = [0.5, 0.5, 0]
        self.rejects("triangles[1]")

    def test_bad_numbers_and_vectors_do_not_leak_into_json(self):
        for value in (None, True, math.nan, -math.inf, 1e39, 10**500):
            with self.subTest(value=value):
                self.section["positions"][1][2] = value
                self.rejects("positions[1]")
        self.section["positions"][1] = [0, 0]
        self.rejects("positions[1]")
        self.section["positions"][1] = [1, 0, 0]
        self.section["uv_layers"][0][0][0] = math.inf
        self.rejects("uv_layers[0][0]")
        self.section["uv_layers"] = [[]]
        self.rejects("4 UV pairs")

    def test_identity_topology_and_counts(self):
        for obj, key, value, message in (
            (self.mesh, "format", "mesh", "format"),
            (self.mesh, "file_id", "12", "file_id"),
            (self.mesh, "source_sha256", "00" * 32, "source_sha256"),
            (self.mesh, "mesh_index", 2, "mesh_index"),
            (self.section, "section_index", 4, "section_index"),
            (self.section, "material_slot_id", 118, "material_slot_id"),
            (self.section, "triangles", [[0, 1, -1]], "indices"),
            (self.section, "triangles", [[0, 1, True]], "indices"),
            (self.section, "triangles", [[0, 1, 4]], "indices"),
            (self.section, "triangles", [[0, 2, 3], [0, 1, 2]], "changed triangles"),
            (self.section, "triangles", [], "no triangles"),
            (self.section, "uv_layers", [], "uv_layers count"),
        ):
            with self.subTest(key=key, value=value):
                old = obj[key]
                obj[key] = value
                self.rejects(message)
                obj[key] = old
        self.section["positions"].append([0, 0, 0])
        self.section["uv_layers"][0].append([0, 0])
        self.rejects("vertex count")
        self.mesh["sections"].append(copy.deepcopy(self.section))
        self.rejects("duplicate")
        self.mesh["sections"][-1]["section_index"] = 6
        self.rejects("section count")

    def test_anchor_lookup_by_section_id_and_local_index(self):
        for doc in (self.mesh, self.reference):
            other = copy.deepcopy(self.section)
            other["section_index"] = 2
            doc["sections"].insert(0, other)
        self.section["positions"][0] = [3, 4, 0]
        anchors = [{"section_index": 2, "vertex_index": 0, "tolerance": 0},
                   {"section_index": 5, "vertex_index": 0, "tolerance": 5}]
        report = validate_mesh(self.mesh, self.reference, anchors=anchors)
        self.assertTrue(report["ok"], report)
        self.assertEqual([a["displacement"] for a in report["anchors"]], [0, 5])
        anchors[1]["tolerance"] = 4.99
        self.rejects("anchors[1]", anchors=anchors)

    def test_invalid_constraints_are_blocking(self):
        self.assertFalse(validate_mesh(self.mesh, max_displacement=0)["ok"])
        for bad in (True, -1, math.inf, math.nan, "1"):
            self.rejects("max_displacement", max_displacement=bad)
            self.rejects("tolerance", anchors=[
                {"section_index": 5, "vertex_index": 2, "tolerance": bad}])
        for si, vi in ((1, 0), (5, -1), (5, 4), (5, False)):
            self.rejects("anchors[0]", anchors=[
                {"section_index": si, "vertex_index": vi, "tolerance": 0}])

    def test_malformed_document_or_reference(self):
        for bad in (False, [], {}, dict(self.mesh, sections=[None]),
                    dict(self.mesh, sections=[]), dict(self.mesh, sections="bad")):
            self.assertFalse(validate_mesh(bad)["ok"])
            self.assertFalse(validate_mesh(self.mesh, bad)["ok"])


if __name__ == "__main__":
    unittest.main()
