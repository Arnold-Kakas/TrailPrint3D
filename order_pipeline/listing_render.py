"""Etsy/Sashe listing photos for a generated map (runs inside Blender).

Called by blender_job.py after the order's print files and .blend are saved,
so the studio set-up and the PLA-look material changes never reach either.

Views (file suffix -> what it sells):
    01_hero      3/4 front view, shallow depth of field: the thumbnail
    02_top       straight down: the whole map, readable text
    03_detail    close-up on the pin (or the title), very shallow focus
    04_profile   low angle: shows the terrain relief and plate height
    05_cutout    hero angle on a transparent background, for mockups
"""

import math
import os

import bpy  # type: ignore
from mathutils import Vector  # type: ignore

DEFAULTS = {
    "resolution": [3000, 2250],  # 4:3, >= 2000 px short side
    "samples": 128,
    "views": ["hero", "top", "detail", "profile", "cutout"],
    "backdrop": [0.86, 0.84, 0.80],  # warm light grey, sRGB 0-1
    "roughness": 0.42,  # matte PLA
    "layer_lines": True,
    "layer_height_mm": 0.2,
    "exposure": 0.0,
}

_VIEW_ORDER = {"hero": 1, "top": 2, "detail": 3, "profile": 4, "cutout": 5}


def _bbox(objs):
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def _srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


# ---------------------------------------------------------------------------
# Materials
# ---------------------------------------------------------------------------


def _pla_look(objs, roughness, layer_lines, layer_mm):
    """Matte plastic with faint horizontal print lines on every material the
    model uses. Base colours are left exactly as the addon set them."""
    seen = set()
    for obj in objs:
        for slot in obj.material_slots:
            mat = slot.material
            if mat is None or mat.name in seen or mat.node_tree is None:
                continue
            seen.add(mat.name)
            nodes, links = mat.node_tree.nodes, mat.node_tree.links
            bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
            if bsdf is None:
                continue
            bsdf.inputs["Roughness"].default_value = roughness
            if "Specular IOR Level" in bsdf.inputs:
                bsdf.inputs["Specular IOR Level"].default_value = 0.35
            if not layer_lines or bsdf.inputs["Normal"].is_linked:
                continue
            # height = sin(z * 2pi / layer) in object space (scene units are mm)
            coord = nodes.new("ShaderNodeTexCoord")
            sep = nodes.new("ShaderNodeSeparateXYZ")
            mul = nodes.new("ShaderNodeMath")
            mul.operation = "MULTIPLY"
            mul.inputs[1].default_value = 2 * math.pi / layer_mm
            sine = nodes.new("ShaderNodeMath")
            sine.operation = "SINE"
            bump = nodes.new("ShaderNodeBump")
            bump.inputs["Strength"].default_value = 0.12
            bump.inputs["Distance"].default_value = layer_mm * 0.15
            links.new(coord.outputs["Object"], sep.inputs[0])
            links.new(sep.outputs["Z"], mul.inputs[0])
            links.new(mul.outputs[0], sine.inputs[0])
            links.new(sine.outputs[0], bump.inputs["Height"])
            links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])


def _matte(name, rgb):
    mat = bpy.data.materials.new(name)
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    lin = tuple(_srgb_to_linear(c) for c in rgb) + (1.0,)
    bsdf.inputs["Base Color"].default_value = lin
    bsdf.inputs["Roughness"].default_value = 0.9
    mat.diffuse_color = lin
    return mat


# ---------------------------------------------------------------------------
# Studio
# ---------------------------------------------------------------------------


def _backdrop(lo, hi, extent, rgb):
    """Seamless sweep: floor at the model's base curving up into a wall
    behind it, so there is no horizon line in any view."""
    floor_front, floor_back = extent * 4, extent * 1.2
    radius, wall_h, half_w = extent * 2.0, extent * 6, extent * 8
    profile = [(-floor_front, 0.0), (floor_back, 0.0)]
    for i in range(1, 13):
        a = (math.pi / 2) * i / 12
        profile.append((floor_back + radius * math.sin(a), radius * (1 - math.cos(a))))
    profile.append((floor_back + radius, wall_h))

    verts, faces = [], []
    for x in (-half_w, half_w):
        verts += [(x, y, z) for y, z in profile]
    n = len(profile)
    for i in range(n - 1):
        faces.append((i, i + 1, n + i + 1, n + i))
    mesh = bpy.data.meshes.new("ListingBackdrop")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    for poly in mesh.polygons:
        poly.use_smooth = True
    obj = bpy.data.objects.new("ListingBackdrop", mesh)
    obj.location = ((lo.x + hi.x) / 2, hi.y, lo.z - 0.01)
    bpy.context.scene.collection.objects.link(obj)
    obj.data.materials.append(_matte("ListingBackdrop", rgb))
    return obj


