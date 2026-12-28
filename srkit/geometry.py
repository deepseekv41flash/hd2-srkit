"""Offline geometry and assembly checks for one srkit/mesh-v1 document.

Coordinates, distances and tolerances use the mesh's local coordinate system.
Each section has its own vertex numbering. Vertices on material boundaries
may be represented more than once, so boundary edges are advisory.
"""

from __future__ import annotations

import math
import re

__all__ = ["validate_mesh"]

_FLOAT_MAX = float.fromhex("0x1.fffffep127")


def _uint(value, path):
    if type(value) is not int or not 0 <= value < 2**32:
        raise ValueError(f"{path}: expected uint32")
    return value


def _distance_limit(value, path):
    if type(value) not in (int, float) or value < 0 or not math.isfinite(value):
        raise ValueError(f"{path}: expected a finite non-negative distance")
    return value


def _array(value, path):
    if not isinstance(value, list):
        raise ValueError(f"{path}: expected an array")
    return value


def _vectors(values, size, path):
    for i, vector in enumerate(_array(values, path)):
        if (not isinstance(vector, list) or len(vector) != size or
                any(type(c) not in (int, float) or not -_FLOAT_MAX <= c <= _FLOAT_MAX
                    for c in vector)):
            raise ValueError(f"{path}[{i}]: expected {size} finite float32 components")


def _sections(doc, path):
    if not isinstance(doc, dict) or doc.get("format") != "srkit/mesh-v1":
        raise ValueError(f"{path}.format: expected srkit/mesh-v1")
    file_id = doc.get("file_id")
    if (not isinstance(file_id, str) or not re.fullmatch("[0-9]{1,20}", file_id)
            or int(file_id) >= 2**64):
        raise ValueError(f"{path}.file_id: expected decimal uint64 string")
    digest = doc.get("source_sha256")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", digest):
        raise ValueError(f"{path}.source_sha256: expected 64 hex digits")
    _uint(doc.get("mesh_index"), f"{path}.mesh_index")
    sections = _array(doc.get("sections"), f"{path}.sections")
    if not sections:
        raise ValueError(f"{path}.sections: mesh contains no sections")
    seen = set()
    for i, section in enumerate(sections):
        name = f"{path}.sections[{i}]"
        if not isinstance(section, dict):
            raise ValueError(f"{name}: expected a section object")
        index = _uint(section.get("section_index"), f"{name}.section_index")
        if index in seen:
            raise ValueError(f"{name}: duplicate section_index {index}")
        seen.add(index)
        _uint(section.get("material_slot_id"), f"{name}.material_slot_id")
        _vectors(section.get("positions"), 3, f"{name}.positions")
        count = len(section["positions"])
        layers = _array(section.get("uv_layers"), f"{name}.uv_layers")
        for j, layer in enumerate(layers):
            key = f"{name}.uv_layers[{j}]"
            _vectors(layer, 2, key)
            if len(layer) != count:
                raise ValueError(f"{key}: expected {count} UV pairs")
        triangles = _array(section.get("triangles"), f"{name}.triangles")
        if not triangles:
            raise ValueError(f"{name}: section contains no triangles")
        for j, face in enumerate(triangles):
            if (not isinstance(face, list) or len(face) != 3 or
                    any(type(k) is not int or not 0 <= k < count for k in face)):
                raise ValueError(f"{name}.triangles[{j}]: expected 3 indices in [0, {count})")
    return sections


def _bounds(sections):
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for section in sections:
        for v in section["positions"]:
            for i in range(3):
                if v[i] < lo[i]:
                    lo[i] = v[i]
                if v[i] > hi[i]:
                    hi[i] = v[i]
    return {"min": lo, "max": hi, "size": [b - a for a, b in zip(lo, hi)]}


def _degenerate(a, b, c):
    x, y, z = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    u, v, w = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    return y * w == z * v and z * u == x * w and x * v == y * u


