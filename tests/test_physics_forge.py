"""Geometry, guarded template replay, relocation and optional community fixtures."""

import json
import math
import os
from pathlib import Path
import struct
import tempfile
import unittest

from srkit.errors import CodecError
from srkit.physics_forge import _hull, _planes, _vector, forge, load_recipe
from srkit.resources.havok_shapes import read_shape_tree
from srkit.resources.physics import parse_physics


class ForgeTests(unittest.TestCase):
    def test_box_and_taper(self):
        vertices, planes, volume = _planes({"size": [2, 4, 6]})
        _hull(vertices, planes)
        self.assertEqual(vertices[0], (.994, 1.994, 2.994))
        self.assertEqual(vertices[-1], (-.994, -1.994, -2.994))
        self.assertEqual(volume, 48)
        # Scale the rectangle by 1/2 at the top. Slanting leaves volume unchanged.
        tilted = dict(size=[2, 4, 6], top_size=[1, 2], top_offset=[1, -1])
        vertices, planes, volume = _planes(tilted)
        self.assertEqual(volume, 28)
        self.assertGreater(vertices[0][0]+vertices[1][0], 0)
        self.assertLess(vertices[0][1]+vertices[2][1], 0)
        _hull(vertices, planes)
        with self.assertRaisesRegex(CodecError, "inconsistent"):
            _hull(vertices[::-1], planes)

    def test_invalid_geometry(self):
        for component in (-65, 65, True, math.inf, math.nan, None, "1"):
            with self.subTest(component=component), self.assertRaises(CodecError):
                _vector([component, 1, 2], 3)
        for size in ([0, 1, 2], [-1, 1, 2], [.012, 1, 2], [1, 2], None):
            with self.subTest(size=size), self.assertRaises(CodecError):
                _planes({"size": size})
        with self.assertRaisesRegex(CodecError, "degenerate"):
            points, planes, _ = _planes(dict(size=[.02, .02, .02], top_offset=[1, 1]))
            _hull(points, planes)

    def test_strict_json_and_profile(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "recipe.json"
            (root / "fake.newphys").write_bytes(b"unsupported")
            for raw in ('{"body":1,"body":2,"parts":[]}', '[]', '{"parts":[],"body":1,"extra":2}',
                        '{"body":"append","template":"fake.newphys","parts":[]}',
                        '{"body":"append","template":"other.txt","parts":[]}',
                        '{"body":"append","template":"//host/example.newphys","parts":[]}',
                        '{"body":"append","blocks":"no","parts":[]}'):
                path.write_text(raw)
                with self.subTest(raw=raw), self.assertRaises(CodecError):
                    load_recipe(path)
            path.write_text('{"body":40,"parts":[{}]}')
            payload = load_recipe(path)
            self.assertEqual(payload, {"body": 40, "parts": [{}]})
            with self.assertRaisesRegex(CodecError, "matching cage template"):
                forge(b"", {"file_id": str(0xCC21C7FFD3EBEFB9)}, payload)
            with self.assertRaisesRegex(CodecError, "unsupported vehicle"):
                forge(b"", {"file_id": "123"}, payload)


@unittest.skipUnless(os.getenv("SRKIT_P2_HANDOFF"), "requires local HD2 P2 reference data")
class ForgeSamples(unittest.TestCase):
    def setUp(self):
        self.data = Path(os.environ["SRKIT_P2_HANDOFF"]) / "samples" / "frv"
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "recipe.json"

    def recipe(self, key):
        path = self.data / (key+".newphys")
        self.path.write_text(json.dumps(dict(template=str(path.resolve()), body="append", parts=[])))
        return load_recipe(self.path)

    def test_rebuild_reshape_and_replay(self):
        for key, index, shift in (("0_cc21c7ffd3ebefb9", 40, 0), ("1_9b2140378640432e", 45, 10848),
                                  ("2_2d85bfe3d8717fe5", 39, 11328)):
            with self.subTest(key=key):
                stock = (self.data / (key+".phys")).read_bytes()
                reference = (self.data / (key+".newphys")).read_bytes()
                fid = int(key[2:], 16)
                stock_layout = parse_physics(stock, fid)
                recipe = self.recipe(key)
                self.assertEqual(set(recipe), {"body", "parts", "blocks"})
                result, report = forge(stock, stock_layout, recipe)
                self.assertEqual(result, reference)
                self.assertEqual(report["body"], index)
                self.assertEqual(report["chassis"]["nmod_delta"], shift)
                recipe["parts"] = [
                    dict(index=0, center=[0, 1.8, 0.1], size=[1.7, 1.1, .04]),
                    dict(index=5, center=[0, 1.25, 1], size=[1.6, .2, .35],
                         top_size=[1.6, .1], top_offset=[0, -.04]),
                ]
                edited, report = forge(stock, stock_layout, json.loads(json.dumps(recipe)))
                layout = parse_physics(reference, fid)
                altered, _ = forge(reference, layout, dict(body=index, parts=recipe["parts"]))
                self.assertEqual(edited, altered)
                actor = layout["bodies"][-1]
                self.assertEqual(edited[:actor["offset"]], reference[:actor["offset"]])
                self.assertEqual(edited[actor["end"]:], reference[actor["end"]:])
                self.assertEqual(len(edited), len(reference))
                tag = actor["children"][-1]["sh"]["tagfile"]
                begin, end = tag["offset"], tag["offset"]+tag["size"]
                old = read_shape_tree(reference, begin, end)
                new = read_shape_tree(edited, begin, end)
                for i, child in enumerate(new["children"]):
                    if i not in (0, 5):
                        self.assertEqual(child, old["children"][i])
                floor = new["children"][0]
                self.assertAlmostEqual(floor["matrix"][13], 1.8)
                self.assertAlmostEqual(floor["shape"]["vertices"][0][2], .014)
                self.assertEqual(len(floor["shape"]["triangles"]), 12)
                self.assertAlmostEqual(report["parts"][0]["volume"], .0748)
                # Independently read lane data from the pinned 4-node tree.
                data = next(x["offset"]+8 for x in tag["sections"] if x["name"] == "DATA")
                for leaf in (data+1184+256, data+1184+384):
                    for lane, child_index in enumerate(struct.unpack_from("<4I", edited, leaf+96)):
                        if child_index not in (0, 5):
                            continue
                        part = report["parts"][int(child_index == 5)]
                        for axis in range(3):
                            for side in (0, 1):
                                at = leaf+32*axis+16*side+4*lane
                                self.assertAlmostEqual(struct.unpack_from("<f", edited, at)[0],
                                                       part["bounds"][side][axis], places=5)

    def test_wrong_profile_and_bad_edits(self):
        key = "0_cc21c7ffd3ebefb9"
        fid = int(key[2:], 16)
        recipe = self.recipe(key)
        stock = (self.data / (key+".phys")).read_bytes()
        layout = parse_physics(stock, fid)
        for forged in (self.recipe("1_9b2140378640432e"), dict(recipe, blocks="!"*len(recipe["blocks"])),
                       dict(recipe, blocks="A"+recipe["blocks"][1:])):
            with self.assertRaises(CodecError):
                forge(stock, layout, forged)
        ref = (self.data / (key+".newphys")).read_bytes()
        view = parse_physics(ref, fid)
        part = dict(index=0, center=[0, 1.8, .1], size=[1.7, 1.1, .04])
        for recipe in (dict(body=0, parts=[part]), dict(body=40, parts=[]),
                       dict(body=40, parts=[part, part]), dict(body=40, parts=[dict(part, index=8)]),
                       dict(body=40, parts=[dict(part, index=True)]),
                       dict(body=40, parts=[dict(part, offset=8)])):
            with self.subTest(recipe=recipe), self.assertRaises(CodecError):
                forge(ref, view, recipe)
