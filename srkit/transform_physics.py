"""Read-only node-reference candidates in a raw Physics TOC. No shape decoding."""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from struct import unpack_from

from .errors import CodecError
from .util.ids import TYPE_PHYSICS
from .workspace import RESOURCE_FILE, _read_resource


def _ranges(blob, base, end, count_at, minimum):
    if count_at + 4 > end:
        raise CodecError(f"physics: missing count at {count_at:#x}")
    count = unpack_from("<I", blob, count_at)[0]
    table_end = count_at + 4 + 4 * count
    if table_end > end:
        raise CodecError(f"physics: truncated offset table at {count_at:#x}")
    start = None
    for i in range(count + 1):
        limit = end if i == count else base + unpack_from("<I", blob, count_at + 4 + 4*i)[0]
        if limit > end or limit < table_end or (i < count and limit % 16):
            raise CodecError(f"physics: invalid record offset {limit:#x}")
        if start is not None:
            if start + minimum > limit:
                raise CodecError(f"physics: short or overlapping record at {start:#x}")
            yield start, limit
        start = limit


def physics_links(resource, unit_id, nodes):
    path = Path(resource)
    if path.is_dir():
        path /= RESOURCE_FILE
    if path.name != RESOURCE_FILE or path.is_symlink():
        raise CodecError("expected a Physics resource directory or resource.json")
    ir, payloads = _read_resource(str(path), str(path.parent))
    if ir.get("format") != "srkit/raw" or int(ir.get("type_id", 0)) != TYPE_PHYSICS:
        raise CodecError("expected an unpacked raw Physics resource")
    if int(ir["file_id"]) != unit_id:
        raise CodecError("Physics and Unit FileIDs differ")
    blob = payloads.get("toc.bin", b"")
    if (len(blob) < 0x68 or unpack_from("<QQI", blob) != (TYPE_PHYSICS, unit_id, len(blob))
            or unpack_from("<QQ", blob, 0x38) != (unit_id, unit_id)):
        raise CodecError("physics: invalid type, embedded FileID or TOC length")
    pr, ar, end = unpack_from("<4sII", blob, 0x48)
    if pr != b"PR  " or ar != 0x60 or not 0x68 <= end <= len(blob) or blob[ar:ar+4] != b"AR  ":
        raise CodecError("physics: unsupported PR / AR directory")

    indices = defaultdict(list)
    for node in nodes:
        indices[int(node["name_hash"])].append(node["index"])
    references = []
    matches = {}
    counts = {"unique": 0, "missing": 0, "ambiguous": 0, "zero": 0}

    def link(kind, offset, b, r=None):
        value = unpack_from("<I", blob, offset)[0]
        label = f"0x{value:08X}"
        hits = indices.get(value, ()) if value else ()
        status = ("zero" if not value else "missing" if not hits else
                  "unique" if len(hits) == 1 else "ambiguous")
        counts[status] += 1
        if value:
            matches[label] = hits
        references.append({"kind": kind, "b_offset": b, "r_offset": r,
                           "toc_offset": offset, "name_hash_hex": label, "status": status})

    for b, stop in _ranges(blob, ar, end, ar+4, 0x3C):
        link("B", b+8, b)
        for r, _ in _ranges(blob, b, stop, b+0x38, 0x90):
            link("R", r+12, b, r)
    return {"file": str(path), "file_id": ir["file_id"], "toc_sha256": sha256(blob).hexdigest(),
            "counts": counts, "node_indices_by_hash": matches, "references": references}
