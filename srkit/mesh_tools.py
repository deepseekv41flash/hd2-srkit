"""CLI for editing a mesh in its original Unit vertex buffers."""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path

from . import blender_bridge
from .errors import CodecError, SrkitError
from .geometry import validate_mesh
from .lod_report import lod_report
from .mesh_io import WorkspaceMesh
from .mesh_rebuild import rebuild_meshes
from .unit_tools import _encode, _load, _readback
from .util.binary import StreamError


def inspect_meshes(resource):
    _, ir, payloads = _load(resource)
    warnings = []
    unit, _ = _readback(ir, _encode(ir, payloads, warnings))
    meshes = []
    for i, mesh in enumerate(unit["meshes"]):
        sections = mesh["sections"]
        si = mesh["stream_index"]
        stream = unit["streams"][si] if si < len(unit["streams"]) else None
        meshes.append({
            "mesh_index": i, "mesh_id": mesh["mesh_id"], "lod_index": mesh["lod_index"],
            "stream_index": si, "transform_index": mesh["transform_index"],
            "local_geometry": bool(stream and sections),
            "components": [f"{c['type_name']}:{c['format_name']}"
                           for c in stream["components"]] if stream else [],
            "sections": sections,
        })
    return dict(ok=True, errors=[], warnings=warnings, file_id=unit["file_id"], meshes=meshes)


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _read(path, index, blender):
    if path.is_dir() or path.name == "resource.json":
        return WorkspaceMesh.open(path, index if index is not None else 0).document, True
    if index is not None:
        raise CodecError("--mesh selects a mesh within a unit, not an interchange file")
    if path.suffix.lower() == ".blend":
        return blender_bridge.read_blend(path, blender=blender), False
    if path.suffix.lower() == ".json":
        return _json(path), False
    raise CodecError("expected an unpacked unit, mesh JSON or srkit .blend")


def _save(document, output, blender):
    if output.suffix.lower() == ".blend":
        return blender_bridge.export_blend(document, output, blender=blender)
    if output.suffix.lower() != ".json" or output.name.lower() == "resource.json":
        raise CodecError("output must be a mesh .json or .blend file")
    output.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(document, separators=(",", ":"), allow_nan=False)
    with output.open("x", encoding="utf-8") as handle:
        handle.write(text)
    return {"file": str(output)}


def _transform(document, scale, pivot, translate):
    if not all(math.isfinite(x) for x in (*scale, *pivot, *translate)) or min(scale) <= 0:
        raise CodecError("transform requires finite values and positive scale factors")
    for section in document["sections"]:
        for vertex in section["positions"]:
            for i, x in enumerate(vertex):
                if scale[i] != 1.0:
                    x = (x - pivot[i]) * scale[i] + pivot[i]
                vertex[i] = x + translate[i]
    return document


def _constraints(args):
    anchors = _json(args.anchors) if args.anchors else None
    if args.anchors and not isinstance(anchors, list):
        raise CodecError("anchors must be a JSON array")
    return dict(anchors=anchors, max_displacement=args.max_displacement)


def _run(args):
    action = args.action
    if action == "rebuild":
        if args.save_document and (args.apply or args.also or args.save_document.suffix.lower() != ".json"):
            raise CodecError("--save-document requires a single mesh preview and a new .json path")
        documents = {}
        blend = False
        for number, file in [(args.mesh, args.input), *args.also]:
            index, path = int(number), Path(file)
            if index in documents:
                raise CodecError(f"duplicate mesh index {index}")
            if path.suffix.lower() == ".blend":
                reference = WorkspaceMesh.open(args.resource, index).document
                documents[index] = blender_bridge.read_rebuild(path, reference, blender=args.blender)
                blend = True
            elif path.suffix.lower() == ".json":
                documents[index] = _json(path)
            else:
                raise CodecError("rebuild expects .json or .blend files")
        result = rebuild_meshes(args.resource, documents, shading=args.shading,
                                index_width=args.index_width, max_displacement=args.max_displacement,
                                expect_plan=args.expect_plan, apply=args.apply)
        if blend:
            result["warnings"].append("Check srkit_vertex_index on new Blender vertices. "
                                      "Blender may interpolate it or default to 0.")
        if args.save_document:
            result.update(_save(documents[args.mesh], args.save_document, None))
        return result
    if action == "inspect":
        return inspect_meshes(args.resource)
    if action == "lod-report":
        return lod_report(args.resource, reference=args.reference)
    if action == "set-triangle":
        mesh = WorkspaceMesh.open(args.resource, args.mesh)
        return mesh.set_triangle(args.section, args.triangle, args.expect, args.indices,
                                 apply=args.apply)
    if action == "transform":
        mesh = WorkspaceMesh.open(args.resource, args.mesh)
        doc = _transform(mesh.document, args.scale, args.pivot, args.translate)
        return mesh.edit(doc, apply=args.apply, **_constraints(args))
    if action == "import":
        doc, is_unit = _read(args.input, None, args.blender)
        if is_unit:
            raise CodecError("import needs a mesh JSON or srkit .blend file")
        mesh = WorkspaceMesh.open(args.resource, doc["mesh_index"])
        return mesh.edit(doc, apply=args.apply, **_constraints(args))

    doc, is_unit = _read(args.input, args.mesh, args.blender)
    if action == "validate":
        if args.reference:
            if is_unit:
                raise CodecError("pass an edited .json or .blend with --reference UNIT")
            mesh = WorkspaceMesh.open(args.reference, doc["mesh_index"])
            return mesh.edit(doc, **_constraints(args))
        return validate_mesh(doc, doc if is_unit else None, **_constraints(args))

    # A preview can help diagnose existing zero-area faces. Invalid indices
    # and malformed attributes must never reach Blender.
    report = validate_mesh(doc, doc)
    if report["ok"]:
        if action == "export":
            report.update(_save(doc, args.output, args.blender))
        else:
            report.update(blender_bridge.preview(doc, args.output, blender=args.blender,
                                                 size=args.size))
        report.update(mesh_index=doc["mesh_index"], file_id=doc["file_id"],
                      source_sha256=doc["source_sha256"])
    return report


