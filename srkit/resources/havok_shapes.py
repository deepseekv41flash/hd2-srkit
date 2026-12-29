"""Read-only Havok shape trees for the supported HD2 tagfile profiles."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import struct

from .havok import _Unsupported, _check, _geometry, _lineage, _tag_tables

__all__ = ["read_shape_tree"]

_IDENTITY = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)


def _require(condition, reason):
    if not condition:
        raise _Unsupported(reason)


def _instance_matrix(data, offset):
    # The fourth lane of a stored Havok vector may carry packed flags. Only
    # read XYZ; the affine fourth column is constructed explicitly.
    matrix = list(_IDENTITY)
    for row in range(4):
        matrix[4*row:4*row+3] = struct.unpack_from("<3f", data, offset + 16*row)
    scale = struct.unpack_from("<3f", data, offset+64)
    _check(all(map(math.isfinite, (*matrix, *scale))), "non-finite instance transform")
    _require(scale == (1, 1, 1), "unverified non-unit shape scale")
    for r in range(3):
        for c in range(r+1):
            dot = sum(matrix[4*r+k] * matrix[4*c+k] for k in range(3))
            _check(abs(dot - (r == c)) < 1e-4, "invalid instance rotation")
    return matrix


@dataclass
class _Reader:
    data: memoryview
    types: list
    items: list
    patches: dict
    path: set = field(default_factory=set)
    count: int = 0
    total_vertices: int = 0
    total_indices: int = 0

    def member(self, owner, name, offset, kind, size):
        actual, tid = owner.fields.get(name, (None, 0))
        desc = self.types[tid]
        width = next((self.types[i].size for i in _lineage(self.types, tid) if self.types[i].size), 0)
        _require((actual, desc.name, width) == (offset, kind, size) and offset+size <= owner.size,
                 f"unrecognized {owner.name}.{name} layout")
        return tid

    def reference(self, offset, tid):
        actual, index = self.patches.get(offset, (None, None))
        _check(actual == tid, f"missing or mismatched shape patch at DATA+{offset:#x}")
        return index

    def compound(self, desc, pos):
        _require(desc.size == 288, "unknown compound layout")
        _check(self.data[pos+26] == 11, "compound discriminator mismatch")
        array = self.types[self.member(desc, "instances", 64, "hkFreeListArray", 24)]
        elements = self.member(array, "elements", 0, "hkArray", 16)
        self.member(array, "firstFree", 16, "hkInt32", 4)
        self.member(array, "numAllocated", 20, "hkUint32", 4)
        item = self.items[self.reference(pos+64, elements)]
        element = self.types[item.type_id]
        instance = self.types[element.parent]
        _require(element.name == "hkFreeListArrayElement" and not element.size
                 and instance.name == "hknpShapeInstance" and instance.size == 112,
                 "unknown compound instance layout")
        self.member(instance, "transform", 0, "hkTransform", 64)
        self.member(instance, "scale", 64, "hkVector4", 16)
        ref = self.member(instance, "shape", 80, "hkRefPtr", 8)
        self.member(instance, "isEmpty", 92, "hkUint8", 1)
        _require(self.types[self.types[ref].target].name == "hknpShape", "unknown compound reference")
        free, allocated = struct.unpack_from("<iI", self.data, pos+80)
        _require(free == -1, "sparse compound instances")
        _check(allocated == item.count, "instance allocation count mismatch")
        _check(item.count <= 4096 - self.count, "shape tree too large")
        children = []
        for i in range(item.count):
            base = item.offset + 112*i
            _check(self.data[base+92] == 0, "unexpected empty instance")
            child = self.reference(base+80, ref)
            matrix = _instance_matrix(self.data, base)
            children.append(dict(index=i, matrix=matrix, shape=self.read(child)))
        return dict(kind="compound", children=children)

    def lod(self, desc, pos):
        _require(desc.size == 192, "unknown LOD layout")
        _check(self.data[pos+26] == 19, "LOD discriminator mismatch")
        array = self.types[self.member(desc, "variants", 64, "T[N]", 64)]
        ref = self.types[array.target]
        _require(ref.name == "hkRefPtr" and ref.size == 8 and self.types[ref.target].name == "hknpShape",
                 "unknown LOD reference")
        slots = {}
        for slot in range(8):
            child = self.reference(pos+64+8*slot, array.target)
            slots.setdefault(child, []).append(slot)
        return dict(kind="lod", children=[
            dict(index=indices[0], slots=indices, matrix=list(_IDENTITY), shape=self.read(child))
            for child, indices in slots.items()
        ])

    def topology(self, desc, pos, n):
        triangle = desc.name == "hknpTriangleShape"
        if triangle:
            desc = self.types[desc.parent]
        hull = self.types[self.member(desc, "hull", 60, "hknpConvexHull", 48)]
        face_id = self.member(hull, "faces", 16, "hkRelArray32", 8)
        index_id = self.member(hull, "indices", 24, "hkRelArray32", 8)
        faces = self.items[self.reference(pos+76, face_id)]
        indices = self.items[self.reference(pos+84, index_id)]
        face = self.types[faces.type_id]
        _require(face.name == "hknpConvexHull::Face" and face.size == 4
                 and self.types[indices.type_id].name == "hkUint8",
                 "unknown hull face layout")
        self.member(face, "firstIndex", 0, "hkUint16", 2)
        self.member(face, "numIndices", 2, "hkUint8", 1)
        width = next((self.types[i].size for i in _lineage(self.types, indices.type_id)
                      if self.types[i].size), 0)
        _require(width == 1, "unknown hull index width")
        self.total_indices += indices.count
        _check(self.total_indices <= 1_000_000 and faces.count <= 4096, "hull topology too large")
        triangles, seen = [], set()
        end = 0
        for i in range(faces.count):
            start, count = struct.unpack_from("<HB", self.data, faces.offset+4*i)
            # Planar shapes can repeat a span when padding their face table.
            if (start, count) in seen:
                continue
            _check(start == end and count >= 3 and start+count <= indices.count,
                   "invalid hull face span")
            seen.add((start, count))
            end = start+count
            poly = list(self.data[indices.offset+start:indices.offset+end])
            if triangle and len(poly) == 4 and poly[-1] == 0:
                # Both windings have a fourth zero byte, including [2, 1, 0, 0].
                poly.pop()
            _check(len(set(poly)) == len(poly) and max(poly) < n, "invalid hull face index")
            for j in range(1, len(poly)-1):
                triangles.append([poly[0], poly[j], poly[j+1]])
        _check(end == indices.count, "unconsumed hull indices")
        return triangles

    def read(self, index):
        self.count += 1
        _check(self.count <= 4096 and len(self.path) < 32, "shape tree too large or deep")
        _check(index not in self.path, "cyclic shape reference")
        self.path.add(index)
        item = self.items[index]
        desc = self.types[item.type_id]
        shape = dict(item=index, type_name=desc.name, children=[])
        try:
            if desc.name == "hknpCompoundShape":
                shape.update(self.compound(desc, item.offset))
            elif desc.name == "hknpLodShape":
                shape.update(self.lod(desc, item.offset))
            else:
                info = {}
                vertices = _geometry(self.data, self.types, self.items, self.patches, info,
                                     index, triangles=True)
                # Bound aggregate output even if many instances reference one
                # large vertex array with only a few face records.
                self.total_vertices += len(vertices or ())
                _check(self.total_vertices <= 131072, "shape vertex data too large")
                if "primitive" in info:
                    shape.update(info["primitive"])
                elif vertices:
                    faces = self.topology(desc, item.offset, len(vertices))
                    shape.update(kind="convex", vertices=vertices, triangles=faces,
                                 convex_radius=info["hull"]["convex_radius"])
                else:
                    raise _Unsupported(f"unsupported geometry {desc.name}")
        except _Unsupported as exc:
            shape.update(kind="unsupported", reason=str(exc))
        finally:
            self.path.remove(index)
        return shape


def read_shape_tree(blob: bytes, start: int, end: int) -> dict:
    """Decode ITEM[1] and its reachable shape references, preserving local frames.

    Child matrices multiply row vectors on the right. LOD children group slots
    by referenced ITEM. Callers choose a slot and supply the Unit transform.
    """
    try:
        tables = _tag_tables(blob, start, end, {"sections": []})
    except _Unsupported as exc:
        return dict(kind="unsupported", reason=str(exc), item=1, type_name=None, children=[])
    return _Reader(*tables).read(1)
