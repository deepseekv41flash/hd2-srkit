"""Structural checks for a decoded unit and its master payloads.

No package lookup, Blender, or original entry is needed. Offsets in the IR
are hints for reproducing the original layout. Bound them *before* any
Stream.writer().seek() can allocate padding from user-supplied JSON.
"""

from __future__ import annotations

import hashlib

from ..errors import CodecError
from ..util.binary import align_up
from ..util.ids import NameTable

__all__ = ["validate_unit"]

_ORDER = (
    "wwise_callback", "pre_light_list", "light_list", "lod_group_list",
    "transform_info", "customization", "unk_header1", "connecting_bones",
    "bone_info", "stream_info", "mesh_info", "materials", "ending",
)
_OPAQUE = set(_ORDER) - {"light_list", "stream_info", "mesh_info", "materials", "ending"}


def _uint(value, path: str, bits: int = 32) -> int:
    # Resource IDs are decimal strings in JSON. Reject silent truncation of
    # floats and accidental booleans (Python's int(True) would be 1).
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 <= value < 1 << bits:
        raise ValueError(f"{path}: expected uint{bits}, got {value!r}")
    return value


def _array(value, path: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{path}: expected an array")
    return value


def validate_unit(ir: dict, payloads: dict[str, bytes], *,
                  allow_unknown_version: bool = False) -> dict[str, list[str]]:
    """Return JSON-friendly errors (blocking) and warnings (advisory).

    Old workspaces can lack toc_size, tail sizes and num_components_declared.
    Opaque data is checked for presence and size only, never reconstructed.
    """
    checks = _Checks()
    try:
        checks.run(ir, payloads, allow_unknown_version)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        checks.errors.append(f"invalid unit metadata: {error}")
    return {"errors": checks.errors, "warnings": checks.warnings}


class _Checks:
    def __init__(self):
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def run(self, ir, payloads, allow_unknown_version):
        from .unit import NEW_UNIT_VERSION, OLD_UNIT_VERSION, _check_views

        version = _uint(ir.get("version"), "version")
        if version not in (OLD_UNIT_VERSION, NEW_UNIT_VERSION):
            messages = self.warnings if allow_unknown_version else self.errors
            messages.append(f"unsupported unit version {version}")
        elif ir.get("version_supported") is False:
            self.errors.append("version_supported conflicts with the recorded unit version")

        streams = _array(ir.get("streams"), "streams")
        meshes = _array(ir.get("meshes"), "meshes")
        materials = _array(ir.get("materials"), "materials")
        for i, light in enumerate(_array(ir.get("lights", []), "lights")):
            path = f"lights[{i}].color"
            if len(_array(light.get("color"), path)) != 3:
                self.errors.append(f"{path}: expected 3 components")

        self.payloads(ir, payloads)
        snapshot = ir.get("derived_views", {}).get("customization", {})
        if "customization" in ir and not snapshot.get("sha256"):
            self.warnings.append("legacy customization is a read-only view; changes will not be written")
        try:
            _check_views(ir, payloads, NameTable(), self.warnings)
        except CodecError as error:
            self.errors.append(str(error))
        self.layout(ir, payloads, streams, meshes)
        counts = self.streams(streams, version, len(payloads.get("gpu.bin", b"")))
        slots = set()
        for i, item in enumerate(materials):
            slot = _uint(item.get("slot_id"), f"materials[{i}].slot_id")
            _uint(item.get("material_id"), f"materials[{i}].material_id", 64)
            if slot in slots:
                self.warnings.append(f"materials[{i}]: duplicate slot_id {slot}")
            slots.add(slot)

        # Use the actual master for the count. A stale or edited transforms
        # view must never authorize an out-of-range transform_index.
        transform_count = None
        data = payloads.get("opaque_transform_info.bin", b"")
        if data:
            count = int.from_bytes(data[:4], "little")
            if 16 + count * 136 <= len(data):
                transform_count = count
            else:
                self.warnings.append("opaque_transform_info.bin: cannot verify transform_index")
        self.meshes(meshes, slots, counts, transform_count)

    def payloads(self, ir, payloads):
        sizes = {
            "gpu.bin": _uint(ir.get("gpu_size"), "gpu_size"),
            "stream.bin": _uint(ir.get("stream_size"), "stream_size"),
        }
        for name, field in (("toc_tail.bin", "toc_tail_size"),
                            ("unreversed2.bin", "unreversed2_size")):
            if field in ir:
                sizes[name] = _uint(ir[field], field)
        digests = {}
        for key, meta in ir["opaque_sections"].items():
            if key not in _OPAQUE:
                self.errors.append(f"unknown opaque section {key!r}")
            name = f"opaque_{key}.bin"
            sizes[name] = _uint(meta.get("size"), f"opaque_sections.{key}.size")
            if meta.get("sha256"):
                digests[name] = meta["sha256"]
        for key in _OPAQUE:
            name = f"opaque_{key}.bin"
            if key not in ir["opaque_sections"] and (key in ir["section_offsets"] or name in payloads):
                self.errors.append(f"{name}: missing opaque_sections metadata")

        for record in ir.get("payloads", []):
            if record.get("view"):
                continue
            name = record["name"]
            if "size" in record:
                size = _uint(record["size"], f"{name}.size")
                if sizes.setdefault(name, size) != size:
                    self.errors.append(f"{name}: inconsistent payload sizes in metadata")
            digest = record.get("sha256")
            if digest and name.startswith("opaque_"):
                digests.setdefault(name, digest)
        for name, digest in digests.items():
            if name in payloads and not hashlib.sha256(payloads[name]).hexdigest().startswith(digest):
                self.warnings.append(f"{name}: opaque bytes changed; internal semantics unverified")
        for name, size in sizes.items():
            if name not in payloads and (size or name.startswith("opaque_")):
                self.errors.append(f"{name}: missing required payload")
            elif len(payloads.get(name, b"")) != size:
                self.errors.append(f"{name}: byte length differs from declared size {size}; "
                                   "check payload and buffer metadata")

    def layout(self, ir, payloads, streams, meshes):
        from .unit import HEADER_SIZE

        # Even toc_size is editable. Bound padding independently of this
        # hint using actual master sizes and the number of structured rows.
        bound = (HEADER_SIZE + 4096 + len(ir.get("lights", [])) * 112
                 + len(ir["materials"]) * 12 + len(streams) * 472
                 + sum(136 + 4 * len(m["material_slot_ids"]) + 24 * len(m["sections"])
                       for m in meshes)
                 + sum(len(data) for name, data in payloads.items()
                       if name.startswith("opaque_") or name in ("unreversed2.bin", "toc_tail.bin")))
        toc_size = _uint(ir.get("toc_size", bound), "toc_size")
        if not HEADER_SIZE <= toc_size <= bound:
            self.errors.append(f"toc_size {toc_size} is inconsistent with the unit layout")
        offsets = ir["section_offsets"]
        if not isinstance(offsets, dict) or set(offsets) - set(_ORDER):
            raise ValueError("section_offsets: expected known section names")
        previous_end = HEADER_SIZE
        for key in _ORDER:
            if key not in offsets:
                continue
            start = _uint(offsets[key], f"section_offsets.{key}")
            size = len(payloads.get(f"opaque_{key}.bin", b"")) if key in _OPAQUE else 1
            if key == "ending":
                size = 8 + len(payloads.get("toc_tail.bin", b""))
            if start < previous_end or start + size > toc_size:
                self.errors.append(f"section_offsets.{key}: overlap, wrong order or outside TOC")
            previous_end = start + size
        if ir.get("has_ending_marker", True) != ("ending" in offsets):
            self.errors.append("has_ending_marker conflicts with section_offsets.ending")
        for name, rows, base, key in (("streams", streams, 8, "stream_info"),
                                      ("meshes", meshes, 4, "mesh_info")):
            start = int(offsets.get(key, 0))
            end = min((int(v) for v in offsets.values() if int(v) > start), default=toc_size)
            cursor = base + 8 * len(rows)
            for i, row in enumerate(rows):
                path = f"{name}[{i}].section_offset"
                hint = _uint(row.get("section_offset", 0), path)
                size = (448 if name == "streams" else
                        128 + 4 * len(row["material_slot_ids"]) + 24 * len(row["sections"]))
                if hint and (hint < cursor or hint + size > end - start):
                    self.errors.append(f"{path}: overlaps previous data or outside {key}")
                cursor = (hint or cursor) + size

    def streams(self, streams, version, gpu_size):
        from .unit import StreamInfo, _format_table

        formats = _format_table(version)
        counts = []
        for i, stream in enumerate(streams):
            path = f"streams[{i}]"
            components = _array(stream.get("components"), f"{path}.components")
            declared = _uint(stream.get("num_components_declared", len(components)),
                             f"{path}.num_components_declared")
            if declared != len(components) or len(components) * 20 > StreamInfo.COMPONENT_REGION:
                self.errors.append(f"{path}.num_components_declared: inconsistent with component table")
            width = 0
            for j, component in enumerate(components):
                key = f"{path}.components[{j}]"
                fmt = _uint(component.get("format"), f"{key}.format")
                if fmt not in formats:
                    self.errors.append(f"{key}.format: unknown vertex component format {fmt}")
                    continue
                size = formats[fmt][1]
                if component.get("size", size) != size:
                    self.errors.append(f"{key}.size: format {fmt} requires {size} bytes")
                width += size
            stride = _uint(stream.get("vertex_stride"), f"{path}.vertex_stride")
            vertices = _uint(stream.get("num_vertices"), f"{path}.num_vertices")
            index = stream["index_buffer"]
            indices = _uint(index.get("num_indices"), f"{path}.index_buffer.num_indices")
            counts.append((vertices, indices))
            if width != stride or (vertices and not stride):
                self.errors.append(f"{path}.vertex_stride {stride} does not match components ({width})")
            kind = _uint(index.get("type"), f"{path}.index_buffer.type")
            index_size = 4 if kind == 1 else 2
            if kind not in (0, 1) or index.get("index_size", index_size) != index_size:
                self.errors.append(f"{path}.index_buffer: invalid type or index_size")
            ranges = []
            for key, needed in (("vertex_buffer", vertices * stride),
                                ("index_buffer", indices * index_size)):
                buf = stream[key]
                offset = _uint(buf.get("offset"), f"{path}.{key}.offset")
                size = _uint(buf.get("size"), f"{path}.{key}.size")
                if size not in (needed, align_up(needed, 16)):
                    self.errors.append(f"{path}.{key}.size {size} inconsistent with {needed} bytes")
                if offset + size > gpu_size:
                    self.errors.append(f"{path}.{key}: range exceeds gpu.bin ({gpu_size} bytes)")
                if size:
                    ranges.append((offset, offset + size))
            if len(ranges) == 2:
                first, second = sorted(ranges)
                if second[0] < first[1]:
                    self.errors.append(f"{path}: vertex_buffer and index_buffer overlap")
        return counts

    def meshes(self, meshes, slots, counts, transform_count):
        for i, mesh in enumerate(meshes):
            path = f"meshes[{i}]"
            stream = _uint(mesh.get("stream_index"), f"{path}.stream_index")
            # Retail units without local buffers can still carry sections.
            external = not counts and stream == 0xFFFFFFFF
            if not external and stream >= len(counts):
                self.errors.append(f"{path}.stream_index {stream} outside stream table")
            transform = _uint(mesh.get("transform_index"), f"{path}.transform_index")
            if transform_count is not None and transform >= transform_count:
                self.errors.append(f"{path}.transform_index {transform} outside transform table")
            if _uint(mesh.get("material_offset", 128), f"{path}.material_offset") != 128:
                self.errors.append(f"{path}.material_offset: expected 128")
            local = _array(mesh["material_slot_ids"], f"{path}.material_slot_ids")
            for j, value in enumerate(local):
                slot = _uint(value, f"{path}.material_slot_ids[{j}]")
                if slot and slot not in slots:
                    self.warnings.append(f"{path}.material_slot_ids[{j}]: slot {slot} absent from materials")
            for j, sec in enumerate(_array(mesh["sections"], f"{path}.sections")):
                key = f"{path}.sections[{j}]"
                material = _uint(sec.get("material_index"), f"{key}.material_index")
                if material >= len(local):
                    self.errors.append(f"{key}.material_index {material} outside mesh slot table")
                for axis, (kind, field) in enumerate((("vertex", "num_vertices"),
                                                      ("index", "num_indices"))):
                    offset = _uint(sec.get(f"{kind}_offset"), f"{key}.{kind}_offset")
                    count = _uint(sec.get(field), f"{key}.{field}")
                    if stream < len(counts) and offset + count > counts[stream][axis]:
                        self.errors.append(f"{key}.{kind}_offset + {field} exceeds stream {stream}")
