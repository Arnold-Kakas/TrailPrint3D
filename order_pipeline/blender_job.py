"""Run one order inside Blender: generate, pin, export, render previews.

Started by run_orders.py, one Blender process per order:

    blender --background --python order_pipeline/blender_job.py -- job.json

Reads the job JSON written by run_orders.py and writes result.json next to it.
The TrailPrint3D addon (Premium build for location products) must be installed
in that Blender, or the repo's TrailPrint3D/ folder must be importable.
"""

import json
import math
import os
import sys
import traceback

import bpy  # type: ignore
from mathutils import Vector  # type: ignore

# Order matters: shape rebuilds the plate/layout enum items, plate rebuilds
# the layout items, so each must be set before the next.
_ORDERED_PROPS = ("shape", "plateMode", "textLayout")


def _job_path() -> str:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    if not argv:
        raise SystemExit("usage: blender --background --python blender_job.py -- job.json")
    return argv[0]


def _enable_addon() -> str:
    for key in bpy.context.preferences.addons.keys():
        if key.lower().endswith(".trailprint3d") or key == "TrailPrint3D":
            return key
    # Installed extension that isn't enabled yet.
    import addon_utils  # type: ignore

    for mod in addon_utils.modules():
        if mod.__name__.lower().endswith(".trailprint3d"):
            bpy.ops.preferences.addon_enable(module=mod.__name__)
            return mod.__name__
    # Fall back to the repo checkout next to this script.
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    bpy.ops.preferences.addon_enable(module="TrailPrint3D")
    return "TrailPrint3D"


def _addon(module: str, sub: str):
    return __import__(f"{module}.{sub}", fromlist=["_"])


def _clear_scene() -> None:
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)


def _apply_props(tp3d, job: dict, addon: str, warnings: list) -> None:
    props_mod = _addon(addon, "props")
    if job.get("preset"):
        presets = _addon(addon, "utils.presets")
        presets.load_myproperties_from_csv(job["preset"])

    wanted = {
        "shape": job["shape"],
        "plateMode": job["plate"],
        "textLayout": job["text_layout"],
        "objSize": int(round(job["size_mm"])),
        "shapeExtrasActive": job["text_layout"] != "NONE" or job["plate"] != "NONE",
        "pinCutout": bool(job.get("pin_cutout")),
    }
    if job.get("element_mode"):
        wanted["elementMode"] = job["element_mode"]
    if job.get("font"):
        wanted["textFont"] = job["font"]
    wanted.update(job.get("props", {}))

    for name in _ORDERED_PROPS:
        if name in wanted:
            setattr(tp3d, name, wanted.pop(name))
    for name, value in wanted.items():
        if not hasattr(tp3d, name):
            warnings.append(f"unknown property {name!r} ignored")
            continue
        setattr(tp3d, name, value)

    # Texts: every slot is set, so a preset's "{length}" defaults can't leak in.
    from orders import SLOT_TO_ICON_PROP, SLOT_TO_PROP  # noqa: E402

    for slot, prop in SLOT_TO_PROP.items():
        setattr(tp3d, prop, job["texts"].get(slot, ""))
        try:
            setattr(tp3d, SLOT_TO_ICON_PROP[slot], "no")
        except (TypeError, AttributeError):
            pass

    # Elements: only touched when the product lists any, so a preset can own them.
    if job.get("elements"):
        from orders import ALL_ELEMENT_PROPS, ALL_ROAD_TIERS, ELEMENT_PROPS, ROAD_ELEMENTS  # noqa: E402

        on_props = {p for el in job["elements"] for p in ELEMENT_PROPS.get(el, ())}
        on_roads = {t for el in job["elements"] for t in ROAD_ELEMENTS.get(el, ())}
        for p in ALL_ELEMENT_PROPS:
            setattr(tp3d, p, p in on_props)
        for tier in ALL_ROAD_TIERS:
            props_mod.set_road_active(tp3d, tier, tier in on_roads)

    for name in _ORDERED_PROPS:
        actual = getattr(tp3d, name)
        expected = {"shape": job["shape"], "plateMode": job["plate"], "textLayout": job["text_layout"]}[name]
        if actual != expected:
            raise RuntimeError(f"{name} is {actual!r}, expected {expected!r} (not allowed by the addon?)")


class _OperatorShim:
    """Calls an Operator's helper methods without a registered instance (the
    Map Generator only runs them from its browser-driven modal)."""

    def __init__(self, op_cls):
        self._cls = op_cls

    def report(self, level, message):
        print(f"[{'/'.join(sorted(level))}] {message}")

    def __getattr__(self, name):
        for klass in self._cls.__mro__:
            if name in klass.__dict__:
                attr = klass.__dict__[name]
                if isinstance(attr, staticmethod):
                    return attr.__func__
                if isinstance(attr, classmethod):
                    return attr.__func__.__get__(self._cls)
                if callable(attr):
                    return attr.__get__(self)
                return attr
        raise AttributeError(name)


