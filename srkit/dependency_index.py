"""Collect typed HD2 resource references from package TOCs or editable workspaces.

No pixel or mesh buffers are needed. FileIDs are decimal strings throughout,
including in SQLite, so values above 2**63-1 stay exact.
"""
from __future__ import annotations

import json
import sqlite3
import struct
from collections import Counter
from pathlib import Path

from .container.package import Package
from .container.repo import Repository
from .container.unit_refs import _unit_slot_ranges
from .errors import FormatError, SrkitError
from .resources.unit import UnitHeader, NEW_UNIT_VERSION, OLD_UNIT_VERSION
from .util.ids import type_name

VERSION = "srkit/dependencies-v1"
KINDS = ("unit", "material", "texture", "bones", "state_machine", "geometry_group")
HEADER = (("bones_ref", "bones"), ("geometry_group_ref", "geometry_group"),
          ("state_machine_ref", "state_machine"), ("unk_ref1", "unknown"),
          ("unk_ref2", "unknown"))
SCAN_ERRORS = (SrkitError, KeyError, TypeError, ValueError, AttributeError, OSError,
               OverflowError, IndexError, struct.error)


def _id(value, bits=64):
    if (type(value) not in (str, int) or not str(value).isascii()
            or not str(value).isdecimal() or int(value) >= 1 << bits):
        raise FormatError(f"invalid uint{bits} {value!r}")
    return int(value)


def _table(blob, start, count):
    if start + 12 * count > len(blob):
        raise FormatError("truncated reference table")
    ids = start + 4 * count
    for i in range(count):
        slot, = struct.unpack_from("<I", blob, start + i * 4)
        fid, = struct.unpack_from("<Q", blob, ids + i * 8)
        yield slot, fid


def _materials(entries, users, issues):
    bindings = Counter()
    for slot, fid in entries:
        if fid:
            bindings[slot] += 1
        yield "material", fid, "material", slot, users.get(slot, [])
    for slot, sections in users.items():
        if bindings[slot] != 1:
            issues.append((slot, bindings[slot], json.dumps(sections, separators=(",", ":"))))


def _binary_links(kind, blob, issues):
    if kind == "material":
        if len(blob) < 136:
            raise FormatError("short material header")
        parent, = struct.unpack_from("<Q", blob, 24)
        yield "material_template", parent, "parent_material_id", None, None
        count, = struct.unpack_from("<I", blob, 64)
        for slot, fid in _table(blob, 136, count):
            yield "texture", fid, "texture", slot, None
    elif kind == "unit":
        header = UnitHeader.parse(blob)
        # Check section, table and variable-length array bounds before iteration.
        _unit_slot_ranges(blob)
        for key, target in HEADER:
            yield target, getattr(header, key), key, None, None
        users = {}
        base = header.mesh_info_offset
        if base:
            count, = struct.unpack_from("<I", blob, base)
            for i in range(count):
                rel, = struct.unpack_from("<I", blob, base + 4 + 4*i)
                mesh = base + rel
                lod, = struct.unpack_from("<i", blob, mesh + 56)
                slots, _, n, offset = struct.unpack_from("<II8xII", blob, mesh + 104)
                for j in range(n):
                    pos, = struct.unpack_from("<I", blob, mesh + offset + j*24)
                    if pos >= slots:
                        raise FormatError(f"mesh {i} section {j}: invalid material index {pos}")
                    slot, = struct.unpack_from("<I", blob, mesh + 128 + 4*pos)
                    users.setdefault(slot, []).append((i, j, lod))
        base = header.materials_offset
        entries = ()
        if base:
            count, = struct.unpack_from("<I", blob, base)
            entries = _table(blob, base + 4, count)
        yield from _materials(entries, users, issues)


