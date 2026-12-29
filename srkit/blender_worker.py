"""Executed by Blender in a fresh background process. Z up, section-local indices."""

import hashlib
import json
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector


SOURCE = "srkit_mesh.json"
VERTEX_ID = "srkit_vertex_index"
SECTION_ID = "srkit_section_index"
COLORS = [(0.32, 0.47, 0.60), (0.56, 0.47, 0.35), (0.25, 0.45, 0.42),
          (0.53, 0.57, 0.63), (0.36, 0.37, 0.47)]
DIRECTIONS = {"front": (0, -1, 0), "right": (1, 0, 0), "top": (0, 0, 1),
              "isometric": (1, -1, 1), "back": (0, 1, 0), "left": (-1, 0, 0),
              "bottom": (0, 0, -1)}


def _slot(section):
    return f"slot_{int(section['material_slot_id']):08X}"


def _add_meshes(doc, editable):
    if doc["format"] != "srkit/mesh-v1" or not doc["sections"]:
        raise ValueError("expected a non-empty srkit/mesh-v1 document")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    context = bpy.context
    materials = {}
    for section in doc["sections"]:
        index = section["section_index"]
        label = f"mesh{doc['mesh_index']}_section{index}"
        mesh = bpy.data.meshes.new(label)
        obj = bpy.data.objects.new(label, mesh)
        context.scene.collection.objects.link(obj)
        obj[SECTION_ID] = index
        vertices, faces = section["positions"], section["triangles"]
        mesh.from_pydata(vertices, [], faces)
        mesh.update()
        slot = _slot(section)
        if slot not in materials:
            mat = bpy.data.materials.new(slot)
            mat.diffuse_color = (*COLORS[len(materials) % len(COLORS)], 1)
            mat.roughness = 0.43
            mat.metallic = 0.15
            if bpy.app.version < (5, 0):
                mat.use_nodes = True
            inputs = mat.node_tree.nodes["Principled BSDF"].inputs
            inputs["Base Color"].default_value = mat.diffuse_color
            inputs["Roughness"].default_value = mat.roughness
            inputs["Metallic"].default_value = mat.metallic
            materials[slot] = mat
        mesh.materials.append(materials[slot])
        if editable:
            ids = mesh.attributes.new(VERTEX_ID, "INT", "POINT")
            ids.data.foreach_set("value", list(range(len(vertices))))
            for layer_index, values in enumerate(section["uv_layers"]):
                if len(values) != len(vertices):
                    raise ValueError(f"{label}: UV count mismatch")
                layer = mesh.uv_layers.new(name=f"UV_{layer_index}", do_init=False)
                layer.uv.foreach_set("vector", [v for f in faces for i in f for v in values[i]])
            obj.select_set(True)
            context.view_layer.objects.active = obj
    context.view_layer.update()


def _fingerprint(triangles):
    return hashlib.sha256(json.dumps(triangles, separators=(",", ":")).encode()).hexdigest()


def _manifest(doc):
    # Text.write can be quadratic on multi-megabyte lines. Leave geometry in the
    # Blender meshes and store only invariant counts and the original index hash.
    sections = []
    for original in doc["sections"]:
        section = original.copy()
        section["vertex_count"] = len(section.pop("positions"))
        section["topology_sha256"] = _fingerprint(section.pop("triangles"))
        section["uv_count"] = len(section.pop("uv_layers"))
        sections.append(section)
    return dict(doc, sections=sections)


def _embed_manifest(doc):
    bpy.data.texts.new(SOURCE).from_string(json.dumps(_manifest(doc), indent=2))


def _check_object(obj, section):
    mesh = obj.data
    if (obj.modifiers or obj.constraints or obj.parent or obj.animation_data
            or mesh.shape_keys or mesh.animation_data or obj.instance_type != "NONE"):
        raise ValueError("apply modifiers and remove rigging, constraints or animation first")
    if len(obj.material_slots) != 1 or obj.material_slots[0].name != _slot(section):
        raise ValueError("material assignment changed")


