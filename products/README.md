# Products

What the shop sells. The order pipeline (`../order_pipeline/`) reads this folder.

```
catalog.json          one entry per listing / variation (settings, text templates, photo settings)
listing_samples.csv   one sample order per product, used to render listing photos
shapes/               SVG outlines for SVG-shaped products (heart.svg)
<product>/photos/     rendered listing photos (not committed; regenerate any time)
```

## Add a product

1. Add an entry to `catalog.json`; the key becomes the product id (use it as the
   Etsy/Sashe SKU so orders map to it).
2. Add a sample row for it to `listing_samples.csv`. Pick a place that looks good
   printed: water, a river or a lake, dense streets, some relief.
3. Check it, then render its photos:

```powershell
python order_pipeline/run_orders.py products/listing_samples.csv --products products/catalog.json --validate-only
python order_pipeline/run_orders.py products/listing_samples.csv --products products/catalog.json --out out/listing --listing-photos --quick --only sample-where-we-met
python order_pipeline/run_orders.py products/listing_samples.csv --products products/catalog.json --out out/listing --listing-photos
```

`--quick` renders at 1200x900 with few samples in about a minute, for checking the
framing. The full run is 3000x2250 (4:3) and takes several minutes per photo on a CPU.

## Listing photo set

| file | use |
|---|---|
| `*_01_hero.png` | first photo / thumbnail: 3/4 view on a studio backdrop |
| `*_02_top.png` | whole map, all text readable |
| `*_03_detail.png` | close-up on the pin (or title), shallow focus |
| `*_04_profile.png` | low angle: relief and plate height |
| `*_05_cutout.png` | transparent background, for wall/shelf/gift mockups |

Per-product overrides in `catalog.json` under `"listing"`: `resolution`, `samples`,
`views`, `backdrop` (sRGB 0-1), `roughness`, `layer_lines`, `layer_height_mm`, `exposure`.

These are renders, not photos. Listing images must represent the item accurately
(check Etsy's and Sashe's current photo rules), and buyers trust a real print more:
include at least one photo of an actual printed piece (in hand for scale, gift box).
