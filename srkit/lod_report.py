"""Read-only Unit LOD inventory. Geometry is in stream-local coordinates."""

from __future__ import annotations

import hashlib
import math
import struct
from collections import defaultdict
from pathlib import Path

from .errors import CodecError
from .resources.unit import NEW_UNIT_VERSION, OLD_UNIT_VERSION, component_format_name, component_size
from .resources.unit_validation import _uint
from .util.ids import TYPE_UNIT
from .workspace import RESOURCE_FILE, _read_json


def _layout(stream, version):
    components = [(_uint(c["type"], "type"), _uint(c["format"], "format"))
                  for c in stream["components"]]
    uv_layers = sum(kind == 4 for kind, _ in components)
    if version not in (OLD_UNIT_VERSION, NEW_UNIT_VERSION):
        return uv_layers, None
    offset = 0
    positions = []
    for kind, fmt in components:
        if kind == 0:
            name = component_format_name(fmt, version)
            if name in ("vec3_float", "vec4_float", "vec3_half", "vec4_half"):
                positions.append((offset, struct.Struct("<3e" if name.endswith("half") else "<3f")))
        offset += component_size(fmt, version)
    if offset != _uint(stream["vertex_stride"], "vertex_stride"):
        raise CodecError("vertex stride differs from component layout")
    field = positions[0] if len(positions) == 1 and sum(k == 0 for k, _ in components) == 1 else None
    return uv_layers, field


def _bounds(points):
    if not points:
        return None
    lo = [min(point[i] for point in points) for i in range(3)]
    hi = [max(point[i] for point in points) for i in range(3)]
    return {"min": lo, "max": hi, "size": [b - a for a, b in zip(lo, hi)]}


def _measure(mesh, stream, gpu, field):
    """Use only referenced vertices. Material sections can share a declared range."""
    vb, ib = stream["vertex_buffer"], stream["index_buffer"]
    stride = _uint(stream["vertex_stride"], "vertex_stride")
    kind = _uint(ib["type"], "index type")
    if not stride or kind not in (0, 1):
        raise CodecError("invalid vertex stride or index format")
    width = 4 if kind else 2
    if int(ib.get("index_size", width)) != width:
        raise CodecError("index_size does not match index type")
    for buf, count, step in ((vb, stream["num_vertices"], stride), (ib, ib["num_indices"], width)):
        size = _uint(buf["size"], "buffer size")
        if _uint(buf["offset"], "buffer offset") + size > len(gpu) or _uint(count, "count") * step > size:
            raise CodecError("buffer or declared count exceeds GPU range")
    base = int(vb["offset"])
    digest = hashlib.sha256()
    seen = set()
    boxes = []
    for section in mesh["sections"]:
        vo, io = section["vertex_offset"], section["index_offset"]
        nv, ni = section["num_vertices"], section["num_indices"]
        if vo + nv > int(stream["num_vertices"]) or io + ni > int(ib["num_indices"]):
            raise CodecError(f"section {section['section_index']}: range outside stream")
        start = int(ib["offset"]) + io * width
        raw = memoryview(gpu)[start:start + ni * width]
        digest.update(raw)
        ids = {vo + value for value, in struct.iter_unpack("<I" if kind else "<H", raw)}
        if ids and max(ids) >= vo + nv:
            raise CodecError(f"section {section['section_index']}: index outside section vertex range")
        points = []
        for i in sorted(ids):
            address = base + i * stride
            digest.update(gpu[address:address + stride])
            if field is not None:
                point = field[1].unpack_from(gpu, address + field[0])
                if not all(map(math.isfinite, point)):
                    raise CodecError(f"non-finite position at vertex {i}")
                points.append(point)
        seen.update(ids)
        section.update(vertices=len(ids), bounds=_bounds(points))
        if section["bounds"]:
            boxes.extend((section["bounds"]["min"], section["bounds"]["max"]))
    mesh.update(vertices=len(seen), bounds=_bounds(boxes), geometry_sha256=digest.hexdigest())