def _read_section(obj, section):
    """Accept fixed-index XYZ and per-vertex UV changes only."""
    _check_object(obj, section)
    mesh = obj.data
    ids = mesh.attributes.get(VERTEX_ID)
    if (len(mesh.vertices) != section.pop("vertex_count") or ids is None
            or ids.domain != "POINT" or ids.data_type != "INT"
            or any(v.value != i for i, v in enumerate(ids.data))):
        raise ValueError("vertex order or count changed")
    triangles = [list(p.vertices) for p in mesh.polygons]
    if (_fingerprint(triangles) != section.pop("topology_sha256")
            or any(p.material_index != 0 for p in mesh.polygons)
            or any(e.is_loose for e in mesh.edges)):
        raise ValueError("topology, triangle order, or face material changed")
    section["triangles"] = triangles
    if len(mesh.uv_layers) != section.pop("uv_count"):
        raise ValueError("UV layer count changed")
    section["uv_layers"] = []
    for i, layer in enumerate(mesh.uv_layers):
        if layer.name != f"UV_{i}":
            raise ValueError("UV layer name or order changed")
        values = [None] * len(mesh.vertices)
        for loop, coord in zip(mesh.loops, layer.uv):
            j = loop.vertex_index
            uv = list(coord.vector)
            if values[j] is not None and values[j] != uv:
                raise ValueError(f"UV_{i}: split UVs on vertex {j} require a topology change")
            values[j] = uv
        if None in values:
            raise ValueError("UVs of unreferenced vertices cannot be recovered")
        section["uv_layers"].append(values)
    world = obj.matrix_world
    section["positions"] = [list(world @ v.co) for v in mesh.vertices]


def _read_rebuild_section(obj, section):
    """Triangulate without editing the scene. Split UV seams across all layers."""
    _check_object(obj, section)
    mesh = obj.data
    source_count = section.pop("vertex_count")
    section.pop("topology_sha256")
    ids = mesh.attributes.get(VERTEX_ID)
    if ids is None or ids.domain != "POINT" or ids.data_type != "INT":
        raise ValueError(f"need an INT point attribute named {VERTEX_ID} for vertex templates")
    templates = [v.value for v in ids.data]
    for i, index in enumerate(templates):
        if not 0 <= index < source_count:
            raise ValueError(f"{VERTEX_ID}[{i}] = {index} outside [0, {source_count})")
    if any(p.material_index != 0 for p in mesh.polygons):
        raise ValueError("face material changed")
    if not mesh.polygons or any(e.is_loose for e in mesh.edges):
        raise ValueError("each section needs faces and no loose edges")
    if [layer.name for layer in mesh.uv_layers] != [
            f"UV_{i}" for i in range(section.pop("uv_count"))]:
        raise ValueError("UV layer count, name or order changed")

    mesh.calc_loop_triangles()
    world = obj.matrix_world
    positions = [list(world @ v.co) for v in mesh.vertices]
    # Keep the first UV combination in the source Blender vertex's slot. An
    # unchanged section then retains its indices even if face order starts at
    # a high vertex. Extra combinations become new vertices at the end.
    layers = [layer.uv for layer in mesh.uv_layers]
    uvs = [[None] * len(mesh.vertices) for _ in layers]
    seen = [False] * len(mesh.vertices)
    corners = {}
    triangles = []
    for tri in mesh.loop_triangles:
        face = []
        for li in tri.loops:
            v = mesh.loops[li].vertex_index
            values = tuple(tuple(layer[li].vector) for layer in layers)
            key = (v, values)
            if key not in corners:
                if seen[v]:
                    out = len(positions)
                    positions.append(positions[v].copy())
                    templates.append(templates[v])
                    for layer in uvs:
                        layer.append(None)
                else:
                    seen[v] = True
                    out = v
                for layer, value in zip(uvs, values):
                    layer[out] = list(value)
                corners[key] = out
            face.append(corners[key])
        triangles.append(face)
    if not triangles or not all(seen):
        raise ValueError("section contains no triangles or has unreferenced vertices")
    section.update(positions=positions, triangles=triangles, uv_layers=uvs,
                   template_indices=templates)


def _read_document(reference=None):
    source = bpy.data.texts.get(SOURCE)
    if source is None:
        raise ValueError("missing embedded srkit mesh document")
    doc = json.loads(source.as_string())
    if doc["format"] != "srkit/mesh-v1" or not doc["sections"]:
        raise ValueError("invalid embedded srkit mesh document")
    if reference is not None:
        expected = _manifest(reference)
        if doc != expected:
            raise ValueError("source fingerprint or embedded mesh manifest does not match the current Unit")
        doc = expected
    if bpy.context.mode == "EDIT_MESH":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.context.view_layer.update()
    if any(o.type != "MESH" and o.type not in ("LIGHT", "CAMERA") for o in bpy.context.scene.objects):
        raise ValueError("unsupported non-mesh objects in scene")
    objs = [o for o in bpy.data.objects if o.type == "MESH" and o.users]
    sections = {o.get(SECTION_ID): o for o in objs}
    if len(objs) != len(doc["sections"]) or len(sections) != len(objs):
        raise ValueError("mesh sections added, duplicated or deleted")
    for section in doc["sections"]:
        obj = sections.get(section["section_index"])
        if obj is None or obj.name not in bpy.context.view_layer.objects:
            raise ValueError(f"missing mesh section {section['section_index']}")
        try:
            if reference is None:
                _read_section(obj, section)
            else:
                _read_rebuild_section(obj, section)
        except ValueError as exc:
            raise ValueError(f"{obj.name}: {exc}") from exc
    return doc


