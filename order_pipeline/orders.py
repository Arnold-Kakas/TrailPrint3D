"""Order parsing and validation for the TrailPrint3D order pipeline.

Pure Python (no bpy): turns an order CSV plus a products JSON into one job
dict per order, which blender_job.py then applies to the scene. Everything
that can be checked without Blender is checked here, so bad orders are caught
before a slow generation run.

Statuses:
    ok        - ready to generate
    review    - generates, but a person should look first (long text, odd radius)
    rejected  - cannot generate (missing/invalid location, impossible text)
"""

from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Addon facts mirrored from TrailPrint3D/utils/shape_capabilities.py and
# TrailPrint3D/utils/text_layouts.py. Keep in sync when the addon changes.
# ---------------------------------------------------------------------------

SHAPES = ("HEXAGON", "SQUARE", "CIRCLE", "OCTAGON", "ELLIPSE", "HEART", "SVG")

# Location products go through the free Map Generator flow, which draws only
# these outlines (TP3D_OT_map_generator._TYPE_MAP). A heart there = an SVG.
LOCATION_SHAPES = {"HEXAGON": "hexagon", "SQUARE": "square", "CIRCLE": "circle",
                   "OCTAGON": "octagon", "SVG": "svg"}

TEXT_LAYOUTS_BY_SHAPE = {
    "HEXAGON": ("NONE", "ON_MAP", "OUTER_EDGE", "FRONT_FACE"),
    "OCTAGON": ("NONE", "OUTER_EDGE", "FRONT_FACE"),
    "CIRCLE": ("NONE", "CURVED"),
    "SQUARE": ("NONE", "OUTER_EDGE", "FRONT_FACE"),
    "ELLIPSE": ("NONE",),
    "HEART": ("NONE",),
    "SVG": ("NONE",),
}

PLATE_MODES_BY_SHAPE = {
    "HEXAGON": ("NONE", "SOLID_PLATE", "SHELL"),
    "OCTAGON": ("NONE", "SOLID_PLATE", "SHELL"),
    "CIRCLE": ("NONE", "SOLID_PLATE", "SHELL"),
    "SQUARE": ("NONE", "SOLID_PLATE", "SHELL"),
    "ELLIPSE": ("NONE", "SOLID_PLATE", "SHELL"),
    "HEART": ("NONE", "SOLID_PLATE"),
    "SVG": ("NONE", "SOLID_PLATE"),
}

LAYOUTS_REQUIRING_PLATE = frozenset({"OUTER_EDGE", "FRONT_FACE", "CURVED"})
LAYOUTS_BY_PLATE_MODE = {
    "NONE": frozenset({"NONE", "ON_MAP"}),
    "SOLID_PLATE": frozenset({"NONE", "ON_MAP", "OUTER_EDGE", "FRONT_FACE", "CURVED"}),
    "SHELL": frozenset({"NONE", "ON_MAP", "FRONT_FACE"}),
}

# Text slots in placement order: "title" -> titlefield, "1" -> textfield1, ...
TEXT_SLOTS = ("title", "1", "2", "3", "4", "5", "6", "7")
SLOT_TO_PROP = {"title": "titlefield", **{str(i): f"textfield{i}" for i in range(1, 8)}}
SLOT_TO_ICON_PROP = {"title": "titleIcon", **{str(i): f"iconText{i}" for i in range(1, 8)}}

# How many slots each (shape, layout) places.
SLOT_COUNT = {
    ("HEXAGON", "OUTER_EDGE"): 6,
    ("HEXAGON", "FRONT_FACE"): 6,
    ("HEXAGON", "ON_MAP"): 6,
    ("OCTAGON", "OUTER_EDGE"): 8,
    ("OCTAGON", "FRONT_FACE"): 4,
    ("SQUARE", "OUTER_EDGE"): 4,
    ("SQUARE", "FRONT_FACE"): 4,
    ("CIRCLE", "CURVED"): 4,
}

# Map elements -> scene properties. Roads use set_road_active() tiers.
ELEMENT_PROPS = {
    "water": ("col_wBodiesActive",),
    "rivers": ("col_wMajorActive", "col_wMinorActive"),
    "forest": ("col_fActive",),
    "cities": ("col_cActive",),
    "greenspace": ("col_grActive",),
    "buildings": ("el_bActive",),
}
ROAD_ELEMENTS = {
    "roads": ("highways", "major", "minor", "residential"),
    "roads_major": ("highways", "major"),
    "roads_minor": ("minor",),
    "roads_residential": ("residential",),
}
ALL_ELEMENT_PROPS = sorted({p for props in ELEMENT_PROPS.values() for p in props})
ALL_ROAD_TIERS = ("highways", "major", "minor", "residential")

