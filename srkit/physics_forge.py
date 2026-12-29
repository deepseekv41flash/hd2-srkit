"""Rebuild one of three verified FRV cage layouts, then author its convex children."""

from __future__ import annotations

from base64 import b64decode, b64encode
from hashlib import sha256
import json
import math
from pathlib import Path
import struct

from .errors import CodecError
from .resources.havok_shapes import read_shape_tree
from .resources.physics import parse_physics

__all__ = ["load_recipe", "forge"]

# Plain original TOC, then the matching community rebuild/qa .newphys TOC.
# These fingerprints bind both SH payloads, owner, actor layout and variant.
_PROFILES = {
    0xCC21C7FFD3EBEFB9: ("9a18bbd59cdbca37b7de3ec479e64004eed17fbe516c7240d25324c7d49ad812",
                         "3db8728f6bde7d1d43fdd4218d588aee70c5ca4c373df450630d0558af22c9cd"),
    0x9B2140378640432E: ("f138bdb86715449364c76e598f1ae696736acc076044602cd211033684b5cbdc",
                         "df0f84db6b43a8611dc2b16f830797f5587d5b2f11b46cf60c1dfbd97e5efc54"),
    0x2D85BFE3D8717FE5: ("8c92eb08c18f43bed3bb5ab4496597e5a8267714c560a836eb572b800cc894ad",
                         "91e9e65495909b5e76c3a0864c577d0102f7de3f6cea9f128c966e8d9753fa5e"),
}
_CHASSIS = 0x5F60  # Actor prefix, before any NMOD section.
_CARGO = 0x5F40
_MARGIN = 0.006


def _require(value, message):
    if not value:
        raise CodecError(f"physics forge: {message}")


def _sha(data):
    return sha256(data).hexdigest()


