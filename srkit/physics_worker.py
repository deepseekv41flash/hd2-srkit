"""Standalone Blender process. All source data arrives as JSON in a new scene."""

import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector


WIDTH, HEIGHT = 1600, 960
COLORS = {
    "text": (0.86, 0.92, 1.0), "dim": (0.39, 0.53, 0.67), "line": (0.11, 0.19, 0.29),
    "B": (1.0, 0.50, 0.085), "R": (0.055, 0.88, 0.85), "alert": (1.0, 0.34, 0.25),
    "SH": (0.72, 0.53, 1.0),
    "convex": (0.055, 0.86, 0.80), "box": (1.0, 0.48, 0.07),
    "capsule": (0.68, 0.37, 1.0), "sphere": (1.0, 0.23, 0.31),
}


def _collection(name):
    group = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(group)
    return group


def _object(group, name, data=None):
    obj = bpy.data.objects.new(name, data)
    group.objects.link(obj)
    return obj


def _material(name, color, emission=False):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*color, 1)
    if bpy.app.version < (5, 0):
        mat.use_nodes = True
    shader = mat.node_tree.nodes["Principled BSDF"].inputs
    shader["Base Color"].default_value = mat.diffuse_color
    if emission:
        shader["Emission Color"].default_value = mat.diffuse_color
        shader["Emission Strength"].default_value = 1
    return mat


def _key(ref):
    label = f"B{ref['b_index']}"
    if ref["kind"] == "R":
        label += f".R{ref['r_index']}"
    return label


