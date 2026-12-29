"""Relocate stream buffers without overwriting unrelated meshes or gaps."""

from __future__ import annotations

import struct
from collections import defaultdict

from .errors import ValidationError
from .util.binary import align_up


def _require(condition, message):
    if not condition:
        raise ValidationError(message)


def _exclusive_runs(rows, selected, axis):
    """Ranges used by a replacement and no retained section, in element units."""
    events = defaultdict(lambda: [0, 0])
    count = "num_vertices" if axis == "vertex" else "num_indices"
    for mi, section in rows:
        start = section[axis + "_offset"]
        owner = int(mi not in selected)
        events[start][owner] += 1
        events[start + section[count]][owner] -= 1
    edited = keep = previous = 0
    for end, (change, other) in sorted(events.items()):
        if edited and not keep and previous < end:
            yield previous, end
        edited += change
        keep += other
        previous = end


def _compact(rows, selected, axis, source, width):
    """Drop only replaced data. Rebase the offsets of surviving sections."""
    output = bytearray()
    cursor = 0
    runs = list(_exclusive_runs(rows, selected, axis))
    for a, b in runs:
        output.extend(source[cursor * width:a * width])
        cursor = b
    output.extend(source[cursor * width:])
    field = axis + "_offset"
    for mi, section in rows:
        if mi not in selected:
            old = section[field]
            section[field] -= sum(min(old, b) - a for a, b in runs if a < old)
    return output


def _indices(raw, width):
    return struct.unpack(f"<{len(raw) // width}{'I' if width == 4 else 'H'}", raw)


def _pack_indices(values, width):
    if width == 2 and max(values, default=0) >= 65536:
        raise ValidationError("section exceeds uint16 indices. Rebuild with --index-width 32")
    return struct.pack(f"<{len(values)}{'I' if width == 4 else 'H'}", *values)


