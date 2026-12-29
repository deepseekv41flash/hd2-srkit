"""Optional integration tests for edited topology, UV seams and template mapping."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from srkit.blender_bridge import export_blend, read_blend, read_rebuild
from srkit.errors import CodecError
from srkit.geometry import validate_mesh


def sample():
    return {
        "format": "srkit/mesh-v1", "file_id": "432", "mesh_index": 0,
        "source_sha256": "9c" * 32,
        "sections": [
            {"section_index": 0, "material_slot_id": 1,
             "positions": [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]],
             "triangles": [[2, 3, 0], [0, 1, 2]],
             "uv_layers": [[[0, 0], [1, 0], [1, 1], [0, 1]],
                           [[0, 0], [1, 0], [1, 1], [0, 1]]]},
            {"section_index": 1, "material_slot_id": 2,
             "positions": [[0, 0, 1], [1, 0, 1], [1, 1, 1]],
             "triangles": [[0, 1, 2]], "uv_layers": []},
        ],
    }


class BlenderRebuildGuards(unittest.TestCase):
    def test_reject_non_blend(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "mesh.json"
            fake.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(CodecError, "requires a .blend"):
                read_rebuild(fake, sample())


@unittest.skipUnless(os.environ.get("SRKIT_TEST_BLENDER") == "1", "set SRKIT_TEST_BLENDER=1")
class BlenderRebuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="srkit rebuild ")
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        source = cls.root / "source.blend"
        export_blend(sample(), source)
        script = cls.root / "edit.py"
        script.write_text("""
import bpy
from pathlib import Path

def save(name):
    path = Path(__file__).with_name(name + ".blend")
    bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True)

def replace(obj, positions, templates, *, with_uv=False):
    mesh = bpy.data.meshes.new("edited")
    mesh.from_pydata(positions, [], [list(range(len(positions)))])
    mesh.update()
    mesh.materials.append(obj.data.materials[0])
    obj.data = mesh
    ids = mesh.attributes.new("srkit_vertex_index", "INT", "POINT")
    ids.data.foreach_set("value", templates)
    if with_uv:
        for i in range(2):
            layer = mesh.uv_layers.new(name=f"UV_{i}", do_init=False)
            layer.uv.foreach_set("vector", [0, 0, 1, 0, 0, 1])

a = bpy.data.objects["mesh0_section0"]
b = bpy.data.objects["mesh0_section1"]
a.data.uv_layers[1].uv[3].vector.x = 0.25
save("seam")
replace(a, [(0,0,0),(1,0,0),(0,1,0)], [0,1,3], with_uv=True)
a.location.z = 2
replace(b, [(0,0,1),(2,0,1),(3,1,1),(1,2,1),(0,1,1)], [0,1,1,2,0])
save("changed")
ids = b.data.attributes["srkit_vertex_index"]
ids.data[4].value = 3
save("invalid")
b.data.attributes.remove(ids)
save("missing")
""", encoding="utf-8")
        exe = shutil.which(os.environ.get("SRKIT_BLENDER") or "blender")
        subprocess.run([exe, "--background", "--factory-startup", "--disable-autoexec",
                        str(source), "--python-exit-code", "1", "--python", str(script)],
                       check=True, timeout=120, stdout=subprocess.PIPE)

    def test_unchanged_keeps_vertex_order(self):
        reference = sample()
        rebuilt = read_rebuild(self.root / "source.blend", reference)
        for section in rebuilt["sections"]:
            self.assertEqual(section.pop("template_indices"), list(range(len(section["positions"]))))
        self.assertEqual(rebuilt, sample())
        self.assertEqual(reference, sample())

    def test_second_uv_layer_seam(self):
        path = self.root / "seam.blend"
        section = read_rebuild(path, sample())["sections"][0]
        self.assertEqual(section["template_indices"], [0, 1, 2, 3, 0])
        self.assertEqual(section["triangles"], [[2, 3, 0], [4, 1, 2]])
        self.assertEqual(section["positions"][4], section["positions"][0])
        self.assertEqual(section["uv_layers"][0][4], [0, 0])
        self.assertEqual(section["uv_layers"][1][4], [0.25, 0])
        with self.assertRaisesRegex(CodecError, "split UVs"):
            read_blend(path)

    def test_remove_vertices_and_triangulate_ngon(self):
        path = self.root / "changed.blend"
        edited = read_rebuild(path, sample())
        self.assertTrue(validate_mesh(edited)["ok"])
        a, b = edited["sections"]
        self.assertEqual(a["positions"], [[0, 0, 2], [1, 0, 2], [0, 1, 2]])
        self.assertEqual(a["template_indices"], [0, 1, 3])
        self.assertEqual(len(a["triangles"]), 1)
        self.assertEqual(len(b["triangles"]), 3)
        self.assertEqual(b["template_indices"], [0, 1, 1, 2, 0])
        self.assertEqual(b["uv_layers"], [])
        with self.assertRaisesRegex(CodecError, "vertex order or count changed"):
            read_blend(path)

    def test_reference_and_template_guards(self):
        source = self.root / "changed.blend"
        stale = sample()
        stale["source_sha256"] = "f" * 64
        incorrect_faces = sample()
        incorrect_faces["sections"][1]["triangles"][0].reverse()
        for reference in [stale, incorrect_faces]:
            with self.assertRaisesRegex(CodecError, "source fingerprint"):
                read_rebuild(source, reference)
        for name in ("missing", "invalid"):
            with self.subTest(name=name), self.assertRaisesRegex(CodecError, "srkit_vertex_index"):
                read_rebuild(self.root / f"{name}.blend", sample())


if __name__ == "__main__":
    unittest.main()
