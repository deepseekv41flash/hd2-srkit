"""Deterministic nonzero FileIDs for isolated material and texture variants."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from .dependency_index import KINDS, VERSION
from .errors import FormatError, SrkitError
from .util.hashing import murmur64_hash


_TYPES = ("material", "texture")


def _valid_id(value):
    if type(value) is not int or not 0 < value < 1 << 64:
        raise FormatError(f"expected a nonzero uint64 FileID, got {value!r}")
    return value


def _number(text):
    # parse_resource_id also accepts friendly names. Never hash a mistyped ID.
    if not re.fullmatch(r"(?:0[xX][0-9A-Fa-f]{1,16}|[0-9]{1,20})", text):
        raise FormatError(f"expected a decimal or 0x-prefixed FileID, got {text!r}")
    return _valid_id(int(text, 16 if text[:2].lower() == "0x" else 10))


def _snapshot_id(value):
    # SQLite stores FileIDs as text to retain the full unsigned range.
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise FormatError("invalid FileID in dependency index")
    number = int(value)
    if number >= 1 << 64:
        raise FormatError("out-of-range FileID in dependency index")
    return number


class IdPool:
    """Check all known numeric IDs, even when an existing type differs.

    Counts for external dependency checks are typed and include only actual
    definitions. References without definitions still prevent allocating an ID.
    """
    def __init__(self, reserved=(), indexes=()):
        self._reserved = {_valid_id(fid) for fid in reserved}
        self._allocated = set()
        self._definitions = Counter()
        self._indexed = set()
        self.scope = {"reserved_count": len(self._reserved), "indexes": []}
        seen = set()
        for item in indexes:
            try:
                path = Path(item).resolve(strict=True)
                if path in seen:
                    continue
                seen.add(path)
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                    db.execute("PRAGMA trusted_schema=OFF")
                    db.execute("PRAGMA query_only=ON")
                    db.execute("BEGIN")
                    info = self._read_index(db)
                self.scope["indexes"].append({"path": str(path), **info})
            except (sqlite3.Error, OSError, RuntimeError, ValueError, TypeError, KeyError,
                    RecursionError, SrkitError) as exc:
                raise FormatError(f"invalid dependency index {item}: {exc}") from exc

    def _read_index(self, db):
        rows = db.execute("SELECT report FROM metadata LIMIT 2").fetchall()
        if len(rows) != 1:
            raise FormatError("expected a single scan report")
        report = json.loads(rows[0][0])
        if not isinstance(report, dict) or report.get("format") != VERSION:
            raise FormatError("unsupported dependency index format")
        if type(report.get("failed")) is not int or report["failed"] != 0 or report.get("errors"):
            raise FormatError("incomplete dependency scan, rebuild the index")
        if not isinstance(report.get("sources"), list) or not report["sources"]:
            raise FormatError("missing scan scope")
        packages = db.execute("SELECT COUNT(*) FROM packages").fetchone()[0]
        counts = Counter()
        for kind, fid, count in db.execute(
                "SELECT kind, fid, COUNT(*) FROM objects GROUP BY kind, fid"):
            if kind not in KINDS:
                raise FormatError("unsupported resource type in index")
            value = _snapshot_id(fid)
            self._indexed.add(value)
            self._definitions[kind, value] += count
            counts[kind] += count
        links = 0
        for fid, count in db.execute("SELECT fid, COUNT(*) FROM links GROUP BY fid"):
            self._indexed.add(_snapshot_id(fid))
            links += count
        if (packages != report.get("packages") or dict(counts) != report.get("definitions")
                or links != report.get("links")):
            raise FormatError("row counts differ from scan report, rebuild the index")
        return dict(sources=report["sources"], packages=packages, definitions=dict(counts),
                    links=links)

    def definition_count(self, kind: str, fid: int) -> int:
        return self._definitions[kind, _valid_id(fid)]

    def allocate(self, kind: str, key: str, explicit: int | None = None) -> int:
        """Return a new ID. A collision never silently changes a reproducible build."""
        if kind not in _TYPES:
            raise FormatError("new FileIDs support only material and texture")
        if not isinstance(key, str) or not key.strip() or "\0" in key:
            raise FormatError("expected a nonempty variant key without NUL")
        try:
            candidate = (murmur64_hash(f"srkit/variant/v1/{kind}/{key}")
                         if explicit is None else explicit)
        except UnicodeError as exc:
            raise FormatError("variant key must be encodable as UTF-8") from exc
        fid = _valid_id(candidate)
        for ids, reason in ((self._reserved, "reserved"), (self._allocated, "already allocated"),
                            (self._indexed, "defined or referenced in a dependency index")):
            if fid in ids:
                raise FormatError(f"FileID collision 0x{fid:016X} ({reason}), choose another key or ID")
        self._allocated.add(fid)
        return fid


def _run(args):
    try:
        pool = IdPool((_number(x) for x in args.reserve), args.index)
        explicit = _number(args.id) if args.id is not None else None
        fid = pool.allocate(args.type, args.key, explicit)
        result = dict(ok=True, type=args.type, key=args.key, id=f"0x{fid:016X}",
                      file_id=str(fid), explicit=explicit is not None, scope=pool.scope,
                      warnings=[] if args.index else ["No index supplied. Only --reserve was checked."])
    except SrkitError as error:
        result = dict(ok=False, errors=[str(error)])
    print(json.dumps(result, indent=None if args.json else 2))
    return 0 if result["ok"] else 2


def register_new_id(actions):
    cmd = actions.add_parser("new-id", help="generate or check a material or texture FileID")
    cmd.add_argument("--type", choices=_TYPES, required=True)
    cmd.add_argument("--key", required=True, help="stable project-specific key, case sensitive")
    cmd.add_argument("--id", help="check an explicit decimal or 0x FileID instead of hashing")
    cmd.add_argument("--reserve", action="append", default=[], help="exclude a FileID (repeatable)")
    cmd.add_argument("--index", action="append", default=[], help="resource index snapshot (repeatable)")
    cmd.add_argument("--json", action="store_true", help="emit compact JSON")
    cmd.set_defaults(func=_run)