def _mesh(i, row, streams, gpu, version, warnings):
    lod = row["lod_index"]
    if type(lod) is not int or not -(2**31) <= lod < 2**31:
        raise CodecError("expected signed int32 lod_index")
    si = _uint(row["stream_index"], "stream_index")
    if not streams and si == 0xFFFFFFFF:
        stream = None
    elif si >= len(streams):
        raise CodecError(f"stream_index {si} outside stream table")
    else:
        stream = streams[si]
    uv_layers, field = _layout(stream, version) if stream is not None else (None, None)
    slots = [_uint(slot, "material slot") for slot in row["material_slot_ids"]]
    sections = []
    for j, s in enumerate(row["sections"]):
        mi = _uint(s["material_index"], "material_index")
        if mi >= len(slots):
            raise CodecError(f"section {j}: material_index outside mesh slot table")
        sec = {key: _uint(s[key], key) for key in (
            "vertex_offset", "num_vertices", "index_offset", "num_indices", "group_index")}
        n = sec["num_indices"]
        if n % 3:
            raise CodecError(f"section {j}: index count is not a multiple of three")
        sec.update(section_index=j, material_slot_id=slots[mi], material_index=mi,
                   triangles=n // 3, vertices=None, bounds=None)
        sections.append(sec)
    result = dict(mesh_index=i, mesh_id=_uint(row["mesh_id"], "mesh_id"), lod_index=lod,
                  stream_index=si, transform_index=_uint(row["transform_index"], "transform_index"),
                  uv_layers=uv_layers, slot_order=[s["material_slot_id"] for s in sections],
                  triangles=None, sections=sections, vertices=None, bounds=None, geometry_sha256=None)
    result["triangles"] = sum(s["triangles"] for s in sections)
    if not result["triangles"]:
        warnings.append(f"mesh {i}: no triangles")
    elif stream is None:
        warnings.append(f"mesh {i}: external geometry; metadata only")
    elif gpu is not None:
        _measure(result, stream, gpu, field)
        if field is None:
            warnings.append(f"mesh {i}: position layout not recognized; bounds unavailable")
    return result


def _overview(meshes, warnings):
    groups, uses = defaultdict(list), defaultdict(list)
    for mesh in meshes:
        mi, lod = mesh["mesh_index"], mesh["lod_index"]
        groups[lod].append(mi)
        for j, slot in enumerate(mesh["slot_order"]):
            uses[slot].append(dict(mesh_index=mi, lod_index=lod, section_index=j))
    for lod, indices in groups.items():
        if lod < 0 or len(indices) > 1:
            warnings.append(f"LOD {lod}: review meshes {indices} separately")
    # No pairing inference for negative LOD markers or multi-mesh levels.
    levels = sorted(k for k in groups if k >= 0)
    transitions = []
    for left, right in zip(levels, levels[1:]):
        if len(groups[left]) != 1 or len(groups[right]) != 1:
            continue
        a, b = meshes[groups[left][0]], meshes[groups[right][0]]
        x, y = set(a["slot_order"]), set(b["slot_order"])
        reasons = []
        if right != left + 1:
            reasons.append("lod_gap")
        if x and y and not x.intersection(y):
            reasons.append("disjoint_slots")
        if a["slot_order"] != b["slot_order"] and sorted(a["slot_order"]) == sorted(b["slot_order"]):
            reasons.append("slot_reordered")
        if b["triangles"] > a["triangles"]:
            reasons.append("triangle_count_increase")
        if a["uv_layers"] != b["uv_layers"]:
            reasons.append("uv_count_change")
        added, dropped = sorted(y - x), sorted(x - y)
        if set(reasons) - {"slot_reordered"} or added:
            warnings.append(f"LOD {left} -> {right}: review before copying geometry; "
                            "may be a different part, material variant or LOD family")
        transitions.append(dict(from_lod=left, to_lod=right, reasons=reasons,
                                added_slots=added, dropped_slots=dropped))
    return groups, uses, transitions


def _report(resource):
    path = Path(resource)
    if path.is_dir():
        path /= RESOURCE_FILE
    if path.name != RESOURCE_FILE or path.is_symlink():
        raise CodecError("expected an unpacked Unit directory or resource.json")
    ir = _read_json(str(path))
    if ir.get("format") != "srkit/unit" or _uint(ir["type_id"], "type_id", 64) != TYPE_UNIT:
        raise CodecError("expected an unpacked srkit/unit")
    warnings = []
    version = _uint(ir["version"], "version")
    gpu_path = path.parent / "gpu.bin"
    gpu = None
    if ir["streams"] and ir["meshes"]:
        if version not in (OLD_UNIT_VERSION, NEW_UNIT_VERSION):
            warnings.append("unknown Unit version; metadata only")
        elif not gpu_path.is_file() or gpu_path.is_symlink():
            warnings.append("local gpu.bin unavailable; metadata only")
        else:
            gpu = gpu_path.read_bytes()
            if len(gpu) != _uint(ir["gpu_size"], "gpu_size"):
                raise CodecError("gpu.bin size differs from Unit metadata")
    meshes = []
    for i, row in enumerate(ir["meshes"]):
        try:
            meshes.append(_mesh(i, row, ir["streams"], gpu, version, warnings))
        except (CodecError, IndexError, KeyError, TypeError, ValueError) as exc:
            raise CodecError(f"mesh {i}: {exc}") from exc
    if not meshes:
        warnings.append("no meshes in this Unit")
    groups, uses, transitions = _overview(meshes, warnings)
    ids = defaultdict(list)
    for mat in ir["materials"]:
        ids[_uint(mat["slot_id"], "slot_id")].append(str(_uint(mat["material_id"], "material_id", 64)))
    slots = []
    for slot, refs in sorted(uses.items()):
        moved = len({r["section_index"] for r in refs}) > 1
        if moved:
            warnings.append(f"slot {slot}: section positions vary; check per-mesh bindings")
        if len(ids[slot]) != 1:
            warnings.append(f"slot {slot}: {len(ids[slot])} material bindings")
        slots.append(dict(slot_id=slot, material_ids=ids[slot], uses=refs,
                          section_index_varies=moved))
    return dict(ok=True, errors=[], warnings=warnings, file_id=str(_uint(ir["file_id"], "file_id", 64)),
                version=version, meshes=meshes, slots=slots, transitions=transitions,
                levels=[dict(lod_index=k, mesh_indices=groups[k]) for k in sorted(groups)],
                geometry_complete=bool(meshes) and all(m["bounds"] is not None for m in meshes))


def lod_report(resource, *, reference=None):
    """Summarize an unpacked Unit and optionally compare it with a baseline by mesh index."""
    report = _report(resource)
    if reference is not None:
        original = _report(reference)
        if report["file_id"] != original["file_id"]:
            raise CodecError("reference Unit FileID differs")
        before, after = original["meshes"], report["meshes"]
        differences = []
        for i, (a, b) in enumerate(zip(before, after)):
            changed = [k for k in a if a[k] != b[k]]
            if changed:
                differences.append({"mesh_index": i, "changed_fields": changed})
        old, new = len(before), len(after)
        report["comparison"] = dict(
            changed_meshes=differences, added_indices=list(range(old, new)),
            removed_indices=list(range(new, old)), slots_changed=original["slots"] != report["slots"],
            reference_warnings=original["warnings"], reference_geometry_complete=original["geometry_complete"],
            version_changed=original["version"] != report["version"])
    return report
