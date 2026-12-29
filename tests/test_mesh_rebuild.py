"""Topology edits through the CLI, with independent byte- and package-level checks."""

import json
import struct
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from make_mesh_sample import sample_package
from make_sample import PACKAGE_NAME, build_package
from test_unit_views import two_stream_unit
from test_workspace_edits import run_cli

from srkit import Repository, workspace
from srkit.errors import ValidationError
from srkit.mesh_io import WorkspaceMesh
from srkit.mesh_rebuild import _check_faces, rebuild_meshes
from srkit.rebuild_buffers import _compact, _pack_indices, rebuild_gpu
from srkit.unit_tools import _replace
from srkit.util.ids import TYPE_UNIT


def split(doc):
    s = doc["sections"][0]
    a, b, c = s["triangles"][0]
    n = len(s["positions"])
    for arr in [s["positions"], *s["uv_layers"]]:
        arr.append([sum(v)/3 for v in zip(arr[a], arr[b], arr[c])])
    s["triangles"][:1] = [[a, b, n], [b, c, n], [c, a, n]]
    s["template_indices"] = [*range(n), a]
    return doc


class RebuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws = self.root / "ws"
        self.rel = Path(PACKAGE_NAME) / "resources" / "unit_0000000000001002"
        self.unit = self.ws / self.rel
        self.gpu = self.unit / "gpu.bin"
        self.meta = self.unit / "resource.json"

    def load(self, kind="single"):
        package = sample_package() if kind == "case" else build_package()
        entry = package.entries_of_type(TYPE_UNIT)[0]
        if kind == "double":
            other = two_stream_unit()
            entry.set_data(bytes(other.toc_data), bytes(other.gpu_data))
            start = struct.unpack_from("<I", entry.toc_data, 0x5C)[0]
            table = start + struct.unpack_from("<I", entry.toc_data, start+8)[0]
            second_vb = struct.unpack_from("<I", entry.toc_data, table + 416)[0]
            for i in (0, 3):
                struct.pack_into("<f", entry.gpu_data, second_vb + (i+2)*24 + 4, 1)
        if kind != "case":
            for i, v in enumerate(((0.,0.,0.),(1.,0.,0.),(0.,1.,0.))):
                struct.pack_into("<3f", entry.gpu_data, i * 24, *v)
            struct.pack_into("<I", entry.gpu_data, 12, 0xFEED1234)
        source = self.root / "source"
        source.mkdir()
        for suffix, data in zip(("", ".gpu_resources", ".stream"), package.to_bytes()):
            if data:
                (source / (PACKAGE_NAME + suffix)).write_bytes(data)
        workspace.unpack(source, self.ws, decode_vertices=True)
        self.original = self.meta.read_bytes(), self.gpu.read_bytes()
        return self.doc()

    def doc(self, i=0):
        return WorkspaceMesh.open(self.unit, i).document

    def command(self, doc, *opts, ok=True):
        path = self.root / "change.json"
        path.write_text(json.dumps(doc))
        rc, out, err = run_cli("mesh", "rebuild", self.unit, path, "--mesh",
                               doc["mesh_index"], "--json", *opts)
        self.assertEqual(rc, 0 if ok else 1, out + err)
        self.assertEqual(json.loads(out)["ok"], ok)
        return json.loads(out)

    def unchanged(self):
        self.assertEqual(self.original, (self.meta.read_bytes(), self.gpu.read_bytes()))

    def verify(self):
        packed = self.root / "packed"
        self.assertTrue(workspace.pack(self.ws, packed)["ok"])
        entry = Repository.open(packed).load_entry(PACKAGE_NAME, 0x1002, TYPE_UNIT)
        mesh = WorkspaceMesh.open(self.unit, 0)
        self.assertEqual(mesh.blobs, (entry.toc_data, entry.gpu_data, entry.stream_data))
        workspace.unpack(packed, self.root / "again", decode_vertices=True)
        self.assertEqual(WorkspaceMesh.open(self.root / "again" / self.rel, 0).document, mesh.document)

    def test_grow_preview_apply_stale_and_pack(self):
        doc = split(self.load())
        preview = self.command(doc)
        self.assertEqual(preview["mode"], "relocate")
        self.assertEqual(preview["meshes"][0]["after"]["triangles"], 3)
        self.assertFalse(list(self.unit.glob("*.bak")))
        self.command(doc, "--apply", "--expect-plan", "bad", ok=False)
        self.unchanged()
        report = self.command(doc, "--apply", "--expect-plan", preview["plan_sha256"])
        self.assertTrue(report["applied"])
        for name, data in zip(("resource.json", "gpu.bin"), self.original):
            self.assertEqual(Path(report["backups"][name]).read_bytes(), data)
        ir = json.loads(self.meta.read_bytes())
        stream = ir["streams"][0]
        self.assertEqual((stream["num_vertices"], stream["index_buffer"]["num_indices"]), (4, 9))
        self.assertEqual(ir["gpu_size"], len(self.gpu.read_bytes()))
        self.assertEqual(struct.unpack_from("<I", self.gpu.read_bytes(), 84)[0], 0xFEED1234)
        self.assertEqual(self.doc()["sections"][0]["triangles"], doc["sections"][0]["triangles"])
        self.assertIn("source_sha256", str(self.command(doc, "--apply", ok=False)))
        self.verify()

    def test_no_change_is_lossless(self):
        doc = self.load("case")
        result = self.command(doc, "--apply")
        self.assertFalse(result["changed"] or result["applied"])
        self.unchanged()

    def test_mapping_export_never_overwrites_or_applies(self):
        doc = split(self.load())
        target = self.root / "saved.json"
        result = self.command(doc, "--save-document", target)
        self.assertEqual(json.loads(target.read_bytes()), doc)
        self.assertEqual(result["meshes"][0]["templates"][0]["using_template_zero"], 2)
        self.command(doc, "--save-document", target, ok=False)
        self.command(doc, "--save-document", self.root / "another.json", "--apply", ok=False)
        self.unchanged()

    def test_attribute_only_does_not_relocate(self):
        doc = self.load()
        doc["sections"][0]["positions"][2][1] = 2.
        plan = self.command(doc, "--apply")
        self.assertEqual(plan["mode"], "in_place")
        expected = bytearray(self.original[1])
        struct.pack_into("<f", expected, 52, 2.)
        self.assertEqual(self.gpu.read_bytes(), expected)
        self.assertEqual(plan["blobs"]["toc"]["sha256_before"], plan["blobs"]["toc"]["sha256_after"])

    def test_shrink_and_promote(self):
        doc = self.load("case")
        s = doc["sections"][0]
        orig = s["triangles"][0]
        for arr in [s["positions"], *s["uv_layers"]]:
            arr[:] = [arr[i] for i in orig]
        s.update(triangles=[[0,1,2]], template_indices=orig)
        result = self.command(doc, "--index-width", 32, "--apply")
        stream = json.loads(self.meta.read_bytes())["streams"][0]
        self.assertEqual(stream["index_buffer"]["index_size"], 4)
        self.assertLess(result["meshes"][0]["after"]["vertices"], result["meshes"][0]["before"]["vertices"])
        reread = self.doc()["sections"]
        self.assertEqual(reread[1:], doc["sections"][1:])
        self.assertEqual(reread[0]["triangles"], [[0,1,2]])
        self.verify()

    def test_second_stream_gap_and_untouched_first_mesh(self):
        first = self.load("double")
        second = split(self.doc(1))
        self.command(second, "--apply")
        self.assertEqual(self.doc()["sections"], first["sections"])
        stream = json.loads(self.meta.read_bytes())["streams"][1]
        self.assertEqual(stream["vertex_buffer"]["offset"] % 16, 0)
        self.assertEqual(struct.unpack_from("<I", self.gpu.read_bytes(),
                                            stream["index_buffer"]["offset"])[0], 0xFFFFFFFF)
        self.assertEqual(self.doc(1)["sections"][1], second["sections"][1])
        self.verify()

    def test_batch_source_mismatch_does_not_apply_first(self):
        first = split(self.load("double"))
        second = split(self.doc(1))
        second["source_sha256"] = "f"*64
        extra = self.root / "second.json"
        extra.write_text(json.dumps(second))
        self.command(first, "--also", 1, extra, "--apply", ok=False)
        self.unchanged()
        extra.write_text(json.dumps(split(self.doc(1))))
        self.assertEqual(len(self.command(first, "--also", 1, extra, "--apply")["meshes"]), 2)
        self.verify()

    def test_malformed_mapping_slot_uv_and_geometry_fail_closed(self):
        doc = split(self.load())
        for field, value in (("template_indices", [0,1,2,False]), ("template_indices", [0,1,2,3]),
                             ("template_indices", []), ("uv_layers", []), ("material_slot_id", 0),
                             ("section_index", 1), ("bad_field", 0), ("weights", []),
                             ("triangles", [[0,1,2]]), ("triangles", [[0,1,2],[3,2,1],[2,1,0]])):
            with self.subTest(field=field):
                bad = deepcopy(doc)
                bad["sections"][0][field] = value
                self.command(bad, "--apply", ok=False)
        self.command(doc, "--max-displacement", 0, "--apply", ok=False)
        self.command(doc, "--also", 0, self.root / "change.json", ok=False)
        self.unchanged()

    def test_quantized_collapse(self):
        doc = split(self.load())
        doc["sections"][0]["positions"][3] = [1e-50, 1e-50, 0]
        self.assertIn("degenerate", str(self.command(doc, "--apply", ok=False)))
        self.unchanged()

    def test_duplicating_an_existing_degenerate_face_is_rejected(self):
        original = dict(positions=[[0,0,0],[1,0,0],[2,0,0]], triangles=[[0,1,2]])
        doubled = dict(positions=original["positions"]*2, triangles=[[0,1,2],[3,4,5]])
        with self.assertRaisesRegex(ValidationError, "degenerate triangle"):
            _check_faces(doubled, original, [0,1,2,0,1,2])

    def test_legacy_numeric_strings(self):
        self.load()
        ir = json.loads(self.meta.read_bytes())
        ir["meshes"][0]["stream_index"] = "0"
        ir["streams"][0]["vertex_stride"] = "24"
        self.meta.write_text(json.dumps(ir))
        doc = self.doc()
        doc["sections"][0]["positions"][1][0] = 2
        self.assertEqual(self.command(doc, "--apply")["mode"], "in_place")

    def test_rollback_metadata_failure(self):
        doc = split(self.load())
        def write(path, old, new):
            if path == self.meta:
                raise OSError("injected failure")
            return _replace(path, old, new)
        with patch("srkit.mesh_rebuild._replace", side_effect=write):
            with self.assertRaisesRegex(OSError, "injected"):
                rebuild_meshes(self.unit, {0:doc}, apply=True)
        self.unchanged()

    def test_shared_overlap_and_unused_gaps(self):
        rows = [(0, dict(vertex_offset=2, num_vertices=4)), (1, dict(vertex_offset=4, num_vertices=3)),
                (0, dict(vertex_offset=8, num_vertices=2))]
        self.assertEqual(_compact(rows, {0}, "vertex", b"0123456789ab", 1), b"014567ab")
        self.assertEqual(rows[1][1]["vertex_offset"], 2)
        self.assertEqual(_pack_indices([65535], 2), b"\xff\xff")
        with self.assertRaises(ValidationError):
            _pack_indices([65536], 2)

    def test_cross_stream_overlap_refused(self):
        self.load("double")
        ir = json.loads(self.meta.read_bytes())
        ir["streams"][1]["vertex_buffer"]["offset"] = 1
        with self.assertRaisesRegex(ValidationError, "overlapping"):
            rebuild_gpu(ir, self.gpu.read_bytes(), {}, None)
        self.unchanged()
