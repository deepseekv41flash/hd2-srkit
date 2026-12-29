"""Audit an extracted HD2 P2 handoff against srkit, without executing bundled code."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from srkit import NameTable, Package, TocEntry, decode_entry
from srkit.physics_references import animation_references, unit_tree_bytes, read_materials
from srkit.physics_vehicle import vehicle_fields, set_vehicle
from srkit.physics_shape import _slot
from srkit.physics_resize import resize
from srkit.errors import CodecError
from srkit.physics_scene import shape_graphs
from srkit.resources.physics import parse_physics
from srkit.transform_physics import match_nodes
from srkit.util.ids import TYPE_ANIMATION, TYPE_BONES, TYPE_PHYSICS, TYPE_STATE_MACHINE, TYPE_UNIT


def require(test, context):
    if not test:
        raise ValueError(context)


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        require(reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames),
                f"invalid columns in {path.name}")
        for row in reader:
            require(None not in row and None not in row.values(),
                    f"invalid {path.name} row {reader.line_num}")
            yield row


def indexed(path, *fields):
    result = {}
    for row in table(path):
        key = tuple(row[k] for k in fields)
        require(key not in result, f"duplicate {path.name} key {key}")
        result[key] = row
    return result


def verified_files(root):
    def safe(name):
        path = root
        for part in name.split("/"):
            require(part not in ("", ".", "..") and re.fullmatch(r"[\w.-]+", part)
                    and not part.endswith("."), f"unsafe manifest path {name!r}")
            path /= part
            attrs = getattr(path.lstat(), "st_file_attributes", 0)
            require(not path.is_symlink() and not attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                    f"unexpected link {name!r}")
        require(path.is_file() and path.resolve().is_relative_to(root), f"not a local file {name!r}")
        return path

    files, seen = {}, {"manifest.csv"}
    manifest = safe("MANIFEST.csv")
    for row in table(manifest):
        key = row["path"]
        require(key.casefold() not in seen, f"duplicate manifest path {key!r}")
        seen.add(key.casefold())
        path = safe(key)
        require(path.stat().st_size == int(row["bytes"]), f"size mismatch {key}")
        digest = sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024*1024), b""):
                digest.update(block)
        require(digest.hexdigest() == row["sha256"], f"SHA-256 mismatch {key}")
        files[key] = path
    return files, sha256(manifest.read_bytes()).hexdigest()


def actor_shape(actor):
    shapes = [r["sh"] for r in actor["children"] if r["sh"]]
    require(len(shapes) == 1, f"expected one SH for actor {actor['index']}")
    return shapes[0], shapes[0]["tagfile"]


def audit_archive(files):
    actors = indexed(files["data/physics_shapes.csv"], "physics_sha256", "actor_index")
    stats, kinds, roots, catalog = Counter(), Counter(), Counter(), {}

    def count(shape):
        kinds[shape["kind"]] += 1
        if shape["kind"] == "unsupported":
            require(shape["type_name"] == "hknpCompressedMeshShape", shape["reason"])
        elif shape["kind"] == "convex":
            stats["convex_vertices"] += len(shape["vertices"])
            stats["convex_triangles"] += len(shape["triangles"])
        for child in shape["children"]:
            count(child["shape"])

    path = files["data/physics.bin"]
    total = path.stat().st_size
    with path.open("rb") as stream:
        for row in table(files["data/catalog.csv"]):
            key, fid = row["sha256"], int(row["fid"], 16)
            size = int(row["size"])
            require(key not in catalog and stream.tell() == int(row["bin_offset"])
                    and 0 < size <= total-stream.tell(), f"bad catalog interval or duplicate {key}")
            blob = stream.read(size)
            require(sha256(blob).hexdigest() == key, f"catalog SHA-256 mismatch {key}")
            catalog[key] = row
            layout = parse_physics(blob, fid)
            expected = tuple(int(row[k]) for k in ("ar_offset", "mr_offset", "vr_offset"))
            require(struct.unpack_from("<III", blob, 0x4C) == expected
                    and int(row["actors"]) == len(layout["bodies"]), f"catalog layout mismatch {key}")
            stats.update(layout["counts"])
            stats["empty"] += not layout["bodies"]
            for actor in layout["bodies"]:
                identity = (key, str(actor["index"]))
                record = actors.pop(identity)
                sh, tag = actor_shape(actor)
                expected = (fid, int(row["archive"], 16), int(row["archive_offset"]), size,
                            layout["ar_offset"], actor["offset"], int(actor["node_hash"], 16),
                            len(actor["children"]), sh["offset"], tag["offset"], tag["size"])
                fields = ("fid", "archive", "archive_offset", "physics_bytes", "ar_offset",
                          "actor_offset", "node_hash_u32", "row_count", "sh_offset", "tag_offset", "tag_bytes")
                require(tuple(int(record[k], 0) for k in fields) == expected
                        and record["root_shape"] == tag["root_type"], f"actor mismatch {identity}")
                roots[tag["root_type"]] += 1
                if tag["root_type"] in ("hknpSphereShape", "hknpCapsuleShape"):
                    try:
                        slot = _slot(blob, layout, actor["index"], 0)
                    except CodecError:
                        stats["resize_unsupported"] += 1
                    else:
                        args = dict(body=actor["index"], child=0, radius=slot.dimensions[0]*1.01)
                        if slot.kind == "capsule":
                            args["length"] = slot.dimensions[1]*1.01
                        changed, _ = resize(blob, layout, **args)
                        require(len(changed) == len(blob) and changed != blob, "resize failed")
                        stats["resize_"+slot.kind] += 1
            for graph in shape_graphs(blob, layout):
                count(graph["roots"][0]["tree"])
        require(stream.tell() == total and not actors and len(catalog) == 4901, "incomplete Physics catalog")
    sources = set()
    for row in table(files["data/archive_records.csv"]):
        key = row["sha256"]
        entry = catalog[key]
        require(all(row[k] == entry[k] for k in ("fid", "size", "internal_name")),
                f"archive and catalog disagree for {key}")
        if row["archive"] == entry["archive"] and row["offset"] == entry["archive_offset"]:
            sources.add(key)
        stats["archive_rows"] += 1
    require(sources == catalog.keys() and stats["archive_rows"] == 37850, "incomplete archive coverage")
    require(sum(kinds.values()) == stats["children"] and sum(roots.values()) == 9430,
            "unexpected shape total")
    fingerprint = sha256("".join(sorted(r["fid"]+" "+k+"\n" for k, r in catalog.items())).encode()).hexdigest()
    return dict(bytes=total, distinct=len(catalog), totals=stats, roots=roots, tree_nodes=kinds,
                dataset_sha256=fingerprint), catalog


def audit_fields(files, catalog):
    raw = files["samples/global_havok.bin"].read_bytes()
    materials = read_materials(raw)
    for row in table(files["data/materials.csv"]):
        record = materials[f"0x{int(row['key_u32'], 16):08X}"]
        start = int(row["offset"], 0)
        require(int(row["index"]) == record["index"] and row["name"] == record["name"]
                and int(row["flags_u32"], 0) == record["flags"]
                and raw[start:start+80].hex() == row["raw80_hex"], "material mismatch")
    candidates = indexed(files["data/fields.csv"], "fid", "key")
    keys = {k for _, k in candidates}
    totals = Counter(materials=len(materials), unique_keys=len(keys))
    with files["data/physics.bin"].open("rb") as stream:
        for row in table(files["data/vehicles.csv"]):
            info = catalog[row["sha256"]]
            stream.seek(int(info["bin_offset"]))
            blob = stream.read(int(info["size"]))
            fid = row["fid"]
            layout = parse_physics(blob, int(fid, 16))
            data = vehicle_fields(blob, layout)
            require(data["verified_profile"] and len(data["fields"]) == int(row["fields"]), fid)
            require(all(int(row[k]) == p for k, p in data["tables"].items()), "vehicle tables")
            totals["vehicles"] += 1
            totals["wheel_tags"] += sum(w["tag_offset"] is not None for w in data["wheels"])
            for key, field in data["fields"].items():
                item = candidates.pop((fid, key))
                slots = field["slots"]
                positions = [s["offset"] for s in slots]
                require(positions == list(map(int, item["offsets"].split()))
                        and [s["value"] for s in slots] == list(map(float, item["values"].split()))
                        and [blob[p:p+4].hex() for p in positions] == item["hex"].split()
                        and item["dtype"] == field["dtype"], f"field mismatch {fid}/{key}")
                totals["fields"] += 1
                totals["slots"] += len(slots)
                if field["editable"]:
                    for index, slot in enumerate(slots):
                        p, old = slot["offset"], slot["value"]
                        args = dict(field=key, slot=index, offset=p)
                        changed, diff = set_vehicle(blob, layout, expect=old, value=old+0.125, **args)
                        require(changed[:p] == blob[:p] and changed[p+4:] == blob[p+4:], "changed other slots")
                        restored, _ = set_vehicle(changed, parse_physics(changed, int(fid, 16)),
                                                  expect=diff["after"], value=old, **args)
                        require(restored == blob, "slot restore")
                        totals["edited_then_restored"] += 1
    require(not candidates, "unmatched vehicle fields")
    return totals


def toc_records(path):
    blob = path.read_bytes()
    package = Package.parse(blob, name=path.stem, load_blobs=False)
    records = {}
    for entry in package.entries:
        key = (entry.type_id, entry.file_id)
        start, size = entry.toc_data_offset, entry.declared_toc_size
        require(key not in records and 0 <= start <= start+size <= len(blob),
                f"ambiguous or truncated record {key} in {path.name}")
        records[key] = blob[start:start+size]
    return records


def audit_links(sample, variant, blob, tree, names, links):
    layout = parse_physics(blob, int(tree["file_id"]))
    matched = match_nodes(layout, tree["nodes"])
    for actor in layout["bodies"]:
        sh, tag = actor_shape(actor)
        hits = matched["node_indices_by_hash"].get(actor["node_hash"], [])
        for child in actor["children"]:
            key = (sample, variant, str(actor["index"]), str(child["index"]))
            row = links.pop(key)
            r = child["offset"]
            expected = (actor["offset"], int(actor["node_hash"], 16), r, child["flags"],
                        int(child["material_hash"], 16), int(child["group_hash"], 16),
                        sh["offset"]-r if child["sh"] else 0, sh["offset"], tag["offset"], tag["size"])
            fields = ("actor_off", "node_hash", "row_off", "raw00", "raw04", "raw08",
                      "sh_rel", "sh_off", "tag_off", "tag_bytes")
            require(tuple(int(row[k], 0) for k in fields) == expected
                    and [int(x) for x in row["node_indices"].split()] == hits
                    and row["bone_name"] == names.get(expected[1], "")
                    and row["root_shape"] == tag["root_type"]
                    and bytes.fromhex(row["matrix16f_hex"]) == blob[r+16:r+80], f"link mismatch {key}")
    return dict(actors=len(layout["bodies"]), rows=layout["counts"]["children"], matches=matched["counts"])


def audit_vehicles(files, catalog):
    links = indexed(files["data/frv_links.csv"], "sample", "variant", "actor", "row")
    nodes = indexed(files["data/nodes.csv"], "sample", "variant", "index")
    deps = indexed(files["data/dependencies.csv"], "sample", "variant")
    samples = sorted({key[0] for key in deps})
    require(len(samples) == 3 and len(deps) == 6, "unexpected vehicle set")
    reports = []
    for sample in samples:
        require(re.fullmatch(r"[012]_[a-f0-9]{16}", sample), "invalid sample ID")
        fid = int(sample[2:], 16)
        for variant in ("stock", "v45"):
            key = (sample, variant)
            row = deps[key]
            records = None
            if variant == "stock":
                unit = files[f"samples/frv/{sample}.unit"]
                data = unit.read_bytes()
                tree = unit_tree_bytes(data, fid)
                physics = files[f"samples/frv/{sample}.phys"].read_bytes()
                bones = files[f"samples/frv/{sample}.bones"].read_bytes()
                sm = files[f"samples/frv/{sample}.sm"].read_bytes()
                require(catalog[row["physics_sha256"]]["archive"] == row["archive"],
                        f"unexpected stock package {sample}")
            else:
                records = toc_records(files[f"samples/v45/{sample}.toc"])
                data, physics = records[TYPE_UNIT, fid], records[TYPE_PHYSICS, fid]
                tree = unit_tree_bytes(data, fid)
                bones = records.get((TYPE_BONES, int(row["bones_fid"], 16)))
                sm = records.get((TYPE_STATE_MACHINE, int(row["sm_fid"], 16)))
            for kind, payload in (("unit", data), ("physics", physics), ("bones", bones), ("sm", sm)):
                digest = sha256(payload).hexdigest() if payload is not None else ""
                require(digest == row[kind+"_sha256"], f"{kind} digest mismatch {key}")
            for off, field in ((8, "bones_fid"), (32, "sm_fid")):
                require(struct.unpack_from("<Q", data, off)[0] == int(row[field], 16),
                        f"Unit {field} mismatch {key}")
            require(tree["node_count"] == int(row["nodes"]), f"node count mismatch {key}")
            names, ids = {}, []
            if bones is not None:
                entry = TocEntry(type_id=TYPE_BONES, file_id=int(row["bones_fid"], 16))
                entry.set_data(toc=bones)
                names = {int(x["hash"]): x["name"] for x in decode_entry(entry, NameTable()).ir["bones"]}
                require(len(names) == int(row["bones"]), f"bone count mismatch {key}")
            if sm is not None:
                ids = [int(x) for x in animation_references(sm)["animation_ids"]]
                require(len(ids) == int(row["animations"])
                        and ids == [int(x, 16) for x in row["animation_ids"].split()], f"animation mismatch {key}")
                if records is not None:
                    require(all((TYPE_ANIMATION, x) in records for x in ids), f"missing V45 animation {key}")
            for n in tree["nodes"]:
                ident = (*key, str(n["index"]))
                node = nodes.pop(ident)
                coords = [float(node[f"{frame}_{c}"]) for frame in ("local", "model") for c in "xyz"]
                require(int(node["name_hash"], 16) == int(n["name_hash"])
                        and int(node["parent"]) == n["parent_bone"]
                        and node["bone_name"] == names.get(int(n["name_hash"]), "")
                        and coords == [*n["position"], *n["world_position"]], f"node mismatch {ident}")
            report = dict(sample=sample, variant=variant, nodes=tree["node_count"],
                          bones=len(names) if bones is not None else None,
                          animation_refs=len(ids) if sm is not None else None,
                          local_animations=sum(t == TYPE_ANIMATION for t, _ in records) if records else None)
            report.update(audit_links(sample, variant, physics, tree, names, links))
            reports.append(report)
            if variant == "stock":
                cage = files[f"samples/frv/{sample}.newphys"].read_bytes()
                reports.append(dict(sample=sample, variant="cage", unit="stock",
                                    **audit_links(sample, "cage", cage, tree, names, links)))
    require(not links and not nodes, "unmatched node or FRV link records")
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extracted", type=Path, nargs="?", default=os.environ.get("SRKIT_P2_HANDOFF"))
    parser.add_argument("--out", type=Path, required=True, help="new JSON report outside the handoff")
    args = parser.parse_args()
    if args.extracted is None:
        parser.error("provide the extracted directory or set SRKIT_P2_HANDOFF")
    root = args.extracted.resolve(strict=True)
    if args.out.exists() or args.out.is_symlink() or args.out.resolve().is_relative_to(root):
        parser.error("choose a new report path outside the extracted directory")
    try:
        files, manifest = verified_files(root)
        archive, catalog = audit_archive(files)
        vehicles = audit_vehicles(files, catalog)
        report = dict(ok=True, manifest_files=len(files), manifest_sha256=manifest,
                      archive=archive, vehicles=vehicles, fields=audit_fields(files, catalog))
    except Exception as exc:
        report = dict(ok=False, error=f"{type(exc).__name__}: {exc}")
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print(args.out if report["ok"] else report["error"])
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
