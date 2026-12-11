"""TrailPrint3D order pipeline: orders CSV -> 3MF + previews + proof sheet.

    python order_pipeline/run_orders.py orders.csv --products products.json --out out/
    python order_pipeline/run_orders.py orders.csv --products products.json --validate-only

Each valid order runs in its own Blender process (blender_job.py), so one
failing order cannot leave state behind for the next. Results:

    out/<order_id>/<order_id>.3mf       print file (or STL/OBJ without the 3MF addon)
    out/<order_id>/<order_id>_top.png   top view, for the buyer's proof
    out/<order_id>/<order_id>_angle.png angled view, for photos/messages
    out/<order_id>/<order_id>.blend     scene, for manual fixes
    out/<order_id>/proof.html           page to send/screenshot for approval
    out/summary.csv                     one line per order with status
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from orders import Job, build_jobs, load_products  # noqa: E402

JOB_SCRIPT = Path(__file__).resolve().parent / "blender_job.py"

ATTRIBUTION = (
    "Map data © OpenStreetMap contributors (ODbL). "
    "Elevation: Mapzen Terrain Tiles / OpenTopoData / OpenTopography."
)


def find_blender(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    if os.environ.get("BLENDER"):
        return os.environ["BLENDER"]
    found = shutil.which("blender")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Blender Foundation\Blender 5.1\blender.exe",
        "/Applications/Blender.app/Contents/MacOS/Blender",
    ):
        if os.path.exists(candidate):
            return candidate
    return None


def blender_command(blender: str, job_json: Path) -> list[str]:
    # A Python interpreter with the bpy module (pip install bpy) runs the script
    # directly; a Blender executable gets --background --python.
    name = Path(blender).name.lower()
    if name.startswith("python"):
        return [blender, str(JOB_SCRIPT), str(job_json)]
    return [blender, "--background", "--python-exit-code", "1", "--python", str(JOB_SCRIPT), "--", str(job_json)]


QUICK_LISTING = {"resolution": [1200, 900], "samples": 24}


def run_job(job: Job, out_root: Path, blender: str, timeout: int, listing: dict | None = None) -> dict:
    out_dir = out_root / job.order_id
    out_dir.mkdir(parents=True, exist_ok=True)
    job_json = out_dir / "job.json"
    payload = dict(job.data, out_dir=str(out_dir))
    if listing is not None:
        payload["listing"] = listing
    job_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    result_file = out_dir / "result.json"
    if result_file.exists():
        result_file.unlink()

    log_path = out_dir / "blender.log"
    started = time.time()
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        try:
            proc = subprocess.run(
                blender_command(blender, job_json),
                stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=False,
            )
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            rc = None
    elapsed = time.time() - started

    if result_file.exists():
        result = json.loads(result_file.read_text(encoding="utf-8"))
    else:
        result = {"status": "failed", "error": "timed out" if rc is None else f"Blender exited with {rc}, no result.json"}
    result["seconds"] = round(elapsed, 1)
    result["log"] = log_path.name
    return result


def write_proof(job: Job, out_dir: Path, result: dict) -> Path:
    d = job.data
    esc = html.escape
    rows = []
    labels = {"title": "Title"}
    for slot, value in d.get("texts", {}).items():
        if value:
            rows.append(f"<tr><th>{esc(labels.get(slot, 'Text ' + slot))}</th><td>{esc(value)}</td></tr>")
    if d["type"] == "location":
        osm = f"https://www.openstreetmap.org/?mlat={d['lat']:.6f}&mlon={d['lon']:.6f}#map=17/{d['lat']:.6f}/{d['lon']:.6f}"
        place = (
            f"<tr><th>Location</th><td>{esc(d['fields'].get('coords', ''))} "
            f"(<a href=\"{esc(osm)}\">check on map</a>)</td></tr>"
            f"<tr><th>Area</th><td>{d['radius_km']:g} km around the pin</td></tr>"
        )
    else:
        place = f"<tr><th>Route</th><td>{esc(Path(d['gpx_file']).name)}</td></tr>"
    images = "".join(
        f'<img src="{esc(f)}" alt="preview">' for f in result.get("files", []) if f.endswith(".png")
    )
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Proof {esc(job.order_id)}</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;color:#222}}
img{{width:49%;border:1px solid #ddd;border-radius:6px;background:#eee}}
table{{border-collapse:collapse;margin:1rem 0;width:100%}}
th,td{{text-align:left;padding:.4rem .6rem;border-bottom:1px solid #eee}}th{{width:9rem;color:#666;font-weight:500}}
.note{{color:#666;font-size:.85rem}}
</style></head><body>
<h1>Your map preview</h1>
<p>Order {esc(job.order_id)}. Please check the names, date and the spot on the map,
then reply to approve or tell us what to change.</p>
<div>{images}</div>
<table>{place}
<tr><th>Shape</th><td>{esc(d['shape'].title())}, {d['size_mm']:g} mm</td></tr>
{''.join(rows)}
</table>
<p class="note">Preview colours are approximate; the printed model uses our filament colours.
{esc(ATTRIBUTION)}</p>
</body></html>
"""
    path = out_dir / "proof.html"
    path.write_text(page, encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("orders", help="orders CSV")
    ap.add_argument("--products", required=True, help="products JSON")
    ap.add_argument("--out", default="out", help="output folder (default: out)")
    ap.add_argument("--blender", help="Blender executable (or python with bpy); default: $BLENDER, PATH, standard install")
    ap.add_argument("--only", action="append", help="run only this order_id (repeatable)")
    ap.add_argument("--validate-only", action="store_true", help="check orders, generate nothing")
    ap.add_argument("--skip-review", action="store_true", help="do not generate orders that need review")
    ap.add_argument("--timeout", type=int, default=1800, help="seconds per order (default 1800)")
    ap.add_argument("--listing-photos", action="store_true",
                    help="also render listing photos; copies them to <products dir>/<product>/photos/")
    ap.add_argument("--quick", action="store_true", help="listing photos at low resolution/samples, to check framing")
    args = ap.parse_args(argv)

    products = load_products(args.products)
    jobs = build_jobs(args.orders, products)
    if args.only:
        jobs = [j for j in jobs if j.order_id in set(args.only)]

    for job in jobs:
        print(f"[{job.status:8}] {job.order_id}  {job.data.get('product', '')}")
        for msg in job.messages:
            print(f"           {msg}")
    if args.validate_only:
        return 1 if any(j.status == "rejected" for j in jobs) else 0

    blender = find_blender(args.blender)
    if not blender:
        print("Blender not found: pass --blender or set BLENDER", file=sys.stderr)
        return 2

    out_root = Path(args.out).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    summary_rows = []
    for job in jobs:
        row = {"order_id": job.order_id, "product": job.data.get("product", ""), "validation": job.status,
               "messages": " | ".join(job.messages), "result": "", "error": "", "seconds": "", "files": ""}
        runnable = job.status == "ok" or (job.status == "review" and not args.skip_review)
        if runnable:
            print(f"--> generating {job.order_id} ...", flush=True)
            listing = None
            if args.listing_photos:
                listing = dict(job.data.get("listing_settings", {}))
                if args.quick:
                    listing.update(QUICK_LISTING)
            result = run_job(job, out_root, blender, args.timeout, listing)
            if result.get("listing_photos"):
                photos_dir = Path(args.products).resolve().parent / job.data["product"] / "photos"
                photos_dir.mkdir(parents=True, exist_ok=True)
                for rel in result["listing_photos"]:
                    shutil.copy2(out_root / job.order_id / rel, photos_dir / Path(rel).name)
                print(f"    {len(result['listing_photos'])} listing photos -> {photos_dir}")
            row.update(result=result.get("status", ""), error=result.get("error", ""),
                       seconds=result.get("seconds", ""), files=" ".join(result.get("files", [])))
            if result.get("status") == "done":
                write_proof(job, out_root / job.order_id, result)
            print(f"    {result.get('status')} in {result.get('seconds')} s {result.get('error', '')}")
        else:
            row["result"] = "skipped"
        summary_rows.append(row)

    with open(out_root / "summary.csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary_rows[0]) if summary_rows else ["order_id"])
        writer.writeheader()
        writer.writerows(summary_rows)
    print(f"summary: {out_root / 'summary.csv'}")
    return 0 if all(r["result"] in ("done", "skipped") for r in summary_rows) else 1


if __name__ == "__main__":
    sys.exit(main())