def _new_stream(ir, si, replacements, gpu, index_width):
    stream = ir["streams"][si]
    meshes = ir["meshes"]
    rows = [(mi, section) for mi, mesh in enumerate(meshes) if mesh["stream_index"] == si
            for section in mesh["sections"]]
    stride = stream["vertex_stride"]
    vb, ib = stream["vertex_buffer"], stream["index_buffer"]
    old_width = ib["index_size"]
    width = 4 if index_width == 32 else old_width

    def compact(axis, buf, count, size):
        start = buf["offset"]
        data = gpu[start:start + count * size]
        # Reject non-zero slack rather than discarding an unknown extension.
        if any(gpu[start + len(data):start + buf["size"]]):
            raise ValidationError(f"stream {si}: nonzero {axis} buffer padding")
        return _compact(rows, replacements, axis, data, size)

    vertices = compact("vertex", vb, stream["num_vertices"], stride)
    indices = compact("index", ib, ib["num_indices"], old_width)
    if width != old_width:
        indices = bytearray(_pack_indices(_indices(indices, old_width), width))
    for mi, groups in sorted(replacements.items()):
        mesh = meshes[mi]
        if mesh["stream_index"] != si:
            continue
        # Preserve the distinction between separate per-section windows and
        # the common whole-mesh window used by retail multi-material meshes.
        windows = defaultdict(list)
        for section, (encoded, triangles) in zip(mesh["sections"], groups):
            key = section["vertex_offset"], section["num_vertices"]
            windows[key].append((section, encoded, triangles))
        for parts in windows.values():
            base = len(vertices) // stride
            count = sum(len(data) // stride for _, data, _ in parts)
            for section, data, triangles in parts:
                shift = len(vertices) // stride - base
                values = [i + shift for face in triangles for i in face]
                section.update(vertex_offset=base, num_vertices=count,
                               index_offset=len(indices) // width, num_indices=len(values))
                vertices.extend(data)
                indices.extend(_pack_indices(values, width))
    stream["num_vertices"] = len(vertices) // stride
    ib.update(num_indices=len(indices) // width, type=int(width == 4), index_size=width)
    return vertices, indices


def _buffers(ir):
    return {(i, axis): stream[axis + "_buffer"]
            for i, stream in enumerate(ir["streams"]) for axis in ("vertex", "index")}


def rebuild_gpu(ir, gpu, replacements, index_width):
    """Modify a private IR copy only. Keep the inter-buffer layout in file order."""
    buffers = _buffers(ir)
    changed = {ir["meshes"][mi]["stream_index"] for mi in replacements}
    pending = {}
    for si in sorted(changed):
        vb, ib = _new_stream(ir, si, replacements, gpu, index_width)
        pending[si, "vertex"] = vb
        pending[si, "index"] = ib
    output = bytearray()
    previous = 0
    for key, info in sorted(buffers.items(), key=lambda pair: pair[1]["offset"]):
        start, size = info["offset"], info["size"]
        if not size:
            _require(key not in pending, "cannot replace an empty stream buffer")
            continue
        _require(start >= previous and start + size <= len(gpu),
                 "overlapping or out-of-range GPU streams")
        gap = gpu[previous:start]
        # Regenerate only the alignment gap. Keep prefix bytes, arbitrary
        # slack and the final tail verbatim, even if the preceding data shrinks.
        if not previous or start != align_up(previous, 16) or any(gap):
            output.extend(gap)
        output.extend(bytes(-len(output) % 16))
        info["offset"] = len(output)
        if key in pending:
            data = pending[key]
            output.extend(data)
            info["size"] = len(data)
        else:
            output.extend(gpu[start:start + size])
        previous = start + size
    output.extend(gpu[previous:])
    _require(len(output) < 2**32, "GPU payload exceeds uint32")
    ir["gpu_size"] = len(output)
    return bytes(output)


def _slice(ir, gpu, mesh, sec, axis):
    stream = ir["streams"][mesh["stream_index"]]
    buf = stream[axis + "_buffer"]
    vertex = axis == "vertex"
    width = stream["vertex_stride"] if vertex else buf["index_size"]
    start = buf["offset"] + sec[axis + "_offset"] * width
    length = sec["num_vertices" if vertex else "num_indices"] * width
    raw = gpu[start:start + length]
    return raw if vertex else _indices(raw, width)


def verify_rebuild(old, new, before, after, replacements):
    """Cross-check serialized offsets, indices and all unaffected section bytes."""
    _require(before[2] == after[2], "stream companion changed")
    expected_toc = bytearray(before[0])

    def word(pos):
        return struct.unpack_from("<I", before[0], pos)[0]

    # The only legal TOC edits are stream counts, index kind, buffer ranges,
    # and section offsets/counts. Also protects bounds, bone and opaque tables.
    st, mt = word(0x5C), word(0x64)
    for i, stream in enumerate(new["streams"]):
        base = st + word(st + 4 + 4 * i)
        vb, ib = stream["vertex_buffer"], stream["index_buffer"]
        struct.pack_into("<I", expected_toc, base + 352, stream["num_vertices"])
        struct.pack_into("<II", expected_toc, base + 392, ib["num_indices"], ib["type"])
        struct.pack_into("<4I", expected_toc, base + 416,
                         vb["offset"], vb["size"], ib["offset"], ib["size"])
    for mi, mesh in enumerate(new["meshes"]):
        original = old["meshes"][mi]
        base = mt + word(mt + 4 + 4 * mi)
        parts = base + word(base + 124)
        stride = new["streams"][mesh["stream_index"]]["vertex_stride"]
        for j, sec in enumerate(mesh["sections"]):
            struct.pack_into("<4I", expected_toc, parts + 24 * j + 4,
                             sec["vertex_offset"], sec["num_vertices"],
                             sec["index_offset"], sec["num_indices"])
            def read(axis):
                return _slice(new, after[1], mesh, sec, axis)
            if mi not in replacements:
                for axis in ("vertex", "index"):
                    _require(read(axis) == _slice(old, before[1], original, original["sections"][j], axis),
                             f"mesh {mi} section {j}: unrelated {axis} data changed")
                continue
            target, triangles = replacements[mi][j]
            values = read("index")
            _require(len(values) == 3 * len(triangles) and max(values) < sec["num_vertices"],
                     f"mesh {mi} section {j}: index count or range changed")
            used = sorted(set(values))
            _require(len(used) * stride == len(target)
                     and all(a == used[b] for a, b in zip(values, (k for face in triangles for k in face))),
                     f"mesh {mi} section {j}: triangle readback mismatch")
            raw = read("vertex")
            _require(all(raw[k * stride:(k+1) * stride] == target[i * stride:(i+1) * stride]
                         for i, k in enumerate(used)),
                     f"mesh {mi} section {j}: vertex readback mismatch")
    _require(expected_toc == after[0], "unexpected change outside stream and section fields")