def run_mesh(args):
    try:
        result = _run(args)
    except (SrkitError, StreamError, OSError, KeyError, IndexError, AttributeError, TypeError,
            ValueError, OverflowError, struct.error) as error:
        result = {"ok": False, "errors": [str(error)], "warnings": [], "applied": False}
    print(json.dumps(result, indent=None if args.json else 2, allow_nan=False))
    return int(not result["ok"])


def register_mesh_commands(sub):
    mesh = sub.add_parser("mesh", help="inspect, edit and rebuild local Unit geometry")
    actions = mesh.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("inspect", help="list meshes, LODs, material slots and streams")
    lod = actions.add_parser("lod-report", help="trace slots, UVs and geometry across LODs")
    lod.add_argument("--reference", type=Path, help="compare with an unpacked copy of the same Unit")
    export = actions.add_parser("export", help="export an editable .json or .blend")
    validate = actions.add_parser("validate", help="check geometry and optional assembly constraints")
    preview = actions.add_parser("preview", help="render seven views using headless Blender")
    load = actions.add_parser("import", help="preview or apply positions and UVs to gpu.bin")
    transform = actions.add_parser("transform", help="scale about a pivot, then translate a mesh")
    face = actions.add_parser("set-triangle", help="change one index triple using exported vertex IDs")
    rebuild = actions.add_parser("rebuild", help="replace topology and relocate GPU buffers")
    rebuild.add_argument("resource", type=Path, help="unpacked Unit directory or resource.json")
    rebuild.add_argument("input", type=Path, help="edited .json or srkit .blend")
    rebuild.add_argument("--mesh", type=int, required=True, help="destination mesh index")
    rebuild.add_argument("--also", nargs=2, action="append", default=[], metavar=("INDEX", "FILE"),
                         help="rebuild an additional mesh from the same original Unit")
    rebuild.add_argument("--shading", choices=["preserve", "normals", "tangent-space"],
                         default="preserve")
    rebuild.add_argument("--index-width", type=int, choices=[32], help="promote affected streams")
    rebuild.add_argument("--blender", help="Blender executable")
    rebuild.add_argument("--max-displacement", type=float, help="limit distance from template vertex")
    rebuild.add_argument("--expect-plan", help="require the digest from a prior preview")
    rebuild.add_argument("--save-document", type=Path, metavar="NEW.json",
                         help="save a single validated input including Blender template indices")
    rebuild.add_argument("--apply", action="store_true", help="back up and update Unit metadata and GPU")
    rebuild.add_argument("--json", action="store_true", help="compact JSON")
    rebuild.set_defaults(func=run_mesh)
    for command in (inspect, lod, export, validate, preview, load, transform, face):
        command.add_argument("--json", action="store_true", help="emit compact JSON")
        command.set_defaults(func=run_mesh)
    for command in (inspect, lod, load, transform, face):
        command.add_argument("resource", help="unpacked Unit directory or resource.json")
    for command in (export, validate, preview, load):
        command.add_argument("input", type=Path, help="mesh .json or .blend" if command == load
                            else "unpacked Unit, mesh .json or srkit .blend")
        command.add_argument("--blender", help="Blender executable (default SRKIT_BLENDER or PATH)")
    for command in (export, validate, preview, transform, face):
        command.add_argument("--mesh", type=int, required=command in (transform, face),
                             help="mesh index within a Unit (default 0 for read operations)")
    for command in (export, preview):
        command.add_argument("-o", "--output", type=Path, required=True,
                             help="new .json/.blend file" if command == export else "PNG directory")
    for command in (validate, load, transform):
        command.add_argument("--anchors", type=Path, help="vertex constraints as JSON array")
        command.add_argument("--max-displacement", type=float, help="maximum local vertex movement")
    for command in (load, transform, face):
        command.add_argument("--apply", action="store_true", help="back up and update gpu.bin")
    validate.add_argument("--reference", type=Path, help="check against unpacked destination Unit")
    preview.add_argument("--size", type=int, default=512, help="square PNG size (64-2048)")
    face.add_argument("--section", required=True, type=int)
    face.add_argument("--triangle", required=True, type=int)
    face.add_argument("--expect", required=True, type=int, nargs=3)
    face.add_argument("--indices", required=True, type=int, nargs=3)
    for flag, default in (("--scale", 1.0), ("--pivot", 0.0), ("--translate", 0.0)):
        transform.add_argument(flag, nargs=3, type=float, metavar=("X", "Y", "Z"),
                               default=[default] * 3)
