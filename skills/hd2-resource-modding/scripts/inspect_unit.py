"""Read an unpacked srkit Unit and trace used material slots to local texture IDs."""

import argparse
import json
import math
from pathlib import Path


def number(value, bits=64):
    if type(value) not in (str, int) or not str(value).isascii() or not str(value).isdigit():
        raise ValueError(f"invalid unsigned integer {value!r}")
    value = int(value)
    if not 0 <= value < 1 << bits:
        raise ValueError(f"out-of-range uint{bits}: {value}")
    return value


def read(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return data


def visual_parameters(material):
    """Return named clues. A hash-list label alone does not establish shader semantics."""
    tokens = ("color", "colour", "albedo", "emissi", "tint", "opacity", "glow")
    for i, var in enumerate(material.get("shader_variables", [])):
        name = var.get("name") or ""
        if not any(token in name.lower() for token in tokens):
            continue
        values = var.get("values") or []
        yield dict(index=i, name=name, values=[
            x if type(x) in (int, float) and math.isfinite(x) else None for x in values
        ])


def locate(roots, kind, key, warnings):
    if not key:
        return None
    paths = []
    for root in roots:
        subdir = root / f"{kind}_{key:016X}"
        for directory in {subdir, subdir.with_name(subdir.name.lower())}:
            path = directory / "resource.json"
            if path.is_file() and path.resolve().is_relative_to(root):
                paths.append(path.resolve())
    paths = sorted(set(paths))
    if not paths:
        warnings.append(f"{kind} 0x{key:016X} is outside the inspected scope or not unpacked")
        return None
    if len(paths) != 1:
        warnings.append(f"multiple local definitions for {kind} 0x{key:016X}: {paths!s}")
        return None
    data = read(paths[0])
    if (data.get("format") != "srkit/" + kind or number(data["file_id"]) != key):
        warnings.append(f"unexpected format or ID in {paths[0]}")
        return None
    return data


def inspect(unit, extra):
    path = unit / "resource.json" if unit.is_dir() else unit
    doc = read(path)
    if doc.get("format") != "srkit/unit":
        raise ValueError("expected a decoded srkit/unit resource.json")
    roots = list(dict.fromkeys(p.resolve() for p in [path.parent.parent, *extra]))
    for root in roots:
        if not root.is_dir():
            raise ValueError(f"resources directory not found: {root}")
    warnings, errors = [], []
    uid = number(doc["file_id"])
    report = dict(file_id=str(uid), file_id_hex=f"0x{uid:016X}", version=doc["version"],
                  scope=[str(p) for p in roots], meshes=[], slots=[], materials=[],
                  warnings=warnings, errors=errors)
    material_ids = {}
    for row in doc.get("materials", []):
        slot = number(row["slot_id"], 32)
        material_ids.setdefault(slot, []).append(number(row["material_id"]))
    users = {}
    stream_list = doc.get("streams", [])
    for i, mesh in enumerate(doc.get("meshes", [])):
        si = number(mesh["stream_index"], 32)
        stream = stream_list[si] if si < len(stream_list) else None
        uv_count = None
        if stream is None:
            warnings.append(f"mesh {i}: no local stream. Check external geometry and stream index.")
        else:
            uv_count = sum(number(c["type"], 32) == 4 for c in stream["components"])
            if uv_count < 3:
                warnings.append(f"mesh {i}: {uv_count} UV layers. Check shader and source layout "
                                "before using SDK UV duplication.")
        slots = [number(x, 32) for x in mesh.get("material_slot_ids", [])]
        sections = []
        for j, sec in enumerate(mesh.get("sections", [])):
            mi = number(sec["material_index"], 32)
            if mi >= len(slots):
                errors.append(f"mesh {i} section {j}: material_index {mi} outside slot table")
                continue
            slot = slots[mi]
            users.setdefault(slot, []).append([i, j])
            sections.append(dict(section_index=j, slot=slot, indices=sec["num_indices"]))
        report["meshes"].append(dict(mesh_index=i, lod_index=mesh["lod_index"], stream_index=si,
                                     uv_layers=uv_count, transform_index=mesh["transform_index"],
                                     sections=sections))
    if len(report["meshes"]) > 1:
        warnings.append("Review meshes by LOD and function, including reload parts, before propagation.")
    seen, textures, owners = set(), {}, {}
    for slot in sorted(set(users) | set(material_ids)):
        values = material_ids.get(slot, [])
        refs = users.get(slot, [])
        report["slots"].append(dict(slot=slot, material_ids=list(map(str, values)), uses=refs))
        if len({j for _, j in refs}) > 1:
            warnings.append(f"slot {slot}: section indices vary. Trace by slot across meshes.")
        if len(values) != 1:
            warnings.append(f"slot {slot}: {len(values)} bindings. Check the material table first.")
        if not refs:
            continue
        for key in values:
            if not key or key in seen:
                continue
            seen.add(key)
            material = locate(roots, "material", key, warnings)
            item = dict(material_id=str(key), material_id_hex=f"0x{key:016X}",
                        resolved=material is not None, textures=[])
            report["materials"].append(item)
            if material is None:
                continue
            item["template_hint"] = material.get("parent_material_template", "")
            item["visual_parameters"] = list(visual_parameters(material))
            for tex in material["textures"]:
                tid = number(tex["id"])
                if tid not in textures:
                    textures[tid] = locate(roots, "texture", tid, warnings) is not None
                tex_slot = number(tex["unknown"], 32)
                if tid:
                    owners.setdefault(tid, []).append(dict(material_id=str(key), slot=tex_slot))
                item["textures"].append(dict(slot=tex_slot, name_hint=tex.get("name", ""),
                                             texture_id_hex=f"0x{tid:016X}",
                                             texture_id=str(tid), resolved=textures[tid]))
    report["shared_textures"] = [dict(texture_id=str(k), bindings=v)
                                 for k, v in owners.items() if len(v) > 1]
    if report["shared_textures"]:
        warnings.append("Multiple material slots reference a texture. A pixel edit can affect them all.")
    if not report["meshes"]:
        warnings.append("No local meshes listed. Verify the selected Unit before editing geometry.")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("unit", type=Path, help="Unit directory or resource.json")
    parser.add_argument("--resources", action="append", type=Path, default=[],
                        help="another unpacked package's resources/ directory, repeatable")
    args = parser.parse_args()
    try:
        result = inspect(args.unit, args.resources)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        result = {"errors": [str(exc)], "warnings": []}
    result["ok"] = not result["errors"]
    print(json.dumps(result, indent=2))
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
