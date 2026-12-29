"""Build a read-only Blender diagnostic from a Physics layout and a full Unit tree."""

from __future__ import annotations

import tempfile
from pathlib import Path

from .blender_bridge import _check_output, _publish, _run
from .errors import CodecError
from .geometry import validate_mesh
from .transform_physics import match_nodes

__all__ = ["export_physics"]


def _prepare(layout, tree, geometry):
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
    # A TAG0 inside a compound or an unlinked record has no proven placement.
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
    summary = dict(file_id=layout["file_id"], mesh_index=mesh_index, mesh_node=mesh_node,
                   counts=matches["counts"], references=refs, warnings=warnings,
                   shapes=shapes, shape_count=len(shapes))
    return dict(summary=summary, nodes=[nodes[i] for i in sorted(needed)], sections=sections)


def export_physics(physics_ir, transform_report, output, *, blender=None, geometry=None):
    """Write a new .blend or .png. Input records come from the codec and list_transforms."""
    output = Path(output)
    suffix = output.suffix.lower()
    if suffix not in (".blend", ".png"):
        raise CodecError("Physics preview requires a .blend or .png output")
    _check_output(output)
    job = _prepare(physics_ir, transform_report, geometry)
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