def location_bounds(lat: float, lon: float, radius_km: float) -> dict:
    """Square box, radius_km from the centre to each edge. Equal km both
    ways is also (locally) square in Web Mercator, as the picker draws it."""
    dlat = radius_km / 111.32
    dlon = radius_km / (111.32 * max(math.cos(math.radians(lat)), 1e-6))
    return {"north": lat + dlat, "south": lat - dlat, "east": lon + dlon, "west": lon - dlon}


def _generate_location(job: dict, tp3d, addon: str) -> None:
    """The free Map Generator's 'draw an area, Generate' path, fed the same
    payload its page (generators/map_generator.html) posts."""
    from orders import LOCATION_SHAPES  # noqa: E402

    operators = _addon(addon, "operators")
    bounds = location_bounds(job["lat"], job["lon"], job["radius_km"])
    data = {
        "bounds": bounds,
        "center": {"lat": job["lat"], "lng": job["lon"]},
        "type": LOCATION_SHAPES[job["shape"]],
        "svg_path": job.get("svg_file") or None,
        "plate_mode": job["plate"],
        "text_layout": job["text_layout"],
        "objSize": int(round(job["size_mm"])),
        "resolution": tp3d.num_subdivisions,
        "shapeRotation": 0,
        "gpx_paths": [],
        "gpx_names": [],
        "geojson_paths": [],
        "excluded_ids": [],
    }
    _OperatorShim(operators.TP3D_OT_map_generator)._apply_result(bpy.context, data)


def _find_map(tp3d):
    if tp3d.currentMap and tp3d.currentMap.name in bpy.data.objects:
        return tp3d.currentMap
    maps = [o for o in bpy.data.objects if o.get("Object type") == "MAP" and "objSize" in o]
    return maps[-1] if maps else None


def _place_pin(map_obj, scale: float, cutout: bool, clearance: float, addon: str):
    """Pin at the map's XY centre: location maps are drawn centred on the
    location, so that is the spot. Same cone and seating rule as
    TP3D_OT_popup_pin, without its modal UI."""
    utils = _addon(addon, "utils")
    operators = _addon(addon, "operators")
    lo, hi = _bbox([map_obj])
    x, y = (lo.x + hi.x) / 2, (lo.y + hi.y) / 2
    bpy.ops.mesh.primitive_cone_add(vertices=16, radius1=0.4, radius2=0.8, depth=4, location=(x, y, 0))
    pin = bpy.context.active_object
    pin.name = "Pin_Placement"
    pin.scale = (scale, scale, scale)
    mat = bpy.data.materials.get("TRAIL")
    if mat:
        pin.data.materials.append(mat)
    hit_z = utils.RaycastPointToMeshZ((x, y, 0), map_obj)
    if hit_z is None:
        raise RuntimeError("pin raycast missed the map surface")
    pin.location.z = hit_z + 2 * scale - 1  # 1 mm embedded, as in the addon
    if cutout:
        operators.apply_pin_cutout(bpy.context, pin, clearance)
    return pin


def _export_objects():
    return [
        o for o in bpy.context.view_layer.objects
        if o.type in {"MESH", "CURVE"} and o.visible_get() and not o.name.startswith("TempTopCam")
    ]


def _export(order_id: str, out_dir: str, addon: str) -> list:
    export = _addon(addon, "export")
    tp3d = bpy.context.scene.tp3d
    before = set(os.listdir(out_dir))
    objs = _export_objects()
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    if objs:
        bpy.context.view_layer.objects.active = objs[0]

    if export.is_3mf_extension_installed() and not tp3d.disable_3mf_export:
        export.export_selected_to_3mf(filename=order_id, manual=True)
    else:
        fmt = "OBJ" if tp3d.elementMode == "PAINT" else "STL"
        for o in objs:
            export.export_to_STL(o, fmt)
    return sorted(set(os.listdir(out_dir)) - before)


def _bbox(objs):
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def _render_previews(order_id: str, out_dir: str, objs, settings: dict) -> list:
    """Workbench renders (no GPU/view needed): top view for the buyer's
    proof, angled view for the listing. Material colours, not a photo."""
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    shading = scene.display.shading
    shading.light = "STUDIO"
    shading.color_type = settings.get("color_type", "MATERIAL")
    shading.show_shadows = True
    shading.show_cavity = True
    scene.render.film_transparent = bool(settings.get("transparent", False))
    res = int(settings.get("resolution", 1600))
    scene.render.resolution_x = res
    scene.render.resolution_y = res
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    if scene.world is None:
        scene.world = bpy.data.worlds.new("OrderWorld")
    scene.world.color = (0.92, 0.92, 0.92)

    lo, hi = _bbox(objs)
    center = (lo + hi) / 2
    extent = max(hi.x - lo.x, hi.y - lo.y, 1.0)

    cam_data = bpy.data.cameras.new("OrderCam")
    cam = bpy.data.objects.new("OrderCam", cam_data)
    scene.collection.objects.link(cam)
    scene.camera = cam
    cam_data.clip_end = extent * 50

    files = []
    # Top view, orthographic.
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = extent * 1.08
    cam.location = (center.x, center.y, hi.z + extent * 2)
    cam.rotation_euler = (0, 0, 0)
    path = os.path.join(out_dir, f"{order_id}_top.png")
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    files.append(os.path.basename(path))

    # Angled view, perspective, from the front (-Y), tilted down.
    tilt = math.radians(float(settings.get("tilt_deg", 50)))
    cam_data.type = "PERSP"
    cam_data.lens = 50
    fov = 2 * math.atan(cam_data.sensor_width / (2 * cam_data.lens))
    dist = (extent * 0.62) / math.tan(fov / 2) + (hi.z - lo.z)
    direction = Vector((0, -math.cos(tilt), math.sin(tilt)))
    cam.location = center + direction * dist
    cam.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    path = os.path.join(out_dir, f"{order_id}_angle.png")
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    files.append(os.path.basename(path))

    bpy.data.objects.remove(cam, do_unlink=True)
    bpy.data.cameras.remove(cam_data)
    return files