def _geometry(section, original, report):
    index = section["section_index"]
    vertices = section["positions"]
    n = len(vertices)
    result = {"section_index": index, "vertices": n,
              "triangles": len(section["triangles"]), "uv_layers": len(section["uv_layers"])}
    if original is not None:
        for field in ("section_index", "material_slot_id", "triangles"):
            if section[field] != original[field]:
                raise ValueError(f"section {index}: changed {field} relative to reference")
        if n != len(original["positions"]):
            raise ValueError(f"section {index}: vertex count differs from reference")
        if len(section["uv_layers"]) != len(original["uv_layers"]):
            raise ValueError(f"section {index}: uv_layers count differs from reference")
        before = original["positions"]
        result["max_displacement"] = max(map(math.dist, vertices, before), default=0.0)

    # Use one packed integer per undirected edge. Do not retain adjacency
    # lists or count edges shared only through duplicated seam vertices.
    edges = {}
    existing = new = 0
    for i, (a, b, c) in enumerate(section["triangles"]):
        if _degenerate(vertices[a], vertices[b], vertices[c]):
            if original is not None and _degenerate(before[a], before[b], before[c]):
                existing += 1
            else:
                if not new:
                    first = i
                new += 1
            continue
        for x, y in ((a, b), (b, c), (c, a)):
            key = x * n + y if x < y else y * n + x
            edges[key] = edges.get(key, 0) + 1
    if new:
        report["errors"].append(f"section {index}: {new} degenerate triangles "
                                f"(first at triangles[{first}])")
    if existing:
        report["warnings"].append(f"section {index}: {existing} pre-existing degenerate triangles")
    result["degenerate_triangles"] = existing + new
    result["boundary_edges"] = sum(count == 1 for count in edges.values())
    result["non_manifold_edges"] = sum(count > 2 for count in edges.values())
    for field in ("boundary_edges", "non_manifold_edges"):
        if result[field]:
            report["warnings"].append(f"section {index}: {field}={result[field]}")
    return result


def _check_anchors(anchors, sections, baseline, report):
    lookup = {s["section_index"]: (s["positions"], r["positions"])
              for s, r in zip(sections, baseline)}
    report["anchors"] = []
    for i, anchor in enumerate(_array(anchors, "anchors")):
        path = f"anchors[{i}]"
        if not isinstance(anchor, dict):
            raise ValueError(f"{path}: expected a vertex anchor object")
        si = _uint(anchor.get("section_index"), f"{path}.section_index")
        vi = _uint(anchor.get("vertex_index"), f"{path}.vertex_index")
        limit = _distance_limit(anchor.get("tolerance"), f"{path}.tolerance")
        if si not in lookup or vi >= len(lookup[si][0]):
            raise ValueError(f"{path}: section {si}, vertex {vi} out of bounds")
        current, before = lookup[si]
        distance = math.dist(current[vi], before[vi])
        report["anchors"].append({"section_index": si, "vertex_index": vi,
                                  "tolerance": limit, "displacement": distance,
                                  "ok": distance <= limit})
        if distance > limit:
            report["errors"].append(f"{path}: section {si}, vertex {vi} displacement "
                                    f"{distance} exceeds tolerance {limit}")


def validate_mesh(document, reference=None, *, anchors=None, max_displacement=None) -> dict:
    """Check shape, topology and local vertex constraints without changing either input.

    Pass the original mesh as reference to enforce fixed topology and allow
    pre-existing zero-area triangles at their original indices. UV values may
    change but each layer must still have one pair per vertex. Each anchor is
    a dict with section_index, vertex_index and a non-negative tolerance.
    """
    report = {"ok": False, "errors": [], "warnings": []}
    try:
        sections = _sections(document, "mesh")
        baseline = None
        if reference is not None:
            baseline = sections if reference is document else _sections(reference, "reference")
            for field in ("file_id", "mesh_index", "source_sha256"):
                if document[field] != reference[field]:
                    raise ValueError(f"{field} differs from reference")
            if len(baseline) != len(sections):
                raise ValueError("section count differs from reference")
        elif anchors is not None or max_displacement is not None:
            raise ValueError("anchors and max_displacement require a reference")
        report["sections"] = [
            _geometry(s, baseline[i] if baseline is not None else None, report)
            for i, s in enumerate(sections)
        ]
        report["counts"] = {"sections": len(sections),
                            "vertices": sum(len(s["positions"]) for s in sections),
                            "triangles": sum(len(s["triangles"]) for s in sections)}
        report["bounds"] = _bounds(sections)
        if baseline is not None:
            report["reference_bounds"] = _bounds(baseline)
            peak = max(s["max_displacement"] for s in report["sections"])
            report["max_displacement"] = peak
            if max_displacement is not None and peak > _distance_limit(
                    max_displacement, "max_displacement"):
                report["errors"].append(f"max_displacement {peak} exceeds limit {max_displacement}")
            if anchors is not None:
                _check_anchors(anchors, sections, baseline, report)
    except (ValueError, OverflowError) as error:
        report["errors"].append(str(error))
    report["ok"] = not report["errors"]
    return report
