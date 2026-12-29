"""Havok shape graphs and conservative projection into a static Unit's model space."""

from __future__ import annotations

from collections import Counter
import math
import struct

from .errors import CodecError
from .transform_physics import match_nodes

IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
_KINDS = ("sphere", "box", "capsule", "mesh", "convex", None, "compound", "lod")


def _multiply(a, b):
    return [sum(a[i*4+k]*b[k*4+j] for k in range(4)) for i in range(4) for j in range(4)]


def _point(p, matrix):
    return [matrix[12+i] + sum(p[j]*matrix[4*j+i] for j in range(3)) for i in range(3)]


def _near(a, b):
    return all(math.isclose(x, y, rel_tol=1e-5, abs_tol=1e-5) for x, y in zip(a, b))


def _affine(m):
    return len(m) == 16 and all(map(math.isfinite, m)) and _near(m[3::4], (0, 0, 0, 1))


def _bounds(shape, matrix):
    # Hull vertices are the core. A sphere or capsule gets its full swept radius,
    # including the per-axis projections of a non-uniform Unit scale.
    kind = shape["kind"]
    if kind in ("sphere", "capsule"):
        points = [shape["center"]] if kind == "sphere" else [shape["a"], shape["b"]]
        radii = [shape["radius"]*math.hypot(*matrix[i:12:4]) for i in range(3)]
    else:
        points = shape["vertices"]
        radii = [0.0]*3
    axes = list(zip(*(_point(p, matrix) for p in points)))
    if len(axes) != 3:
        raise CodecError("physics: empty collision shape")
    return {"min": [min(a)-r for a, r in zip(axes, radii)],
            "max": [max(a)+r for a, r in zip(axes, radii)],
            "scope": "core" if kind in ("box", "convex") else "surface"}


def _row(blob, child, materials):
    m = list(struct.unpack_from("<16f", blob, child["offset"]+16))
    code = child["flags"] & 255
    key = child["material_hash"]
    return dict(index=child["index"], offset=child["offset"], flags=child["flags"],
                kind=_KINDS[code] if code < len(_KINDS) else None,
                node_hash=child["node_hash"], material_hash=key, material=materials.get(key),
                filter_hash=child["group_hash"], matrix=m if _affine(m) else None)


def shape_graphs(toc, layout, *, body=None, materials=None):
    from .resources.havok_shapes import read_shape_tree

    if body is not None and (type(body) is not int or not 0 <= body < len(layout["bodies"])):
        raise CodecError("physics: body index out of range")
    graphs = []
    for b in layout["bodies"]:
        if body is not None and b["index"] != body:
            continue
        records = b["children"]
        rows = [_row(toc, r, materials or {}) for r in records]
        roots = []
        for r in records:
            if r["sh"]:
                tag = r["sh"]["tagfile"]
                start = tag["offset"]
                roots.append(dict(r_index=r["index"], offset=start,
                                  tree=read_shape_tree(toc, start, start+tag["size"])))
        graphs.append(dict(b_index=b["index"], node_hash=b["node_hash"], rows=rows, roots=roots))
    return graphs


def _match_row(rows, shape, local):
    # Several shape records can have the same type and transform. Do not
    # attribute a material or filter if their association would be ambiguous.
    candidates = [r for r in rows if r["matrix"] and r["kind"] == shape["kind"]
                  and _near(r["matrix"], local)]
    return candidates[0] if len(candidates) == 1 else None


def project_colliders(layout, graphs, tree, *, lod=0):
    """Use one selected LOD slot and apply each instance transform exactly once."""
    if tree["file_id"] != layout["file_id"]:
        raise CodecError("Physics and Unit FileIDs differ")
    if not tree["matrix_consistent"] or len(tree["nodes"]) != tree["node_count"]:
        raise CodecError("physics: expected the complete consistent Unit transform tree")
    if type(lod) is not int or not 0 <= lod < 8:
        raise CodecError("physics: LOD slot must be in 0..7")
    matches = match_nodes(layout, tree["nodes"])
    refs = {r["b_index"]: r for r in matches["references"] if r["kind"] == "B"}
    instances, skipped = [], []
    warnings = list(layout["warnings"]) + list(tree.get("warnings", []))
    warnings.append("Static model-space projection. Runtime animation, collision and filters are unverified.")
    unresolved = 0
    for graph in graphs:
        i, rows = graph["b_index"], graph["rows"]
        ref = refs[i]
        label = f"B{i}"

        def skip(path, reason):
            skipped.append(dict(b_index=i, path=path, reason=reason))

        if ref["status"] != "unique":
            skip(label, "actor node is " + ref["status"])
            continue
        if len(graph["roots"]) != 1:
            skip(label, "expected exactly one SH root")
            continue
        node = tree["nodes"][ref["node_index"]]
        world = node["matrix"]
        root = graph["roots"][0]
        owner = rows[root["r_index"]]
        if not _affine(world) or not owner["matrix"] or not _near(owner["matrix"], IDENTITY):
            skip(label, "unverified non-identity root row or invalid node transform")
            continue

        def visit(shape, local, path):
            nonlocal unresolved
            kind = shape["kind"]
            if kind in ("compound", "lod"):
                children = shape["children"]
                if kind == "lod":
                    children = [c for c in children if lod in c.get("slots", [c["index"]])]
                if not children or (kind == "lod" and len(children) != 1):
                    skip(path, "missing or ambiguous child selection")
                    return
                for child in children:
                    branch = f"{path}/{kind}[{child['index']}]"
                    if not _affine(child["matrix"]):
                        skip(branch, "invalid instance transform")
                        continue
                    visit(child["shape"], _multiply(child["matrix"], local), branch)
                return
            if kind not in ("sphere", "capsule", "box", "convex"):
                skip(path, shape.get("reason", f"unsupported {kind}"))
                return
            row = _match_row(rows, shape, local)
            if not row:
                unresolved += 1
            matrix = _multiply(local, world)
            instances.append(dict(b_index=i, node_index=node["index"], path=path, item=shape["item"],
                                  r_index=row["index"] if row else None,
                                  material_hash=row and row["material_hash"], material=row and row["material"],
                                  filter_hash=row and row["filter_hash"], kind=kind,
                                  matrix=matrix, shape=shape, bounds=_bounds(shape, matrix)))

        visit(root["tree"], IDENTITY, label)
    if unresolved:
        warnings.append(f"{unresolved} shapes lack a unique matching R row. Material and filter left unset.")
    if skipped:
        warnings.append(f"{len(skipped)} branches skipped. See skipped for reasons.")
    return dict(file_id=layout["file_id"], instances=instances, skipped=skipped, warnings=warnings,
                lod=lod, space="unit_model", matrix_convention="row-vector",
                counts=dict(actors=len(graphs), instances=len(instances), skipped=len(skipped),
                            unassigned_rows=unresolved, kinds=dict(Counter(s["kind"] for s in instances))))
