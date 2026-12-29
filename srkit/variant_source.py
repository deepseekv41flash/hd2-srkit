"""Read complete, round-trippable resources for an isolated variant workspace."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import struct

from .container.package import TocEntry
from .dependency_index import _workspace_links
from .errors import CodecError
from .resources import decode_entry, encode_entry
from .resources.unit_validation import _uint
from .surface_tools import _texture_layout
from .util.binary import StreamError
from .util.ids import (NameTable, TYPE_MATERIAL, TYPE_TEXTURE, TYPE_UNIT,
                       TYPE_PHYSICS, TYPE_BONES, TYPE_STATE_MACHINE)
from .workspace import MANIFEST_NAME, PACKAGE_FILE, RESOURCE_FILE, _read_json, safe_name

__all__ = ["read_source", "sibling", "reserved_ids"]

_TYPES = {"unit": TYPE_UNIT, "material": TYPE_MATERIAL, "texture": TYPE_TEXTURE,
          "physics": TYPE_PHYSICS, "bones": TYPE_BONES, "state_machine": TYPE_STATE_MACHINE}
_ERRORS = (OSError, KeyError, ValueError, TypeError, IndexError, AttributeError,
           OverflowError, struct.error, StreamError)


def _plain(path):
    """Check links before opening a manifest, a resource or a payload."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise CodecError(f"link or junction not allowed in variant input: {path}")
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise CodecError(f"expected a regular file or directory: {path}")
    return path


def _name(name):
    if not isinstance(name, str) or safe_name(name) != name or not name:
        raise CodecError(f"invalid workspace filename {name!r}")
    return name


def _identity(record):
    return _uint(record["type_id"], "type_id", 64), _uint(record["file_id"], "file_id", 64)


def _directory(path):
    directory = Path(os.path.abspath(path))
    if directory.name == RESOURCE_FILE:
        directory = directory.parent
    _plain(directory.parent)
    _plain(directory)
    _plain(directory / RESOURCE_FILE)
    return directory


def _packages(resources):
    """Find the owning package and all peers, without following manifest paths."""
    package = resources.parent
    if resources.name != "resources":
        # A backup folder one level away from a registered resource doesn't
        # turn its parent package into an unregistered resource collection.
        if (os.path.lexists(package / PACKAGE_FILE)
                or (package.name == "resources" and os.path.lexists(package.parent / PACKAGE_FILE))):
            raise CodecError(f"{resources}: expected a registered resources directory")
        return {}
    _plain(package)
    root = _plain(package.parent)
    if os.path.lexists(root / MANIFEST_NAME):
        manifest = _read_json(_plain(root / MANIFEST_NAME))
        if manifest["format"] != "srkit/workspace" or not isinstance(manifest["packages"], list):
            raise CodecError(f"{root}: invalid workspace manifest")
        packages, names = {}, set()
        for item in manifest["packages"]:
            folder = root / _name(item["directory"])
            if folder in packages or item["name"] in names:
                raise CodecError(f"{folder}: duplicate package directory or name")
            names.add(item["name"])
            packages[folder] = item["name"]
        if package not in packages:
            raise CodecError(f"{package}: package not listed in workspace manifest")
        return packages
    if os.path.lexists(package / PACKAGE_FILE):
        return {package: None}
    return {}


def _entries(folder, expected):
    _plain(folder)
    record = _read_json(_plain(folder / PACKAGE_FILE))
    name = record["name"]
    if (record["format"] != "srkit/package" or not isinstance(name, str) or not name
            or not isinstance(record["entries"], list) or (expected is not None and name != expected)):
        raise CodecError(f"{folder}: invalid package metadata or package name mismatch")
    seen = set()
    for item in record["entries"]:
        # unpack writes exactly one folder under resources for every item.
        parts = item["resource_dir"].replace("\\", "/").split("/")
        if len(parts) != 2 or parts[0] != "resources":
            raise CodecError(f"{folder}: invalid resource directory")
        directory = folder / "resources" / _name(parts[1])
        if directory in seen:
            raise CodecError(f"{directory}: duplicate resource directory")
        seen.add(directory)
        yield directory, name, item


