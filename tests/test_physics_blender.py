"""Synthetic read-only Physics views. Set SRKIT_TEST_BLENDER=1 to exercise Blender."""

import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from srkit.errors import CodecError
from srkit.physics_blender import _prepare, export_physics


def sample():
    # The root rotates +90 degrees around Z. Local (2, 1, 3) becomes (9, 2, 3).
    rotation = [0, 1, 0, -1, 0, 0, 0, 0, 1]
    nodes = []
    for i, name in enumerate((11, 22, 33, 33)):
        nodes.append(dict(index=i, name_hash=str(name), name_hash_hex=f"0x{name:08X}",
                          parent_index=0 if i else None, meshes=[2] if i == 1 else [],
                          position=[2, 1, 3] if i else [10, 0, 0],
                          rotation=[1, 0, 0, 0, 1, 0, 0, 0, 1] if i else rotation,
                          scale=[1, 1, 1],
                          matrix=[0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0] +
                                 ([9, 2, 3, 1] if i else [10, 0, 0, 1])))
    tree = dict(file_id="321", nodes=nodes, node_count=4, matrix_consistent=True)
    shapes = [
        dict(kind="sphere", center=[1, 2, 1], radius=0.5),
        dict(kind="capsule", a=[0, 0, 0], b=[0, 2, 0], radius=0.25),
        dict(kind="box", center=[0, 0, 0], convex_radius=0.05,
             vertices=[[-1 if i & 1 else 1, -2 if i & 2 else 2, -3 if i & 4 else 3]
                       for i in range(8)]),
        dict(kind="compound"),
    ]
    children = [dict(index=i, offset=192+144*i, node_hash=f"0x{h:08X}", shape=shapes[i])
                for i, h in enumerate((22, 33, 0, 44))]
    layout = dict(file_id="321", bodies=[dict(index=0, offset=112, node_hash="0x0000000B",
                                             children=children)])
    mesh = dict(format="srkit/mesh-v1", file_id="321", source_sha256="ab"*32, mesh_index=2,
                sections=[dict(section_index=0, material_slot_id=0, uv_layers=[],
                               positions=[[0, 0, 0], [1, 0, 0], [0, 1, 0]], triangles=[[0, 1, 2]])])
    return layout, tree, mesh


def overlay_sample():
    layout, tree, mesh = sample()
    shapes = [r["shape"] for r in layout["bodies"][0]["children"][:3]]
    tetra = dict(kind="convex", vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]],
                 triangles=[[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]])
    shapes.extend((tetra, dict(tetra, triangles=[])))
    # A sheared matrix already contains all ancestor transformations.
    m = [0, 1, 0, 0, -2, 0, 0, 0, 0.5, 0, 1, 0, 9, 2, 3, 1]
    instances = [dict(kind=s["kind"], shape=s, matrix=m.copy(), node_index=1,
                      b_index=0, r_index=None, path=f"body0/child{i}") for i, s in enumerate(shapes)]
    colliders = dict(file_id="321", instances=instances, warnings=["test warning"],
                     skipped=[dict(b_index=0, path="body0/child5", reason="unsupported")])
    return layout, tree, mesh, colliders


