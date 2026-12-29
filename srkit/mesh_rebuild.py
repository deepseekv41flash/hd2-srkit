"""Topology-changing, template-based replacement of one or more local Unit meshes."""

from __future__ import annotations

import json
import math
from collections import Counter
from copy import deepcopy

from .errors import CodecError, ValidationError
from .geometry import _degenerate, _sections, validate_mesh
from .mesh_io import WorkspaceMesh, _decode
from .rebuild_buffers import rebuild_gpu, verify_rebuild
from .rebuild_vertices import encode_vertices
from .unit_tools import _encode, _json_bytes, _load, _readback, _replace, _sha


def _check_faces(section, old, mapping):
    """Keep pre-existing defects only when the original vertices survived."""
    previous = Counter(tuple(sorted(f)) for f in old["triangles"])
    retained_degenerate = Counter()
    seen = Counter()
    for j, face in enumerate(section["triangles"]):
        key = tuple(sorted(face))
        seen[key] += 1
        source = tuple(sorted(mapping[k] for k in face))
        points = [section["positions"][k] for k in face]
        if seen[key] > 1 and seen[key] > previous[source]:
            raise ValidationError(f"new duplicate triangle {j}")
        if _degenerate(*points):
            retained_degenerate[source] += 1
            if retained_degenerate[source] > previous[source] or any(
                    section["positions"][k] != old["positions"][mapping[k]] for k in face):
                raise ValidationError(f"degenerate triangle {j}")


def _prepare(mesh, candidate, stream, shading, max_displacement):
    ref = mesh.document
    sections = _sections(candidate, "mesh")
    if candidate.keys() != ref.keys():
        raise ValidationError("unexpected mesh document fields")
    for field in ("file_id", "mesh_index", "source_sha256"):
        if candidate[field] != ref[field]:
            raise ValidationError(f"{field} differs from reference")
    if len(sections) != len(ref["sections"]):
        raise ValidationError("keep the original section count and material bindings")
    stride = stream["vertex_stride"]
    parts, stored, peak, changed = [], [], 0.0, False
    templates_used = []
    for i, (old, section, addresses) in enumerate(zip(ref["sections"], sections, mesh.addresses)):
        if section.keys() - old.keys() - {"template_indices", "weights"}:
            raise ValidationError(f"section {i}: unexpected fields")
        for key in ("section_index", "material_slot_id"):
            if section[key] != old[key]:
                raise ValidationError(f"section {i}: {key} differs from destination")
        size = len(section["positions"])
        mapping = section.get("template_indices", list(range(len(addresses))))
        if (not isinstance(mapping, list) or len(mapping) != size or
                any(type(k) is not int or not 0 <= k < len(addresses) for k in mapping)):
            raise ValidationError(f"section {i}: need one valid source template_indices entry "
                                  "per vertex when changing the vertex count")
        if len({k for f in section["triangles"] for k in f}) != size:
            raise ValidationError(f"section {i}: remove unused vertices before rebuilding")
        templates_used.append(dict(section_index=i, source_vertices=len(addresses),
                                   output_vertices=size, distinct_templates=len(set(mapping)),
                                   using_template_zero=mapping.count(0)))
        if len(section["uv_layers"]) != len(old["uv_layers"]):
            raise ValidationError(f"section {i}: UV layer count differs from destination")
        try:
            _check_faces(section, old, mapping)
            gpu = mesh.blobs[1]
            templates = [gpu[addresses[k]:addresses[k] + stride] for k in mapping]
            data = encode_vertices(stream, int(mesh.ir["version"]), section, templates,
                                   shading=shading)
            if len(data) != size * stride:
                raise ValidationError("encoded vertex length mismatch")
            actual = dict(section, positions=[_decode(data, k * stride, mesh.fields[0], False)
                                              for k in range(size)])
            _check_faces(actual, old, mapping)
            for j, template in enumerate(mapping):
                start = old["positions"][template]
                peak = max(peak, math.dist(start, section["positions"][j]),
                           math.dist(start, actual["positions"][j]))
        except ValidationError as exc:
            raise ValidationError(f"section {i}: {exc} (checked input and GPU precision)") from exc
        changed |= (mapping != list(range(len(addresses))) or data != b"".join(templates)
                    or section["triangles"] != old["triangles"])
        parts.append((data, section["triangles"]))
        stored.append(actual)
    if max_displacement is not None and peak > max_displacement:
        raise ValidationError(f"vertex distance from template {peak} exceeds limit {max_displacement}")
    result = dict(candidate, sections=stored)
    after = validate_mesh(result, result)
    before = validate_mesh(ref, ref)
    if not after["ok"] or not before["ok"]:
        raise ValidationError(str(after["errors"] + before["errors"]))
    return parts, changed, dict(before=before["counts"], after=after["counts"],
                                bounds_before=before["bounds"], bounds_after=after["bounds"],
                                max_template_distance=peak, templates=templates_used,
                                warnings=after["warnings"])


def _same_layout(mesh, parts):
    """Keep buffer positions on single-mesh attribute edits, if sharing allows."""
    ref = mesh.document
    stream = int(mesh.ir["meshes"][ref["mesh_index"]]["stream_index"])
    stride = int(mesh.ir["streams"][stream]["vertex_stride"])
    changes, seen = {}, {}
    for section, bases, (raw, triangles) in zip(ref["sections"], mesh.addresses, parts):
        if section["triangles"] != triangles or len(raw) != len(bases) * stride:
            return None
        for i, base in enumerate(bases):
            data = raw[i*stride:(i+1)*stride]
            if seen.setdefault(base, data) != data:
                return None
            if data != mesh.blobs[1][base:base+stride]:
                changes[base] = data
    try:
        mesh._protect_other_meshes(changes)
    except CodecError:
        return None
    output = bytearray(mesh.blobs[1])
    for base, data in changes.items():
        output[base:base+stride] = data
    return bytes(output)


