"""Independent Physics codec, workspace overlays and same-ID packages."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from make_physics_demo import fixture, physics_toc, write_fixture
from make_sample import PACKAGE_NAME
from srkit import CodecError, NameTable, Repository, TocEntry, decode_entry, encode_entry, workspace
from srkit.physics_pack import pack_physics
from srkit.physics_tools import PhysicsResource, inspect_physics
from srkit.resources.physics import parse_physics
from srkit.util.ids import TYPE_PHYSICS
from test_workspace_edits import run_cli


def entry_for(toc):
    entry = TocEntry(file_id=0x1002, type_id=TYPE_PHYSICS)
    entry.set_data(toc, b"gpu", b"stream")
    return entry


def mass_profile(toc):
    # Never permit a test ID in the production allowlist.
    return patch("srkit.resources.physics._VEHICLES", {0x1002: (0x90, 3000, sha256(toc).hexdigest())})


class PhysicsCodecTests(unittest.TestCase):
    def test_mixed_endian_shapes_and_unlinked_tags(self):
        entry = entry_for(physics_toc(extra=True))
        decoded = decode_entry(entry, NameTable())
        ir = json.loads(json.dumps(decoded.ir, allow_nan=False))
        self.assertEqual(ir["format"], "srkit/physics")
        view = ir["layout"]
        self.assertEqual(view["counts"], dict(bodies=3, children=3, sh=3, tagfiles=4, unlinked=1))
        self.assertEqual([b["children"][0]["shape"]["kind"] for b in view["bodies"]],
                         ["box", "capsule", "sphere"])
        self.assertEqual(view["unlinked_tagfiles"][0]["root_type"], "hknpSphereShape")
        self.assertFalse(view["mass_editable"])
        masters = {p.name: p.data for p in decoded.payloads}
        self.assertEqual(encode_entry(ir, masters, entry, NameTable()), (entry.toc_data, b"gpu", b"stream"))
        for key in masters:
            with self.subTest(key=key), self.assertRaises(CodecError):
                encode_entry(ir, {**masters, key: b"x"}, entry, NameTable())
        for value in (dict(layout={}), dict(edits=[{"op": "raw"}]), dict(version=True), dict(extra=0)):
            with self.subTest(value=value), self.assertRaises(CodecError):
                encode_entry({**ir, **value}, masters, entry, NameTable())
        ir["layout"]["bodies"][0]["children"][0]["shape"]["center"][0] = 5
        with self.assertRaisesRegex(CodecError, "read-only"):
            encode_entry(ir, masters, entry, NameTable())

    def test_corruption_is_bounded_by_parent(self):
        toc = physics_toc()
        r = 0xC0
        sh = r + 0x90
        for offset, value in ((0x10, 10), (0x40, 44), (0x4c, 0), (0x50, len(toc)+1),
                               (0x64, 0xFFFFFFFF), (0x68, 1), (0x6C, 0x20), (0xB8, 0x10000000),
                               (0xBC, 0), (r+0x88, 0xFFFFFFF0), (r+0x8C, 0), (sh, 0),
                               (sh+8, 0x21), (sh+12, 12), (sh+32, 0), (sh+36, 0)):
            buf = bytearray(toc)
            struct.pack_into("<I", buf, offset, value)
            with self.subTest(offset=offset), self.assertRaises(CodecError):
                parse_physics(buf, 0x1002)
        for stop in (0, 8, 32, 64, 0x68, r, sh+33, len(toc)-1):
            with self.assertRaises(CodecError):
                parse_physics(toc[:stop], 0x1002)

    def test_empty_and_unknown_records(self):
        for data in (b"", b"unknown"):
            raw = decode_entry(entry_for(data), NameTable())
            self.assertEqual(raw.ir["format"], "srkit/raw")
        buf = bytearray(physics_toc()[:0x68])
        for pos, value in ((0x10, len(buf)), (0x50, len(buf)), (0x64, 0)):
            struct.pack_into("<I", buf, pos, value)
        self.assertEqual(parse_physics(buf, 0x1002)["bodies"], [])
        buf = bytearray(physics_toc())
        struct.pack_into("<f", buf, 0x90, float("nan"))
        self.assertIsNone(parse_physics(buf, 0x1002)["bodies"][0]["mass_candidate"])
        buf[0x94] = 0
        self.assertEqual(decode_entry(entry_for(buf), NameTable()).ir["format"], "srkit/raw")

    def test_duplicate_rows_do_not_overwrite_each_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = fixture()
            second = deepcopy(package.entries_of_type(TYPE_PHYSICS)[0])
            second.set_data(physics_toc(extra=True))
            package.entries.append(second)
            resources = write_fixture(root, package)
            files = sorted(resources.glob("physics_*/toc.bin"))
            self.assertEqual([p.read_bytes() for p in files], [physics_toc(), physics_toc(extra=True)])
            with self.assertRaisesRegex(CodecError, "ambiguous"):
                pack_physics(files[0].parent, resources/"unit_0000000000001002", root/"out", PACKAGE_NAME)
            result = workspace.pack(root/"ws", root/"out")
            self.assertEqual(result["errors"], 0)
            entries = Repository.open(root/"out").load_package(PACKAGE_NAME).entries_of_type(TYPE_PHYSICS)
            self.assertEqual([e.toc_data for e in entries], [physics_toc(), physics_toc(extra=True)])


class PhysicsToolsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.toc = physics_toc()
        guard = mass_profile(self.toc)
        guard.start()
        self.addCleanup(guard.stop)
        self.resources = write_fixture(self.root, fixture())
        self.ph = self.resources / "physics_0000000000001002"
        self.unit = self.resources / "unit_0000000000001002"
        self.ir = self.ph / "resource.json"
        self.digest = sha256(self.toc).hexdigest()

    def cli(self, *args, fail=False):
        code, stdout, err = run_cli("physics", args[0], self.ph, *args[1:], "--json")
        self.assertEqual(code, int(fail), (stdout[:500], err))
        result = json.loads(stdout)
        self.assertEqual(result["ok"], not fail)
        return result

    def mass(self, fail=False, **options):
        opts = dict(body=0, offset="0x90", expect=3000, mass=3990, sha256=self.digest)
        apply = options.pop("apply", False)
        opts.update(options)
        args = [s for k, v in opts.items() for s in ("--"+k, v)]
        return self.cli("set-mass", *args, *(["--apply"] if apply else []), fail=fail)

    def test_mass_overlays_and_repack(self):
        original = self.ir.read_bytes()
        report = self.cli("inspect", "--unit", self.unit)
        self.assertTrue(report["can_set_mass"])
        self.assertEqual(report["links"]["counts"]["unique"], 6)
        self.assertEqual(report["toc_sha256"], self.digest)
        self.assertFalse(self.mass()["applied"])
        self.assertEqual(self.ir.read_bytes(), original)
        applied = self.mass(apply=True)
        self.assertEqual(Path(applied["backup"]).read_bytes(), original)
        self.assertEqual((self.ph/"toc.bin").read_bytes(), self.toc)
        self.mass(apply=True, fail=True)
        changed = self.toc[:0x90] + struct.pack("<f", 3990) + self.toc[0x94:]
        self.assertEqual(PhysicsResource.open(self.ph).blobs[0], changed)
        view = inspect_physics(self.ir)
        self.assertEqual(view["layout"]["bodies"][0]["mass_candidate"], 3990)
        self.assertEqual(view["toc_sha256"], applied["toc_sha256"])
        self.assertEqual(workspace.pack(self.root/"ws", self.root/"out")["errors"], 0)
        final = Repository.open(self.root/"out").load_package(PACKAGE_NAME)
        self.assertEqual(final.entry(0x1002, TYPE_PHYSICS).toc_data, changed)
        self.mass(expect=3990, mass=3000, sha256=view["toc_sha256"], apply=True)
        self.assertEqual(PhysicsResource.open(self.ph).blobs[0], self.toc)

    def test_require_guards_and_valid_floats(self):
        before = self.ir.read_bytes()
        for opts in (dict(body=1), dict(body=-1), dict(offset=4), dict(expect=0), dict(expect=3001),
                     dict(sha256="abc"), dict(mass=3000), dict(mass="nan"), dict(mass="inf"),
                     dict(mass=-1), dict(mass="1e-50"), dict(mass="1e42")):
            with self.subTest(opts=opts):
                self.mass(apply=True, fail=True, **opts)
        self.cli("transplant", "--body", 0, "--child", 0, "--donor-body", 1, "--donor-child", 0,
                 "--sha256", self.digest, "--apply", fail=True)
        self.assertEqual(self.ir.read_bytes(), before)
        self.assertFalse(list(self.ph.glob("*.bak")))
        (self.ph/"toc.bin").write_bytes(self.toc[:-1]+b"X")
        self.cli("inspect", fail=True)

    def test_joint_pack_requires_reviewed_current_plan(self):
        target = self.root/"out"
        args = ("pack", "--unit", self.unit, "--name", PACKAGE_NAME+".patch_0", "-o", target)
        self.cli(*args, "--bones", self.unit, fail=True)
        self.cli(*args, "--apply", fail=True)
        args += ("--bones", self.resources/"bones_0000000000001004",
                 "--state-machine", self.resources/"state_machine_0000000000001006")
        plan = self.cli(*args)
        self.assertEqual(len(plan["resources"]), 4)
        self.mass(apply=True)
        self.cli(*args, "--apply", "--expect-plan", plan["plan_sha256"], fail=True)
        self.assertFalse(target.exists())
        verified = self.cli(*args, "--apply", "--expect-plan", self.cli(*args)["plan_sha256"])
        self.assertTrue(verified["verified"])
        self.assertEqual(len(Repository.open(target).load_package(plan["package"]).entries), 4)
        self.cli(*args, fail=True)