ELEMENT_MODES = ("PAINT", "SINGLECOLORMODE_REMESH", "MULTI_EXTRUDER")

# Character width as a fraction of font size. Heuristic for Blender's default
# font: calibrate against a real print and adjust.
CHAR_WIDTH_FACTOR = 0.62
# Share of an edge/arc that text may occupy before it crowds the corners.
# Checked once: 15 chars at font 5 fit a 100 mm hexagon's outer-edge ring
# with room to spare (Blender 5.1, DejaVu Sans Bold).
USABLE_EDGE_FRACTION = 0.95

RADIUS_KM_MIN = 0.2
RADIUS_KM_MAX = 30.0
RADIUS_KM_REVIEW_BUILDINGS = 3.0  # buildings over a larger area: slow + noisy


# ---------------------------------------------------------------------------
# Coordinates
# ---------------------------------------------------------------------------

_NUM = r"[-+]?\d{1,3}(?:\.\d+)?"
_DECIMAL_PAIR = re.compile(rf"^\s*({_NUM})\s*[,;\s]\s*({_NUM})\s*$")
_DMS = re.compile(
    r"(?<![\d.])(\d{1,3})\s*°\s*(?:(\d{1,2}(?:\.\d+)?)\s*['′]\s*)?(?:(\d{1,2}(?:\.\d+)?)\s*(?:\"|″|'')\s*)?([NSEW])",
    re.IGNORECASE,
)
_DECIMAL_HEMI = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*°?\s*([NSEW])", re.IGNORECASE)
# Google Maps: the place pin (!3d..!4d..) beats the viewport centre (@lat,lon).
_GMAPS_PIN = re.compile(rf"!3d({_NUM})!4d({_NUM})")
_GMAPS_QUERY = re.compile(rf"[?&](?:q|query|ll|center|destination)=(?:loc:)?({_NUM})(?:,|%2C)\s*({_NUM})", re.IGNORECASE)
_GMAPS_AT = re.compile(rf"@({_NUM}),({_NUM})")
_OSM_MLAT = re.compile(rf"mlat=({_NUM}).*?mlon=({_NUM})")
_OSM_HASH = re.compile(rf"#map=\d+(?:\.\d+)?/({_NUM})/({_NUM})")
_SHORT_LINK = re.compile(r"(maps\.app\.goo\.gl|goo\.gl/maps|g\.co/kgs)", re.IGNORECASE)


class LocationError(ValueError):
    pass


def _check_range(lat: float, lon: float) -> tuple[float, float]:
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise LocationError(f"coordinates out of range: {lat}, {lon}")
    return lat, lon


def parse_location(text: str) -> tuple[float, float]:
    """Return (lat, lon) from decimal/DMS coordinates or a map link.

    Short links (maps.app.goo.gl) need a network round-trip to resolve and are
    rejected: ask the buyer for the full link or for the coordinates.
    """
    s = (text or "").strip()
    if not s:
        raise LocationError("no location given")
    if _SHORT_LINK.search(s):
        raise LocationError(
            "short Google Maps link cannot be read offline; ask the buyer for "
            "coordinates (right-click the spot in Google Maps, click the numbers)"
        )
    for pattern in (_GMAPS_PIN, _GMAPS_QUERY, _OSM_MLAT, _OSM_HASH, _GMAPS_AT):
        m = pattern.search(s)
        if m:
            return _check_range(float(m.group(1)), float(m.group(2)))
    m = _DECIMAL_PAIR.match(s)
    if m:
        return _check_range(float(m.group(1)), float(m.group(2)))

    dms = _DMS.findall(s)
    if len(dms) == 2:
        values = {}
        for deg, minutes, seconds, hemi in dms:
            v = float(deg) + float(minutes or 0) / 60 + float(seconds or 0) / 3600
            hemi = hemi.upper()
            v = -v if hemi in "SW" else v
            values["lat" if hemi in "NS" else "lon"] = v
        if len(values) == 2:
            return _check_range(values["lat"], values["lon"])
    hemi_pairs = _DECIMAL_HEMI.findall(s)
    if len(hemi_pairs) == 2:
        values = {}
        for num, hemi in hemi_pairs:
            hemi = hemi.upper()
            v = -float(num) if hemi in "SW" else float(num)
            values["lat" if hemi in "NS" else "lon"] = v
        if len(values) == 2:
            return _check_range(values["lat"], values["lon"])
    raise LocationError(f"could not read coordinates from: {s[:80]!r}")


