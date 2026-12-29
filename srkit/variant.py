"""Isolate a material or texture and rebind only explicitly selected slots.

All operations take a snapshot of encoded source entries. No input path is
opened for writing. The ordinary workspace codecs handle later edits.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
import struct

from .container.unit_refs import MATERIAL_TEX_BASE, MATERIAL_NUM_TEXTURES_FIELD
from .dependency_index import _binary_links, _table
from .errors import ValidationError
from .resources.unit import UnitHeader
from .util.ids import type_name
from .variant_ids import IdPool
from .variant_source import read_source, reserved_ids, sibling
from .variant_workspace import validate_package_name


SCHEMA = "srkit/variant-v1"
DEFAULT_PACKAGE = "9ba626afa44a3aa3.patch_0"


def hex_id(fid):
    return f"0x{fid:016X}"


def identity(entry):
    return f"{type_name(entry.type_id)}:{hex_id(entry.file_id)}"


def hashes(entry):
    return {blob: sha256(getattr(entry, blob + "_data")).hexdigest()
            for blob in ("toc", "gpu", "stream")}


def _links(entry, issues):
    return _binary_links(type_name(entry.type_id), entry.toc_data, issues)


def graph(entries):
    """Direct, typed dependencies. Never assign an assumed type to an opaque ID."""
    included = [identity(e) for e in entries]
    external, other, links, issues = set(), set(), [], []
    for entry in entries:
        key = identity(entry)
        missing = []
        for kind, fid, field, slot, uses in _links(entry, missing):
            if not fid:
                continue
            target = f"{kind}:{hex_id(fid)}"
            if kind in ("material_template", "unknown"):
                scope = "metadata"
                other.add(target)
            elif target in included:
                scope = "included"
            else:
                scope = "external"
                external.add(target)
            row = dict(source=key, target=target, field=field, slot=slot, scope=scope)
            if uses is not None:
                row["sections"] = [dict(mesh=i, section=j, lod=lod) for i, j, lod in uses]
            links.append(row)
        for slot, count, uses in missing:
            issues.append(dict(owner=key, slot=slot, bindings=count,
                               sections=[dict(mesh=i, section=j, lod=lod)
                                         for i, j, lod in json.loads(uses)]))
    return dict(included=included, external=sorted(external), metadata=sorted(other),
                links=links, slot_issues=issues)


def _slot_table(entry):
    data = entry.toc_data
    kind = type_name(entry.type_id)
    if kind == "unit":
        pos = UnitHeader.parse(data).materials_offset
        if not pos:
            raise ValidationError("Unit has no material table")
        start = pos + 4
    elif kind == "material":
        pos = MATERIAL_NUM_TEXTURES_FIELD
        start = MATERIAL_TEX_BASE
    else:
        raise ValidationError("only Unit and material have editable bindings")
    count, = struct.unpack_from("<I", data, pos)
    ids = start + 4 * count
    return [(slot, fid, ids + 8 * i)
            for i, (slot, fid) in enumerate(_table(data, start, count))]


def _binding(entry, slot):
    if type(slot) is not int or not 0 <= slot < 1 << 32:
        raise ValidationError(f"invalid uint32 slot {slot!r}")
    matches = [(fid, offset) for key, fid, offset in _slot_table(entry) if key == slot]
    if len(matches) != 1 or not matches[0][0]:
        raise ValidationError(f"{identity(entry)}: expected one non-null binding for slot {slot}")
    return matches[0]


def _redirect(entry, mapping, changes):
    """A FileID may appear under several keys. Never rewrite it globally."""
    old_table = _slot_table(entry)
    data = bytearray(entry.toc_data)
    for slot, (expected, new) in sorted(mapping.items()):
        old, offset = _binding(entry, slot)
        if old != expected:
            raise ValidationError(f"slot {slot}: expected {hex_id(expected)}, found {hex_id(old)}")
        struct.pack_into("<Q", data, offset, new)
        changes.append(dict(owner=identity(entry), slot=slot, before=hex_id(old),
                            after=hex_id(new), toc_offset=offset))
    result = replace(entry, toc_data=data)
    expected_table = [(s, mapping[s][1] if s in mapping else fid, pos)
                      for s, fid, pos in old_table]
    if _slot_table(result) != expected_table:
        raise ValidationError("slot remapping readback failed")
    return result


def _slots(values):
    values = list(values)
    if len(set(values)) != len(values):
        raise ValidationError("duplicate slot selection")
    return sorted(values)


def _describe(source, target, role, key, explicit):
    return dict(resource=identity(target), type=type_name(target.type_id),
                id=hex_id(target.file_id), role=role, original_id=hex_id(source.file_id),
                source_package=source.source_package, allocation_key=key,
                allocation=("explicit" if explicit else "generated") if key else "retained",
                entry_metadata=[str(getattr(target, f"unknown{i}")) for i in range(1, 5)],
                source_sha256=hashes(source), initial_sha256=hashes(target))


def _with_id(entry, new_id):
    return replace(entry, file_id=new_id)


def _pool(paths, sources, indexes):
    reserved = reserved_ids(paths, include_references=True)
    for entry in sources:
        reserved.add(entry.file_id)
        reserved.update(fid for _, fid, *_ in _links(entry, []) if fid)
    return IdPool(reserved=reserved - {0}, indexes=indexes)


def create_plan(kind, path, *, names, namespace=None, package=DEFAULT_PACKAGE,
                slots=(), expected=None, material=None, textures=(), new_id=None,
                texture_ids=(), indexes=()):
    """Build the patch in memory. The returned entries are independent of the originals."""
    validate_package_name(package)
    if kind not in ("unit", "material", "texture"):
        raise ValidationError("expected unit, material or texture")
    if kind != "unit" and (slots or expected is not None or material is not None):
        raise ValidationError("only a Unit accepts material slot selection")
    if kind == "texture" and (textures or texture_ids):
        raise ValidationError("a standalone texture has no texture bindings")
    if namespace is not None and (not namespace.strip() or len(namespace) > 160
                                  or any(ord(c) < 32 for c in namespace)):
        raise ValidationError("expected a non-empty namespace of up to 160 characters")
    if new_id is None and not namespace:
        raise ValidationError("use --namespace to generate IDs, or specify new IDs explicitly")
    shader_names = {}
    root = read_source(path, kind, names, shader_names=shader_names)
    paths, sources = [path], [root]
    slots = _slots(slots)
    unit = None
    if kind == "unit":
        if not slots or type(expected) is not int or not 0 < expected < 1 << 64:
            raise ValidationError("select at least one Unit slot and a nonzero expected material ID")
        unit = root
        for slot in slots:
            old, _ = _binding(unit, slot)
            if old != expected:
                raise ValidationError(f"slot {slot}: expected {hex_id(expected)}, found {hex_id(old)}")
        material = material or sibling(path, "material", expected)
        mat = read_source(material, "material", names, shader_names=shader_names)
        if mat.file_id != expected:
            raise ValidationError("material source does not match --expect")
        paths.append(material)
        sources.append(mat)
    elif kind == "material":
        material, mat = path, root
    else:
        mat = None

    # One clone per distinct source texture, even when several slots opt in.
    selected = {}
    tex_sources = {}
    _slots(s for s, _ in textures)
    for slot, location in sorted(textures):
        old, _ = _binding(mat, slot)
        src = sibling(material, "texture", old) if str(location) == "-" else location
        tex = read_source(src, "texture", names)
        if tex.file_id != old:
            raise ValidationError(f"texture slot {slot} expects {hex_id(old)}, got {hex_id(tex.file_id)}")
        if old in tex_sources and hashes(tex_sources[old]) != hashes(tex):
            raise ValidationError(f"conflicting source textures for {hex_id(old)}")
        selected[slot] = old
        tex_sources[old] = tex
        paths.append(src)
        sources.append(tex)
    explicit = {}
    _slots(s for s, _ in texture_ids)
    for slot, fid in texture_ids:
        if slot not in selected:
            raise ValidationError(f"--new-texture requires --texture for slot {slot}")
        old = selected[slot]
        if explicit.setdefault(old, fid) != fid:
            raise ValidationError("one source texture cannot have conflicting new IDs")

    pool = _pool(paths, sources, indexes)
    key_base = [namespace, identity(root), slots]
    entries, resources, changes = [], [], []

    def clone(source, explicit_id):
        if not namespace and explicit_id is None:
            raise ValidationError("use --namespace or provide all new texture IDs")
        key = json.dumps(key_base + [identity(source)], ensure_ascii=True, separators=(",", ":"))
        fid = pool.allocate(type_name(source.type_id), key, explicit=explicit_id)
        return _with_id(source, fid), key

    def add(source, target, key=None):
        entries.append(target)
        supplied = source.file_id in explicit if mat is not None and source is not mat else new_id is not None
        resources.append(_describe(source, target, "clone" if key else "override", key, supplied))

    if kind == "texture":
        add(root, *clone(root, new_id))
    else:
        new_mat, mat_key = clone(mat, new_id)
        if unit is not None:
            add(unit, _redirect(unit, {s: (expected, new_mat.file_id) for s in slots}, changes))
        copies = {old: clone(tex, explicit.get(old)) for old, tex in tex_sources.items()}
        redirects = {s: (old, copies[old][0].file_id) for s, old in selected.items()}
        add(mat, _redirect(new_mat, redirects, changes), mat_key)
        for old, (new, key) in copies.items():
            add(tex_sources[old], new, key)

    dependencies = graph(entries)
    plan = dict(format=SCHEMA, package=package, namespace=namespace,
                root=identity(entries[0]), resources=resources, remaps=changes,
                dependencies=dependencies, collision_scope=pool.scope, shader_names=shader_names)
    return plan, entries, pool


def check_external(plan, pool, indexes, strict=False):
    """A definition in an index is evidence of availability, not of load order."""
    if strict and not indexes:
        raise ValidationError("--require-resolved needs at least one --index")
    warnings = []
    deps = plan["dependencies"]
    if not indexes:
        warnings.append("No index supplied. ID checks cover local inputs only at creation.")
    if deps["slot_issues"]:
        warnings.append("Some Unit sections have missing or ambiguous local material bindings.")
    for link in deps["links"]:
        if link["scope"] == "included" and link.get("sections") == []:
            warnings.append(f"Unit slot {link['slot']} is listed but has no known section users.")
    if not plan["remaps"] or plan["resources"][0]["role"] == "clone":
        warnings.append("Standalone clone: bind the new ID in a consumer before expecting a visible change.")
    counts = {}
    if indexes:
        for key in deps["external"]:
            kind, value = key.split(":")
            counts[key] = pool.definition_count(kind, int(value, 16))
        missing = [key for key, n in counts.items() if not n]
        if missing:
            message = "External dependencies absent from supplied indexes: " + ", ".join(missing)
            if strict:
                raise ValidationError(message)
            warnings.append(message)
        if any(n > 1 for n in counts.values()):
            warnings.append("Multiple candidate definitions for some external IDs. Check package priority.")
    return dict(warnings=warnings, external_counts=counts,
                external_checked=bool(indexes), require_resolved=strict)
