"""Build a read-only Blender diagnostic from a Physics layout and a full Unit tree."""

from __future__ import annotations

from collections import Counter
import math
import tempfile
from pathlib import Path

from .blender_bridge import _check_output, _publish, _run
from .errors import CodecError
from .geometry import validate_mesh
from .transform_physics import match_nodes

__all__ = ["export_physics"]


def _vector(values, length=3):
    return (isinstance(values, (list, tuple)) and len(values) == length
            and all(type(v) in (float, int) and math.isfinite(v) for v in values))


def _overlay(summary, colliders):
    """Check model-space geometry before it reaches Blender's mesh constructor."""
    if colliders.get("file_id", summary["file_id"]) != summary["file_id"]:
        raise CodecError("Collider and Unit FileIDs differ")
    counts, points = Counter(), 0
    for i, instance in enumerate(colliders["instances"]):
        kind, shape = instance["kind"], instance["shape"]
        m = instance["matrix"]
        if (not _vector(m, 16) or any(abs(a-b) > 1e-5
                                      for a, b in zip(m[3::4], (0, 0, 0, 1)))):
            raise CodecError(f"Collider {i} requires a finite affine matrix")
        if kind != shape["kind"] or kind not in ("box", "sphere", "capsule", "convex"):
            raise CodecError(f"Unsupported collider kind at index {i}")
        if kind in ("box", "convex"):
            vertices = shape["vertices"]
            if (not vertices or (kind == "box" and (len(vertices) != 8 or not _vector(shape["center"])))
                    or any(not _vector(v) for v in vertices)):
                raise CodecError(f"Invalid collider vertices at index {i}")
            if kind == "convex":
                triangles = shape["triangles"]
                if any(len(t) != 3 or any(type(v) is not int or not 0 <= v < len(vertices)
                                          for v in t) or len(set(t)) != 3 for t in triangles):
                    raise CodecError(f"Invalid convex triangle at index {i}")
                points += int(not triangles)
        else:
            keys = ("center",) if kind == "sphere" else ("a", "b")
            if (not all(_vector(shape[k]) for k in keys) or not _vector([shape["radius"]], 1)
                    or shape["radius"] <= 0):
                raise CodecError(f"Invalid {kind} geometry at index {i}")
        counts[kind] += 1
    warnings = summary["warnings"]
    for warning in colliders.get("warnings", []):
        if warning not in warnings:
            warnings.append(warning)
    if counts["box"] or counts["convex"]:
        warnings.append("Box and convex hulls show stored cores, without convex radius expansion.")
    if points:
        warnings.append(f"{points} convex hulls lack a face table and are shown as vertices only.")
    summary.update(colliders=colliders, collider_count=len(colliders["instances"]),
                   collider_kinds=dict(counts), point_cloud_count=points)


def _prepare(layout, tree, geometry, colliders=None):
    if layout["file_id"] != tree["file_id"]:
        raise CodecError("Physics and Unit FileIDs differ")
    nodes = tree["nodes"]
    if not tree.get("matrix_consistent"):
        raise CodecError("Physics preview requires a consistent Unit transform tree")
    if len(nodes) != tree["node_count"] or any(n["index"] != i for i, n in enumerate(nodes)):
        raise CodecError("Physics preview requires the complete, unfiltered Unit transform tree")
    matches = match_nodes(layout, nodes)
    refs = matches["references"]
    warnings = [*layout.get("warnings", []), *tree.get("warnings", [])]
    if colliders is None:
        warnings.append("Markers indicate Unit node hash matches. In-game binding is unverified.")
        if matches["counts"]["unique"] < len(refs):
            warnings.append("Only unique nonzero node matches have spatial markers.")
    mesh_index = mesh_node = None
    sections = []
    if geometry is not None:
        report = validate_mesh(geometry, geometry)
        if not report["ok"]:
            raise CodecError("; ".join(report["errors"]))
        if geometry["file_id"] != tree["file_id"]:
            raise CodecError("Mesh and Unit FileIDs differ")
        mesh_index = geometry["mesh_index"]
        owners = [n["index"] for n in nodes if mesh_index in n["meshes"]]
        if len(owners) != 1:
            raise CodecError(f"Expected one Unit node for mesh {mesh_index}")
        mesh_node = owners[0]
        sections = [{k: s[k] for k in ("section_index", "positions", "triangles")}
                    for s in geometry["sections"]]
        warnings.append("Mesh shown at its static Unit transform without skinning or animation.")
    for ref in refs:
        if ref["node_index"] is not None:
            node = nodes[ref["node_index"]]
            ref.update(node_name=node.get("name"), parent_index=node["parent_index"],
                       world_position=node["matrix"][12:15])
    # Include ancestors, even those with no direct physics reference.
    needed = set()
    for index in [mesh_node, *(r["node_index"] for r in refs)]:
        while index is not None and index not in needed:
            needed.add(index)
            index = nodes[index]["parent_index"]
    summary = dict(file_id=layout["file_id"], mesh_index=mesh_index, mesh_node=mesh_node,
                   counts=matches["counts"], references=refs, warnings=warnings)
    job = dict(summary=summary, nodes=[nodes[i] for i in sorted(needed)], sections=sections)
    if colliders is not None:
        _overlay(summary, colliders)
        return job
    # Default view retains the original independent SH thumbnails.
    shapes = []
    for body in layout["bodies"]:
        for child in body["children"]:
            primitive = child.get("shape")
            if primitive and primitive.get("kind") in ("sphere", "capsule", "box"):
                shapes.append(dict(b_index=body["index"], r_index=child["index"],
                                   kind="R", primitive=primitive))
    if shapes:
        warnings.append("SH shapes use independent local frames. Unit placement is unknown.")
    if any(s["primitive"]["kind"] == "box" for s in shapes):
        warnings.append("Boxes show the eight stored vertices, without convex radius expansion.")
    if len(shapes) < sum(len(b["children"]) for b in layout["bodies"]):
        warnings.append("Some child records have no supported direct SH primitive.")
    summary.update(shapes=shapes, shape_count=len(shapes))
    return job


def export_physics(physics_ir, transform_report, output, *, blender=None, geometry=None,
                   colliders=None):
    """Write a new .blend or .png. Input records come from the codec and list_transforms."""
    output = Path(output)
    suffix = output.suffix.lower()
    if suffix not in (".blend", ".png"):
        raise CodecError("Physics preview requires a .blend or .png output")
    _check_output(output)
    job = _prepare(physics_ir, transform_report, geometry, colliders)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="srkit-") as tmp:
        folder = Path(tmp).resolve()
        job.update(action="preview" if suffix == ".png" else "export")
        result = _run(job, folder, blender, worker_name="physics_worker.py")
        source = folder / ("physics" + suffix)
        signature = b"BLENDER" if suffix == ".blend" else b"\x89PNG\r\n\x1a\n"
        if not source.is_file():
            raise CodecError(f"Missing Blender output: {source.name}")
        with source.open("rb") as f:
            if f.read(len(signature)) != signature:
                raise CodecError(f"Invalid Blender output: {source.name}")
        _publish(source, output)
    return dict(ok=True, file=str(output), errors=[], **job["summary"], **result)