def format_coords(lat: float, lon: float, decimals: int = 4) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"{abs(lat):.{decimals}f}° {ns}  {abs(lon):.{decimals}f}° {ew}"


def format_coords_short(lat: float, lon: float) -> str:
    """'48.144N 17.109E' -- 15 chars, fits one hexagon edge at 120 mm."""
    return f"{abs(lat):.3f}{'N' if lat >= 0 else 'S'} {abs(lon):.3f}{'E' if lon >= 0 else 'W'}"


def format_coords_dms(lat: float, lon: float) -> str:
    def one(v: float, pos: str, neg: str) -> str:
        hemi = pos if v >= 0 else neg
        v = abs(v)
        d = int(v)
        m = int((v - d) * 60)
        s = round(((v - d) * 60 - m) * 60)
        if s == 60:
            s, m = 0, m + 1
        if m == 60:
            m, d = 0, d + 1
        return f"{d}°{m:02d}'{s:02d}\"{hemi}"

    return f"{one(lat, 'N', 'S')} {one(lon, 'E', 'W')}"


# ---------------------------------------------------------------------------
# Text capacity
# ---------------------------------------------------------------------------


def slot_length_mm(shape: str, layout: str, size_mm: float) -> float | None:
    """Rough length (mm) one text slot may use. None = not estimated."""
    if layout == "NONE":
        return None
    if shape == "HEXAGON":
        edge = size_mm / 2  # regular hexagon side = circumradius
    elif shape == "OCTAGON":
        edge = size_mm * math.tan(math.pi / 8)  # side for flat-to-flat width
    elif shape == "SQUARE":
        edge = size_mm
    elif shape == "CIRCLE":
        edge = math.pi * size_mm / 4  # four slots on the ring
    else:
        return None
    return edge * USABLE_EDGE_FRACTION


def max_chars(shape: str, layout: str, size_mm: float, font_size: float) -> int | None:
    length = slot_length_mm(shape, layout, size_mm)
    if length is None or font_size <= 0:
        return None
    return max(1, int(length / (CHAR_WIDTH_FACTOR * font_size)))


# ---------------------------------------------------------------------------
# Products and orders
# ---------------------------------------------------------------------------


@dataclass
class Job:
    order_id: str
    status: str = "ok"
    messages: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)

    def review(self, msg: str) -> None:
        self.messages.append(f"REVIEW: {msg}")
        if self.status == "ok":
            self.status = "review"

    def reject(self, msg: str) -> None:
        self.messages.append(f"REJECTED: {msg}")
        self.status = "rejected"


def load_products(path: str | Path) -> dict:
    path = Path(path)
    with open(path, encoding="utf-8") as f:
        products = json.load(f)
    problems = []
    for name, prod in products.items():
        if name.startswith("_"):
            continue
        problems += [f"{name}: {p}" for p in validate_product(prod)]
        for key in ("svg_file", "font"):
            if prod.get(key):
                file = Path(prod[key])
                if not file.is_absolute():
                    file = path.parent / file
                if not file.is_file():
                    problems.append(f"{name}: {key} not found: {file}")
                prod[key] = str(file.resolve())
    if problems:
        raise ValueError("invalid products file:\n  " + "\n  ".join(problems))
    return {k: v for k, v in products.items() if not k.startswith("_")}