def _workspace_links(kind, data, path, issues):
    if kind not in ("unit", "material"):
        return
    if data["format"] == "srkit/raw":
        toc = path.with_name("toc.bin")
        if toc.is_symlink():
            raise FormatError("unexpected symlink for raw TOC")
        yield from _binary_links(kind, toc.read_bytes(), issues)
    elif data["format"] != "srkit/" + kind:
        raise FormatError(f"expected srkit/{kind}")
    elif kind == "material":
        yield "material_template", _id(data["parent_material_id"]), "parent_material_id", None, None
        for item in data["textures"]:
            yield "texture", _id(item["id"]), "texture", _id(item["unknown"], 32), None
    else:
        if data["version"] not in (OLD_UNIT_VERSION, NEW_UNIT_VERSION):
            raise FormatError(f"unsupported unit version {data['version']}")
        for key, target in HEADER:
            yield target, _id(data["header"].get(key, 0)), key, None, None
        users = {}
        for i, mesh in enumerate(data["meshes"]):
            lod = mesh["lod_index"]
            if type(lod) is not int or not -(1 << 31) <= lod < 1 << 31:
                raise FormatError(f"mesh {i}: invalid int32 lod_index {lod!r}")
            for j, sec in enumerate(mesh["sections"]):
                slot = mesh["material_slot_ids"][_id(sec["material_index"], 32)]
                users.setdefault(_id(slot, 32), []).append((i, j, lod))
        entries = ((_id(item["slot_id"], 32), _id(item["material_id"]))
                   for item in data["materials"])
        yield from _materials(entries, users, issues)


def _child(folder, name):
    path = (folder / name).resolve()
    if not path.is_relative_to(folder) or path == folder:
        raise FormatError(f"path outside workspace: {name!r}")
    return path


def _read(path):
    if path.is_symlink():
        raise FormatError(f"unexpected symlink: {path}")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _package_dirs(path, packages):
    if (path / "manifest.json").is_file():
        manifest = _read(path / "manifest.json")
        if manifest.get("format") != "srkit/workspace":
            raise FormatError("expected srkit workspace manifest")
        for package in manifest["packages"]:
            if not packages or package["name"] in packages:
                yield _child(path, package["directory"]), package["name"]
    else:
        yield path, None


