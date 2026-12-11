"""Tests for orders.py. Plain Python, no Blender:

    python order_pipeline/test_orders.py
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orders  # noqa: E402
from orders import LocationError, build_job, parse_location, validate_product  # noqa: E402

HERE = Path(__file__).resolve().parent

LOC_PRODUCT = {
    "type": "location", "shape": "HEXAGON", "size_mm": 120, "radius_km": 1.0,
    "plate": "SOLID_PLATE", "text_layout": "OUTER_EDGE", "text_size": 5,
    "personalization_format": ["names", "date"],
    "texts": {"title": "{names}", "1": "{date}", "2": "{coords_short}"},
}


class ParseLocation(unittest.TestCase):
    def assertLoc(self, text, lat, lon):
        got = parse_location(text)
        self.assertAlmostEqual(got[0], lat, places=4)
        self.assertAlmostEqual(got[1], lon, places=4)

    def test_decimal(self):
        self.assertLoc("48.14366, 17.10935", 48.14366, 17.10935)
        self.assertLoc("-33.8568 151.2153", -33.8568, 151.2153)

    def test_dms(self):
        self.assertLoc("49°11'42.0\"N 16°36'25.0\"E", 49.195, 16.606944)
        self.assertLoc("33°51'24.5\"S 151°12'55.1\"E", -33.856806, 151.215306)

    def test_hemisphere_decimal(self):
        self.assertLoc("48.1437° N, 17.1094° E", 48.1437, 17.1094)
        self.assertLoc("40.7 N 74.0 W", 40.7, -74.0)

    def test_google_place_pin_beats_viewport(self):
        url = "https://www.google.com/maps/place/X/@49.1186,20.0571,15z/data=!3m1!4b1!8m2!3d49.11903!4d20.06124"
        self.assertLoc(url, 49.11903, 20.06124)

    def test_google_viewport_and_query(self):
        self.assertLoc("https://www.google.com/maps/@48.1,17.2,14z", 48.1, 17.2)
        self.assertLoc("https://maps.google.com/?q=48.15,17.11", 48.15, 17.11)
        self.assertLoc("https://www.google.com/maps/search/?api=1&query=48.15%2C17.11", 48.15, 17.11)

    def test_osm(self):
        self.assertLoc("https://www.openstreetmap.org/?mlat=48.1&mlon=17.1#map=17/48.1/17.1", 48.1, 17.1)
        self.assertLoc("https://www.openstreetmap.org/#map=16/48.2/17.3", 48.2, 17.3)

    def test_rejects(self):
        for bad in ("", "Bratislava", "https://maps.app.goo.gl/abc", "95, 17", "48.1, 200"):
            with self.subTest(bad=bad), self.assertRaises(LocationError):
                parse_location(bad)


class Products(unittest.TestCase):
    def test_example_products_valid(self):
        products = orders.load_products(HERE.parent / "products" / "catalog.json")
        self.assertIn("where-we-met-hex-120", products)

    def test_heart_cannot_have_text(self):
        errs = validate_product({"type": "location", "shape": "HEART", "text_layout": "OUTER_EDGE"})
        self.assertTrue(any("not available for HEART" in e for e in errs))
        errs = validate_product({"type": "location", "shape": "HEART", "texts": {"title": "x"}})
        self.assertTrue(any("text_layout is NONE" in e for e in errs))

    def test_layout_needs_plate(self):
        errs = validate_product({"type": "location", "shape": "HEXAGON", "plate": "NONE", "text_layout": "OUTER_EDGE"})
        self.assertTrue(any("SOLID_PLATE" in e for e in errs))

    def test_location_shapes(self):
        errs = validate_product({"type": "location", "shape": "HEART"})
        self.assertTrue(any("for a heart use" in e for e in errs))
        errs = validate_product({"type": "location", "shape": "SVG"})
        self.assertTrue(any("needs svg_file" in e for e in errs))
        self.assertEqual(validate_product({"type": "gpx", "shape": "HEART"}), [])

    def test_too_many_slots(self):
        errs = validate_product({"type": "location", "shape": "CIRCLE", "plate": "SOLID_PLATE",
                                 "text_layout": "CURVED", "texts": {"4": "x"}})
        self.assertTrue(any("only 4 text slots" in e for e in errs))


class BuildJob(unittest.TestCase):
    products = {"p": LOC_PRODUCT}

    def test_personalization_split_and_texts(self):
        job = build_job({"order_id": "A1", "product": "p", "location": "48.14366, 17.10935",
                         "personalization": "Anna & Marek | 14.02.2019"}, self.products)
        self.assertEqual(job.status, "ok", job.messages)
        self.assertEqual(job.data["texts"]["title"], "Anna & Marek")
        self.assertEqual(job.data["texts"]["1"], "14.02.2019")
        self.assertEqual(job.data["texts"]["2"], "48.144N 17.109E")
        self.assertEqual(job.data["texts"]["3"], "")
        self.assertEqual(job.data["radius_km"], 1.0)

    def test_explicit_columns_beat_personalization(self):
        job = build_job({"order_id": "A1", "product": "p", "location": "48.1, 17.1", "names": "Eva",
                         "personalization": "Ignored | 01.01.2020"}, self.products)
        self.assertEqual(job.data["texts"]["title"], "Eva")
        self.assertEqual(job.data["texts"]["1"], "01.01.2020")

    def test_missing_field_rejects(self):
        job = build_job({"order_id": "A1", "product": "p", "location": "48.1, 17.1"}, self.products)
        self.assertEqual(job.status, "rejected")
        self.assertTrue(any("{names}" in m for m in job.messages))

    def test_long_text_needs_review(self):
        job = build_job({"order_id": "A1", "product": "p", "location": "48.1, 17.1",
                         "names": "Alexandra & Maximilian", "date": "1.1.2020"}, self.products)
        self.assertEqual(job.status, "review")

    def test_radius_limits(self):
        job = build_job({"order_id": "A1", "product": "p", "location": "48.1, 17.1", "radius_km": "100",
                         "names": "A", "date": "B"}, self.products)
        self.assertEqual(job.status, "rejected")

    def test_bad_order_id(self):
        job = build_job({"order_id": "../etc", "product": "p", "location": "48.1, 17.1"}, self.products)
        self.assertEqual(job.status, "rejected")

    def test_unknown_product(self):
        job = build_job({"order_id": "A1", "product": "nope"}, self.products)
        self.assertEqual(job.status, "rejected")

    def test_gpx_relative_path_and_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "t.gpx").write_text("<gpx/>")
            Path(d, "orders.csv").write_text(
                "order_id,product,gpx_file,title\nB1,g,t.gpx,Hike\nB1,g,t.gpx,Hike\nB2,g,missing.gpx,Hike\n")
            prods = {"g": {"type": "gpx", "shape": "SQUARE", "plate": "SOLID_PLATE",
                           "text_layout": "OUTER_EDGE", "texts": {"title": "{title}"}}}
            jobs = orders.build_jobs(Path(d, "orders.csv"), prods)
            self.assertEqual([j.status for j in jobs], ["rejected", "rejected", "rejected"])
            self.assertIn("duplicate", jobs[0].messages[0])
            self.assertIn("not found", jobs[2].messages[0])

    def test_job_is_json_serialisable(self):
        job = build_job({"order_id": "A1", "product": "p", "location": "48.1, 17.1",
                         "personalization": "A | B"}, self.products)
        json.dumps(job.data)


if __name__ == "__main__":
    unittest.main(verbosity=1)
