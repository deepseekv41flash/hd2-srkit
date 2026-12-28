"""Fixed-layout mesh interchange. Byte addresses always come from the destination unit."""

from __future__ import annotations

import hashlib
import math
import struct
from bisect import bisect_left
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from .errors import CodecError
from .geometry import validate_mesh
from .resources.unit import component_format_name, component_size
from .unit_tools import _encode, _load, _readback, _replace, _sha

FORMAT = "srkit/mesh-v1"
_FLOAT = struct.Struct("<f")


def _fingerprint(blobs, mesh_index):
    digest = hashlib.sha256(struct.pack("<I", mesh_index))
    for blob in blobs:
        digest.update(struct.pack("<Q", len(blob)))
        digest.update(blob)
    return digest.hexdigest()


def _layout(stream, version):
    """Preserve all other components, including any fourth position channel."""
    cursor = 0
    position = None
    uvs = []
    for item in stream["components"]:
        name = component_format_name(item["format"], version)
        if item["type"] == 0:
            if position is not None or name not in (
                    "vec3_float", "vec4_float", "vec3_half", "vec4_half"):
                raise CodecError(f"unsupported or duplicate position component: {name}")
            position = (cursor, struct.Struct("<3e" if name.endswith("half") else "<3f"))
        elif item["type"] == 4:
            if name not in ("vec2_float", "vec2_half"):
                raise CodecError(f"unsupported uv format: {name}")
            uvs.append((cursor, struct.Struct("<2e" if name.endswith("half") else "<2f")))
        cursor += component_size(item["format"], version)
    if not position or cursor != stream["vertex_stride"]:
        raise CodecError("missing position or inconsistent vertex layout")
    return [position, *uvs]


def _indices(gpu, stream, section):
    ib = stream["index_buffer"]
    width = ib["index_size"]
    offset = ib["offset"] + section["index_offset"] * width
    count = section["num_indices"]
    if not count or count % 3:
        raise CodecError("expected a non-empty triangle list in each section")
    fmt = "I" if width == 4 else "H"
    raw = struct.unpack_from(f"<{count}{fmt}", gpu, offset)
    if max(raw) >= section["num_vertices"]:
        raise CodecError("index outside section vertex range (expected section-local indices)")
    return raw


def _decode(gpu, base, field, uv):
    offset, fmt = field
    values = list(fmt.unpack_from(gpu, base + offset))
    if uv:
        # Use Blender's V convention, including its float32 precision. Preserve
        # the original bytes when the visible coordinate has not been edited.
        values[1] = _FLOAT.unpack(_FLOAT.pack(1.0 - values[1]))[0]
    if not all(map(math.isfinite, values)):
        raise CodecError(f"non-finite vertex component at gpu.bin offset {base + offset}")
    return values


def _pack_change(gpu, base, field, original, edited, uv):
    offset, fmt = field
    if original == edited:
        return gpu[base + offset:base + offset + fmt.size]
    raw = list(fmt.unpack_from(gpu, base + offset))
    for i, value in enumerate(edited):
        if original[i] != value:
            raw[i] = 1.0 - value if uv and i == 1 else value
    try:
        packed = fmt.pack(*raw)
    except (OverflowError, struct.error) as exc:
        raise CodecError(f"vertex value outside {fmt.format} range") from exc
    if not all(map(math.isfinite, fmt.unpack(packed))):
        raise CodecError("non-finite component after storage conversion")
    return packed