def _members(directory):
    resources = directory.parent
    packages = _packages(resources)
    if packages:
        yield from _entries(resources.parent, packages[resources.parent])
    else:
        # An explicitly exported, standalone folder can lack package.json.
        package = _read_json(directory / RESOURCE_FILE)["source"]["package"]
        for child in sorted(resources.iterdir()):
            if child.is_dir() and (child / RESOURCE_FILE).is_file():
                _plain(child)
                record = _read_json(_plain(child / RESOURCE_FILE))
                yield child, package, record


def sibling(path, kind: str, fid: int) -> Path:
    """Resolve a typed FileID in the same package. Never guess between matches."""
    try:
        current = _directory(path)
        wanted = _TYPES[kind], _uint(fid, "file_id", 64)
        found = []
        registered = False
        for folder, package, item in _members(current):
            registered |= folder == current
            if _identity(item) == wanted and item.get("source", {}).get("package", package) == package:
                found.append(folder)
        if not registered:
            raise CodecError(f"{current}: resource is not listed in package.json")
        if len(found) != 1:
            raise CodecError(f"expected one sibling {kind} 0x{fid:016X}, found {len(found)}")
        return _directory(found[0])
    except _ERRORS as exc:
        raise CodecError(f"{path}: invalid sibling lookup: {exc}") from exc


def _collect_ids(members, ids, include_references):
    for folder, _, item in members:
        tid, fid = _identity(item)
        ids.add(fid)
        if not include_references or tid not in (TYPE_UNIT, TYPE_MATERIAL):
            continue
        _plain(folder.parent)
        path = _plain(_plain(folder) / RESOURCE_FILE)
        data = _read_json(path)
        if _identity(data) != (tid, fid):
            raise CodecError(f"{path}: identity differs from package metadata")
        if data.get("format") == "srkit/raw":
            _plain(folder / "toc.bin")
        kind = "unit" if tid == TYPE_UNIT else "material"
        ids.update(key for _, key, *_ in _workspace_links(kind, data, path, []) if key)


def reserved_ids(paths, *, include_references=False) -> set[int]:
    """Collect definitions and optionally reserve even unresolved references."""
    ids, seen = set(), set()
    try:
        for path in paths:
            directory = _directory(path)
            resources = directory.parent
            if resources in seen:
                continue
            packages = _packages(resources)
            if packages:
                for folder, expected in packages.items():
                    if folder / "resources" not in seen:
                        _collect_ids(_entries(folder, expected), ids, include_references)
                        seen.add(folder / "resources")
            else:
                _collect_ids(_members(directory), ids, include_references)
                seen.add(resources)
        return ids
    except _ERRORS as exc:
        raise CodecError(f"cannot collect reserved workspace IDs: {exc}") from exc


def _payloads(directory, ir):
    result = {}
    seen = set()
    for meta in ir["payloads"]:
        filename = _name(meta["name"])
        path = directory / filename
        mode = ("derived_view" if meta.get("view") else
                "editable_structured" if meta.get("editable") else "raw_binary")
        if path in seen or meta.get("mode", mode) != mode:
            raise CodecError(f"{path}: duplicate or inconsistent payload record")
        seen.add(path)
        if meta.get("view"):
            if os.path.lexists(path):
                data = _plain(path).read_bytes()
                if not meta.get("sha256") or not hashlib.sha256(data).hexdigest().startswith(meta["sha256"]):
                    raise CodecError(f"{path}: read-only view changed")
            continue
        data = _plain(path).read_bytes()
        if len(data) != _uint(meta["size"], "payload size", 64):
            raise CodecError(f"{path}: payload size changed")
        result[filename] = data
    return result


def _material(ir, payloads):
    if len(payloads["values.bin"]) != _uint(ir["variable_data_size"], "variable_data_size"):
        raise CodecError("material variable data size mismatch")
    if len(payloads.get("tail.bin", b"")) != _uint(ir["leftover_bytes"], "leftover_bytes"):
        raise CodecError("material tail size mismatch")
    for blob in ir.get("preserved_blobs", []):
        if len(payloads[f"blob.{blob['name']}.bin"]) != _uint(blob["size"], "companion size"):
            raise CodecError("material companion size mismatch")
    for key, size in (("undat1", 12), ("undat3", 32), ("undat4", 36), ("undat5", 12), ("undat6", 12)):
        if len(bytes.fromhex(ir["raw_header"][key])) != size:
            raise CodecError(f"invalid material header {key}")
    _uint(ir["parent_material_id"], "parent material ID", 64)
    for texture in ir["textures"]:
        _uint(texture["unknown"], "texture slot")
        _uint(texture["id"], "texture ID", 64)
    for row in ir["shader_variables"]:
        offset = _uint(row["offset"], "variable offset")
        width = _uint(row["class"], "variable class") + 1
        # The codec exposes no values for unknown spans beyond the blob.
        expected = width if offset + width * 4 <= len(payloads["values.bin"]) else 0
        if not isinstance(row["values"], list) or len(row["values"]) != expected:
            raise CodecError("invalid material variable value count")