def _geometry(shape):
    """Tessellate in SH coordinates and retain the local origin separately."""
    kind = shape["kind"]
    if kind == "convex":
        source = [Vector(p) for p in shape["vertices"]]
        center = sum(source, Vector()) / len(source)
        vertices, faces = [p - center for p in source], shape["triangles"]
    elif kind == "box":
        center = Vector(shape["center"])
        vertices = [Vector(p) - center for p in shape["vertices"]]
        # The three bits of the vertex index are the signs along the box axes.
        faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
                 (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    else:
        if kind == "sphere":
            a = b = Vector(shape["center"])
        else:
            a, b = Vector(shape["a"]), Vector(shape["b"])
        center = (a + b) / 2
        axis = b - a
        rotation = axis.to_track_quat("Z", "Y") if axis.length else Matrix.Identity(3)
        radius, half, steps = shape["radius"], axis.length / 2, 32
        vertices = [rotation @ Vector((0, 0, -half-radius))]
        faces = []
        for sign in (-1, 1):
            # Duplicate the equator only for capsules with a cylindrical middle.
            for ring in (range(-7, 1) if sign < 0 else range(0 if half else 1, 8)):
                angle = ring * math.pi / 16
                r, z = radius * math.cos(angle), sign * half + radius * math.sin(angle)
                start = len(vertices)
                for j in range(steps):
                    phi = math.tau * j / steps
                    vertices.append(rotation @ Vector((r * math.cos(phi), r * math.sin(phi), z)))
                    i, k = start + j, start + (j + 1) % steps
                    faces.append((0, k, i) if start == 1 else (i-steps, k-steps, k, i))
        end = len(vertices)
        vertices.append(rotation @ Vector((0, 0, half+radius)))
        faces.extend((start+j, start+(j+1) % steps, end) for j in range(steps))
    return center, vertices, faces


def _primitive(record, group, material):
    shape = record["primitive"]
    center, vertices, faces = _geometry(shape)
    name = f"{_key(record)}  /  SH local {shape['kind']}"
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    mesh.materials.append(material)
    if shape["kind"] != "box":
        mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
    obj = _object(group, name, mesh)
    obj.location = center
    obj["sh_local"] = True
    obj["primitive"] = json.dumps(shape)
    return obj


def _unit(job):
    """Use local TRS for Blender parenting, check against the stored row-vector worlds."""
    group = _collection("01  Unit hierarchy")
    overlay = "colliders" in job["summary"]
    nodes = {}
    for n in job["nodes"]:
        i = n["index"]
        obj = _object(group, f"N{i}  {n['name_hash_hex']}  {n.get('name') or ''}".rstrip())
        nodes[i] = obj
        if n["parent_index"] is not None:
            obj.parent = nodes[n["parent_index"]]
        obj.location = n["position"]
        basis = n["rotation"]
        obj.rotation_mode = "QUATERNION"
        obj.rotation_quaternion = Matrix([basis[i:i+3] for i in (0, 3, 6)]).transposed().to_quaternion()
        obj.scale = n["scale"]
        obj["node_index"] = i
        obj["node_hash"] = n["name_hash_hex"]
        if overlay:
            obj.hide_set(True)
    bpy.context.view_layer.update()
    for n in job["nodes"]:
        world = nodes[n["index"]].matrix_world.transposed()
        if not all(math.isclose(world[i//4][i%4], v, rel_tol=3e-5, abs_tol=3e-5)
                   for i, v in enumerate(n["matrix"])):
            raise ValueError(f"Cannot reproduce stored transform for node {n['index']}")
    info = job["summary"]
    if job["sections"]:
        group = _collection("02  Unit mesh (static)")
        mat = _material("Unit", (0.11, 0.16, 0.23) if overlay else (0.19, 0.29, 0.43))
        for section in job["sections"]:
            name = f"Mesh {info['mesh_index']} / section {section['section_index']}"
            mesh = bpy.data.meshes.new(name)
            mesh.from_pydata(section["positions"], [], section["triangles"])
            mesh.update()
            mesh.materials.append(mat)
            obj = _object(group, name, mesh)
            obj.parent = nodes[info["mesh_node"]]
            obj.color = mat.diffuse_color
    if overlay:
        return nodes
    group = _collection("03  Physics references (node markers)")
    for ref in info["references"]:
        if ref["node_index"] is None:
            continue
        obj = _object(group, f"{_key(ref)}  /  N{ref['node_index']}  /  node marker")
        obj.parent = nodes[ref["node_index"]]
        obj.empty_display_type = "CUBE" if ref["kind"] == "B" else "CIRCLE"
        obj.show_in_front = True
        obj.show_name = info["counts"]["unique"] <= 13
        obj.color = (*COLORS[ref["kind"]], 1)
        for key, value in ref.items():
            if isinstance(value, (str, int)):
                obj[key] = value
    return nodes


def _tint(kind):
    """A thin luminous surface, with the underlying mesh still visible."""
    rgb = COLORS[kind]
    mat = _material(f"{kind} core", rgb)
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    transparent = nodes.new("ShaderNodeBsdfTransparent")
    transparent.inputs[0].default_value = (0.92, 0.92, 0.92, 1)
    glow = nodes.new("ShaderNodeEmission")
    glow.inputs[0].default_value = (*rgb, 1)
    glow.inputs[1].default_value = 0.042
    add = nodes.new("ShaderNodeAddShader")
    links.new(transparent.outputs[0], add.inputs[0])
    links.new(glow.outputs[0], add.inputs[1])
    links.new(add.outputs[0], nodes["Material Output"].inputs[0])
    return mat


def _contours(kind, mesh):
    """Return polylines of vertex indices. Suppress triangulation and dense UV grids."""
    if kind in ("sphere", "capsule"):
        last = len(mesh.vertices) - 1
        rings = range(1, last, 32)
        for ring in {rings[7], rings[-8]}:
            yield [*range(ring, ring+32), ring]
        for j in range(0, 16, 8):
            yield [0, *(i+j for i in rings), last, *(i+j+16 for i in reversed(rings)), 0]
    else:
        adjacent = {}
        for face in mesh.polygons:
            for edge in face.edge_keys:
                adjacent.setdefault(edge, []).append(face.normal)
        for edge, normals in adjacent.items():
            if len(normals) != 2 or abs(normals[0].dot(normals[1])) < 0.99:
                yield edge


def _colliders(info):
    """Bake the row-vector model matrix once. Preserve shear and negative scales."""
    group = _collection("06  Model-space colliders")
    mats = {kind: _tint(kind) for kind in info["collider_kinds"]}
    records = []
    for idx, item in enumerate(info["colliders"]["instances"]):
        kind, m = item["kind"], item["matrix"]
        matrix = Matrix([m[i:i+4] for i in range(0, 16, 4)]).transposed()
        center, local, faces = _geometry(item["shape"])
        origin = matrix @ center
        linear = matrix.to_3x3()
        vertices = [linear @ p for p in local]
        name = f"C{idx:03d}  /  {item['path']}  /  {kind}"
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(vertices, [], faces)
        mesh.update()
        mesh.materials.append(mats[kind])
        obj = _object(group, name, mesh)
        obj.location = origin
        obj.color = (*COLORS[kind], 1)
        obj.display_type, obj.show_in_front = "WIRE", True
        obj.visible_shadow = obj.visible_diffuse = obj.visible_glossy = False
        obj["collider_index"], obj["kind"] = idx, kind
        for key in ("path", "b_index", "r_index", "node_index", "item", "material_hash", "filter_hash"):
            if item.get(key) is not None:
                obj[key] = item[key]
        if item.get("material"):
            obj["material_name"] = item["material"]["name"]
        obj["model_matrix"] = m
        world = [p + origin for p in vertices]
        paths = [[world[i] for i in indices] for indices in _contours(kind, mesh)]
        records.append((kind, world, paths))
    return records


def _strokes(name, paths, width):
    curve = bpy.data.curves.new(name, "CURVE")
    curve.dimensions, curve.bevel_depth, curve.bevel_resolution = "3D", width, 1
    for path in paths:
        spline = curve.splines.new("POLY")
        spline.points.add(len(path)-1)
        for point, vertex in zip(spline.points, path):
            point.co = (*vertex, 1)
    return curve


def _camera(job, colliders=None):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 16
    scene.cycles.max_bounces = 1
    scene.cycles.use_denoising = True
    if colliders is not None:
        scene.cycles.transparent_max_bounces = 48
    scene.render.resolution_x = WIDTH
    scene.render.resolution_y = HEIGHT
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.view_settings.view_transform = "Standard"
    scene.world = bpy.data.worlds.new("Ink")
    if bpy.app.version < (5, 0):
        scene.world.use_nodes = True
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.009, 0.016, 0.031, 1)
    group = _collection("04  Diagnostic camera")
    data = bpy.data.cameras.new("Unit space")
    camera = scene.camera = _object(group, data.name, data)
    data.type = "ORTHO"
    q = Vector((1.2, -1.5, 0.85)).to_track_quat("Z", "Y")
    camera.rotation_euler = q.to_euler()
    # Reserve the right third for records. Fit all visible references and mesh vertices.
    view = q.inverted()
    nodes = {n["index"]: n for n in job["nodes"]}
    info = job["summary"]
    if colliders is None:
        points = [view @ Vector(nodes[r["node_index"]]["matrix"][12:15])
                  for r in info["references"] if r["node_index"] is not None]
    else:
        points = [view @ p for _, vertices, _ in colliders for p in vertices]
    if job["sections"]:
        m = nodes[info["mesh_node"]]["matrix"]
        matrix = view.to_matrix().to_4x4() @ Matrix([m[i:i+4] for i in range(0, 16, 4)]).transposed()
        points.extend(matrix @ Vector(p) for s in job["sections"] for p in s["positions"])
    if not points:
        points.append(Vector((0, 0, 0)))
    lo = Vector(min(p[i] for p in points) for i in range(3))
    hi = Vector(max(p[i] for p in points) for i in range(3))
    dx, dy, dz = hi - lo
    pixel = max(dx / (895 if colliders is not None else 780), dy / 600, dz / 800) or 1 / WIDTH
    center = q @ ((hi + lo) / 2)
    scale = data.ortho_scale = WIDTH * pixel
    data.clip_start, data.clip_end = scale / 100, 10 * scale
    camera.location = center + q @ Vector((265 * pixel, -10 * pixel, 3 * scale))
    for name, power, position in (("Key", 110, (-1, 2, 2)), ("Fill", 55, (2, 0, 1)),
                                  ("Rim", 180, (-1, 1, -2))):
        data = bpy.data.lights.new(name, "AREA")
        data.energy, data.size = power * scale**2, 2 * scale
        lamp = _object(group, name, data)
        lamp.location = center + q @ (Vector(position) * scale)
        lamp.rotation_euler = (center - lamp.location).to_track_quat("-Z", "Y").to_euler()
    for obj in scene.objects:
        if obj.type == "EMPTY":
            obj.empty_display_size = pixel * (13 if obj.show_in_front else 4)
    for area in bpy.context.screen.areas:
        if area.type == "VIEW_3D":
            region = area.spaces.active.region_3d
            region.view_location, region.view_distance = center, scale * 0.8
            region.view_rotation, region.view_perspective = q, "ORTHO"
            area.spaces.active.clip_start = scale / 1000
            if colliders is not None:
                area.spaces.active.shading.color_type = "OBJECT"
                area.spaces.active.overlay.show_relationship_lines = False
    group.hide_viewport = True
    return camera, pixel


class _Overlay:
    """Render-only camera annotations in pixels. Never displace the actual node objects."""

    def __init__(self, camera, pixel):
        self.group = _collection("05  Render annotations")
        self.camera, self.pixel = camera, pixel
        self.colors = {name: _material(name, rgb, True) for name, rgb in COLORS.items()}

    def add(self, data, color, x, y, depth):
        data.materials.append(self.colors[color])
        obj = _object(self.group, data.name, data)
        obj.parent = self.camera
        obj.location = Vector((x - WIDTH/2, HEIGHT/2 - y, depth)) * self.pixel
        obj.scale = (self.pixel,) * 3
        obj.visible_shadow = obj.visible_diffuse = obj.visible_glossy = False

    def text(self, x, y, value, size=24, color="text"):
        data = bpy.data.curves.new(value, "FONT")
        data.body, data.size = value, size
        self.add(data, color, x, y, -100)

    def line(self, path, color="line", width=1):
        data = bpy.data.curves.new("Guide", "CURVE")
        data.dimensions, data.bevel_depth = "3D", width
        spline = data.splines.new("POLY")
        spline.points.add(len(path) - 1)
        for point, (x, y) in zip(spline.points, path):
            point.co = (x, -y, 0, 1)
        self.add(data, color, 0, 0, -140 if color == "line" else -120)

    def primitives(self, shapes):
        self.line([(1090, 520), (1540, 520)])
        self.text(1090, 561, "SH local shapes", 28, "SH")
        self.text(1090, 599, f"{min(3, len(shapes))} of {len(shapes)}   /   scaled individually", 23, "dim")
        group = _collection("06  SH local shapes (inspect individually)")
        mat = _material("SH", (0.56, 0.31, 0.92))
        for i, record in enumerate(shapes):
            obj = _primitive(record, group, mat)
            if i >= 3:
                continue
            x = 1150 + 160 * i
            size = max(v.co.length for v in obj.data.vertices)
            if size:
                thumb = _object(self.group, "SH thumbnail", obj.data)
                thumb.parent = self.camera
                thumb.rotation_euler = self.camera.rotation_euler.to_quaternion().inverted().to_euler()
                thumb.location = Vector((x - WIDTH/2, -208, -4200)) * self.pixel
                thumb.scale = (self.pixel * 62 / size,) * 3
            self.text(x - 44, 787, _key(record), 22)
            self.text(x - 44, 815, record["primitive"]["kind"], 22, "SH")
        group.hide_render = True
        bpy.context.view_layer.layer_collection.children[group.name].hide_viewport = True

    def collision_view(self, info, colliders):
        kinds = info["collider_kinds"]
        scene = info["colliders"]
        bodies = {r["b_index"] for r in scene["instances"] + scene.get("skipped", [])}
        body = f"B{next(iter(bodies))}" if len(bodies) == 1 else f"{len(bodies)} bodies"
        mesh = "No mesh" if info["mesh_index"] is None else f"Static mesh {info['mesh_index']}"
        self.text(55, 65, "Physics   /   Collider overlay", 46)
        self.text(56, 106, f"FileID  {int(info['file_id']):016X}     /     {mesh}     /     {body}"
                  f"     /     LOD slot {scene.get('lod', 0)}", 25, "dim")
        self.text(1090, 62, "Shape instances", 36)
        shown, skipped = len(colliders), len(info["colliders"].get("skipped", []))
        self.text(1090, 105, f"{shown} displayed     /     {skipped} skipped", 25,
                  "alert" if skipped else "dim")
        self.line([(55, 137), (1540, 137)])
        self.line([(1045, 175), (1045, 810)])
        self.line([(55, 845), (1540, 845)])
        for i, (kind, label) in enumerate((("convex", "Convex hull"), ("box", "Box"),
                                            ("capsule", "Capsule"), ("sphere", "Sphere"))):
            y = 199 + 52*i
            color = kind if kind in kinds else "line"
            self.line([(1090, y-8), (1120, y-8)], color, 3)
            self.text(1145, y, label, 26, kind if kind in kinds else "dim")
            self.text(1470, y, str(kinds.get(kind, 0)), 26)
        self.line([(1090, 395), (1540, 395)])
        self.text(1090, 445, "Side projection", 28)
        note = "Unit model space.  Animation and filters excluded."
        if "box" in kinds or "convex" in kinds:
            note = "Box and convex cores exclude radius expansion."
        if info["point_cloud_count"]:
            note = f"{info['point_cloud_count']} hulls shown as points.  Cores exclude radius expansion."
        self.text(55, 907, "Static model   /   Offline reconstruction", 25, "dim")
        self.text(610, 907, note, 25, "dim")
        if colliders:
            self.wireframe(colliders)
        else:
            self.text(1090, 635, "No resolved shape instances", 26, "alert")
            if info["mesh_index"] is None:
                self.text(220, 500, "No supported colliders or mesh", 35, "dim")
        self.group.hide_viewport = True

    def wireframe(self, colliders):
        """Physical strokes share model coordinates. The inset projects these onto YZ."""
        vertices = [p for _, verts, _ in colliders for p in verts]
        y0, y1 = min(p.y for p in vertices), max(p.y for p in vertices)
        z0, z1 = min(p.z for p in vertices), max(p.z for p in vertices)
        scale = max((y1-y0)/420, (z1-z0)/240) or 1
        yc, zc = (y0+y1)/2, (z0+z1)/2
        self.text(1090, 484, f"Y / Z     +     {60*scale:.4g} model units per grid step", 22, "dim")
        for dy in range(-2, 3):
            self.line([(1090, 650+60*dy), (1540, 650+60*dy)], width=0.45)
        for dx in range(-3, 4):
            self.line([(1315+60*dx, 520), (1315+60*dx, 780)], width=0.45)
        grouped = {}
        for kind, verts, paths in colliders:
            if not paths:
                delta = Vector((0, 0, 1.5*self.pixel))
                paths = [(p-delta, p+delta) for p in verts]
            grouped.setdefault(kind, []).extend(paths)
        radius = 1.45 if len(colliders) <= 10 else 1.05
        for kind, paths in grouped.items():
            lines = _strokes(f"{kind} edges", paths, radius*self.pixel)
            lines.materials.append(self.colors[kind])
            obj = _object(self.group, lines.name, lines)
            obj.visible_shadow = obj.visible_diffuse = obj.visible_glossy = False
            inset = [[((p.y-yc)/scale, (p.z-zc)/scale, 0) for p in path] for path in paths]
            self.add(_strokes(f"{kind} profile", inset, 0.78), kind, 1315, 650, -120)

    def draw(self, info, nodes):
        refs, counts = info["references"], info["counts"]
        self.text(55, 65, "Physics   /   Unit nodes", 46)
        mesh = "No mesh" if info["mesh_index"] is None else f"Static mesh {info['mesh_index']}"
        self.text(56, 106, f"FileID  {info['file_id']}      /      {mesh}      /      Orthographic", 25, "dim")
        self.text(1090, 62, "Node references", 36)
        self.text(1090, 105, f"{counts['unique']} of {len(refs)} uniquely matched", 25, "dim")
        self.line([(55, 137), (1540, 137)])
        self.line([(1045, 175), (1045, 810)])
        self.line([(55, 845), (1540, 845)])
        for x, title in ((1090, "RECORD"), (1240, "NODE HASH"), (1420, "MATCH")):
            self.text(x, 190, title, 20, "dim")
        limit = 6 if info["shapes"] else 13
        for i, r in enumerate(refs[:limit]):
            y = 236 + i * 43
            unique = r["node_index"] is not None
            self.text(1090, y, _key(r), 24, r["kind"])
            self.text(1240, y, r["node_hash"], 23)
            self.text(1420, y, f"N{r['node_index']}" if unique else r["status"], 23,
                      "text" if unique else "alert")
        if len(refs) > limit:
            self.text(1090, 236 + limit * 43, f"+ {len(refs)-limit} records in JSON", 22, "dim")
        if info["shapes"]:
            self.primitives(info["shapes"])
        self.text(55, 907, "B   Body node", 26, "B")
        self.text(255, 907, "R   Child node", 26, "R")
        note = "SH placement is unknown." if info["shapes"] else "No supported direct SH shapes."
        self.text(520, 907, "Markers show hash matches only. " + note, 25, "dim")
        if not counts["unique"] and info["mesh_index"] is None:
            self.text(230, 500, "No uniquely matched nodes or mesh", 34, "dim")
        projection = self.camera.rotation_euler.to_quaternion().inverted()
        projected = {}
        for r in refs:
            i = r["node_index"]
            if i is None:
                continue
            point = projection @ (nodes[i].matrix_world.translation - self.camera.location)
            x, y = WIDTH/2 + point.x / self.pixel, HEIGHT/2 - point.y / self.pixel
            projected.setdefault((x, y), set()).add((r["kind"], i))
        for j, ((x, y), group) in enumerate(sorted(projected.items(), key=lambda p: p[0][1])):
            for kind in sorted({k for k, _ in group}):
                steps, radius = (4, 14) if kind == "B" else (20, 7)
                self.line([(x + radius * math.cos(i * math.tau/steps),
                            y + radius * math.sin(i * math.tau/steps)) for i in range(steps+1)],
                          kind, 2.5)
            if len(projected) <= 13:
                # Stagger labels when several node positions coincide on screen.
                label_y = max(y, previous_y + 40) if j else y
                label_y = min(label_y, 790 - (len(projected) - j - 1) * 40)
                previous_y = label_y
                kind, index = min(group)
                self.line([(x + 13, y), (x + 40, label_y), (x + 55, label_y)], kind, 1)
                extra = len({i for _, i in group}) - 1
                label = f"N{index}" + (f" +{extra}" if extra else "")
                self.text(x + 63, label_y + 8, label, 23, kind)
        self.group.hide_viewport = True


def _run(job, folder):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    info = job["summary"]
    nodes = _unit(job)
    colliders = _colliders(info) if "colliders" in info else None
    camera, pixel = _camera(job, colliders)
    overlay = _Overlay(camera, pixel)
    if colliders is None:
        overlay.draw(info, nodes)
    else:
        overlay.collision_view(info, colliders)
    if job["action"] == "preview":
        bpy.ops.render.render()
        bpy.data.images["Render Result"].save_render(str(folder / "physics.png"), scene=bpy.context.scene)
    else:
        bpy.data.texts.new("srkit_physics.json").from_string(json.dumps(info, indent=2))
        bpy.ops.wm.save_as_mainfile(filepath=str(folder / "physics.blend"), compress=False, copy=True)
    return dict(ortho_scale=camera.data.ortho_scale, node_count=len(nodes))


if __name__ == "__main__":
    request = Path(sys.argv[-1])
    try:
        result = _run(json.loads(request.read_text(encoding="utf-8")), request.parent)
        data = json.dumps(result, allow_nan=False)
    except Exception as exc:
        data = json.dumps({"error": f"{type(exc).__name__}: {exc}"})
    (request.parent / "result.json").write_text(data, encoding="utf-8")
