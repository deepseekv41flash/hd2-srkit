"""Physics inspection, guarded workspace edits and CLI entry points."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import struct

from .container.package import TocEntry
from .errors import CodecError, SrkitError
from .resources import decode_entry, encode_entry
from .resources.physics import apply_edit, parse_physics
from .transform_physics import match_nodes
from .transform_tools import list_transforms
from .unit_tools import _json_bytes, _replace
from .util.binary import StreamError
from .util.ids import NameTable, TYPE_PHYSICS
from .workspace import RESOURCE_FILE, _read_resource


def resource_path(resource):
    path = Path(resource)
    if path.is_dir():
        path /= RESOURCE_FILE
    if path.name != RESOURCE_FILE or path.is_symlink():
        raise CodecError("expected a workspace resource directory or resource.json")
    return path


@dataclass
class PhysicsResource:
    path: Path
    original: bytes
    ir: dict
    payloads: dict
    blobs: tuple
    layout: dict

    @classmethod
    def open(cls, resource, *, unit_id=None):
        path = Path(resource)
        if path.is_file() and path.suffix.lower() in (".phys", ".newphys"):
            blob = path.read_bytes()
            if len(blob) < 16:
                raise CodecError("physics: truncated standalone resource")
            fid = struct.unpack_from("<Q", blob, 8)[0]
            if unit_id is not None and fid != unit_id:
                raise CodecError("Physics and Unit FileIDs differ")
            ir = dict(format="srkit/raw", file_id=str(fid), type_id=str(TYPE_PHYSICS))
            return cls(path, blob, ir, {"toc.bin": blob}, (blob, b"", b""), parse_physics(blob, fid))
        path = resource_path(resource)
        original = path.read_bytes()
        ir, payloads = _read_resource(str(path), str(path.parent))
        if path.read_bytes() != original:
            raise CodecError("resource.json changed during read")
        if ir.get("format") not in ("srkit/physics", "srkit/raw") or int(ir.get("type_id", 0)) != TYPE_PHYSICS:
            raise CodecError("expected an unpacked Physics or raw Physics resource")
        fid = int(ir["file_id"])
        if unit_id is not None and unit_id != fid:
            raise CodecError("Physics and Unit FileIDs differ")
        entry = TocEntry(file_id=fid, type_id=TYPE_PHYSICS)
        blobs = encode_entry(ir, payloads, entry, NameTable())
        return cls(path, original, ir, payloads, blobs, parse_physics(blobs[0], fid))

    @property
    def digest(self):
        return sha256(self.blobs[0]).hexdigest()

    def links(self, tree):
        if self.layout["file_id"] != tree["file_id"]:
            raise CodecError("Physics and Unit FileIDs differ")
        return match_nodes(self.layout, tree["nodes"])


def inspect_physics(resource, *, unit=None):
    source = PhysicsResource.open(resource)
    view = source.layout
    warnings = list(view["warnings"])
    raw = source.ir["format"] == "srkit/raw"
    if raw:
        warnings.append("Read-only raw input. Unpack with the Physics codec to enable edits.")
    if view["unlinked_tagfiles"]:
        warnings.append("Unlinked TAG0 objects are inventoried without assigning them to a body.")
    report = dict(ok=True, errors=[], file=str(source.path), format=source.ir["format"],
                  source=source.ir.get("source"), file_id=view["file_id"], type_id=str(TYPE_PHYSICS),
                  toc_sha256=source.digest, source_sha256=sha256(source.payloads["toc.bin"]).hexdigest(),
                  edits=[{k: v for k, v in e.items() if k != "recipe"} for e in source.ir.get("edits", [])],
                  counts=view["counts"], layout=view,
                  can_set_mass=view["mass_editable"] and not raw, warnings=warnings)
    if unit is not None:
        tree = list_transforms(unit)
        report["links"] = source.links(tree)
        warnings.extend(tree["warnings"])
        warnings.append("Hash matches suggest node references. In-game binding is unverified.")
    return report


def edit_physics(resource, edit, *, apply=False, expect_plan=None):
    source = PhysicsResource.open(resource)
    if source.ir["format"] != "srkit/physics":
        raise CodecError("physics: unpack again without --raw before editing")
    toc, diff = apply_edit(source.blobs[0], source.layout, edit)
    expected = (toc, *source.blobs[1:])
    ir = dict(source.ir, edits=[*source.ir["edits"], edit])
    encoded = _json_bytes(ir, source.original)
    entry = TocEntry(file_id=int(ir["file_id"]), type_id=TYPE_PHYSICS)
    if encode_entry(json.loads(encoded), source.payloads, entry, NameTable()) != expected:
        raise CodecError("physics: edit replay differs from planned bytes")
    entry.set_data(*expected)
    decoded = decode_entry(entry, NameTable())
    fresh = {p.name: p.data for p in decoded.payloads}
    if decoded.ir["format"] != "srkit/physics" or encode_entry(decoded.ir, fresh, entry, NameTable()) != expected:
        raise CodecError("physics: edited resource failed lossless readback")
    result = dict(ok=True, errors=[], file=str(source.path), applied=False, op=edit["op"],
                  before_sha256=source.digest, toc_sha256=sha256(toc).hexdigest(), change=diff,
                  warnings=["Offline byte checks only. Runtime behaviour has not been tested."])
    if edit["op"] in ("forge", "resize"):
        from .variant_tools import _digest
        result["plan_sha256"] = _digest(dict(edit=edit, output=result["toc_sha256"]), expect_plan, "geometry plan")
        result["warnings"].extend(diff.get("warnings", []))
        if apply and not expect_plan:
            raise CodecError("physics: --apply requires --expect-plan from a geometry preview")
    if apply:
        if PhysicsResource.open(resource).payloads != source.payloads:
            raise CodecError("physics: source changed during edit")
        result.update(applied=True, backup=str(_replace(source.path, source.original, encoded)))
    return result


def _geometry(args):
    from .mesh_io import WorkspaceMesh
    from .physics_references import read_materials, unit_tree
    from .physics_scene import shape_graphs, project_colliders
    from .cli import load_names

    source = PhysicsResource.open(args.resource)
    layout = source.layout
    graphs = None
    if args.action != "preview" or args.colliders:
        materials = read_materials(Path(args.materials).read_bytes()) if args.materials else None
        graphs = shape_graphs(source.blobs[0], layout, body=args.body, materials=materials)
        if args.action == "shapes":
            return dict(ok=True, errors=[], warnings=layout["warnings"], file_id=layout["file_id"],
                        toc_sha256=source.digest, graphs=graphs)
    elif args.body is not None or args.materials or args.lod != 0:
        raise CodecError("physics preview: use --colliders with --body, --lod or --materials")
    if Path(args.unit).suffix.lower() == ".unit":
        if getattr(args, "mesh", None) is not None:
            raise CodecError("mesh overlay requires an unpacked Unit with GPU data")
        tree = unit_tree(args.unit, args.unit_id)
    else:
        if args.unit_id is not None:
            raise CodecError("supply --unit-id only for standalone .unit files")
        tree = list_transforms(args.unit, names=load_names(args) if args.action == "preview" else None)
    if tree["file_id"] != layout["file_id"]:
        raise CodecError("Physics and Unit FileIDs differ")
    scene = None if graphs is None else project_colliders(layout, graphs, tree, lod=args.lod)
    if args.action == "colliders":
        return dict(ok=True, errors=[], toc_sha256=source.digest, unit_sha256=tree["sha256"], **scene)
    from .physics_blender import export_physics
    geometry = None if args.mesh is None else WorkspaceMesh.open(args.unit, args.mesh).document
    return export_physics(layout, tree, args.output, blender=args.blender, geometry=geometry, colliders=scene)


def _dispatch(args):
    if args.action == "resize":
        edit = dict(op="resize", sha256_hex=args.sha256.lower(), body=args.body, child=args.child,
                    radius=args.radius, length=args.length)
        return edit_physics(args.resource, edit, apply=args.apply, expect_plan=args.expect_plan)
    if args.action == "vehicle":
        from .physics_vehicle import vehicle_fields
        source = PhysicsResource.open(args.resource)
        info = vehicle_fields(source.blobs[0], source.layout)
        writable = source.ir["format"] == "srkit/physics" and info["verified_profile"]
        warnings = [] if writable else ["Read-only input or unverified vehicle template."]
        if not writable:
            for field in info["fields"].values():
                field["editable"] = False
        return dict(ok=True, errors=[], warnings=warnings, file_id=source.layout["file_id"],
                    toc_sha256=source.digest, **info)
    if args.action == "set-vehicle":
        edit = dict(op="vehicle", sha256_hex=args.sha256.lower(), field=args.field,
                    slot=args.slot, offset=args.offset, expect=args.expect, value=args.value)
        return edit_physics(args.resource, edit, apply=args.apply)
    if args.action == "inspect":
        return inspect_physics(args.resource, unit=args.unit)
    if args.action == "pack":
        from .physics_pack import pack_physics
        return pack_physics(args.resource, args.unit, args.output, args.name, bones=args.bones,
                            state_machine=args.state_machine, expect_plan=args.expect_plan, apply=args.apply,
                            clone_key=args.clone_key, inventories=args.inventory)
    if args.action in ("preview", "shapes", "colliders"):
        return _geometry(args)
    if args.action == "forge":
        from .physics_forge import load_recipe
        edit = dict(op="forge", sha256_hex=args.sha256.lower(), recipe=load_recipe(args.recipe))
        return edit_physics(args.resource, edit, apply=args.apply, expect_plan=args.expect_plan)
    edit = dict(body=args.body, sha256_hex=args.sha256.lower())
    if args.action == "set-mass":
        edit.update(op="mass", offset=args.offset, expect=args.expect, mass=args.mass)
    else:
        edit.update(op="transplant", child=args.child, donor_body=args.donor_body, donor_child=args.donor_child)
    return edit_physics(args.resource, edit, apply=args.apply)


def _run(args):
    try:
        result = _dispatch(args)
        output = json.dumps(result, indent=None if args.json else 2, allow_nan=False)
    except (SrkitError, StreamError, OSError, KeyError, IndexError, AttributeError, TypeError,
            ValueError, OverflowError, struct.error) as exc:
        result = dict(ok=False, errors=[str(exc)], warnings=[], applied=False)
        output = json.dumps(result)
    print(output)
    return int(not result["ok"])


def register_physics_commands(sub):
    group = sub.add_parser("physics", help="inspect Physics, edit verified fields and check same-ID resources")
    actions = group.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("inspect", help="inspect effective bytes, B/R records, shapes and Havok tags")
    mass = actions.add_parser("set-mass", help="edit a verified vehicle mass candidate")
    shape = actions.add_parser("transplant", help="copy a compatible baked shape within the same Physics")
    forge = actions.add_parser("forge", help="preview a verified vehicle compound recipe")
    resize = actions.add_parser("resize", help="experimental fixed-layout sphere or capsule dimensions")
    vehicle = actions.add_parser("vehicle", help="inspect wheel groups and fields of a known VR layout")
    change = actions.add_parser("set-vehicle", help="edit one verified vehicle field slot")
    shapes = actions.add_parser("shapes", help="read local shape trees, instance transforms and LOD slots")
    colliders = actions.add_parser("colliders", help="project supported collision shapes into model space")
    view = actions.add_parser("preview", help="export a Blender diagnostic scene or PNG")
    pack = actions.add_parser("pack", help="plan or build a same-ID Unit and Physics package")
    for command in (inspect, mass, shape, view, pack, forge, shapes, colliders, vehicle, change, resize):
        command.add_argument("resource", help="Physics directory or resource.json. Read-only inputs also accept .phys and .newphys")
        command.add_argument("--json", action="store_true", help="compact JSON")
        command.set_defaults(func=_run)
    for command in (inspect, view, pack, colliders):
        command.add_argument("--unit", required=command is not inspect, help="same-ID Unit resource")
    for command in (mass, shape, pack, forge, change, resize):
        command.add_argument("--apply", action="store_true", help="write after validation, default preview only")
    for command in (mass, shape, resize):
        command.add_argument("--body", type=int, required=True)
        command.add_argument("--sha256", required=True, help="current toc_sha256 from physics inspect")
    mass.add_argument("--offset", type=lambda v: int(v, 0), required=True)
    mass.add_argument("--expect", type=float, required=True)
    mass.add_argument("--mass", type=float, required=True)
    for option in ("--child", "--donor-body", "--donor-child"):
        shape.add_argument(option, type=int, required=True)
    view.add_argument("--mesh", type=int)
    view.add_argument("--colliders", action="store_true", help="draw model-space collider overlays")
    for command in (view, colliders, shapes):
        command.add_argument("--body", type=int, help="restrict to one actor")
        command.add_argument("--materials", help="optional global Havok properties binary")
    for command in (view, colliders):
        command.add_argument("--lod", type=int, default=0, help="Havok LOD slot (0..7)")
        command.add_argument("--unit-id", type=lambda v: int(v, 0), help="required for bare .unit files")
    forge.add_argument("--recipe", required=True, help="JSON compound recipe")
    resize.add_argument("--child", type=int, required=True)
    resize.add_argument("--radius", type=float, required=True)
    resize.add_argument("--length", type=float, help="capsule endpoint separation")
    resize.add_argument("--expect-plan", help="plan_sha256 from preview, required for --apply")
    forge.add_argument("--sha256", required=True)
    forge.add_argument("--expect-plan", help="plan_sha256 from preview, required for --apply")
    change.add_argument("--sha256", required=True)
    change.add_argument("--field", required=True)
    change.add_argument("--slot", required=True, type=int)
    change.add_argument("--offset", required=True, type=lambda v: int(v, 0))
    change.add_argument("--expect", required=True, type=float)
    change.add_argument("--value", required=True, type=float)
    view.add_argument("--blender")
    view.add_argument("--hashlists")
    view.add_argument("-o", "--output", required=True, help="new .blend or .png")
    pack.add_argument("--bones")
    pack.add_argument("--state-machine")
    pack.add_argument("--clone-key", help="experimental new ID sharing the original upper 32 bits")
    pack.add_argument("--inventory", action="append", help="additional archive directory to check for ID collisions")
    pack.add_argument("--name", required=True, help="output package filename")
    pack.add_argument("-o", "--output", required=True, help="new output directory")
    pack.add_argument("--expect-plan", help="plan_sha256 from preview, required for --apply")