def _area_light(name, location, target, size, power, warmth=1.0):
    data = bpy.data.lights.new(name, "AREA")
    data.shape = "DISK"
    data.size = size
    data.energy = power
    data.color = (1.0, 0.97 * warmth + 0.03, 0.92 * warmth + 0.08)
    obj = bpy.data.objects.new(name, data)
    obj.location = location
    obj.rotation_euler = (target - Vector(location)).to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _lights(center, extent):
    # Power grows with distance^2 so exposure doesn't depend on model size.
    def power(dist, k):
        return k * dist * dist

    d = extent * 3.0
    key = _area_light("Key", center + Vector((-0.8, -1.0, 1.3)).normalized() * d,
                      center, extent * 2.0, power(d, 22), warmth=1.0)
    d2 = extent * 3.5
    fill = _area_light("Fill", center + Vector((1.2, -0.6, 0.6)).normalized() * d2,
                       center, extent * 3.0, power(d2, 6), warmth=0.92)
    d3 = extent * 3.0
    rim = _area_light("Rim", center + Vector((0.3, 1.2, 1.0)).normalized() * d3,
                      center, extent * 1.5, power(d3, 16), warmth=0.85)
    return [key, fill, rim]


def _has_oidn():
    try:
        import _cycles  # type: ignore

        return bool(getattr(_cycles, "with_openimagedenoise", False))
    except ImportError:
        return False


def _setup_render(settings, out_res):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = int(settings["samples"])
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.use_denoising = _has_oidn()
    scene.cycles.max_bounces = 6
    scene.render.resolution_x, scene.render.resolution_y = out_res
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.view_settings.exposure = float(settings["exposure"])
    if scene.world is None:
        scene.world = bpy.data.worlds.new("ListingWorld")
    world = scene.world
    bg = world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs["Color"].default_value = (0.8, 0.8, 0.8, 1.0)
        bg.inputs["Strength"].default_value = 0.12


# ---------------------------------------------------------------------------
# Cameras
# ---------------------------------------------------------------------------


def _camera(scene):
    data = bpy.data.cameras.new("ListingCam")
    cam = bpy.data.objects.new("ListingCam", data)
    scene.collection.objects.link(cam)
    scene.camera = cam
    data.sensor_fit = "HORIZONTAL"
    data.sensor_width = 36
    return cam


def _aim(cam, target, azimuth_deg, elevation_deg, dist):
    az, el = math.radians(azimuth_deg), math.radians(elevation_deg)
    direction = Vector((math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)))
    cam.location = target + direction * dist
    cam.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()


def _fit_distance(cam, radius, aspect, margin):
    """Distance at which a sphere of `radius` fills the frame's short side."""
    data = cam.data
    hfov = 2 * math.atan(data.sensor_width / (2 * data.lens))
    vfov = 2 * math.atan(math.tan(hfov / 2) / aspect)
    return radius * margin / math.sin(min(hfov, vfov) / 2)


def _views(settings, center, extent, height, focus_point):
    radius = 0.5 * math.sqrt(2 * extent * extent + height * height)
    return {
        "hero": dict(target=center, az=-28, el=34, lens=70, margin=0.78, fstop=5.6, focus=center),
        "top": dict(target=center, az=0, el=89.9, lens=85, margin=0.8, fstop=16, focus=center),
        "detail": dict(target=focus_point, az=-20, el=45, lens=100, margin=0.62, fstop=2.0,
                       focus=focus_point),
        "profile": dict(target=center + Vector((0, 0, -height * 0.15)), az=-8, el=11, lens=85,
                        margin=0.6, fstop=8, focus=center),
        "cutout": dict(target=center, az=-28, el=34, lens=70, margin=0.78, fstop=22, focus=center,
                       transparent=True),
    }, radius


def render_listing_photos(order_id, out_dir, model_objs, focus_point, settings=None):
    """Render the listing set; returns the file paths written."""
    settings = {**DEFAULTS, **(settings or {})}
    scene = bpy.context.scene
    out_dir = os.path.join(out_dir, "listing")
    os.makedirs(out_dir, exist_ok=True)

    lo, hi = _bbox(model_objs)
    center = (lo + hi) / 2
    extent = max(hi.x - lo.x, hi.y - lo.y, 1.0)
    height = hi.z - lo.z
    if focus_point is None:
        focus_point = Vector((center.x, hi.y - extent * 0.08, hi.z))

    _pla_look(model_objs, settings["roughness"], settings["layer_lines"], settings["layer_height_mm"])
    res = tuple(int(v) for v in settings["resolution"])
    _setup_render(settings, res)
    backdrop = _backdrop(lo, hi, extent, settings["backdrop"])
    lights = _lights(center, extent)
    cam = _camera(scene)
    cam.data.clip_end = extent * 100
    views, radius = _views(settings, center, extent, height, focus_point)
    aspect = res[0] / res[1]

    written = []
    for name in settings["views"]:
        if name not in views:
            print(f"listing: unknown view {name!r} skipped")
            continue
        v = views[name]
        cam.data.lens = v["lens"]
        dist = _fit_distance(cam, radius, aspect, v["margin"])
        _aim(cam, v["target"], v["az"], v["el"], dist)
        cam.data.dof.use_dof = True
        cam.data.dof.focus_distance = (cam.location - v["focus"]).length
        cam.data.dof.aperture_fstop = v["fstop"]
        transparent = v.get("transparent", False)
        scene.render.film_transparent = transparent
        backdrop.hide_render = transparent
        path = os.path.join(out_dir, f"{order_id}_{_VIEW_ORDER[name]:02d}_{name}.png")
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        written.append(path)
    scene.render.film_transparent = False

    for obj in [backdrop, cam, *lights]:
        bpy.data.objects.remove(obj, do_unlink=True)
    return written
