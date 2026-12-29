"""Offline packaging of an existing Unit/Physics pair and explicit dependencies."""

from __future__ import annotations

from hashlib import sha256

from .container.package import Package
from .container.repo import Repository
from .errors import CodecError
from .resources import decode_entry
from .transform_physics import match_nodes
from .transform_tools import _check_tree, _nodes
from .util.ids import NameTable, type_name
from .variant_source import read_source
from .variant_tools import _destination, _digest, _stage
from .variant_workspace import validate_package_name
from .workspace import _save


def _describe(entry):
    return dict(type=type_name(entry.type_id), file_id=str(entry.file_id),
                source=entry.source_package, type_id=str(entry.type_id),
                metadata=[str(getattr(entry, f"unknown{i}")) for i in range(1, 5)],
                blobs={k: dict(size=len(blob), sha256=sha256(blob).hexdigest())
                       for k in ("toc", "gpu", "stream") for blob in [getattr(entry, k+"_data")]})


def _publish(entries, name, target):
    package = Package(name)
    for entry in entries:
        package.add_entry(entry)
    with _stage(target) as folder:
        _save(package, str(folder), compress=False, chunk_size=0x10000)
        actual = Repository.open(folder).load_package(name)
        if len(actual.entries) != len(entries):
            raise CodecError("physics: entry count changed after packing")
        for source in entries:
            entry = actual.entry(source.file_id, source.type_id)
            if entry is None or any(getattr(entry, field) != getattr(source, field)
                                    for field in ("toc_data", "gpu_data", "stream_data",
                                                  "unknown1", "unknown2", "unknown3", "unknown4")):
                raise CodecError(f"physics: {type_name(source.type_id)} failed package readback")
        return sorted(p.name for p in folder.iterdir())


def pack_physics(physics, unit, output, name, *, bones=None, state_machine=None, expect_plan=None, apply=False,
                 clone_key=None, inventories=None):
    """Preview by default. The digest binds all effective bytes, metadata and destination."""
    validate_package_name(name)
    target = _destination(output)
    names = NameTable()
    model = read_source(unit, "unit", names)
    collision = read_source(physics, "physics", names)
    if collision.file_id != model.file_id:
        raise CodecError("Physics and Unit FileIDs differ")
    decoded = decode_entry(model, names)
    transforms = decoded.payload("opaque_transform_info.bin")
    if transforms is None:
        raise CodecError("physics: missing Unit transforms")
    nodes = _nodes(transforms.data, names)
    _check_tree(nodes)
    layout = decode_entry(collision, names).ir["layout"]
    links = match_nodes(layout, nodes)
    warnings = list(layout["warnings"])
    if links["counts"]["missing"] or links["counts"]["ambiguous"]:
        warnings.append("Some nonzero node references are missing or ambiguous. Review physics inspect --unit.")
    entries = [model, collision]
    references = {}
    for kind, path in (("bones", bones), ("state_machine", state_machine)):
        fid = int(decoded.ir["header"][kind+"_ref"])
        ref = dict(file_id=str(fid), included=path is not None)
        references[kind] = ref
        if path is None:
            if fid:
                warnings.append(f"{kind} 0x{fid:016X} remains an external reference.")
            continue
        entry = read_source(path, kind, names)
        if not fid or entry.file_id != fid:
            raise CodecError(f"physics: {kind} must match Unit header reference 0x{fid:016X}")
        if kind == "bones":
            hashes = {int(b["hash"]) for b in decode_entry(entry, names).ir["bones"]}
            ref["matching_nodes"] = sum(int(node["name_hash"]) in hashes for node in nodes)
            ref["node_count"] = len(nodes)
            if ref["matching_nodes"] != len(nodes):
                warnings.append("Bones does not name every Unit transform. Review any missing names.")
        else:
            from .physics_references import animation_references
            try:
                state = animation_references(entry.toc_data)
            except CodecError as exc:
                warnings.append(f"State Machine carried as opaque bytes: {exc}")
            else:
                ref.update(animation_count=state["animation_count"], animation_ids=state["animation_ids"])
                warnings.append("Animation IDs are external references. Runtime state selection is unverified.")
        entries.append(entry)
    if len({e.source_package for e in entries}) > 1:
        warnings.append("Selected resources come from different packages. Check their build and variants.")
    clone = None
    if clone_key is not None:
        from .physics_clone import clone_entries
        paths = [path for path in (unit, physics, bones, state_machine) if path is not None]
        clone = clone_entries(entries, paths, references, clone_key, inventories, warnings)
    elif inventories:
        raise CodecError("physics: --inventory requires --clone-key")
    plan = dict(mode="new-id" if clone else "same-id-override", clone=clone,
                package=name, output=str(target), nodes=links["counts"],
                references=references, resources=[_describe(e) for e in entries], warnings=warnings)
    digest = _digest(plan, expect_plan, "physics plan")
    if apply and not expect_plan:
        raise CodecError("physics: --apply requires --expect-plan from a preview")
    files = _publish(entries, name, target) if apply else []
    return dict(ok=True, applied=apply, errors=[], plan_sha256=digest, verified=apply, files=files, **plan)
