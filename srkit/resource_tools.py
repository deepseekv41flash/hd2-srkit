"""Offline dependency queries. A definition is package-local, an ID is typed."""
from __future__ import annotations

from collections import defaultdict, deque
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

from .dependency_index import KINDS, SCAN_ERRORS, VERSION, build, _read
from .errors import FormatError
from .util.ids import parse_resource_id, PARENT_MATERIALS, TYPE_UNIT


def _identity(kind, fid):
    return f"{kind}:0x{int(fid):016X}"


def _created(db, args):
    return build(db, args.source, args.package, args.include)


def _save(args):
    destination = Path(args.output).absolute()
    if os.path.lexists(destination):
        raise FormatError(f"output already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        temp = Path(folder) / "index.sqlite"
        with closing(sqlite3.connect(temp)) as db:
            report = _created(db, args)
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise FormatError("SQLite integrity check failed")
        # Publish an already closed DB, without replacing another writer's result.
        if os.name == "nt":
            temp.rename(destination)
        else:
            os.link(temp, destination)
    return {"index": str(destination), "scan": report}


def _snapshot(path):
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return stream.read(16) == b"SQLite format 3\x00"


@contextmanager
def _database(args):
    source = Path(args.source).resolve(strict=True)
    if _snapshot(source):
        if args.package or args.include:
            raise FormatError("a snapshot has fixed scope, create a new index to change it")
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            row = db.execute("SELECT report FROM metadata LIMIT 1").fetchone()
            if not row or (report := json.loads(row[0])).get("format") != VERSION:
                raise FormatError("unsupported dependency index")
            yield db, report, str(source)
    else:
        # Let SQLite spill to disk on large scans. No persistent cache by default.
        with closing(sqlite3.connect("")) as db:
            yield db, _created(db, args), None


def _node(db, kind, fid):
    result = dict(type=kind, id=f"0x{int(fid):016X}", file_id=str(fid))
    if kind in ("unknown", "material_template"):
        result.update(resolution="untyped" if kind == "unknown" else "template")
        if kind == "material_template":
            result["template_name"] = PARENT_MATERIALS.get(int(fid))
        return result
    where = " FROM objects o JOIN packages p ON p.key=o.pkg WHERE o.kind=? AND o.fid=?"
    count = db.execute("SELECT count(*)" + where, (kind, fid)).fetchone()[0]
    result.update(definition_count=count, definitions=[
        dict(definition=k, package=name, source=path)
        for k, name, path in db.execute(
            "SELECT o.key,p.name,p.source" + where + " ORDER BY o.key LIMIT 10", (kind, fid))],
        definitions_truncated=count > 10,
        resolution="not_in_scope" if not count else "resolved" if count == 1 else "ambiguous")
    return result


def _edges(db, kind, fid, reverse, limit):
    condition = "l.kind=? AND l.fid=?" if reverse else "o.kind=? AND o.fid=?"
    return db.execute("""
        SELECT o.key, p.name, p.source, o.kind, o.fid, l.kind, l.fid, l.field, l.slot, l.uses
          FROM links l JOIN objects o ON l.owner=o.key JOIN packages p ON o.pkg=p.key
         WHERE """ + condition + " ORDER BY l.rowid LIMIT ?", (kind, fid, limit))


def _query(db, kind, fid, reverse, direct, limit):
    root = _identity(kind, fid)
    issues = []
    if not reverse:
        rows = db.execute("""
            SELECT o.key,p.name,i.slot,i.bindings,i.uses FROM objects o
            JOIN issues i ON o.key=i.owner JOIN packages p ON p.key=o.pkg
            WHERE o.kind='unit' AND o.fid=? ORDER BY o.key, i.slot LIMIT ?""", (fid, limit+1))
        issues = [dict(definition=k, package=pkg, slot=slot, bindings=count,
                       sections=[dict(mesh=i, section=j, lod=lod) for i,j,lod in json.loads(uses)])
                  for k, pkg, slot, count, uses in rows]
    nodes = {root: _node(db, kind, fid)}
    edges = []
    pending = deque([(kind, fid, 1)])
    queued = {root}
    textures = defaultdict(list)
    truncated = False
    while pending and not truncated:
        kind, fid, depth = pending.popleft()
        for key, pkg, path, sk, sid, tk, tid, field, slot, uses in _edges(
                db, kind, fid, reverse, limit - len(edges) + 1):
            if len(edges) == limit:
                truncated = True
                break
            source, target = _identity(sk, sid), _identity(tk, tid)
            other, other_kind, other_id = (source, sk, sid) if reverse else (target, tk, tid)
            if other not in nodes:
                nodes[other] = _node(db, other_kind, other_id)
            edge = dict(source=source, target=target, definition=key, package=pkg,
                        location=path, field=field, slot=slot, depth=depth)
            if uses is not None:
                edge["sections"] = [dict(mesh=i, section=j, lod=lod)
                                    for i, j, lod in json.loads(uses)]
            edges.append(edge)
            if tk == "texture":
                textures[target].append((source, slot))
            if not direct and other_kind == "material" and other not in queued:
                queued.add(other)
                pending.append((other_kind, other_id, depth+1))
    return dict(root=root, direction="references" if reverse else "dependencies",
                direct=direct, truncated=truncated or len(issues) > limit, nodes=nodes, edges=edges,
                slot_issues=issues[:limit] if not reverse else None,
                unresolved=[k for k, n in nodes.items() if n["resolution"] == "not_in_scope"],
                ambiguous=[k for k, n in nodes.items() if n["resolution"] == "ambiguous"],
                shared_textures=[dict(texture=t, materials=sorted({s for s, _ in refs}),
                                      bindings=len(set(refs)))
                                 for t, refs in textures.items() if len(set(refs)) > 1])


def _target(args):
    if args.id is not None:
        fid = parse_resource_id(args.id)
    else:
        path = Path(args.source)
        if path.is_dir():
            path = path / "resource.json"
        if path.name != "resource.json" or not path.is_file():
            raise FormatError("specify --id or pass a Unit resource directory")
        data = _read(path)
        if int(data["type_id"]) != TYPE_UNIT:
            raise FormatError("expected a Unit resource for id inference")
        fid = int(data["file_id"])
    if not 0 <= fid < 1 << 64:
        raise FormatError("FileID must be uint64")
    return str(fid)


def _summarize(result):
    """Collapse identical links only. Distinct slot use and LODs stay visible."""
    groups = {}
    for edge in result["edges"]:
        pattern = (edge["source"], edge["target"], edge["field"], edge["slot"],
                   json.dumps(edge.get("sections")))
        if pattern not in groups:
            row = {key: value for key, value in edge.items()
                   if key not in ("definition", "package", "location")}
            row.update(example_package=edge["package"], occurrences=0)
            groups[pattern] = row
        groups[pattern]["occurrences"] += 1
    result["edge_instances"] = len(result["edges"])
    result["edges"] = list(groups.values())
    for node in result["nodes"].values():
        if node.get("definitions"):
            node["definitions"] = node["definitions"][:1]
            node["definitions_truncated"] = node["definition_count"] > 1


def _run(args):
    try:
        if args.action == "index":
            result = _save(args)
        else:
            if args.limit <= 0 or args.limit > 1_000_000:
                raise FormatError("--limit must be between 1 and 1000000")
            fid = _target(args)
            with _database(args) as (db, report, path):
                result = _query(db, args.type, fid, args.action == "references",
                                args.direct, args.limit)
                result.update(scan=report, index=path)
                if args.summary:
                    _summarize(result)
                if args.action == "dependencies" and result["root"] in result["unresolved"]:
                    raise FormatError(f"Unit {result['root']} not found in scope "
                                      f"({report['failed']} scan errors)")
        result["scan_complete"] = result["scan"]["failed"] == 0
        result["ok"] = result["scan_complete"] and not result.get("truncated", False)
        print(json.dumps(result, indent=None if args.json else 2, allow_nan=False))
        return 0 if result["ok"] else 1
    except SCAN_ERRORS + (sqlite3.Error,) as error:
        if args.json:
            print(json.dumps(dict(ok=False, errors=[str(error)])))
        else:
            print(f"error: {error}", file=sys.stderr)
        return 2


def register_resource_commands(sub, unit_actions):
    from .variant_ids import register_new_id
    group = sub.add_parser("resource", help="index or trace typed HD2 resource references")
    actions = group.add_subparsers(dest="action", required=True)
    register_new_id(actions)
    index = actions.add_parser("index", help="save a new SQLite dependency snapshot")
    index.add_argument("-o", "--output", required=True, help="new SQLite file")
    refs = actions.add_parser("references", help="find references, including indirect Unit owners")
    refs.add_argument("--type", choices=(*KINDS[1:], "material_template", "unknown"), required=True)
    deps = unit_actions.add_parser("dependencies", help="trace Unit slots, materials and textures")
    deps.set_defaults(type="unit")
    for command in (index, refs, deps):
        command.add_argument("source", help="archive, workspace, resource folder or query snapshot")
        command.add_argument("--package", action="append", help="limit primary scan to package (repeatable)")
        command.add_argument("--include", action="append", default=[], help="additional scan root (repeatable)")
        command.add_argument("--json", action="store_true", help="emit compact JSON")
        command.set_defaults(func=_run)
    for command in (refs, deps):
        command.add_argument("--id", required=command is refs, help="FileID, decimal or 0x...")
        command.add_argument("--direct", action="store_true", help="follow only one hop")
        command.add_argument("--summary", action="store_true",
                             help="group identical edges across packages after applying the limit")
        command.add_argument("--limit", type=int, default=2000, help="maximum edges, default 2000")