def validate_product(prod: dict) -> list[str]:
    errs = []
    kind = prod.get("type")
    if kind not in ("location", "gpx"):
        errs.append("type must be 'location' or 'gpx'")
    shape = prod.get("shape", "HEXAGON")
    if shape not in SHAPES:
        errs.append(f"unknown shape {shape!r}")
        return errs
    if kind == "location" and shape not in LOCATION_SHAPES:
        errs.append(
            f"location maps can be {', '.join(LOCATION_SHAPES)}; for a heart use "
            "shape SVG with svg_file pointing to a heart outline"
        )
    if shape == "SVG" and not prod.get("svg_file"):
        errs.append("shape SVG needs svg_file")
    if kind == "gpx" and shape == "SVG":
        errs.append("SVG outlines are only wired up for location products")
    plate = prod.get("plate", "NONE")
    layout = prod.get("text_layout", "NONE")
    if plate not in PLATE_MODES_BY_SHAPE[shape]:
        errs.append(f"plate {plate!r} not available for {shape}")
    if layout not in TEXT_LAYOUTS_BY_SHAPE[shape]:
        errs.append(
            f"text_layout {layout!r} not available for {shape} "
            f"(options: {', '.join(TEXT_LAYOUTS_BY_SHAPE[shape])})"
        )
    elif layout not in LAYOUTS_BY_PLATE_MODE.get(plate, frozenset()):
        hint = " (needs plate SOLID_PLATE)" if layout in LAYOUTS_REQUIRING_PLATE else ""
        errs.append(f"text_layout {layout!r} not possible with plate {plate!r}{hint}")
    texts = prod.get("texts", {})
    bad_slots = [s for s in texts if s not in TEXT_SLOTS]
    if bad_slots:
        errs.append(f"unknown text slots {bad_slots}; use {list(TEXT_SLOTS)}")
    if layout == "NONE" and any(texts.values()):
        errs.append(f"texts given but text_layout is NONE ({shape} supports: {', '.join(TEXT_LAYOUTS_BY_SHAPE[shape])})")
    else:
        n = SLOT_COUNT.get((shape, layout))
        if n is not None:
            used = [s for s in texts if texts[s] and TEXT_SLOTS.index(s) >= n]
            if used:
                errs.append(f"{shape}/{layout} places only {n} text slots; {used} would be dropped")
    for el in prod.get("elements", []):
        if el not in ELEMENT_PROPS and el not in ROAD_ELEMENTS:
            errs.append(f"unknown element {el!r}")
    mode = prod.get("element_mode")
    if mode is not None and mode not in ELEMENT_MODES:
        errs.append(f"element_mode must be one of {ELEMENT_MODES}")
    if not isinstance(prod.get("size_mm", 100), (int, float)) or prod.get("size_mm", 100) <= 0:
        errs.append("size_mm must be a positive number")
    return errs


class _Fields(dict):
    def __missing__(self, key):
        raise KeyError(key)


def _split_personalization(raw: str) -> list[str]:
    """Etsy/Sashe free-text box -> parts. Accepts '|' or new lines."""
    parts = re.split(r"\s*\|\s*|\s*\n\s*", (raw or "").strip())
    return [p for p in parts if p]


def _first(row: dict, *keys: str) -> str:
    for k in keys:
        v = (row.get(k) or "").strip()
        if v:
            return v
    return ""