class Builder:
    def __init__(self, db):
        self.db = db
        self.scope = []
        self.failures = []
        self.failure_count = 0
        self.packages = 0
        self.seen = set()
        self.archives = set()
        self.db.executescript("""
            CREATE TABLE metadata (report TEXT);
            CREATE TABLE packages (key INTEGER PRIMARY KEY, source TEXT, name TEXT);
            CREATE TABLE objects (key INTEGER PRIMARY KEY, pkg INTEGER, kind TEXT, fid TEXT);
            CREATE TABLE links (owner INTEGER, kind TEXT, fid TEXT, field TEXT, slot INTEGER, uses TEXT);
            CREATE TABLE issues (owner INTEGER, slot INTEGER, bindings INTEGER, uses TEXT);
        """)

    def _record_error(self, where, exc):
        self.failure_count += 1
        if len(self.failures) < 25:
            self.failures.append(f"{where}: {exc}")

    def _package(self, path, name):
        self.packages += 1
        return self.db.execute("INSERT INTO packages VALUES(NULL,?,?)",
                               (str(path), name)).lastrowid

    def _add(self, pkg, kind, fid, reader, *args):
        issues = []
        links = reader(kind, *args, issues)
        rows = [(target, str(key), field, slot,
                 json.dumps(uses, separators=(",", ":")) if uses is not None else None)
                for target, key, field, slot, uses in links if key]
        owner = self.db.execute("INSERT INTO objects VALUES(NULL,?,?,?)",
                                (pkg, kind, str(fid))).lastrowid
        if issues:
            self.db.executemany("INSERT INTO issues VALUES(?,?,?,?)",
                                ((owner, *row) for row in issues))
        if rows:
            self.db.executemany("INSERT INTO links VALUES(?,?,?,?,?,?)",
                                ((owner, *row) for row in rows))

    def _archive(self, path, packages):
        repo = Repository.open(path)
        available = repo.package_names()
        if not available:
            raise FormatError(f"no packages found under {path}")
        if packages and not set(packages).issubset(available):
            raise FormatError(f"unknown packages: {sorted(set(packages).difference(available))}")
        root = Path(repo.root).resolve()
        for name in dict.fromkeys(packages or available):
            identity = repo.kind, root, name
            if identity in self.archives:
                continue
            self.archives.add(identity)
            try:
                toc = repo.raw_streams(name, include_companions=False)[0]
                items = Package.parse(toc, name=name, load_blobs=False)
            except SCAN_ERRORS as exc:
                self._record_error(name, exc)
                continue
            pkg = self._package(path, name)
            for item in items.entries:
                kind = type_name(item.type_id)
                if kind not in KINDS:
                    continue
                try:
                    start = item.toc_data_offset
                    end = start + item.declared_toc_size
                    if end > len(toc):
                        raise FormatError("entry extends past TOC")
                    blob = memoryview(toc)[start:end]
                    self._add(pkg, kind, item.file_id, _binary_links, blob)
                except SCAN_ERRORS as exc:
                    self._record_error(f"{name}/{kind}_{item.file_id:016X}", exc)

    def _folder(self, folder, name, paths):
        pkg = None
        for path, entry in paths:
            try:
                if path in self.seen:
                    continue
                if pkg is None:
                    pkg = self._package(folder, name)
                data = _read(path)
                fid, tid = _id(data["file_id"]), _id(data["type_id"])
                if entry and (fid, tid) != (_id(entry["file_id"]), _id(entry["type_id"])):
                    raise FormatError("package entry and resource.json identity differ")
                self.seen.add(path)
                kind = type_name(tid)
                if kind in KINDS:
                    self._add(pkg, kind, fid, _workspace_links, data, path)
            except SCAN_ERRORS as exc:
                self._record_error(str(path), exc)

    def scan(self, path, packages=None):
        path = Path(path).resolve(strict=True)
        if path.is_file() and path.name in ("resource.json", "manifest.json", "package.json"):
            path = path.parent
        requested = None
        if (path / "resource.json").is_file():
            requested = path / "resource.json"
            path = path.parent
        # An unpacked package's entry list is authoritative, even when a
        # backup folder is located next to the resources being edited.
        if path.name == "resources" and (path.parent / "package.json").is_file():
            path = path.parent
        self.scope.append({"path": str(path), "packages": packages or "all"})
        # Retail data has its own manifest.json next to bundles.nxa.
        if (path / "bundles.nxa").is_file():
            self._archive(path, packages)
        elif (path / "manifest.json").is_file() or (path / "package.json").is_file():
            selected = set()
            for folder, expected in _package_dirs(path, packages):
                metadata = _read(folder / "package.json")
                name = metadata["name"]
                if expected is not None and expected != name:
                    raise FormatError(f"{folder}: package name differs from manifest")
                if metadata.get("format") != "srkit/package":
                    raise FormatError(f"{folder}: not an srkit package")
                if not packages or name in packages:
                    selected.add(name)
                    self._folder(folder, name, (
                        (_child(folder, e["resource_dir"]) / "resource.json", e)
                        for e in metadata["entries"]))
            if packages and set(packages) - selected:
                raise FormatError(f"packages not in workspace: {sorted(set(packages)-selected)}")
        elif path.is_dir() and (path.name == "resources" or any(path.glob("*/resource.json"))):
            if packages:
                raise FormatError("--package needs an archive or workspace root")
            paths = sorted(_child(path, p) for p in path.glob("*/resource.json")
                           if not p.parent.is_symlink() and not p.is_symlink())
            if not paths:
                raise FormatError(f"no resource.json files under {path}")
            self._folder(path, path.parent.name, ((p, None) for p in paths))
        else:
            self._archive(path, packages)
        if requested is not None and requested not in self.seen:
            raise FormatError(f"requested resource is invalid or unlisted: {requested}")

    def finish(self):
        db = self.db
        db.executescript("""
            CREATE INDEX forward ON links(owner);
            CREATE INDEX reverse ON links(kind, fid);
            CREATE INDEX lookup ON objects(kind, fid);
            CREATE INDEX issue_owner ON issues(owner);
        """)
        info = dict(format=VERSION, sources=self.scope, packages=self.packages,
                    definitions=dict(db.execute("SELECT kind,COUNT(*) FROM objects GROUP BY kind")),
                    links=db.execute("SELECT COUNT(*) FROM links").fetchone()[0],
                    slot_issues=db.execute("SELECT COUNT(*) FROM issues").fetchone()[0],
                    failed=self.failure_count, errors=self.failures)
        db.execute("INSERT INTO metadata VALUES(?)", (json.dumps(info),))
        db.commit()
        return info


def build(db: sqlite3.Connection, source, packages=None, include=()):
    builder = Builder(db)
    builder.scan(source, packages)
    seen = {Path(source).resolve()}
    for path in include:
        path = Path(path).resolve()
        if path not in seen:
            builder.scan(path)
            seen.add(path)
    return builder.finish()
