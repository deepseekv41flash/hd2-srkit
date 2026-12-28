"""Run five independent in-memory edits on one real unit.

    python tests/validate_unit_edits.py <data> [--json FILE]

Only a JSON report is emitted. The source archive is never rewritten. These
checks cover the unit codec, not in-game rendering or resource resolution.
"""

from __future__ import annotations

import argparse
import copy
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from srkit import (  # noqa: E402
    NameTable, Package, Repository, SrkitError, TocEntry, decode_entry, encode_entry,
)
from srkit.resources.unit import UnitHeader  # noqa: E402
from srkit.util.ids import TYPE_UNIT  # noqa: E402


def find_sample(repo, names):
    """Scan TOCs first. Read companion data only for plausible candidates."""
    for name in repo.package_names():
        toc, _, _ = repo.raw_streams(name, include_companions=False)
        package = Package.parse(toc, name=name, load_blobs=False)
        for item in package.entries_of_type(TYPE_UNIT):
            start = item.toc_data_offset
            data = toc[start:start + item.declared_toc_size]
            header = UnitHeader.parse(data)
            if not (header.light_list_offset and header.materials_offset and header.mesh_info_offset):
                continue
            if not struct.unpack_from("<I", data, header.light_list_offset)[0]:
                continue
            entry = repo.load_entry(name, item.file_id, TYPE_UNIT)
            decoded = decode_entry(entry, names)
            ir = decoded.ir
            if not ir["version_supported"] or not ir.get("lights"):
                continue
            meshes, materials = ir["meshes"], ir["materials"]
            # An unused table slot can change independently of every mesh.
            used = {slot for mesh in meshes for slot in mesh["material_slot_ids"]}
            spare = next((i for i, m in enumerate(materials) if m["slot_id"] not in used), None)
            multi = next((i for i, m in enumerate(meshes)
                          if m["sections"] and len(set(m["material_slot_ids"])) > 1), None)
            if spare is not None and multi is not None and len(materials) >= 2:
                return entry, decoded, spare, multi
    raise SrkitError("no supported unit with lights, a spare slot and a multi-slot mesh found")


def edits(toc, ir, spare, multi):
    """Compute expected field addresses directly from the source TOC."""
    header = UnitHeader.parse(toc)
    table = header.materials_offset
    count, = struct.unpack_from("<I", toc, table)
    meshes = header.mesh_info_offset
    relative, = struct.unpack_from("<I", toc, meshes + 4 + 4 * multi)
    base = meshes + relative
    sections, = struct.unpack_from("<I", toc, base + 124)
    mesh = ir["meshes"][multi]
    slots = mesh["material_slot_ids"]
    current = mesh["sections"][0]["material_index"]
    other = next(i for i, s in enumerate(slots) if s != slots[current])
    materials = ir["materials"]
    old_id = materials[0]["material_id"]
    new_id = next((m["material_id"] for m in materials if m["material_id"] != old_id),
                  str(int(old_id) ^ 1))
    taken = {m["slot_id"] for m in materials}
    slot = materials[spare]["slot_id"] ^ 1
    while not slot or slot in taken:
        slot = (slot + 1) & 0xFFFFFFFF
    intensity = 0.5 if ir["lights"][0]["intensity"] != 0.5 else 1.0
    return [
        (("lights", 0, "intensity"), header.light_list_offset + 16 + 20, "<f", intensity),
        (("materials", 0, "material_id"), table + 4 + 4 * count, "<Q", new_id),
        (("materials", spare, "slot_id"), table + 4 + 4 * spare, "<I", slot),
        (("meshes", multi, "lod_index"), base + 56, "<i", 1 if mesh["lod_index"] == 0 else 0),
        (("meshes", multi, "sections", 0, "material_index"), base + sections, "<I", other),
    ]


def field_parent(ir, path):
    for part in path[:-1]:
        ir = ir[part]
    return ir


def check_edit(entry, ir, payloads, names, path, offset, fmt, value):
    edited = copy.deepcopy(ir)
    parent = field_parent(edited, path)
    old = parent[path[-1]]
    parent[path[-1]] = value
    source = entry.toc_data
    expected = bytearray(source)
    result = {
        "field": "/" + "/".join(map(str, path)), "before": old, "after": value,
        "toc_offset": offset, "width": struct.calcsize(fmt), "warnings": [], "errors": [],
    }
    try:
        # FileIDs are decimal strings in the JSON IR, but uint64 in the blob.
        if struct.unpack_from(fmt, source, offset)[0] != (int(old) if fmt == "<Q" else old):
            raise SrkitError("source field value disagrees with the expected TOC address")
        struct.pack_into(fmt, expected, offset, int(value) if fmt == "<Q" else value)
        toc, gpu, stream = encode_entry(edited, payloads, entry, names, warnings=result["warnings"])
        result["changed_offsets"] = [i for i, (a, b) in enumerate(zip(source, toc)) if a != b]
        result["gpu_unchanged"] = gpu == entry.gpu_data
        result["stream_unchanged"] = stream == entry.stream_data
        if toc != expected or toc == source:
            result["errors"].append("TOC differs from the expected single-field mutation")
        if not result["gpu_unchanged"] or not result["stream_unchanged"]:
            result["errors"].append("companion data changed")
        readback = TocEntry(file_id=entry.file_id, type_id=TYPE_UNIT)
        readback.set_data(toc, gpu, stream)
        reread = decode_entry(readback, names).ir
        result["decoded"] = field_parent(reread, path)[path[-1]]
        if result["decoded"] != value:
            result["errors"].append("decoded value differs from the requested value")
    except (SrkitError, ValueError, TypeError, KeyError, IndexError, struct.error) as error:
        result["errors"].append(str(error))
    result["ok"] = not result["errors"]
    return result


def run(data):
    names = NameTable()
    entry, decoded, spare, multi = find_sample(Repository.open(data), names)
    ir = decoded.ir
    payloads = {p.name: p.data for p in decoded.payloads if not p.view}
    baseline = encode_entry(ir, payloads, entry, names)
    if baseline != (entry.toc_data, entry.gpu_data, entry.stream_data):
        raise SrkitError(f"{entry.source_package}/{entry.label}: unedited baseline differs")
    results = [check_edit(entry, ir, payloads, names, *edit)
               for edit in edits(entry.toc_data, ir, spare, multi)]
    return {
        "ok": all(item["ok"] for item in results), "baseline_identical": True,
        "package": entry.source_package, "file_id": entry.label, "version": ir["version"],
        "sizes": dict(zip(("toc", "gpu", "stream"), entry.sizes())), "edits": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--json", type=Path, help="write report outside the source directory")
    args = parser.parse_args()
    root = args.data.resolve()
    if root.is_file():
        root = root.parent
    if args.json and args.json.resolve().is_relative_to(root):
        parser.error("choose a report path outside the input directory")
    try:
        report = run(args.data)
    except (OSError, SrkitError, ValueError, KeyError, IndexError, struct.error) as error:
        report = {"ok": False, "errors": [str(error)]}
    text = json.dumps(report, indent=2, ensure_ascii=True)
    print(text)
    if args.json:
        args.json.write_text(text + "\n", encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