def build_job(row: dict, products: dict, base_dir: Path | None = None) -> Job:
    """One CSV row -> Job. Never raises for bad order data; marks the job."""
    order_id = _first(row, "order_id")
    job = Job(order_id=order_id or "?", data={"product": _first(row, "product")})
    if not order_id:
        job.reject("order_id is empty")
        return job
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", order_id):
        job.reject("order_id may only contain letters, digits, '.', '_' and '-'")
        return job

    product_name = _first(row, "product")
    prod = products.get(product_name)
    if prod is None:
        job.reject(f"unknown product {product_name!r} (known: {', '.join(sorted(products))})")
        return job

    shape = prod.get("shape", "HEXAGON")
    layout = prod.get("text_layout", "NONE")
    size_mm = float(_first(row, "size_mm") or prod.get("size_mm", 100))
    text_size = float(prod.get("text_size", 5))
    title_size = float(prod.get("title_size", 0)) or text_size

    # --- personalization fields ------------------------------------------
    fields = _Fields({k: (v or "").strip() for k, v in row.items() if k})
    parts = _split_personalization(row.get("personalization", ""))
    for i, key in enumerate(prod.get("personalization_format", [])):
        if not fields.get(key) and i < len(parts):
            fields[key] = parts[i]
    if parts and len(parts) > len(prod.get("personalization_format", [])):
        job.review(f"personalization has extra parts that were ignored: {parts[len(prod.get('personalization_format', [])):]}")

    data: dict = {
        "order_id": order_id,
        "product": product_name,
        "type": prod["type"],
        "shape": shape,
        "plate": prod.get("plate", "NONE"),
        "text_layout": layout,
        "size_mm": size_mm,
        "preset": prod.get("preset", ""),
        "element_mode": prod.get("element_mode"),
        "elements": list(prod.get("elements", [])),
        "props": dict(prod.get("props", {})),
        "pin": bool(prod.get("pin", False)),
        "pin_cutout": bool(prod.get("pin_cutout", False)),
        "pin_scale": float(prod.get("pin_scale", 1.0)),
        "font": prod.get("font", ""),
        "svg_file": prod.get("svg_file", ""),
        "render": dict(prod.get("render", {})),
        "listing_settings": dict(prod.get("listing", {})),
    }

    # --- location / gpx ----------------------------------------------------
    if prod["type"] == "location":
        loc_text = _first(row, "location", "coordinates")
        try:
            lat, lon = parse_location(loc_text)
        except LocationError as e:
            job.reject(str(e))
            return job
        radius = _first(row, "radius_km")
        try:
            radius_km = float(radius) if radius else float(prod.get("radius_km", 1.0))
        except ValueError:
            job.reject(f"radius_km is not a number: {radius!r}")
            return job
        if not (RADIUS_KM_MIN <= radius_km <= RADIUS_KM_MAX):
            job.reject(f"radius_km {radius_km} outside {RADIUS_KM_MIN}-{RADIUS_KM_MAX}")
            return job
        if radius_km > RADIUS_KM_REVIEW_BUILDINGS and "buildings" in data["elements"]:
            job.review(f"buildings over a {radius_km} km radius: slow to fetch and too small to print well")
        data.update(lat=lat, lon=lon, radius_km=radius_km)
        fields.setdefault("lat", f"{lat:.5f}")
        fields.setdefault("lon", f"{lon:.5f}")
        fields["coords"] = format_coords(lat, lon)
        fields["coords_short"] = format_coords_short(lat, lon)
        fields["coords_dms"] = format_coords_dms(lat, lon)
    else:
        gpx = _first(row, "gpx_file")
        if not gpx:
            job.reject("gpx product but gpx_file is empty")
            return job
        gpx_path = Path(gpx)
        if not gpx_path.is_absolute() and base_dir is not None:
            gpx_path = base_dir / gpx_path
        if not gpx_path.is_file():
            job.reject(f"gpx_file not found: {gpx_path}")
            return job
        if gpx_path.suffix.lower() not in (".gpx", ".igc"):
            job.reject("gpx_file must be a .gpx or .igc file")
            return job
        data["gpx_file"] = str(gpx_path.resolve())
        if data["pin"]:
            job.review("pin is only placed automatically on location products; ignored")
            data["pin"] = False

    # --- texts ---------------------------------------------------------------
    resolved: dict[str, str] = {}
    limit_body = max_chars(shape, layout, size_mm, text_size)
    limit_title = max_chars(shape, layout, size_mm, title_size)
    for slot in TEXT_SLOTS:
        override = _first(row, "title" if slot == "title" else f"text{slot}")
        template = override or prod.get("texts", {}).get(slot, "")
        try:
            value = template.format_map(fields) if template else ""
        except KeyError as e:
            job.reject(f"text slot {slot}: order has no value for {{{e.args[0]}}}")
            continue
        except (ValueError, IndexError) as e:
            job.reject(f"text slot {slot}: bad template {template!r} ({e})")
            continue
        value = re.sub(r"\s+", " ", value).strip()
        if template and not value:
            job.review(f"text slot {slot} is empty after filling {template!r}")
        limit = limit_title if slot == "title" else limit_body
        if value and limit is not None and len(value) > limit:
            job.review(
                f"text slot {slot} has {len(value)} chars, about {limit} fit on "
                f"a {size_mm:g} mm {shape.lower()} at font size "
                f"{title_size if slot == 'title' else text_size:g}: {value!r}"
            )
        resolved[slot] = value
    if layout == "NONE" and any(resolved.values()):
        job.reject(f"{shape} with text_layout NONE cannot carry text")
    data["texts"] = resolved
    data["fields"] = {k: v for k, v in fields.items() if isinstance(v, str)}
    job.data = data
    return job


def read_orders(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def build_jobs(orders_path: str | Path, products: dict) -> list[Job]:
    orders_path = Path(orders_path)
    jobs = [build_job(row, products, base_dir=orders_path.parent) for row in read_orders(orders_path)]
    seen: dict[str, int] = {}
    for job in jobs:
        seen[job.order_id] = seen.get(job.order_id, 0) + 1
    for job in jobs:
        if seen[job.order_id] > 1 and job.status != "rejected":
            job.reject("duplicate order_id in this file")
    return jobs
