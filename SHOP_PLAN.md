# Shop plan: personalized map products (Etsy / Sashe)

Status as of 2026-12-11. Shop tooling lives in `order_pipeline/` and `products/`.
None of it is part of the addon build.

## Done

- [x] **Order pipeline** (`order_pipeline/`): orders CSV to print file, proof
      previews, `.blend` and `proof.html` per order. Location products use the
      free Map Generator area flow (no Premium needed); GPX products use trail generation.
- [x] **Order checks**: coordinates and map links, text fit per shape, shape/plate/text rules.
- [x] **Listing photo renders** (`--listing-photos`): 5-view studio set at 3000x2250.
- [x] **Product folder** (`products/`): catalog, sample orders, outline shapes.

## Next

1. **First real test on the shop PC (Windows, Blender 5.1, 3MF addon).**
   Run `products/listing_samples.csv` end to end: roads, buildings and water
   were never generated in the dev container (OpenStreetMap was blocked there),
   and neither was the single-3MF export or the heart SVG.
2. **Calibrate with real prints**: text fit (`CHAR_WIDTH_FACTOR`), pin size,
   radius per product (a 0.8 km city map vs. a 1.5 km lake map), colours.
3. **Listings**: titles, tags, variations (size, colour count, frame) mapped
   to catalog ids; OpenStreetMap credit in the description and on the card.
4. **Web specification tool** (below).
5. Later: import orders automatically from the Etsy API instead of CSV export;
   dimension/scale graphic for listings; gift-box mockup scene.

---

## Web specification tool

### Goal

A web page where a buyer builds their map specification (place or GPX
file, area, shape, size, texts) and sees a 2D preview. The finished
specification, **with all files we need**, is emailed to us in a form the
order pipeline reads directly. The aims are no back-and-forth messages and
no mistyped coordinates.

### Blocking question: Etsy off-platform rules

Etsy's rules forbid sellers from facilitating off-platform transactions and
list external URLs among the ways buyers are taken off Etsy
([Off-Platform Transactions policy](https://www.etsy.com/legal/policy/off-platform-transactions/1254654515806),
[Seller Policy](https://www.etsy.com/legal/sellers/)). A "fill in this form
on our website" link inside an Etsy listing or message is a risk to the shop.
**Ask Etsy Seller Support before linking to the tool from Etsy.** Check Sashe's
terms the same way.

Designs that limit the risk:

| | what the buyer does | Etsy risk | GPX files |
|---|---|---|---|
| **A. Spec code** | builds the spec on our site, copies a short code, pastes it into Etsy's personalization box | lowest: the order and all data stay on Etsy, the site is only a helper | no |
| **B. Email spec** | submits the spec on our site; it is emailed to us with the files | needs Etsy's OK for Etsy buyers; fine for Sashe/own-shop buyers if their terms allow it | yes |
| **C. Own shop** | orders directly on our site | none on Etsy, but needs our own checkout, VAT and terms | yes |

Recommendation: build **A and B in one tool**. Location products (most gifts)
only need the code, so they stay fully on Etsy. B is used where it's allowed,
and for GPX products, which need a file upload. Confirm whether Etsy messages
accept GPX attachments; they may not.

Spec code format (A): one line the pipeline already splits on `|`, plus a
version tag:
`TP3D1 | where-we-met-hex-120 | 49.11903,20.06124 | r0.8 | Jana & Tomas | 21.06.2024`
The pipeline needs a small parser for this tag. Check Etsy's personalization
character limit against the longest code.

### What the specification contains (B)

The email to us has:
- `spec.json` with exactly the `orders.csv` columns: `order_id` (the buyer's
  Etsy/Sashe order number), `product`, `location`, `radius_km`, `names`, `date`,
  `place`, `title`, `text1..7`, buyer email and language;
- the buyer's GPX file (GPX products), checked on the server;
- `preview.png`, the 2D preview the buyer approved;
- a plain-text summary in the body, so it can be read on a phone.

The buyer gets a confirmation copy.

### Buyer flow

1. Choose product (or arrive from a listing link with the product pre-selected).
2. Find the place: search box, map click, or paste a Google Maps link or
   coordinates (same parser as `orders.py`, ported to JavaScript).
3. Adjust the area: drag/zoom a hexagon/circle/heart overlay drawn at the real
   radius and print size.
4. Enter texts. The live fit check uses the same character limits as the
   pipeline, so the buyer sees "too long" before ordering.
5. Preview: 2D map under the shape mask with the texts on the frame. A true 3D
   preview isn't needed; the proof step after purchase stays as the final check.
6. Output: copy the code (A), or submit the specification by email (B).

### Architecture

- **Front end:** a static page (HTML + Leaflet), hosted on GitHub Pages,
  Cloudflare Pages or similar.
  - Map tiles from a provider that allows this use: the public OpenStreetMap
    tile servers have a usage policy that a shop site should not rely on.
  - Place search through a geocoder with a commercial-use plan (Nominatim's
    public server has strict limits).
- **Shared rules:** export the shape, slot and length rules from `orders.py` to
  one JSON file that both the pipeline and the page read, so they never disagree.
- **Email (B only):** one small serverless function (Cloudflare Worker / AWS
  Lambda) that does five things:
  - validates the spec and the GPX file;
  - rejects files over about 5 MB;
  - rate-limits, with a CAPTCHA such as Turnstile;
  - sends the email through a transactional mail service (Postmark, SES or similar);
  - stores nothing.
- **Intake:** `order_pipeline/import_specs.py` reads saved spec emails, or a
  folder of `spec.json` + GPX files, and appends rows to `orders.csv`. Spec codes
  pasted on Etsy arrive in the normal CSV export.

### Privacy (GDPR applies: EU shop, EU buyers)

A "where we met" or "our home" spec is personal data, and a home address is
sensitive in practice.
- **Privacy notice** on the page: what is collected, why, how long it's kept, who processes it.
- **Retention:** spec emails and GPX files are deleted N days after delivery,
  and so are the `out/` folders. Today these stay on disk indefinitely.
- **Data processing agreements** with the email provider; choose EU hosting where offered.
- **No analytics or tracking** on the tool page beyond what is strictly needed.

### Milestones

1. Shared rules JSON plus the JavaScript location parser, with tests against the Python ones.
2. Static page: product picker, map, shape overlay, texts with fit check, spec code output (A).
3. Serverless email submission with GPX upload, validation, confirmation mail (B).
4. `import_specs.py` and a pipeline parser for the spec code.
5. Privacy notice, retention clean-up script, Etsy/Sashe policy answers on file.

### Open questions

- Etsy Seller Support's answer on linking to the tool (decides A only vs. A+B on Etsy).
- Sashe's rules on external links and its personalization field length.
- Which mailbox receives specs, and who handles them when you're away.
- Languages: Slovak + English at launch? (Sashe buyers are mostly SK/CZ.)
- Domain and hosting account (owned by you, not a personal side account).
