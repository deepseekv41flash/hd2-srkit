"""Run real CPU renders and .blend round trips with SRKIT_TEST_BLENDER=1."""

import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from srkit.blender_bridge import export_blend, preview, read_blend
from srkit.errors import CodecError


def sample():
    return {
        "format": "srkit/mesh-v1", "file_id": "123", "mesh_index": 1,
        "source_sha256": "ab" * 32, "extra": {"value": 3},
        "sections": [
            {"section_index": 0, "material_slot_id": 0xFFFFFFFF,
             "positions": [[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0], [0, 0, 2]],
             "triangles": [[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4], [0, 3, 2], [0, 2, 1]],
             "uv_layers": [[[0, 0], [1, 0], [1, 1], [0, 1], [0.5, 0.5]]]},
            {"section_index": 2, "material_slot_id": 12,
             "positions": [[1, 0, 0], [2, 0, 0], [2, 0, 2]],
             "triangles": [[0, 1, 2]], "uv_layers": []},
        ],
    }


class BlenderGuards(unittest.TestCase):
    def test_invalid_input_and_missing_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(CodecError, "size"):
                preview(sample(), root, size=0)
            with self.assertRaisesRegex(CodecError, "requires"):
                export_blend(sample(), root / "wrong.json")
            with self.assertRaisesRegex(CodecError, "executable not found"):
                export_blend(sample(), root / "model.blend", blender=root / "missing-blender")
            self.assertEqual(list(root.iterdir()), [])

    def test_no_clobber(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model, image = root / "saved.blend", root / "back.png"
            for path in (model, image):
                path.write_bytes(b"existing")
            with self.assertRaisesRegex(CodecError, "already exists"):
                export_blend(sample(), model)
            with self.assertRaisesRegex(CodecError, "already exists"):
                preview(sample(), root)
            self.assertEqual(model.read_bytes(), b"existing")
            self.assertEqual(image.read_bytes(), b"existing")
            self.assertEqual(len(list(root.iterdir())), 2)


@unittest.skipUnless(os.environ.get("SRKIT_TEST_BLENDER") == "1", "set SRKIT_TEST_BLENDER=1")
class BlenderIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="srkit real blender ")
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name)
        cls.source = cls.root / "model.blend"
        export_blend(sample(), cls.source)
        # Save each variant in a single process to keep test startup overhead low.
        script = cls.root / "edit.py"
        script.write_text("""
import bpy
from pathlib import Path

def save(name):
    path = Path(__file__).with_name(name + ".blend")
    bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True)

obj = bpy.data.objects["mesh1_section0"]
mesh = obj.data
obj.location.x += 3
mesh.vertices[0].co.z += 0.25
layer = mesh.uv_layers[0]
for loop in mesh.loops:
    if loop.vertex_index == 4:
        layer.uv[loop.index].vector.x = 0.75
save("edited")
layer.uv[0].vector.y = 0.125
save("seam")
layer.uv[0].vector.y = 0
modifier = obj.modifiers.new("Subdivision", "SUBSURF")
save("modifier")
obj.modifiers.remove(modifier)
mesh.materials.append(bpy.data.materials.new("Unsupported"))
mesh.polygons[0].material_index = 1
save("material")
mesh.materials.pop(index=1)
extra = obj.copy()
bpy.context.scene.collection.objects.link(extra)
save("extra")
bpy.data.objects.remove(extra, do_unlink=True)
mesh.polygons[0].flip()
save("topology")
""", encoding="utf-8")
        exe = shutil.which(os.environ.get("SRKIT_BLENDER") or "blender")
        subprocess.run([exe, "--background", "--factory-startup", "--disable-autoexec",
                        str(cls.source), "--python-exit-code", "1", "--python", str(script)],
                       check=True, timeout=120, stdout=subprocess.PIPE)

    def test_roundtrip(self):
        self.assertEqual(read_blend(self.source), sample())
        doc = sample()
        section = doc["sections"][0]
        for vertex in section["positions"]:
            vertex[0] += 3
        section["positions"][0][2] += 0.25
        section["uv_layers"][0][4][0] = 0.75
        self.assertEqual(read_blend(self.root / "edited.blend"), doc)

    def test_unsupported_edits_fail(self):
        for name, error in (("seam", "split UVs"), ("modifier", "modifiers"),
                            ("material", "material assignment"), ("extra", "duplicated"),
                            ("topology", "topology")):
            with self.subTest(name=name), self.assertRaisesRegex(CodecError, error):
                read_blend(self.root / f"{name}.blend")

    def test_render(self):
        result = preview(sample(), self.root / "renders", size=128)
        self.assertEqual(len(result["views"]), 7)
        self.assertEqual(result["center"], [0.5, 0, 1])
        for view, path in zip(result["views"], result["files"]):
            self.assertEqual(Path(path).name, f"{view}.png")
            data = Path(path).read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack_from(">II", data, 16), (128, 128))


if __name__ == "__main__":
    unittest.main()
