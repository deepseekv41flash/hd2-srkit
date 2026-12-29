"""Make a synthetic Blender case with a folding-style carry handle for srkit.

    python tests/make_rebuild_demo.py output-directory [--repo /path/to/srkit] [--verify] [--views]

Uses only tests/make_mesh_sample.py and procedural shapes. No game files.
--verify exercises srkit mesh rebuild in a disposable unpacked workspace.
--views renders the edited mesh through the standard srkit preview command.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys


def edit_in_blender(destination):
    import bpy
    import bmesh
    from mathutils import Vector

    def octagon(half_width, half_depth, cut):
        w, d, c = half_width, half_depth, cut
        return [(-w+c, -d), (w-c, -d), (w, -d+c), (w, d-c),
                (w-c, d), (-w+c, d), (-w, d-c), (-w, -d+c)]

    def round_profile(radius, sides):
        return [(radius * math.cos(math.tau * (i+.5) / sides),
                 radius * math.sin(math.tau * (i+.5) / sides)) for i in range(sides)]

    def grid(x):
        return round(x * 1024) / 1024

    def sweep(path, profile):
        # Sweep in the XZ plane. The Y offset is fixed per piece. Each knot
        # stores (x, y, z, profile scale), allowing bevels and stepped parts.
        points = [Vector(k[:3]) for k in path]
        rings = []
        along = [0.0]
        for i, center in enumerate(points):
            axis = Vector((0, 0, 0))
            if i:
                axis += (center - points[i-1]).normalized()
                along.append(along[-1] + (center - points[i-1]).length)
            if i+1 < len(points):
                axis += (points[i+1] - center).normalized()
            axis.normalize()
            across = Vector((-axis.z, 0, axis.x))
            ring = []
            for a, b in profile:
                pos = center + path[i][3] * (Vector((0, a, 0)) + across*b)
                vertex = bm.verts.new(pos)
                # The fixture has identical synthetic non-geometric channel
                # data. Pick a same-section template explicitly for each point.
                vertex[ids] = min(range(len(old)), key=lambda j: (old[j]-pos).length_squared)
                ring.append(vertex)
            rings.append(ring)

        def polygon(verts, tex):
            face = bm.faces.new(verts)
            for loop, pair in zip(face.loops, tex):
                loop[uv].uv = pair

        n = len(profile)
        for i, (left, right) in enumerate(zip(rings, rings[1:])):
            u0, u1 = grid(along[i]/along[-1]), grid(along[i+1]/along[-1])
            for j in range(n):
                k = (j+1) % n
                v0, v1 = grid(j/n), grid((j+1)/n)
                polygon((left[j], left[k], right[k], right[j]),
                        ((u0, v0), (u0, v1), (u1, v1), (u1, v0)))
        span = max(max(abs(a), abs(b)) for a, b in profile)
        cap = [(grid(.5 + .45*a/span), grid(.5 + .45*b/span)) for a, b in profile]
        polygon(rings[0][::-1], cap[::-1])
        polygon(rings[-1], cap)

    def sleeve(x, half_length, radius, inset):
        sweep([(x-half_length, 0, 1.58, .93), (x-half_length+inset, 0, 1.58, 1),
               (x+half_length-inset, 0, 1.58, 1), (x+half_length, 0, 1.58, .93)],
              round_profile(radius, 12))

    for section in range(3):
        obj = bpy.data.objects[f"mesh0_section{section}"]
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        old = [v.co.copy() for v in bm.verts]
        ids = bm.verts.layers.int["srkit_vertex_index"]
        uv = bm.loops.layers.uv["UV_0"]
        if section == 0:
            for sign in (-1, 1):
                x = .71 * sign
                sweep([(x, 0, 1.148, .95), (x, 0, 1.167, 1), (x, 0, 1.20, 1),
                       (x, 0, 1.22, .97)], octagon(.204, .084, .035))
            for i in range(8):
                sleeve((i-3.5)*.091, .024, .124, .009)
        elif section == 1:
            sweep([(-.71, 0, 1.20, 1.15), (-.71, 0, 1.435, 1.05),
                   (-.565, 0, 1.58, 1), (.565, 0, 1.58, 1),
                   (.71, 0, 1.435, 1.05), (.71, 0, 1.20, 1.15)],
                  octagon(.085, .068, .024))
            for sign in (-1, 1):
                sleeve(sign*.443, .044, .127, .015)
        else:
            sleeve(0, .421, .115, .014)
            for x in (-.71, .71):
                for y in (-.142, .142):
                    sweep([(x, y, 1.215, 1), (x, y, 1.235, 1), (x, y, 1.247, .78)],
                          round_profile(.033, 8))
        bm.normal_update()
        bm.to_mesh(obj.data)
        bm.free()
        obj.data.update()
    bpy.ops.wm.save_as_mainfile(filepath=str(destination), compress=True, copy=True)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--blender", default=os.environ.get("SRKIT_BLENDER") or "blender")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--views", action="store_true")
    args = parser.parse_args()
    script = Path(__file__).resolve()
    repo = (args.repo or script.parent.parent).resolve()
    sys.path.insert(0, str(repo))
    from srkit.blender_bridge import read_rebuild, read_blend
    from srkit.errors import CodecError
    from srkit.geometry import validate_mesh
    from srkit.mesh_io import WorkspaceMesh

    blender = shutil.which(args.blender)
    if not blender:
        parser.error("Blender not found")
    root = args.directory.resolve()
    root.mkdir(parents=True)
    suffix = Path("9ba626afa44a3aa3/resources/unit_0000000000001002")
    unit = root / "ws" / suffix
    source, edited = root / "case.blend", root / "case-edited.blend"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", SRKIT_BLENDER=blender)

    env["PYTHONPATH"] = str(repo)

    def run(*command):
        p = subprocess.run(list(map(str, command)), cwd=repo, env=env, capture_output=True, timeout=600)
        if p.returncode:
            raise RuntimeError((command, p.stdout[-1600:], p.stderr[-1600:]))
        return p.stdout

    def srkit(*command, raw=False):
        out = run(sys.executable, "-B", "-m", "srkit", *command, *([] if raw else ["--json"]))
        if not raw:
            doc = json.loads(out)
            if doc.get("ok") is False:
                raise RuntimeError(doc)
            return doc

    def write(filename, data):
        (root / filename).write_text(json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n",
                                     encoding="utf-8")

    def counts(doc):
        return {"vertices": sum(len(s["positions"]) for s in doc["sections"]),
                "triangles": sum(len(s["triangles"]) for s in doc["sections"])}

    run(sys.executable, "-B", repo / "tests" / "make_mesh_sample.py", root / "base")
    srkit("unpack", root / "base", "-o", root / "ws", raw=True)
    srkit("mesh", "export", unit, "--mesh", 0, "-o", source)
    run(blender, "--background", "--factory-startup", "--disable-autoexec", source,
        "--python-exit-code", 1, "--python", script, "--", "--edit-srkit-demo", edited)
    original = WorkspaceMesh.open(unit, 0).document
    assert read_blend(source, blender=blender) == original
    try:
        read_blend(edited, blender=blender)
    except CodecError as error:
        assert "vertex order or count changed" in str(error)
    else:
        raise AssertionError("ordinary import accepted a topology edit")
    rebuilt = read_rebuild(edited, original, blender=blender)
    geometry = validate_mesh(rebuilt)
    if not geometry["ok"]:
        raise RuntimeError(geometry)
    for a, b in zip(original["sections"], rebuilt["sections"]):
        n = len(a["positions"])
        assert b["positions"][:n] == a["positions"]
        assert b["triangles"][:len(a["triangles"])] == a["triangles"]
        assert b["uv_layers"][0][:n] == a["uv_layers"][0]
        assert b["template_indices"][:n] == list(range(n))
        assert len(b["positions"]) > n
        assert all(0 <= j < n for j in b["template_indices"])
    write("case.json", original)
    write("case-edited.json", rebuilt)
    data = {"before":counts(original), "after":counts(rebuilt), "strict_import_rejected":True,
            "original_vertices_uvs_faces_preserved":True}
    if args.views:
        srkit("mesh", "preview", root / "case-edited.json", "-o", root / "views", "--size", 512)
    if args.verify:
        op = ("mesh", "rebuild", unit, edited, "--mesh", 0)
        preview = srkit(*op, "--save-document", root / "review.json")
        assert json.loads((root / "review.json").read_bytes()) == rebuilt
        assert WorkspaceMesh.open(unit, 0).document == original
        plan_json = srkit("mesh", "rebuild", unit, root / "case-edited.json", "--mesh", 0)
        assert preview["plan_sha256"] == plan_json["plan_sha256"]
        applied = srkit(*op, "--expect-plan", preview["plan_sha256"], "--apply")
        assert applied["applied"] and applied["plan_sha256"] == plan_json["plan_sha256"]
        data["json_and_blend_plan_equal"] = True
        write("plan.json", preview)
        write("applied.json", applied)
        srkit("pack", root / "ws", "-o", root / "packed")
        srkit("unpack", root / "packed", "-o", root / "readback", raw=True)
        result = WorkspaceMesh.open(root / "readback" / suffix, 0).document
        for a, b in zip(rebuilt["sections"], result["sections"]):
            assert {k:v for k, v in a.items() if k != "template_indices"} == b
        data["packed_readback_exact"] = True
    write("summary.json", data)
    print(root, json.dumps(data))


if __name__ == "__main__":
    if "--edit-srkit-demo" in sys.argv:
        edit_in_blender(Path(sys.argv[-1]))
    else:
        main()
