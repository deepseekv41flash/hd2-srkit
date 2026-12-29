"""Check repeatable HD2 FileIDs against local scope and read-only snapshots."""
import argparse
from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from make_mesh_sample import PACKAGE_NAME, sample_package
from srkit.dependency_index import build
from srkit.errors import SrkitError
from srkit.variant_ids import IdPool, register_new_id


KEY = "demo/amber/v1"
MATERIAL = 0x65AD6E6CAAF6CDDC
TEXTURE = 0x8D52DE122F0F9E46


class VariantIds(unittest.TestCase):
    def index(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        toc = root / PACKAGE_NAME
        toc.write_bytes(sample_package().to_bytes()[0])
        index = root / "索引 #1.sqlite"
        with closing(sqlite3.connect(index)) as db:
            report = build(db, toc)
            self.assertEqual(report["failed"], 0)
        return index

    def invoke(self, *args, status=0):
        parser = argparse.ArgumentParser()
        register_new_id(parser.add_subparsers())
        obj = parser.parse_args(["new-id", "--type", "texture", "--key", KEY, "--json",
                                 *map(str, args)])
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(obj.func(obj), status)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["ok"], status == 0)
        return result

    def test_stable_distinct_ids(self):
        pool = IdPool()
        self.assertEqual(pool.allocate("material", KEY), MATERIAL)
        self.assertEqual(pool.allocate("texture", KEY), TEXTURE)
        self.assertEqual(IdPool().allocate("material", KEY), MATERIAL)
        self.assertNotEqual(pool.allocate("material", KEY.upper()), MATERIAL)
        self.assertEqual(pool.allocate("texture", KEY, 2**64 - 1), 2**64 - 1)
        self.assertEqual(IdPool().allocate("texture", "新材质/蓝"),
                         IdPool().allocate("texture", "新材质/蓝"))

    def test_never_alias_another_allocation_or_reservation(self):
        pool = IdPool(reserved=[MATERIAL, MATERIAL])
        self.assertEqual(pool.scope["reserved_count"], 1)
        with self.assertRaisesRegex(SrkitError, "collision"):
            pool.allocate("material", KEY)
        with self.assertRaisesRegex(SrkitError, "reserved"):
            pool.allocate("texture", KEY, MATERIAL)
        pool.allocate("texture", KEY)
        with self.assertRaisesRegex(SrkitError, "allocated"):
            pool.allocate("material", "something-else", TEXTURE)
        with self.assertRaisesRegex(SrkitError, "allocated"):
            pool.allocate("texture", KEY)
        self.assertEqual(pool.definition_count("texture", TEXTURE), 0)

    def test_invalid_inputs(self):
        for value in [True, False, 0, -10, 1 << 64, "32", 2.5]:
            with self.subTest(value=value):
                with self.assertRaises(SrkitError):
                    IdPool([value])
                with self.assertRaises(SrkitError):
                    IdPool().allocate("texture", KEY, value)
        for key in ("", "  ", "\0name", None, "\ud800"):
            with self.assertRaises(SrkitError):
                IdPool().allocate("texture", key)
        with self.assertRaises(SrkitError):
            IdPool().allocate("unit", KEY)
        with patch("srkit.variant_ids.murmur64_hash", return_value=0), self.assertRaises(SrkitError):
            IdPool().allocate("texture", KEY)

    def test_readonly_definition_and_reference_checks(self):
        index = self.index()
        before = index.read_bytes()
        pool = IdPool(indexes=[index, index.resolve(), str(index)])
        self.assertEqual(len(pool.scope["indexes"]), 1)
        self.assertEqual(pool.definition_count("material", 0x1003), 1)
        self.assertEqual(pool.definition_count("texture", 0x1003), 0)
        # This texture is referenced by a material but absent from the package.
        self.assertEqual(pool.definition_count("texture", 0xABCDEF0123456789), 0)
        for fid in (0x1003, 0x1002, 0xABCDEF0123456789):
            with self.assertRaisesRegex(SrkitError, "collision"):
                pool.allocate("texture", KEY, explicit=fid)
        self.assertEqual(index.read_bytes(), before)

    def test_aggregate_different_snapshots(self):
        index = self.index()
        other = index.with_name("second.sqlite")
        shutil.copyfile(index, other)
        with closing(sqlite3.connect(other)) as db:
            db.execute("UPDATE objects SET fid=? WHERE kind='texture'", (str(TEXTURE),))
            db.commit()
        pool = IdPool(indexes=[index, other])
        self.assertEqual(pool.definition_count("material", 0x1003), 2)
        self.assertEqual(pool.definition_count("texture", TEXTURE), 1)
        with self.assertRaisesRegex(SrkitError, "collision"):
            pool.allocate("texture", KEY)

    def test_refuse_broken_or_incomplete_indexes(self):
        index = self.index()
        missing = index.with_name("missing.sqlite")
        with self.assertRaises(SrkitError):
            IdPool(indexes=[missing])
        self.assertFalse(missing.exists())
        with closing(sqlite3.connect(index)) as db:
            report = json.loads(db.execute("SELECT report FROM metadata").fetchone()[0])
            for change in (dict(failed=1), dict(format="other"), dict(links=999)):
                db.execute("UPDATE metadata SET report=?", (json.dumps(report | change),))
                db.commit()
                with self.assertRaises(SrkitError):
                    IdPool(indexes=[index])
            db.execute("UPDATE metadata SET report=?", (json.dumps(report),))
            db.execute("UPDATE links SET fid='-1'")
            db.commit()
            with self.assertRaises(SrkitError):
                IdPool(indexes=[index])
        index.write_bytes(b"not a database")
        with self.assertRaises(SrkitError):
            IdPool(indexes=[index])

    def test_command(self):
        generated = self.invoke()
        self.assertEqual(generated["id"], f"0x{TEXTURE:016X}")
        self.assertEqual(generated["file_id"], str(TEXTURE))
        self.assertTrue(generated["warnings"])
        index = self.index()
        checked = self.invoke("--index", index, "--id", hex(TEXTURE), "--reserve", 5)
        self.assertTrue(checked["explicit"])
        self.assertEqual(checked["scope"]["reserved_count"], 1)
        self.assertFalse(checked["warnings"])
        self.invoke("--reserve", 5, "--reserve", TEXTURE, status=2)
        self.invoke("--index", index, "--id", "0x1003", status=2)
        for value in ("0", "0xnope", "example", str(2**64)):
            self.invoke("--id", value, status=2)