def read_source(path, kind: str, names: NameTable, *, shader_names=None) -> TocEntry:
    """Read a registered input, including effective edits and every companion."""
    try:
        directory = _directory(path)
        ir = _read_json(directory / RESOURCE_FILE)
        tid, fid = _identity(ir)
        fmt = "srkit/raw" if kind == "state_machine" else f"srkit/{kind}"
        if tid != _TYPES[kind] or not fid or ir["format"] != fmt:
            raise CodecError(f"{directory}: expected an unpacked {fmt} ({kind}) with nonzero ID")
        source = ir["source"]
        if _identity(source) != (tid, fid) or not isinstance(source["package"], str) or not source["package"]:
            raise CodecError(f"{directory}: inconsistent resource source identity")
        entry = TocEntry(type_id=tid, file_id=fid, source_package=source["package"])
        packages = _packages(directory.parent)
        record = None
        if packages:
            matches = [(folder, package, item) for folder, package, item in
                       _entries(directory.parent.parent, packages[directory.parent.parent])
                       if folder == directory or _identity(item) == (tid, fid)]
            if len(matches) != 1 or matches[0][0] != directory:
                raise CodecError(f"{directory}: unlisted or ambiguous resource in package.json")
            _, package, record = matches[0]
            if source["package"] != package or _identity(record) != (tid, fid):
                raise CodecError(f"{directory}: resource identity differs from package.json")
            for key in ("unknown1", "unknown2", "unknown3", "unknown4"):
                setattr(entry, key, _uint(record.get(key, getattr(entry, key)), key,
                                          64 if key in ("unknown1", "unknown2") else 32))

        payloads = _payloads(directory, ir)
        if kind == "material":
            _material(ir, payloads)
        elif kind == "texture":
            _texture_layout(ir, payloads)
        blobs = encode_entry(ir, payloads, entry, names)
        if kind == "state_machine":
            for label, data in zip(("toc", "gpu", "stream"), blobs):
                original = ir["blobs"][label]
                if (len(data) != original["size"] or not original["sha256"]
                        or not hashlib.sha256(data).hexdigest().startswith(original["sha256"])):
                    raise CodecError(f"{directory}: opaque State Machine {label} changed")
        if record and "blobs" in record:
            for label, data in zip(("toc", "gpu", "stream"), blobs):
                # Forge may change the effective TOC size. The archive record
                # still describes the immutable, fingerprinted original.
                before = payloads["toc.bin"] if kind == "physics" and label == "toc" else data
                if len(before) != _uint(record["blobs"][label]["size"], label, 64):
                    raise CodecError(f"{directory}: {label} size differs from package.json")
        entry.set_data(*blobs)
        decoded = decode_entry(entry, names)
        masters = {p.name: p.data for p in decoded.payloads if not p.view}
        # A verified overlay may change its designated master on encode.
        overlay = {"material": "values.bin", "physics": "toc.bin"}.get(kind)
        if masters.keys() != payloads.keys() or any(
                name != overlay and value != payloads[name] for name, value in masters.items()):
            raise CodecError(f"{directory}: inconsistent master payload list")
        blank = TocEntry(type_id=tid, file_id=fid)
        if encode_entry(decoded.ir, masters, blank, names) != blobs:
            raise CodecError(f"{directory}: resource bytes changed on readback")
        if kind == "material" and shader_names is not None:
            # Names are workspace annotations. They are absent from the binary.
            for variable in ir["shader_variables"]:
                label = variable.get("name")
                if isinstance(label, str) and label:
                    key = str(_uint(variable["id"], "shader variable ID"))
                    if shader_names.setdefault(key, label) != label:
                        raise CodecError(f"conflicting shader names for variable {key}")
        return entry
    except _ERRORS as exc:
        raise CodecError(f"{path}: invalid {kind} source: {exc}") from exc
