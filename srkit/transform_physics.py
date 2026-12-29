"""Read-only mapping shared by transform, physics and Blender."""

from __future__ import annotations

from collections import defaultdict


def match_nodes(layout, nodes):
    indices = defaultdict(list)
    for node in nodes:
        indices[int(node["name_hash"])].append(node["index"])
    references = []
    matches = {}
    counts = {"unique": 0, "missing": 0, "ambiguous": 0, "zero": 0}

    def link(body, child=None):
        record = body if child is None else child
        offset = record["offset"] + (8 if child is None else 12)
        label = record["node_hash"]
        value = int(label, 16)
        hits = indices.get(value, []) if value else []
        status = ("zero" if not value else "missing" if not hits else
                  "unique" if len(hits) == 1 else "ambiguous")
        counts[status] += 1
        if value:
            matches[label] = hits
        references.append(dict(kind="B" if child is None else "R",
                               b_index=body["index"], r_index=child and child["index"],
                               b_offset=body["offset"], r_offset=child and child["offset"],
                               toc_offset=offset, offset=offset, name_hash_hex=label, node_hash=label,
                               node_index=hits[0] if len(hits) == 1 else None, status=status))

    for body in layout["bodies"]:
        link(body)
        for child in body["children"]:
            link(body, child)
    return dict(counts=counts, node_indices_by_hash=matches, references=references)


def physics_links(resource, unit_id, nodes):
    from .physics_tools import PhysicsResource

    source = PhysicsResource.open(resource, unit_id=unit_id)
    return dict(file=str(source.path), file_id=source.ir["file_id"], toc_sha256=source.digest,
                **match_nodes(source.layout, nodes))
