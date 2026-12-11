# Order pipeline

Turns an orders CSV (Etsy / Sashe export plus your own columns) into print
files, preview images and a proof page per order, with no clicking in Blender.
Works with the **free** TrailPrint3D build.

- **Location products** ("where we met", "where we got engaged", "our home"):
  the free Map Generator's area flow, centred on the buyer's coordinates,
  with an optional pin on the exact spot.
- **GPX products** (hikes, races): the normal single-trail generation.

## Run

```powershell
# 1. check orders only (fast, no Blender)
python order_pipeline/run_orders.py orders.csv --products products/catalog.json --validate-only

# 2. generate
python order_pipeline/run_orders.py orders.csv --products products/catalog.json --out out `
  --blender "C:\Program Files\Blender Foundation\Blender 5.1\blender.exe"
```

There's no system Python on the dev machine (see AGENTS.md), so use Blender's
own: `& "C:\Program Files\Blender Foundation\Blender 5.1\5.1\python\bin\python.exe" order_pipeline/run_orders.py ...`

TrailPrint3D must be installed and enabled in that Blender. Install the
[3MF addon](https://github.com/Clonephaze/3MF-Blender-Add-on---Maintained) too,
or you get loose STL/OBJ files instead of one multi-colour 3MF per order.

Options: `--only ORDER_ID` (repeatable), `--skip-review`, `--timeout SECONDS`,
`--listing-photos` (studio renders for listings, see `../products/README.md`), `--quick`.

## Output

```
out/summary.csv                one line per order: validation, result, error, files
out/<order_id>/<order_id>.3mf  print file
out/<order_id>/*_top.png       top view: what the buyer approves
out/<order_id>/*_angle.png     angled view: for messages / listing photos
out/<order_id>/<order_id>.blend open this to fix an order by hand
out/<order_id>/proof.html      send (or screenshot) to the buyer before printing
out/<order_id>/blender.log     full Blender output when something fails
```

## Orders CSV

One row per order. Columns (any extra column can be used in text templates):

| column | used for |
|---|---|
| `order_id` | required; letters, digits, `.` `_` `-` |
| `product` | key in products.json |
| `location` | location products: `48.1437, 17.1094`, `48°08'37"N 17°06'34"E`, a full Google Maps or OpenStreetMap link |
| `radius_km` | optional override of the product's radius |
| `gpx_file` | GPX products: path, relative to the CSV |
| `personalization` | the buyer's free-text box, split on `\|` or new lines by the product's `personalization_format` |
| `names`, `date`, `place`, `title`, ... | explicit values; win over `personalization` |
| `title`, `text1`..`text7` | override a whole text slot for one order |

Short links (`maps.app.goo.gl/...`) are rejected: they need a web request to
resolve. Ask buyers in the listing to *right-click the spot in Google Maps and
paste the numbers that appear*.

## products/catalog.json

One entry per listing or variation; see `../products/catalog.json`.

| key | meaning |
|---|---|
| `type` | `location` or `gpx` |
| `shape` | location: `HEXAGON` `SQUARE` `CIRCLE` `OCTAGON` `SVG`; gpx adds `ELLIPSE` `HEART` |
| `svg_file` | outline for `SVG` (e.g. `shapes/heart.svg`), relative to catalog.json |
| `size_mm`, `radius_km` | model size; area = radius from centre to each edge |
| `plate`, `text_layout` | `SOLID_PLATE` + `OUTER_EDGE` etc. (rules checked on load) |
| `text_size`, `title_size`, `font` | font size and a .ttf path (needed on Linux) |
| `texts` | slot to template: `title`, `1`..`7`; placeholders `{names}` `{date}` `{place}` `{coords}` `{coords_short}` `{coords_dms}` `{lat}` `{lon}` or any CSV column |
| `elements` | `roads` `roads_major` `roads_minor` `roads_residential` `buildings` `water` `rivers` `forest` `greenspace` `cities` |
| `element_mode` | `PAINT`, `MULTI_EXTRUDER`, `SINGLECOLORMODE_REMESH` |
| `pin`, `pin_cutout`, `pin_scale` | location products: pin on the exact spot |
| `preset` | name of a saved TrailPrint3D sidebar preset, loaded first |
| `props` | any other `scene.tp3d` property, e.g. `{"scaleElevation": 2}` |
| `render` | proof previews: `resolution`, `tilt_deg`, `transparent`, `color_type` |
| `listing` | listing photos: see `../products/README.md` |

Shape facts the validator enforces (from the addon): heart, ellipse and SVG
outlines can't carry text; OUTER_EDGE / FRONT_FACE / CURVED need a
SOLID_PLATE; a circle holds 4 text slots, a hexagon 6, a square 4.

## Statuses

- `ok` generate
- `review` generates, but check it first (text probably too long, big area with buildings)
- `rejected` not generated (no usable location, missing text value, unknown product)

The text-length check is a heuristic calibrated once (15 characters at font
size 5 on a 100 mm hexagon). Calibrate it against your own prints:
`CHAR_WIDTH_FACTOR` / `USABLE_EDGE_FRACTION` in `orders.py`.

## Tests

```
python order_pipeline/test_orders.py
```

## Licences you must follow when selling

Maps contain OpenStreetMap data (ODbL): put "Map data © OpenStreetMap
contributors" on the product card and in the listing. The proof page already
includes it. See https://trailprint3d.com/attribution.html.