class PhysicsViewTests(unittest.TestCase):
    def test_model_overlay_preserves_source_and_skips(self):
        args = overlay_sample()
        before = deepcopy(args)
        info = _prepare(*args)["summary"]
        self.assertEqual(info["collider_count"], 5)
        self.assertEqual(info["collider_kinds"], dict(box=1, sphere=1, capsule=1, convex=2))
        self.assertEqual(info["point_cloud_count"], 1)
        self.assertEqual(info["colliders"]["skipped"][0]["reason"], "unsupported")
        self.assertIn("test warning", info["warnings"])
        self.assertNotIn("shapes", info)
        self.assertEqual(args, before)
        self.assertEqual(_prepare(*args[:3], {"instances": []})["summary"]["collider_count"], 0)

    def test_model_overlay_rejects_invalid_geometry(self):
        layout, tree, mesh, report = overlay_sample()
        with self.assertRaisesRegex(CodecError, "FileIDs"):
            _prepare(layout, tree, mesh, dict(report, file_id="123"))
        for index, change, reason in ((0, {"radius": float("nan")}, "sphere"),
                                      (1, {"b": [0, 1]}, "capsule"),
                                      (2, {"vertices": []}, "vertices"),
                                      (3, {"triangles": [[0, 1, 4]]}, "triangle"),
                                      (3, {"triangles": [[0, 1, 1]]}, "triangle")):
            bad = deepcopy(report)
            bad["instances"][index]["shape"].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(CodecError, reason):
                _prepare(layout, tree, mesh, bad)
        report["instances"][0]["matrix"][3] = 1
        with self.assertRaisesRegex(CodecError, "affine"):
            _prepare(layout, tree, mesh, report)

    def test_unique_matches_and_independent_shapes(self):
        layout, tree, mesh = sample()
        before = deepcopy((layout, tree, mesh))
        job = _prepare(layout, tree, mesh)
        info = job["summary"]
        self.assertEqual(info["counts"], dict(unique=2, missing=1, zero=1, ambiguous=1))
        self.assertEqual(info["mesh_node"], 1)
        self.assertEqual([n["index"] for n in job["nodes"]], [0, 1])
        self.assertEqual([r["node_index"] for r in info["references"]], [0, 1, None, None, None])
        self.assertEqual(info["references"][1]["world_position"], [9, 2, 3])
        self.assertNotIn("world_position", info["references"][2])
        self.assertEqual(info["shape_count"], 3)
        self.assertEqual([s["primitive"]["kind"] for s in info["shapes"]], ["sphere", "capsule", "box"])
        self.assertEqual((layout, tree, mesh), before)

    def test_no_matches(self):
        layout, tree, _ = sample()
        layout["bodies"][0].update(node_hash="0x00000000", children=[])
        job = _prepare(layout, tree, None)
        self.assertEqual(job["nodes"], [])
        self.assertEqual(job["summary"]["shapes"], [])
        self.assertIsNone(job["summary"]["mesh_index"])

    def test_reject_mismatched_or_partial_sources(self):
        layout, tree, mesh = sample()
        for modified_tree, modified_mesh, error in (
            (dict(tree, file_id="222"), mesh, "FileIDs"),
            (tree, dict(mesh, file_id="222"), "FileIDs"),
            (dict(tree, nodes=tree["nodes"][:3]), mesh, "unfiltered"),
            (dict(tree, matrix_consistent=False), None, "consistent"),
            (tree, dict(mesh, mesh_index=1), "one Unit node"),
            (tree, dict(mesh, sections=[]), "sections"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(CodecError, error):
                _prepare(layout, modified_tree, modified_mesh)

    def test_output_guards(self):
        layout, tree, _ = sample()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "view.png"
            with self.assertRaisesRegex(CodecError, "requires"):
                export_physics(layout, tree, target.with_suffix(".json"))
            with self.assertRaisesRegex(CodecError, "executable not found"):
                export_physics(layout, tree, target, blender=Path(tmp) / "missing")

            def broken_worker(job, folder, blender, *, worker_name):
                (folder / "physics.png").write_bytes(b"partial image")
                return {}

            with patch("srkit.physics_blender._run", broken_worker):
                with self.assertRaisesRegex(CodecError, "Invalid Blender output"):
                    export_physics(layout, tree, target)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            target.write_bytes(b"original")
            with self.assertRaisesRegex(CodecError, "already exists"):
                export_physics(layout, tree, target)
            self.assertEqual(target.read_bytes(), b"original")


@unittest.skipUnless(os.environ.get("SRKIT_TEST_BLENDER") == "1", "set SRKIT_TEST_BLENDER=1")
class PhysicsViewIntegration(unittest.TestCase):
    def test_collider_model_geometry(self):
        layout, tree, mesh, report = overlay_sample()
        with tempfile.TemporaryDirectory(prefix="srkit colliders ") as tmp:
            scene = Path(tmp) / "scene.blend"
            result = export_physics(layout, tree, scene, geometry=mesh, colliders=report)
            self.assertEqual(result["collider_count"], 5)
            checks = Path(tmp) / "check.py"
            checks.write_text("""
import bpy, json
from mathutils import Vector
info = json.loads(bpy.data.texts["srkit_physics.json"].as_string())
assert info["collider_count"] == 5 and len(info["colliders"]["skipped"]) == 1
objects = {o["collider_index"]: o for o in bpy.data.objects if "collider_index" in o}
assert len(objects) == 5
assert all(o.parent is None and o.display_type == "WIRE" for o in objects.values())
assert (objects[0].location - Vector((5.5, 3, 4))).length < 1e-5
assert (objects[1].location - Vector((7, 2, 3))).length < 1e-5
box = objects[2]
assert (box.matrix_world @ box.data.vertices[0].co - Vector((6.5, 3, 6))).length < 1e-5
hull = objects[3]
assert (hull.matrix_world @ hull.data.vertices[3].co - Vector((9.5, 2, 4))).length < 1e-5
assert len(hull.data.polygons) == 4 and len(objects[4].data.polygons) == 0
assert "r_index" not in hull and hull["path"] == "body0/child3"
""", encoding="utf-8")
            blender = shutil.which(os.environ.get("SRKIT_BLENDER") or "blender")
            proc = subprocess.run([blender, "--background", "--factory-startup", "--disable-autoexec",
                                   str(scene), "--python-exit-code", "1", "--python", str(checks)],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
            self.assertEqual(proc.returncode, 0, proc.stdout.decode("utf-8", "replace"))
            image = Path(tmp) / "overlay.png"
            result = export_physics(layout, tree, image, geometry=mesh, colliders=report)
            self.assertTrue(result["ok"])
            self.assertEqual(struct.unpack_from(">II", image.read_bytes(), 16), (1600, 960))

    def test_scene_and_png(self):
        layout, tree, mesh = sample()
        layout["bodies"][0]["children"][3]["shape"] = dict(
            kind="capsule", a=[2, 3, 4], b=[2, 3, 4], radius=0.6)
        with tempfile.TemporaryDirectory(prefix="srkit physics ") as tmp:
            scene = Path(tmp) / "scene.blend"
            result = export_physics(layout, tree, scene, geometry=mesh)
            self.assertEqual(result["node_count"], 2)
            checks = Path(tmp) / "check.py"
            checks.write_text("""
import bpy, json
from mathutils import Vector

info = json.loads(bpy.data.texts["srkit_physics.json"].as_string())
assert info["shape_count"] == 4
markers = [o for o in bpy.data.objects if o.get("status")]
assert len(markers) == 2
child = next(o for o in markers if o["kind"] == "R")
assert child.parent["node_index"] == 1 and child.parent.parent["node_index"] == 0
assert (child.matrix_world.translation - Vector((9, 2, 3))).length < 1e-5
mesh = bpy.data.objects["Mesh 2 / section 0"]
assert (mesh.matrix_world @ mesh.data.vertices[1].co - Vector((9, 3, 3))).length < 1e-5
shapes = {o.name.split()[0]: o for o in bpy.data.objects if o.get("sh_local")}
assert len(shapes) == 4 and all(o.parent is None for o in shapes.values())
assert all(o.users_collection[0].hide_render for o in shapes.values())
assert tuple(shapes["B0.R0"].location) == (1, 2, 1)
assert (shapes["B0.R1"].dimensions - Vector((0.5, 2.5, 0.5))).length < 1e-5
assert tuple(shapes["B0.R2"].dimensions) == (2, 4, 6)
assert (shapes["B0.R3"].dimensions - Vector((1.2, 1.2, 1.2))).length < 1e-5
""", encoding="utf-8")
            blender = shutil.which(os.environ.get("SRKIT_BLENDER") or "blender")
            proc = subprocess.run([blender, "--background", "--factory-startup", "--disable-autoexec",
                                   str(scene), "--python-exit-code", "1", "--python", str(checks)],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
            self.assertEqual(proc.returncode, 0, proc.stdout.decode("utf-8", "replace"))
            image = Path(tmp) / "view.png"
            result = export_physics(layout, tree, image)
            self.assertTrue(result["ok"])
            self.assertIsNone(result["mesh_index"])
            self.assertEqual(struct.unpack_from(">II", image.read_bytes(), 16), (1600, 960))