def _map_stats(map_obj) -> dict:
    keys = ("Map Size in Km", "Elevation Range (m)", "Map Scale Ratio", "Horizontal Scale")
    stats = {}
    for k in keys:
        if k in map_obj:
            v = map_obj[k]
            stats[k] = v if isinstance(v, (int, float, str)) else str(v)
    return stats


def _write_result(out_dir: str, result: dict) -> None:
    with open(os.path.join(out_dir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)


def run(job_path: str, result: dict) -> dict:
    with open(job_path, encoding="utf-8") as f:
        job = json.load(f)
    out_dir = os.path.abspath(job["out_dir"])
    os.makedirs(out_dir, exist_ok=True)
    result.update(order_id=job["order_id"], status="failed", files=[], warnings=[], stats={})

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    addon = _enable_addon()

    _clear_scene()
    tp3d = bpy.context.scene.tp3d
    _apply_props(tp3d, job, addon, result["warnings"])
    text_objects = _addon(addon, "utils.text_objects")
    if job["text_layout"] != "NONE" and not tp3d.textFont and not text_objects.default_font_path():
        raise RuntimeError("no default font on this OS: set \"font\" (a .ttf path) in the product")
    tp3d.export_path = out_dir + os.sep  # export.py concatenates path + name
    tp3d.disable_auto_export = True  # export once, after the pin is placed
    tp3d.trailName = job["order_id"]

    if job["type"] == "location":
        _generate_location(job, tp3d, addon)
        op_result = {"FINISHED"}
    else:
        tp3d.generation_mode = "GENERATION"
        tp3d.file_path = job["gpx_file"]
        op_result = bpy.ops.tp3d.run_generation()
    if "FINISHED" not in op_result:
        raise RuntimeError(f"generation operator returned {op_result}")
    # runGeneration() catches its own errors and still returns FINISHED; the
    # only trace is the warnings overlay, so read it back.
    progress = _addon(addon, "progress")
    messages = list(progress.WarningsOverlay._messages)
    result["warnings"] += [f"{icon}: {msg}" for msg, icon in messages]
    errors = [msg for msg, icon in messages if icon == "error" or "see console" in msg]
    if errors:
        raise RuntimeError("generation failed: " + "; ".join(errors))

    map_obj = _find_map(tp3d)
    if map_obj is None:
        raise RuntimeError("generation finished but no map object was found")
    result["stats"] = _map_stats(map_obj)

    pin = None
    if job.get("pin"):
        pin = _place_pin(map_obj, job.get("pin_scale", 1.0), job.get("pin_cutout", False),
                   tp3d.pinCutoutClearance, addon)

    result["files"] += _export(job["order_id"], out_dir, addon)
    if not result["files"]:
        raise RuntimeError("export wrote no files")
    # The print file exists now: record it before rendering, which is the step
    # most likely to crash the process outright (no GPU/EGL on a server).
    result["status"] = "exported"
    _write_result(out_dir, result)
    result["files"] += _render_previews(job["order_id"], out_dir, _export_objects(), job.get("render", {}))

    blend = os.path.join(out_dir, f"{job['order_id']}.blend")
    bpy.ops.wm.save_as_mainfile(filepath=blend, copy=True)
    result["files"].append(os.path.basename(blend))

    # Listing photos last: they restyle materials and add a studio, which
    # must not end up in the print files or the saved .blend above.
    if job.get("listing") is not None:
        from listing_render import render_listing_photos  # noqa: E402

        focus = None
        if pin is not None:
            lo, hi = _bbox([pin])
            focus = Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, hi.z))
        result["status"] = "rendering listing"
        _write_result(out_dir, result)
        photos = render_listing_photos(job["order_id"], out_dir, _export_objects(), focus, job["listing"])
        result["listing_photos"] = [os.path.relpath(p, out_dir) for p in photos]
    result["status"] = "done"
    return result


def main() -> int:
    job_path = _job_path()
    out_dir = os.path.dirname(os.path.abspath(job_path))
    result: dict = {}
    try:
        run(job_path, result)
        code = 0
    except Exception as e:  # report every failure into result.json for the driver
        traceback.print_exc()
        result.update(status="failed", error=f"{type(e).__name__}: {e}")
        code = 1
    _write_result(out_dir, result)
    return code


if __name__ == "__main__":
    rc = main()
    if bpy.app.background:
        sys.exit(rc)