def _u(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        _require(k not in obj, f"duplicate key {k!r}")
        obj[k] = v
    return obj


def _read(path, limit):
    _require(path.is_file() and not path.is_symlink(), "expected a regular local file")
    with path.open("rb") as stream:
        value = stream.read(limit + 1)
    _require(0 < len(value) <= limit, "empty or oversized input")
    return value


def load_recipe(path):
    """Resolve a user-selected template once. The saved edit contains no paths."""
    path = Path(path)
    try:
        recipe = json.loads(_read(path, 16384).decode("utf-8-sig"), object_pairs_hook=_unique)
        _require(isinstance(recipe, dict), "expected a recipe object")
        if recipe.get("body") != "append":
            _require(set(recipe) == {"body", "parts"}, "expected body and parts")
            return recipe
        _require(set(recipe) == {"body", "parts", "template"}, "expected body, parts and template")
        name = recipe["template"]
        _require(isinstance(name, str) and name and not name.replace("\\", "/").startswith("//")
                 and Path(name).suffix.lower() == ".newphys", "expected a local .newphys file")
        blob = _read(path.parent / name, 350000)
    except (OSError, ValueError, RecursionError) as exc:
        raise CodecError(f"physics forge: cannot read recipe or template: {exc}") from exc
    fid = int.from_bytes(blob[8:16], "little")
    _require(fid in _PROFILES and _sha(blob) == _PROFILES[fid][1], "unknown .newphys fingerprint")
    view = parse_physics(blob, fid)
    start = view["bodies"][0]["offset"]
    end = view["ar_end"]
    blocks = blob[start:start+_CHASSIS] + blob[end-_CARGO:end]
    return dict(body="append", parts=recipe["parts"], blocks=b64encode(blocks).decode("ascii"))


def _append(toc, view, encoded):
    """Use only the new chassis prefix and cargo. Relocate original NMOD and peers."""
    _require(isinstance(encoded, str) and len(encoded) == 4*((_CHASSIS+_CARGO+2)//3),
             "invalid template blocks")
    try:
        blocks = b64decode(encoded, validate=True)
    except ValueError as exc:
        raise CodecError("physics forge: invalid template encoding") from exc
    _require(len(blocks) == _CHASSIS+_CARGO, "invalid template length")
    actors = view["bodies"]
    a = actors[0]["offset"]
    nav = _u(toc, a+52)
    stop = a + nav if nav else actors[0]["end"]
    mr = view["ar_end"]
    vr = _u(toc, 0x54)
    _require((not nav or toc[stop:stop+4] == b"NMOD") and toc[mr:mr+4] == b"MR  "
             and toc[vr:vr+4] == b"VR  ", "unknown section layout")
    table = view["ar_offset"] + 8
    spare = table + 4*len(actors)
    _require(spare+4 <= a and not _u(toc, spare), "no unused actor slot")
    growth = _CHASSIS - (stop - a)
    total = growth + _CARGO
    buf = bytearray(toc[:a] + blocks[:_CHASSIS] + toc[stop:mr] + blocks[_CHASSIS:] + toc[mr:])
    struct.pack_into("<I", buf, 0x10, len(buf))
    struct.pack_into("<II", buf, 0x50, mr+total, vr+total)
    struct.pack_into("<I", buf, table-4, len(actors)+1)
    for i, actor in enumerate(actors[1:], 1):
        struct.pack_into("<I", buf, table+4*i, actor["offset"] + growth - view["ar_offset"])
    struct.pack_into("<I", buf, spare, mr+growth - view["ar_offset"])
    return bytes(buf), dict(replaced=True, offset=a, before_size=stop-a, after_size=_CHASSIS,
                            before_sha256=_sha(toc[a:stop]), after_sha256=_sha(blocks[:_CHASSIS]),
                            nmod_delta=growth if nav else 0)


def _vector(seq, n):
    _require(isinstance(seq, list) and len(seq) == n and
             all(type(x) in (float, int) and -64 <= x <= 64 for x in seq),
             f"expected {n} finite components within the template editor range [-64, 64]")
    return seq


def _planes(part):
    """Inset six supporting planes of a box or a tapered, sheared rectangular prism."""
    width, depth, height = _vector(part["size"], 3)
    top = _vector(part.get("top_size", [width, depth]), 2)
    shift = _vector(part.get("top_offset", [0, 0]), 2)
    _require(min(width, depth, height, *top) > 2*_MARGIN, "size must exceed twice the radius")
    planes = []
    # For each side, signed distance along its horizontal axis is affine in z.
    for a, bottom in enumerate((width, depth)):
        for sign in (1, -1):
            slope = ((top[a]-bottom)/2 + sign*shift[a]) / height
            scale = math.hypot(1, slope)
            normal = [0., 0., -slope/scale]
            normal[a] = sign/scale
            planes.append((*normal, _MARGIN - (bottom + top[a])/(4*scale)))
    h = height/2 - _MARGIN
    planes.extend(((0., 0., 1., -h), (0., 0., -1., -h)))
    points = []
    for k in range(8):
        z = -h if k & 4 else h
        xy = []
        for a in (0, 1):
            plane = planes[2*a + ((k >> a) & 1)]
            xy.append(-(plane[2]*z + plane[3]) / plane[a])
        points.append((*xy, z))
    # Integrate the product of two linearly varying side lengths.
    volume = height * (2*width*depth + width*top[1] + depth*top[0] + 2*top[0]*top[1]) / 6
    return points, planes, volume


def _hull(points, planes):
    """Reject collapsed or inverted faces after conversion to stored float32."""
    for k, point in enumerate(points):
        for j, plane in enumerate(planes):
            gap = sum(x*y for x, y in zip(plane, point)) + plane[3]
            incident = (j & 1) == ((k >> (j//2)) & 1)
            _require(abs(gap) <= 1e-5 if incident else gap < -1e-5,
                     "degenerate or inconsistent convex hull")


def _bounds(pairs):
    pairs = list(pairs)
    return tuple(tuple(fn(b[side][a] for b in pairs) for a in range(3))
                 for side, fn in enumerate((min, max)))


def _change_parts(source, actor, parts):
    """Change the pinned compound's existing storage, leaving all ITEM/PTCH slots intact."""
    rows = actor["children"]
    tag = rows[-1]["sh"]["tagfile"]
    _require(len(rows) == 9 and tag["root_type"] == "hknpCompoundShape"
             and tag["status"] == "parsed" and tag["item_count"] == 87, "unexpected cargo structure")
    section = {v["name"]: v["offset"]+8 for v in tag["sections"]}
    data, table = section["DATA"], section["ITEM"]
    buf = bytearray(source)
    written = []

    def ptr(index):
        return data + _u(source, table + 12*index + 4)

    def put(offset, *values):
        struct.pack_into(f"<{len(values)}f", buf, offset, *values)
        written.append((offset, offset+4*len(values)))

    def rows_of(offset, width, count):
        return list(struct.iter_unpack(f"<{width}f", buf[offset:offset+width*count*4]))

    seen, reports, limits = set(), [], {}
    for part in parts:
        _require(isinstance(part, dict) and {"index", "center", "size"} <= set(part)
                 <= {"index", "center", "size", "top_size", "top_offset"}, "invalid part fields")
        index = part["index"]
        _require(type(index) is int and 0 <= index < 8 and index not in seen,
                 "expected a unique part index 0..7")
        seen.add(index)
        center = _vector(part["center"], 3)
        points, planes, volume = _planes(part)
        inst = ptr(3) + index*112
        convex = ptr(6+index)
        vertex = ptr(17+7*index)
        plane = ptr(18+7*index)
        mass = ptr(73+2*index) + 48
        row = rows[index]["offset"] + 64
        _require(_u(source, inst+80) == 6+index and _u(source, convex+60) == 17+7*index
                 and _u(source, convex+68) == 18+7*index and
                 source[convex+32:convex+36] == struct.pack("<f", _MARGIN), "unexpected child layout")
        begin = len(written)
        put(inst+48, *center)
        put(row, *center)
        put(vertex, *(x for v in points for x in v))
        put(plane, *(x for p in planes for x in p))
        put(mass, volume*10, volume)
        _require(any(buf[a:b] != source[a:b] for a, b in written[begin:]), "unchanged part")
        stored = rows_of(vertex, 3, 8)
        _hull(stored, rows_of(plane, 4, 6))
        origin = rows_of(row, 3, 1)[0]
        _require(origin == rows_of(inst+48, 3, 1)[0], "child and row transforms disagree")
        # M-104's child basis contains a small rotation relative to its R row.
        # Retain the basis and all fourth-lane metadata in the donor instance.
        basis = rows_of(inst, 4, 3)
        rotated = [tuple(sum(p[j]*basis[j][a] for j in range(3)) for a in range(3))
                   for p in stored]
        limits[index] = tuple(tuple(origin[a]+fn(v[a] for v in rotated)+delta for a in range(3))
                              for fn, delta in ((min, -_MARGIN), (max, _MARGIN)))
        reports.append(dict(index=index, center=origin, bounds=limits[index], volume=volume,
                            size=part["size"], top_size=part.get("top_size", part["size"][:2]),
                            top_offset=part.get("top_offset", [0, 0])))

    # The two four-lane leaf nodes use a permutation of instance indices.
    # Preserve every unused lane and vector W, including the instance metadata.
    groups = []
    tree = ptr(4)
    for group in range(2):
        leaf = tree + 128*(2+group)
        boxes = []
        for lane, index in enumerate(struct.unpack_from("<4I", source, leaf+96)):
            if index in limits:
                lo, hi = limits[index]
                put(ptr(5)+16*(4*group+lane), *(x+y for x, y in zip(lo, hi)))
                for a in range(3):
                    put(leaf+32*a+4*lane, lo[a])
                    put(leaf+32*a+4*lane+16, hi[a])
            boxes.append(tuple(tuple(struct.unpack_from("<f", buf, leaf+32*a+4*lane+d)[0]
                                     for a in range(3)) for d in (0, 16)))
        lower, upper = _bounds(boxes)
        groups.append((lower, upper))
        for a in range(3):
            put(tree+128+4*group+32*a, lower[a])
            put(tree+144+4*group+32*a, upper[a])
    lower, upper = _bounds(groups)
    put(data+112, *lower)
    put(data+128, *upper)
    put(data+144, math.dist(lower, upper)/2)
    cursor = 0
    for start, stop in sorted(written):
        _require(cursor <= start and buf[cursor:start] == source[cursor:start], "unexpected write")
        cursor = stop
    _require(buf[cursor:] == source[cursor:] and len(buf) == len(source), "unexpected tail change")
    # Resolve actual references again through the read-only graph API. This
    # independently checks that the edited arrays belong to the intended child.
    start = tag["offset"]
    graph = read_shape_tree(buf, start, start+tag["size"])
    _require(graph["kind"] == "compound" and len(graph["children"]) == 8, "compound readback")
    for part in reports:
        child = graph["children"][part["index"]]
        shape = child["shape"]
        _require(shape["kind"] == "convex" and len(shape["triangles"]) == 12
                 and len(shape["vertices"]) == 8 and tuple(child["matrix"][12:15]) == part["center"],
                 "invalid child readback")
        for side, delta in enumerate((-_MARGIN, _MARGIN)):
            bound = part["bounds"][side]
            for a in range(3):
                proj = [sum(p[j]*child["matrix"][4*j+a] for j in range(3)) for p in shape["vertices"]]
                edge = (max if side else min)(proj) + part["center"][a] + delta
                _require(abs(edge-bound[a]) < 1e-5 and lower[a]-1e-5 <= edge <= upper[a]+1e-5,
                         "shape bounds disagree with readback")
    return bytes(buf), reports, [lower, upper]


def forge(toc, layout, recipe):
    """Return new bytes and a review report. Never open files during edit replay."""
    _require(isinstance(recipe, dict) and isinstance(recipe.get("parts"), list)
             and len(recipe["parts"]) <= 8, "expected up to eight parts")
    fid = int(layout["file_id"])
    _require(fid in _PROFILES, "unsupported vehicle")
    stock, template = _PROFILES[fid]
    append = recipe.get("body") == "append"
    parts = recipe["parts"]
    if append:
        _require(set(recipe) == {"body", "blocks", "parts"} and _sha(toc) == stock,
                 "append requires a pristine stock vehicle and template")
        baseline, chassis = _append(toc, parse_physics(toc, fid), recipe["blocks"])
    else:
        _require(set(recipe) == {"body", "parts"} and type(recipe["body"]) is int and parts,
                 "expected a cargo body index and at least one part")
        baseline, chassis = toc, dict(replaced=False)
    _require(_sha(baseline) == template, "expected exact matching cage template")
    view = parse_physics(baseline, fid)
    actor = view["bodies"][-1]
    _require(append or recipe["body"] == actor["index"], "only the final cargo actor can be edited")
    target = slice(actor["offset"], actor["end"])
    changes, bounds = [], None
    warnings = ["Offline template experiment. Check placement and collisions in game."]
    if append:
        warnings.append("Append replaces the B0 chassis prefix and adds the cargo actor.")
    if parts:
        output, changes, bounds = _change_parts(baseline, actor, parts)
        check = parse_physics(output, fid)
        _require(not check["warnings"] and check["counts"] == view["counts"], "invalid geometry readback")
        warnings.append("Retains template SH keys, root mass properties and compressed inertia. "
                        "Only child mass/volume scalars follow the community convention.")
        if fid == 0x2D85BFE3D8717FE5:
            warnings.append("M-104 has a small rotation between instance and row. "
                            "New child bounds use the existing instance basis.")
    else:
        output = baseline
    cargo = dict(offset=actor["offset"], size=_CARGO, template_sha256=_sha(baseline[target]),
                 after_sha256=_sha(output[target]), bounds=bounds,
                 changed_from_template=sum(a != b for a, b in zip(baseline[target], output[target])))
    report = dict(mode="append" if append else "reshape", body=actor["index"],
                  template_sha256=template, chassis=chassis, cargo=cargo, parts=changes,
                  before_size=len(toc), after_size=len(output), warnings=warnings)
    return output, report