@dataclass
class WorkspaceMesh:
    path: Path
    ir: dict
    payloads: dict
    blobs: tuple
    warnings: list
    _reference: dict
    addresses: list
    fields: list

    @property
    def document(self):
        """Return editable data without exposing the reference used for validation."""
        return deepcopy(self._reference)

    @classmethod
    def open(cls, resource, index):
        path, ir, payloads = _load(resource)
        warnings = []
        blobs = _encode(ir, payloads, warnings)
        # Resolve layout and section slots from bytes, never from descriptive
        # fields such as format_name, material_slot_id, or a user-supplied map.
        canonical, _ = _readback(ir, blobs)
        if type(index) is not int or not 0 <= index < len(canonical["meshes"]):
            raise CodecError(f"mesh index {index!r} outside mesh table")
        mesh = canonical["meshes"][index]
        if not mesh["sections"] or mesh["stream_index"] >= len(canonical["streams"]):
            raise CodecError("mesh has no local sections or uses external geometry")
        stream = canonical["streams"][mesh["stream_index"]]
        fields = _layout(stream, int(canonical["version"]))
        gpu = blobs[1]
        addresses, sections = [], []
        for number, section in enumerate(mesh["sections"]):
            raw = _indices(gpu, stream, section)
            # HD2 often declares the entire mesh vertex range for each material.
            # Compact by actual use, keeping an internal map for the inverse.
            unique = sorted(set(raw))
            local = {v: i for i, v in enumerate(unique)}
            bases = [stream["vertex_buffer"]["offset"] +
                     (section["vertex_offset"] + v) * stream["vertex_stride"] for v in unique]
            addresses.append(bases)
            sections.append({
                "section_index": number,
                "material_slot_id": section["material_slot_id"],
                "positions": [_decode(gpu, b, fields[0], False) for b in bases],
                "triangles": [[local[k] for k in raw[j:j+3]] for j in range(0, len(raw), 3)],
                "uv_layers": [[_decode(gpu, b, field, True) for b in bases]
                              for field in fields[1:]],
            })
        document = {
            "format": FORMAT, "file_id": str(ir["file_id"]), "mesh_index": index,
            "source_sha256": _fingerprint(blobs, index), "sections": sections,
        }
        return cls(path, ir, payloads, blobs, warnings, document, addresses, fields)

    def _protect_other_meshes(self, changed, *, index_section=None):
        # Never let the selected LOD overwrite an index buffer, another
        # stream or vertices that may be consumed by a different mesh.
        selected = self._reference["mesh_index"]
        si = int(self.ir["meshes"][selected]["stream_index"])
        stream = self.ir["streams"][si]
        kind = "vertex" if index_section is None else "index"
        base = int(stream[kind + "_buffer"]["offset"])
        stride = (int(stream["vertex_stride"]) if index_section is None
                  else 4 if int(stream["index_buffer"]["type"]) == 1 else 2)
        intervals = []
        for i, other in enumerate(self.ir["streams"]):
            for name in ("vertex_buffer", "index_buffer"):
                if i == si and name == kind + "_buffer":
                    continue
                buf = other[name]
                start = int(buf["offset"])
                if int(buf["size"]):
                    intervals.append((start, start + int(buf["size"]), f"stream {i}"))
        for i, mesh in enumerate(self.ir["meshes"]):
            if int(mesh["stream_index"]) != si:
                continue
            for j, sec in enumerate(mesh["sections"]):
                if i == selected and (index_section is None or j == index_section):
                    continue
                start = base + int(sec[kind + "_offset"]) * stride
                count = int(sec["num_vertices" if index_section is None else "num_indices"])
                if count:
                    intervals.append((start, start + count * stride, f"mesh {i} section {j}"))
        ordered = sorted(changed)
        for start, end, label in intervals:
            i = bisect_left(ordered, start - stride + 1)
            if i < len(ordered) and ordered[i] < end:
                raise CodecError(f"edited {kind} range shared with {label}")

    def set_triangle(self, section, triangle, expected, indices, *, apply=False):
        """Replace one face using compact section-local IDs from mesh export."""
        if not 0 <= section < len(self.addresses):
            raise CodecError("section index out of range")
        current = self._reference["sections"][section]
        faces = current["triangles"]
        if not 0 <= triangle < len(faces) or faces[triangle] != list(expected):
            raise CodecError("triangle index or expected indices do not match")
        if list(expected) == list(indices):
            raise CodecError("no triangle change requested")
        face = dict(current, triangles=[list(indices)])
        report = validate_mesh(dict(self._reference, sections=[face]))
        if not report["ok"]:
            return report
        if any(sorted(f) == sorted(indices) for i, f in enumerate(faces) if i != triangle):
            raise CodecError("duplicate triangle in section")
        mi = self._reference["mesh_index"]
        mesh = self.ir["meshes"][mi]
        sec = mesh["sections"][section]
        stream = self.ir["streams"][int(mesh["stream_index"])]
        stride = int(stream["vertex_stride"])
        start = int(stream["vertex_buffer"]["offset"]) + int(sec["vertex_offset"]) * stride
        ib = stream["index_buffer"]
        width = 4 if int(ib["type"]) == 1 else 2
        offset = int(ib["offset"]) + (int(sec["index_offset"]) + 3 * triangle) * width
        self._protect_other_meshes([offset + i * width for i in range(3)], index_section=section)

        def encode(triple):
            local = [(self.addresses[section][i] - start) // stride for i in triple]
            return struct.pack("<3I" if width == 4 else "<3H", *local)

        before, after = encode(expected), encode(indices)
        gpu = self.blobs[1]
        end = offset + len(before)
        if gpu[offset:end] != before:
            raise CodecError("index buffer differs from expected bytes")
        edited = gpu[:offset] + after + gpu[end:]
        result = dict(ok=True, errors=[], warnings=self.warnings + [
            "Only this face was checked. Review winding and shading and re-export before editing."],
            applied=False, gpu_offset=offset, before_hex=before.hex(), after_hex=after.hex(),
            changed_bytes=sum(a != b for a, b in zip(before, after)),
            sha256_before=_sha(gpu), sha256_after=_sha(edited))
        return self._publish(edited, result, apply)

    def edit(self, candidate, *, anchors=None, max_displacement=None, apply=False):
        """Validate requested values and actual quantized values before publishing."""
        options = dict(anchors=anchors, max_displacement=max_displacement)
        reference = self._reference
        report = validate_mesh(candidate, reference, **options)
        report.update(applied=False)
        if not report["ok"]:
            return report
        for doc, source in zip([candidate, *candidate["sections"]],
                               [reference, *reference["sections"]]):
            if doc.keys() != source.keys():
                raise CodecError("unexpected mesh document fields; only positions and UVs are editable")
        gpu = self.blobs[1]
        edited = bytearray(gpu)
        seen, changed = set(), set()
        counts = {"positions": 0, "uvs": 0}
        stored = []
        for old, new, bases in zip(reference["sections"], candidate["sections"], self.addresses):
            actual = dict(new, positions=[], uv_layers=[[] for _ in new["uv_layers"]])
            stored.append(actual)
            channels = zip([old["positions"], *old["uv_layers"]],
                           [new["positions"], *new["uv_layers"]],
                           [actual["positions"], *actual["uv_layers"]], self.fields)
            for channel, (before, after, output, field) in enumerate(channels):
                for base, source, target in zip(bases, before, after):
                    packed = _pack_change(gpu, base, field, source, target, channel > 0)
                    start = base + field[0]
                    end = start + len(packed)
                    if start in seen and edited[start:end] != packed:
                        raise CodecError("conflicting edits to a vertex shared across sections")
                    if start not in seen and packed != gpu[start:end]:
                        counts["uvs" if channel else "positions"] += 1
                        changed.add(base)
                        edited[start:end] = packed
                    seen.add(start)
                    output.append(_decode(edited, base, field, channel > 0))
        self._protect_other_meshes(changed)
        result = validate_mesh(dict(reference, sections=stored), reference, **options)
        result.update(applied=False, changed_vertices=len(changed), changed_components=counts,
                      sha256_before=_sha(gpu), sha256_after=_sha(edited),
                      changed_bytes=sum(a != b for a, b in zip(edited, gpu)))
        if not result["ok"]:
            result["errors"].append("geometry failed after conversion to GPU storage precision")
            return result
        warnings = result["warnings"]
        warnings.extend(self.warnings)
        if not changed:
            warnings.append("No binary change at the original storage precision.")
            return result
        warnings.append("Preserved normals, tangents, bounds metadata, weights, other LODs and "
                        "physics. Review shading, fit and clipping separately.")
        return self._publish(bytes(edited), result, apply)

    def _publish(self, edited, result, apply):
        blobs = _encode(self.ir, {**self.payloads, "gpu.bin": edited}, [])
        if blobs != (self.blobs[0], edited, self.blobs[2]):
            raise CodecError("unexpected changes outside the selected GPU data")
        _readback(self.ir, blobs)
        if apply:
            _, current_ir, current_payloads = _load(self.path)
            if (current_ir, current_payloads) != (self.ir, self.payloads):
                raise CodecError("unit changed during edit; reload before applying")
            result["backup"] = str(_replace(self.path.parent / "gpu.bin", self.blobs[1], edited))
            result["applied"] = True
        return result
