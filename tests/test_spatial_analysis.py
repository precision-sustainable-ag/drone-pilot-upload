"""Synthetic geometry and safe-backfill planning tests."""
import importlib.util
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from spatial_analysis import derive_spatial_analysis, principal_axis, GEOD, horizontal_rotation_degrees

spec = importlib.util.spec_from_file_location(
    "backfill", Path(__file__).resolve().parents[1] / "scripts" / "backfill-spatial-analysis.py")
backfill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backfill)


def geometry(points):
    return {"type": "GeometryCollection", "geometries": [
        {"type": "Point", "coordinates": list(p)} for p in points
    ]}


def flight(bearing, lon=-79.69, lat=35.18):
    points = []
    for distance in (-100, -50, 0, 50, 100):
        x, y, _ = GEOD.fwd(lon, lat, bearing, distance)
        points.append((x, y))
    return geometry(points)


class SpatialAnalysisTest(unittest.TestCase):
    def test_cardinal_and_diagonal_axes(self):
        for bearing in (0, 30, 90, 135, 179):
            with self.subTest(bearing=bearing):
                result = derive_spatial_analysis(flight(bearing))["orientation"]
                error = abs((result["dominant_axis_degrees"] - bearing + 90) % 180 - 90)
                self.assertLess(error, 0.01)
                self.assertGreater(result["axis_strength"], 0.9999)
                self.assertEqual(result["sample_count"], 5)

    def test_reversed_order_preserves_axis_but_changes_digest(self):
        original = flight(35)
        reversed_geometry = {"type": "GeometryCollection",
                             "geometries": original["geometries"][::-1]}
        a = derive_spatial_analysis(original)
        b = derive_spatial_analysis(reversed_geometry)
        self.assertAlmostEqual(a["orientation"]["dominant_axis_degrees"],
                               b["orientation"]["dominant_axis_degrees"], places=8)
        self.assertNotEqual(a["source"]["sha256"], b["source"]["sha256"])

    def test_isotropic_and_elongated(self):
        square = principal_axis([-1, -1, 1, 1], [-1, 1, -1, 1])
        self.assertIsNone(square["dominant_axis_degrees"])
        self.assertEqual(square["axis_strength"], 0)
        elongated = principal_axis([-2, -2, 2, 2], [-1, 1, -1, 1])
        self.assertAlmostEqual(elongated["dominant_axis_degrees"], 90)
        self.assertAlmostEqual(elongated["axis_strength"], 0.6)

    def test_display_rotation_convention(self):
        self.assertAlmostEqual(horizontal_rotation_degrees([-1, 1], [0, 0]), 0)
        self.assertAlmostEqual(horizontal_rotation_degrees([0, 0], [-1, 1]), -90)
        self.assertAlmostEqual(horizontal_rotation_degrees([-1, 1], [-1, 1]), -45)
        self.assertAlmostEqual(horizontal_rotation_degrees([-1, 1], [1, -1]), 45)
        self.assertEqual(horizontal_rotation_degrees([-1, -1, 1, 1], [-1, 1, -1, 1]), 0)

    def test_invalid_or_degenerate_geometry(self):
        for item in (None, geometry([(0, 0)]), geometry([(0, 0), (0, 0)]),
                     geometry([(0, 0), (181, 0)]), geometry([(0, 0), (0, float("nan"))]),
                     geometry([(0, 0), (True, 1)]), geometry([(0, 0), (10, 10)])):
            with self.subTest(item=item):
                with self.assertRaises(ValueError):
                    derive_spatial_analysis(item)

    def test_antimeridian(self):
        result = derive_spatial_analysis(geometry([(179.999, 10), (-179.999, 10)]))
        self.assertAlmostEqual(abs(result["orientation"]["center"]["coordinates"][0]), 180)
        self.assertAlmostEqual(result["orientation"]["dominant_axis_degrees"], 90, places=5)

    def test_repeatable_and_versioned(self):
        timestamp = datetime(2026, 12, 8, tzinfo=timezone.utc)
        a = derive_spatial_analysis(flight(60), derived_at=timestamp)
        b = derive_spatial_analysis(flight(60), derived_at=timestamp)
        self.assertEqual(a, b)
        self.assertEqual(a["schema_version"], 1)
        self.assertEqual(a["orientation"]["method_version"], 1)
        self.assertEqual(a["derived_at"], timestamp)

    def test_backfill_plan_is_idempotent_and_non_destructive(self):
        doc = {"flight_polygon": flight(90)}
        proposed, guard = backfill.plan(doc)
        self.assertEqual(guard, {"$exists": False})
        self.assertNotIn("spatial_analysis", doc)
        doc["spatial_analysis"] = proposed
        self.assertEqual(backfill.plan(doc), (None, None))
        doc["flight_polygon"] = flight(30)
        with self.assertRaisesRegex(ValueError, "differs"):
            backfill.plan(doc)
        doc["spatial_analysis"]["schema_version"] = 99
        with self.assertRaisesRegex(ValueError, "unrecognized"):
            backfill.plan(doc)


if __name__ == "__main__":
    unittest.main()
