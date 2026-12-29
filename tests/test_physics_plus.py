"""Static collision projections, dimension overlays and joint clone guardrails."""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from make_physics_demo import fixture, write_fixture, physics_toc
from make_sample import PACKAGE_NAME
from srkit import CodecError, Repository
from srkit.physics_clone import _check_inventory
from srkit.physics_references import animation_references, read_materials
from srkit.physics_resize import resize
from srkit.physics_scene import IDENTITY, shape_graphs, project_colliders
from srkit.resources.physics import parse_physics
from srkit.util.ids import TYPE_UNIT, TYPE_PHYSICS, TYPE_STATE_MACHINE, TYPE_BONES
from test_physics_shape import FILE_ID, fixture as baked, TransplantTests as _Fixture
from test_workspace_edits import run_cli

_allow_synthetic = _Fixture.allow_synthetic_templates
del _Fixture


class PlusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.r = write_fixture(self.root, fixture())
        self.p = self.r/"physics_0000000000001002"
        self.u = self.r/"unit_0000000000001002"

    def cli(self, *args, bad=False):
        code, stdout, stderr = run_cli("physics", args[0], self.p, *args[1:], "--json")
        self.assertEqual(code, int(bad), (stdout[:300], stderr))
        return json.loads(stdout)

    def test_scene_and_failed_inputs(self):
        scene = self.cli("colliders", "--unit", self.u)
        self.assertEqual(scene["counts"]["kinds"], dict(box=1, capsule=1, sphere=1))
        self.assertEqual(self.cli("shapes", "--body", 1)["graphs"][0]["roots"][0]["tree"]["kind"], "capsule")
        self.cli("colliders", "--unit", self.u, "--lod", 8, bad=True)
        self.cli("shapes", "--body", -1, bad=True)
        self.cli("vehicle", bad=True)
        self.cli("preview", "--unit", self.u, "--body", 0, "-o", self.root/"never.png", bad=True)
        self.assertFalse((self.root/"never.png").exists())

    def test_nested_instance_order_lod_and_ambiguous_material(self):
        toc = physics_toc()
        layout = parse_physics(toc, 0x1002)
        graph = shape_graphs(toc, layout, body=2)[0]
        node_hash = int(graph["node_hash"], 16)
        world = [0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 10, 0, 0, 1]
        tree = dict(file_id="4098", node_count=1, matrix_consistent=True,
                    nodes=[dict(name_hash=node_hash, index=0, matrix=world)])
        leaf = graph["roots"][0]["tree"]
        local = list(IDENTITY)
        local[12:15] = [2, 3, 0]
        compound = dict(kind="compound", children=[dict(index=0, shape=leaf, matrix=local)])
        graph["roots"][0]["tree"] = dict(kind="lod", children=[
            dict(index=0, slots=[0, 3], shape=compound, matrix=IDENTITY)])
        graph["rows"].extend([dict(graph["rows"][0], index=i, matrix=local) for i in (1, 2)])
        scene = project_colliders(layout, [graph], tree, lod=3)
        instance, = scene["instances"]
        self.assertEqual(instance["matrix"][12:15], [7, 2, 0])
        self.assertEqual(instance["bounds"]["min"], [6.5, 1.5, -0.5])
        self.assertIsNone(instance["r_index"])
        self.assertIsNone(instance["material_hash"])
        self.assertEqual(len(project_colliders(layout, [graph], tree, lod=2)["skipped"]), 1)
        tree["nodes"][0]["name_hash"] = 0
        self.assertFalse(project_colliders(layout, [graph], tree)["instances"])

    def test_clone_with_and_without_included_dependencies(self):
        for include in (False, True):
            out = self.root/f"out-{include}"
            cmd = ["pack", "--unit", self.u, "--name", PACKAGE_NAME, "-o", out, "--clone-key", "test-kit"]
            if include:
                cmd += ["--bones", self.r/"bones_0000000000001004",
                        "--state-machine", self.r/"state_machine_0000000000001006"]
            plan = self.cli(*cmd)
            fid = int(plan["clone"]["file_id"])
            self.assertNotEqual(fid, 0x1002)
            self.cli(*cmd, "--apply", "--expect-plan", "0"*64, bad=True)
            self.assertFalse(out.exists())
            self.cli(*cmd, "--apply", "--expect-plan", plan["plan_sha256"])
            pkg = Repository.open(out).load_package(PACKAGE_NAME)
            self.assertEqual({r.file_id for r in pkg.entries}, {fid})
            header = pkg.entry(fid, TYPE_UNIT).toc_data
            self.assertEqual(struct.unpack_from("<Q", header, 8)[0], fid if include else 0x1004)
            self.assertEqual(struct.unpack_from("<Q", header, 32)[0], fid if include else 0x1006)
            if include:
                for kind in (TYPE_BONES, TYPE_STATE_MACHINE):
                    self.assertIsNotNone(pkg.entry(fid, kind))
            data = pkg.entry(fid, TYPE_PHYSICS).toc_data
            self.assertEqual(data[0x48:], physics_toc()[0x48:])
            self.assertEqual(parse_physics(data, fid)["file_id"], str(fid))
            with self.assertRaisesRegex(CodecError, "collision"):
                _check_inventory(out, fid)
        with patch("srkit.physics_clone.murmur32_hash", return_value=0x1004):
            self.cli("pack", "--unit", self.u, "--name", PACKAGE_NAME, "-o", self.root/"blocked",
                     "--clone-key", "collision", bad=True)

    def test_resize_and_limits(self):
        for kind in ("sphere", "capsule"):
            toc = baked(kind)
            _allow_synthetic(self, toc)
            layout = parse_physics(toc, FILE_ID)
            args = dict(body=0, child=0, radius=0.3)
            if kind == "capsule":
                args["length"] = 1.2
            result, report = resize(toc, layout, **args)
            self.assertEqual(len(result), len(toc))
            self.assertGreater(report["changed_bytes"], 0)
            view = parse_physics(result, FILE_ID)
            primitive = view["bodies"][0]["children"][0]["shape"]
            self.assertAlmostEqual(primitive["radius"], 0.3)
            if kind == "capsule":
                self.assertAlmostEqual(primitive["a"][2], 0.6)
            self.assertEqual(view["bodies"][1], layout["bodies"][1])
            for invalid in (None, -1, 0, 0.25, 3, float("nan"), True):
                with self.assertRaises(CodecError):
                    resize(toc, layout, body=0, child=0, radius=invalid)

    def test_opaque_state_machine_and_bad_materials(self):
        for blob in (b"", bytes(80), b"xyz"*256):
            with self.assertRaises(CodecError):
                animation_references(blob)
            with self.assertRaises(CodecError):
                read_materials(blob)
        sm = self.r/"state_machine_0000000000001006"
        (sm/"toc.bin").write_bytes(b"fake")
        self.cli("pack", "--unit", self.u, "--name", PACKAGE_NAME, "-o", self.root/"out",
                 "--state-machine", sm, bad=True)

    @unittest.skipUnless(os.environ.get("SRKIT_P2_HANDOFF"), "requires community handoff")
    def test_real_cage_projection_and_metal(self):
        root = Path(os.environ["SRKIT_P2_HANDOFF"])/"samples"
        p = root/"frv"/"0_cc21c7ffd3ebefb9.newphys"
        call = ("physics", "colliders", p, "--unit", p.with_suffix(".unit"), "--body", 40,
                "--materials", root/"global_havok.bin", "--json")
        self.assertEqual(run_cli(*call)[0], 1)
        code, output, _ = run_cli(*call, "--unit-id", "0xCC21C7FFD3EBEFB9")
        self.assertEqual(code, 0)
        scene = json.loads(output)
        self.assertEqual(scene["counts"]["instances"], 8)
        self.assertEqual(scene["counts"]["unassigned_rows"], 2)
        self.assertEqual(scene["instances"][1]["material"]["name"], "metal")
        self.assertEqual(scene["instances"][1]["filter_hash"], "0xF2760503")
        self.assertEqual(scene["instances"][1]["node_index"], 8)
        self.assertEqual([round(x, 5) for x in scene["instances"][0]["bounds"]["min"]], [-.934, 1.436, .851])
        self.assertEqual([round(x, 5) for x in scene["instances"][7]["bounds"]["max"]], [.794, 2.534, .8665])
