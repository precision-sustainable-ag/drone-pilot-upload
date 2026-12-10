import sys
from pathlib import Path
import tempfile
import unittest

import numpy as np
import rasterio
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from orthophoto_publication import SOURCE, digest, prepare


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source = self.root / SOURCE
        self.source.parent.mkdir(parents=True)
        self.pixels = np.random.default_rng(3).integers(
            0, 256, (4, 550, 700), dtype=np.uint8)
        self.pixels[3, :100] = 0
        with rasterio.open(self.source, "w", driver="GTiff", count=4,
                           width=700, height=550, dtype="uint8", crs="EPSG:32617",
                           transform=from_origin(600000, 3900000, .02, .02)) as ds:
            ds.colorinterp = (ColorInterp.red, ColorInterp.green,
                              ColorInterp.blue, ColorInterp.alpha)
            ds.write(self.pixels)

    def test_plan_does_not_write(self):
        plan = prepare(self.root)
        self.assertEqual(plan["source_sha256"], digest(self.source))
        self.assertFalse((self.root / "publication").exists())

    def test_create_and_reuse_lossless_cog(self):
        original = digest(self.source)
        result = prepare(self.root, apply=True)
        target = self.root / result["relative_path"]
        self.assertEqual(result["source"]["sha256"], original)
        self.assertEqual(result["sha256"], digest(target))
        self.assertEqual(result["size_bytes"], target.stat().st_size)
        self.assertEqual(result["spatial"]["crs"], "EPSG:32617")
        before = target.stat()
        with rasterio.open(target) as ds:
            np.testing.assert_array_equal(ds.read(), self.pixels)
            self.assertEqual(ds.tags(ns="IMAGE_STRUCTURE")["LAYOUT"], "COG")
            self.assertTrue(ds.overviews(1))
        again = prepare(self.root, apply=True)
        self.assertEqual(again["sha256"], result["sha256"])
        self.assertEqual(target.stat().st_ino, before.st_ino)
        self.assertEqual(target.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(digest(self.source), original)

    def test_invalid_existing_target_is_not_overwritten(self):
        plan = prepare(self.root)
        target = self.root / plan["relative_path"]
        target.parent.mkdir(parents=True)
        target.write_bytes(b"invalid")
        with self.assertRaises(Exception):
            prepare(self.root, apply=True)
        self.assertEqual(target.read_bytes(), b"invalid")

    def test_symlink_source_rejected(self):
        real = self.source.with_name("real.tif")
        self.source.rename(real)
        self.source.symlink_to(real)
        with self.assertRaises(ValueError):
            prepare(self.root, apply=True)
        self.assertFalse((self.root / "publication").exists())


if __name__ == "__main__":
    unittest.main()