def _basis(direction):
    """Columns are image right, image up, camera facing the origin along local -Z."""
    z = Vector(direction).normalized()
    up = Vector((0, 1, 0) if abs(z.z) == 1 else (0, 0, 1))
    x = up.cross(z).normalized()
    return Matrix((x, z.cross(x), z)).transposed()


def _render(doc, folder, views, size):
    """Normalize only this disposable scene, preserve the same framing across all views."""
    points = [Vector(p) for s in doc["sections"] for p in s["positions"]]
    low = Vector(min(p[i] for p in points) for i in range(3))
    high = Vector(max(p[i] for p in points) for i in range(3))
    center = (low + high) / 2
    extent = max(high - low)
    if extent <= 0:
        raise ValueError("empty mesh bounds")
    scene = bpy.context.scene
    for obj in scene.objects:
        obj.location = -center / extent
        obj.scale = (1 / extent,) * 3
    axes = [_basis(DIRECTIONS[v]) for v in views]
    dimensions = [basis.col[i] for basis in axes for i in (0, 1)]
    half_width = max(abs(axis.dot(p - center)) for p in points for axis in dimensions)
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 8
    scene.cycles.max_bounces = 2
    scene.cycles.use_denoising = True
    scene.render.resolution_x = scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.world = bpy.data.worlds.new("Slate")
    if bpy.app.version < (5, 0):
        scene.world.use_nodes = True
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (
        0.014, 0.022, 0.038, 1)
    camera = bpy.data.cameras.new("Orthographic")
    camera.type = "ORTHO"
    camera.ortho_scale = 2.25 * half_width / extent
    scene.camera = bpy.data.objects.new(camera.name, camera)
    scene.collection.objects.link(scene.camera)
    lights = []
    for name, watts, pos, rgb in (
        ("Key", 185, (-2, 3, 3), (1.0, 0.96, 0.88)),
        ("Fill", 75, (3, -1, 2), (0.72, 0.85, 1.0)),
        ("Rim", 170, (1, 2, -2), (0.83, 0.92, 1.0)),
    ):
        light = bpy.data.lights.new(name, "AREA")
        light.energy, light.size, light.color = watts, 3, rgb
        lamp = bpy.data.objects.new(name, light)
        scene.collection.objects.link(lamp)
        lights.append((lamp, Vector(pos)))
    for view, basis in zip(views, axes):
        scene.camera.location = basis.col[2] * 4
        scene.camera.rotation_euler = basis.to_euler()
        for lamp, pos in lights:
            lamp.location = basis @ pos
            lamp.rotation_euler = (-lamp.location).to_track_quat("-Z", "Y").to_euler()
        # render.filepath treats braces and '#' in user paths as templates.
        bpy.ops.render.render()
        bpy.data.images["Render Result"].save_render(str(folder / f"{view}.png"), scene=scene)
    return {"ortho_scale": camera.ortho_scale * extent, "center": list(center)}


def _run(job, folder):
    if job["action"] in ("read", "rebuild"):
        bpy.ops.wm.open_mainfile(filepath=job["path"], load_ui=False, use_scripts=False)
        if job["action"] == "rebuild":
            if not isinstance(job["reference"], dict):
                raise ValueError("expected a current mesh reference for topology rebuild")
            return {"document": _read_document(job["reference"])}
        return {"document": _read_document()}
    doc = job["document"]
    if job["action"] == "export":
        _add_meshes(doc, editable=True)
        _embed_manifest(doc)
        _read_document()  # Catch unsupported topology before publishing the file.
        bpy.ops.wm.save_as_mainfile(filepath=str(folder / "mesh.blend"), compress=True, copy=True)
        return {"section_count": len(doc["sections"])}
    if job["action"] == "preview":
        _add_meshes(doc, editable=False)
        return _render(doc, folder, job["views"], job["size"])
    raise ValueError("unknown Blender action")


if __name__ == "__main__":
    request = Path(sys.argv[-1])
    try:
        result = _run(json.loads(request.read_text(encoding="utf-8")), request.parent)
        data = json.dumps(result, allow_nan=False)
    except Exception as exc:
        data = json.dumps({"error": f"{type(exc).__name__}: {exc}"})
    (request.parent / "result.json").write_text(data, encoding="utf-8")
