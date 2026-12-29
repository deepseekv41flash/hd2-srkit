"""Optional offline full-codec regression against a local game or a historical TOC sweep."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from srkit import NameTable, Package, Repository, TocEntry, decode_entry, encode_entry
from srkit.util.ids import TYPE_PHYSICS


def entries(args):
    if args.sweep:
        for path in sorted(args.sweep.glob("*/physics_*.toc.bin")):
            yield int(path.parent.name, 16), path.read_bytes(), None, None, None
        return
    repo = Repository.open(args.data)
    for name in repo.package_names():
        toc = repo.raw_streams(name, include_companions=False)[0]
        for row, entry in enumerate(Package.parse(toc, name=name, load_blobs=False).entries):
            if entry.type_id != TYPE_PHYSICS:
                continue
            if entry.declared_gpu_size or entry.declared_stream_size:
                raise ValueError(f"{name}/{row}: this TOC-only audit found a companion")
            start = entry.toc_data_offset
            blob = toc[start:start+entry.declared_toc_size]
            if len(blob) != entry.declared_toc_size:
                raise ValueError(f"{name}/{row}: truncated TOC")
            yield entry.file_id, blob, name, row, entry.entry_index


def audit(args):
    seen, totals, roots, primitives, unlinked = set(), Counter(), Counter(), Counter(), Counter()
    errors, examples, names = [], {}, NameTable()
    for fid, blob, name, row, index in entries(args):
        totals["rows"] += 1
        key = f"{fid:016X} {sha256(blob).hexdigest()}"
        if key in seen:
            continue
        seen.add(key)
        totals["distinct"] += 1
        totals["toc_bytes"] += len(blob)
        entry = TocEntry(file_id=fid, type_id=TYPE_PHYSICS)
        entry.set_data(toc=blob)
        try:
            result = decode_entry(entry, names)
            ir = json.loads(json.dumps(result.ir, allow_nan=False))
            if ir["format"] != "srkit/physics":
                raise ValueError(ir.get("note", "raw fallback"))
            payloads = {p.name: p.data for p in result.payloads}
            if encode_entry(ir, payloads, entry, names) != (blob, b"", b""):
                raise ValueError("different after round trip")
            view = ir["layout"]
            tags = list(view["unlinked_tagfiles"])
            unlinked.update(tag["root_type"] for tag in tags)
            for b in view["bodies"]:
                attached = [r for r in b["children"] if r["sh"]]
                if len(attached) != 1 or attached[0] is not b["children"][-1]:
                    totals["unusual_sh_placement"] += 1
                for child in attached:
                    tag = child["sh"]["tagfile"]
                    tags.append(tag)
                    if tag["object_counts"].get("hknpShapeMassProperties") != len(b["children"]):
                        totals["unusual_mass_properties_count"] += 1
            if len(tags) != blob.count(b"TAG0"):
                raise ValueError("TAG0 count differs from independent marker count")
            totals.update(view["counts"])
            totals["warnings"] += len(view["warnings"])
            totals["mass_templates"] += view["mass_editable"]
            totals["empty"] += not view["bodies"]
            for tag in tags:
                roots[tag.get("root_type", "unknown")] += 1
                totals["unsupported_tags"] += tag["status"] != "parsed"
                if tag["primitive"]:
                    primitives[tag["primitive"]["kind"]] += 1
            totals["identical"] += 1
            if view["mass_editable"] or fid in (0xC5C05FCB5747C799, 0x0AB7B92B131C228C):
                examples[key] = dict(package=name, row0=row, entry_index=index, **view["counts"])
        except Exception as exc:
            totals["failed"] += 1
            if len(errors) < 15:
                errors.append(dict(key=key, package=name, row0=row, entry_index=index, reason=repr(exc)))
    digest = sha256("".join(s+"\n" for s in sorted(seen)).encode()).hexdigest()
    return dict(build=args.build, totals=totals, dataset_sha256=digest,
                roots=roots, unlinked_roots=unlinked, primitives=primitives, examples=examples, errors=errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--sweep", type=Path)
    group.add_argument("--data", type=Path)
    parser.add_argument("--build", required=True)
    parser.add_argument("--out", required=True, type=Path)
    options = parser.parse_args()
    report = audit(options)
    with options.out.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2)
    print(report["totals"])
    print(report["errors"][:2])
    raise SystemExit(int(not report["totals"]["rows"] or bool(report["errors"])))
