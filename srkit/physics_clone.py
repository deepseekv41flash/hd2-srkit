"""Constrained offline FileID remapping for an existing Unit and Physics pair."""

from __future__ import annotations

from hashlib import sha256
import struct
from pathlib import Path

from .container.package import Package, TocEntry
from .container.repo import Repository
from .errors import CodecError
from .resources import decode_entry, encode_entry
from .util.hashing import murmur32_hash
from .util.ids import NameTable, TYPE_UNIT, TYPE_PHYSICS, type_name
from .variant_source import reserved_ids


def _slots(blob, word):
    positions = []
    pos = 0
    while (pos := blob.find(word, pos)) >= 0:
        positions.append(pos)
        pos += 1
    return positions


def _check_inventory(path, candidate):
    repo = Repository.open(path)
    packages = repo.package_names()
    if not packages:
        raise CodecError("physics clone: empty archive inventory")
    count = 0
    for name in packages:
        toc = repo.raw_streams(name, include_companions=False)[0]
        for entry in Package.parse(toc, name=name, load_blobs=False).entries:
            count += 1
            if entry.file_id == candidate:
                raise CodecError(f"physics clone: FileID collision in {name}")
    return dict(source=str(Path(path).resolve()), packages=len(packages), definitions=count)


def _verified_copy(entry, new_id, changes):
    toc = bytearray(entry.toc_data)
    old = struct.pack("<Q", entry.file_id)
    new = struct.pack("<Q", new_id)
    if entry.type_id == TYPE_PHYSICS:
        # The only permitted self references are the three directory IDs.
        # Retain the entire actor region, including every opaque shape key.
        if (_slots(toc, old) != [8, 56, 64] or _slots(toc, old[:4]) != [8, 56, 64]
                or any(old[:4] in part for part in (entry.gpu_data, entry.stream_data))):
            raise CodecError("physics clone: unrecognised Physics self reference")
    elif entry.type_id != TYPE_UNIT:
        if any(old in part for part in (toc, entry.gpu_data, entry.stream_data)):
            raise CodecError(f"physics clone: opaque {type_name(entry.type_id)} contains original ID")
    if any(new in part for part in (toc, entry.gpu_data, entry.stream_data)):
        raise CodecError("physics clone: candidate ID already present in source bytes")
    for offset, fid in changes.items():
        if struct.unpack_from("<Q", toc, offset)[0] != fid:
            raise CodecError("physics clone: stale resource reference")
        toc[offset:offset+8] = new
    entry.file_id = new_id
    entry.set_data(toc=toc)
    names = NameTable()
    decoded = decode_entry(entry, names)
    payloads = {item.name: item.data for item in decoded.payloads if not item.view}
    check = TocEntry(type_id=entry.type_id, file_id=new_id)
    if encode_entry(decoded.ir, payloads, check, names) != (entry.toc_data, entry.gpu_data, entry.stream_data):
        raise CodecError("physics clone: new resource differs after readback")


def clone_entries(entries, paths, refs, key, inventories, warnings):
    """Operate exclusively on private entries read for the current packaging plan."""
    if not isinstance(key, str) or not key.strip() or "\0" in key:
        raise CodecError("physics clone: expected a nonempty project key")
    original = entries[0].file_id
    prefix = original & 0xFFFFFFFF00000000
    new_id = prefix | murmur32_hash(f"srkit/physics-pair/v1/{original:016X}/{key}")
    if not (new_id & 0xFFFFFFFF) or new_id in reserved_ids(paths, include_references=True):
        raise CodecError("physics clone: invalid or conflicting workspace ID, choose another project key")
    checks = [_check_inventory(path, new_id) for path in inventories or ()]
    if not checks:
        warnings.append("Only workspace IDs were checked. Use --inventory for other archives.")
    warnings.append("Experimental new ID. No external resource is redirected to load this pair.")
    warnings.append("Physics owner prefix and shape keys are shared with the original. Runtime sharing is unknown.")
    unit = entries[0]
    positions = {8: int(refs["bones"]["file_id"]), 32: int(refs["state_machine"]["file_id"])}
    known = [p for p, fid in positions.items() if fid == original]
    old = struct.pack("<Q", original)
    if (_slots(unit.toc_data, old) != known or old in unit.gpu_data or old in unit.stream_data):
        raise CodecError("physics clone: unknown Unit self reference")
    changes = {pos: positions[pos] for pos, kind in ((8, "bones"), (32, "state_machine"))
               if refs[kind]["included"]}
    sources = []
    for entry in entries:
        patches = {8: original, 56: original, 64: original} if entry.type_id == TYPE_PHYSICS else {}
        if entry.type_id == TYPE_UNIT:
            patches = changes
        kind = type_name(entry.type_id)
        sources.append(dict(type=kind, file_id=str(entry.file_id), toc_sha256=sha256(entry.toc_data).hexdigest(),
                            updated_offsets=sorted(patches)))
        if kind in refs:
            refs[kind].update(source_file_id=str(entry.file_id), file_id=str(new_id))
        _verified_copy(entry, new_id, patches)
    return dict(key=key, file_id=str(new_id), file_id_hex=f"0x{new_id:016X}", sources=sources,
                inventories=checks)