def _publish(mesh, original, metadata, gpu, expected):
    """Update both masters with verified backups, rolling back on an ordinary failure."""
    path = mesh.path
    target = path.parent / "gpu.bin"
    if (path.read_bytes() != original or _load(path)[1:] != (mesh.ir, mesh.payloads)
            or target.is_symlink()):
        raise ValidationError("Unit changed before apply, reload the source")
    updates = [(target, mesh.blobs[1], gpu), (path, original, metadata)]
    backups = {}
    try:
        for name, old, new in updates:
            if old != new:
                backups[name.name] = str(_replace(name, old, new))
        _, current_ir, current_payloads = _load(path)
        if _encode(current_ir, current_payloads, []) != expected:
            raise ValidationError("published Unit differs from verified rebuild")
    except BaseException as error:
        failed = []
        for name, old, new in reversed(updates):
            if name.name in backups:
                try:
                    _replace(name, new, old)
                except Exception:
                    failed.append(str(name))
        if failed:
            raise ValidationError(f"restore these files from backups {backups}: {failed}") from error
        raise
    return backups


def rebuild_meshes(resource, documents, *, shading="preserve", index_width=None,
                   max_displacement=None, expect_plan=None, apply=False):
    """documents maps destination mesh indices to mesh-v1 objects, all from one revision."""
    if not documents or any(type(i) is not int or i < 0 for i in documents):
        raise ValidationError("expected a nonempty set of mesh indices")
    if index_width not in (None, 32):
        raise ValidationError("only explicit promotion to 32-bit indices is supported")
    if max_displacement is not None and (type(max_displacement) not in (float, int)
            or not math.isfinite(max_displacement) or max_displacement < 0):
        raise ValidationError("expected a finite, non-negative displacement limit")
    replacements, reports = {}, []
    first = WorkspaceMesh.open(resource, min(documents))
    original = first.path.read_bytes()
    if json.loads(original) != first.ir:
        raise ValidationError("resource.json changed while opening the Unit")
    canonical, _ = _readback(first.ir, first.blobs)
    for index, document in sorted(documents.items()):
        mesh = first if index == min(documents) else WorkspaceMesh.open(resource, index)
        if mesh.blobs != first.blobs:
            raise ValidationError("all replacements must reference the same Unit revision")
        row = canonical["meshes"][index]
        si = row["stream_index"]
        stream = canonical["streams"][si]
        parts, changed, report = _prepare(mesh, document, stream, shading, max_displacement)
        if changed or (index_width == 32 and stream["index_buffer"]["type"] != 1):
            replacements[index] = parts
        reports.append(dict(report, mesh_index=index, stream_index=si, lod_index=row["lod_index"],
                            transform_index=row["transform_index"], replaced=index in replacements))
    before = first.blobs
    after = before
    warnings = list(first.warnings)
    mode = "unchanged"
    if replacements:
        ir = deepcopy(first.ir)
        # Keep display names, raw metadata, source information and derived views.
        layout = deepcopy(canonical)
        gpu = None
        if len(documents) == 1 and index_width is None:
            gpu = _same_layout(first, replacements[min(documents)])
        if gpu is None:
            mode = "relocate"
            gpu = rebuild_gpu(layout, before[1], replacements, index_width)
        else:
            mode = "in_place"
        if mode == "relocate":
            for stream, replacement in zip(ir["streams"], layout["streams"]):
                for key in ("num_vertices", "vertex_buffer", "index_buffer"):
                    stream[key] = replacement[key]
            for mesh, replacement in zip(ir["meshes"], layout["meshes"]):
                mesh["sections"] = replacement["sections"]
            ir["gpu_size"] = len(gpu)
        records = [r for r in ir["payloads"] if r["name"] == "gpu.bin" and not r.get("view")]
        if len(records) != 1:
            raise ValidationError("expected exactly one gpu.bin master")
        records[0].update(size=len(gpu), sha256=_sha(gpu)[:16])
        after = _encode(ir, {**first.payloads, "gpu.bin": gpu}, warnings)
        decoded, _ = _readback(ir, after)
        verify_rebuild(canonical, decoded, before, after, replacements)
        metadata = _json_bytes(ir, original)
        warnings.append("Original node bindings, culling metadata and physics are unchanged. "
                        "Check fit, skinning, lighting, clipping and every LOD in game.")
        if shading == "preserve":
            warnings.append("Normals and tangents are copied from the selected templates.")
        if any(r.get("view") and r["name"].startswith("mesh") for r in ir["payloads"]):
            warnings.append("Re-unpack to refresh existing read-only vertex and index dumps.")
    else:
        warnings.append("No change at GPU storage precision.")
    blobs = {name: dict(size_before=len(a), size_after=len(b), sha256_before=_sha(a),
                        sha256_after=_sha(b)) for name, a, b in zip(("toc", "gpu", "stream"), before, after)}
    plan = dict(file_id=str(first.ir["file_id"]), meshes=sorted(documents),
                shading=shading, index_width=index_width, blobs=blobs)
    digest = _sha(json.dumps(plan, sort_keys=True).encode())
    if expect_plan is not None and expect_plan != digest:
        raise ValidationError("plan digest differs from preview")
    result = dict(ok=True, errors=[], applied=False, changed=before != after,
                  file_id=first.ir["file_id"], mode=mode, meshes=reports, blobs=blobs,
                  plan_sha256=digest, warnings=list(dict.fromkeys(warnings)))
    if apply and before != after:
        result["backups"] = _publish(first, original, metadata, after[1], after)
        result["applied"] = True
    return result
