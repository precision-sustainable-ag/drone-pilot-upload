"""Prepare immutable, lossless RGB orthophoto COGs (publication policy v1).

This module does not update MongoDB or submit jobs. The caller must establish
that the flight's ODM attempt succeeded and is not being modified.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
from datetime import datetime, timezone

import numpy as np
import rasterio
from rasterio.enums import ColorInterp
from rasterio.shutil import copy as raster_copy
from rasterio.warp import transform_bounds
from rasterio.windows import Window

SOURCE = "odm/code/odm_orthophoto/odm_orthophoto.tif"
CHUNK = 512
RGBA = (ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def signature(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def safe_file(path):
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Expected a regular file at its canonical path")
    return path


def check_source(ds):
    if (ds.driver != "GTiff" or ds.crs is None or ds.width <= 0 or
            ds.height <= 0 or ds.transform.is_identity or
            not all(math.isfinite(v) for v in ds.transform) or
            abs(ds.transform.determinant) == 0 or
            ds.dtypes != ("uint8",) * 4 or tuple(ds.colorinterp) != RGBA or
            ds.nodata is not None or len(ds.files) != 1):
        raise ValueError("Expected a self-contained georeferenced uint8 RGBA GeoTIFF")


def validate(source, target):
    """Check layout metadata and every native-resolution sample and mask."""
    safe_file(target)
    with rasterio.open(source) as src, rasterio.open(target) as dst:
        check_source(src)
        check_source(dst)
        if (dst.tags(ns="IMAGE_STRUCTURE").get("LAYOUT") != "COG" or
                dst.compression is None or dst.compression.value.upper() != "ZSTD" or
                any(block != (CHUNK, CHUNK) for block in dst.block_shapes) or
                src.crs != dst.crs or src.transform != dst.transform or
                src.shape != dst.shape or src.mask_flag_enums != dst.mask_flag_enums):
            raise ValueError("COG layout or raster metadata mismatch")
        if max(dst.shape) > CHUNK and not dst.overviews(1):
            raise ValueError("Large COG has no overviews")
        if any(dst.overviews(i) != dst.overviews(1) for i in range(2, 5)):
            raise ValueError("Inconsistent COG overviews")
        for row in range(0, src.height, CHUNK):
            for col in range(0, src.width, CHUNK):
                win = Window(col, row, min(CHUNK, src.width-col),
                             min(CHUNK, src.height-row))
                if (not np.array_equal(src.read(window=win), dst.read(window=win)) or
                        not np.array_equal(src.read_masks(window=win),
                                           dst.read_masks(window=win))):
                    raise ValueError("COG native pixels or masks differ from source")
        extent = transform_bounds(dst.crs, "EPSG:4326", *dst.bounds, densify_pts=21)
        if not all(math.isfinite(v) for v in extent):
            raise ValueError("Invalid geographic extent")
        return {"crs": dst.crs.to_string(), "width": dst.width,
                "height": dst.height, "bounds_wgs84": list(extent),
                "overviews": dst.overviews(1)}


def prepare(flight_root, *, apply=False):
    root = Path(flight_root).absolute()
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("Expected canonical flight directory")
    source = safe_file(root / SOURCE)
    before = signature(source)
    source_hash = digest(source)
    rel = f"publication/orthophoto/v1/{source_hash}/odm_orthophoto_cog.tif"
    target = root / rel
    if target.resolve() != target:
        raise ValueError("Publication path contains a symbolic link")
    with rasterio.Env(GDAL_CACHEMAX=128 * 1024 * 1024, GDAL_NUM_THREADS="2"):
        with rasterio.open(source) as src:
            check_source(src)
        if signature(source) != before:
            raise ValueError("Source changed during inspection")
        if not apply:
            return {"mode": "plan", "relative_path": rel,
                    "source_sha256": source_hash, "exists": target.exists()}
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.parent.resolve(strict=True) != target.parent:
            raise ValueError("Publication directory is not canonical")
        if not target.exists():
            # Private temporary directory on the target filesystem; publish
            # only after validation. A hard link cannot replace an existing COG.
            with tempfile.TemporaryDirectory(prefix=".cog-", dir=target.parent) as tmp:
                candidate = Path(tmp) / "candidate.tif"
                raster_copy(source, candidate, driver="COG", COMPRESS="ZSTD",
                            LEVEL=9, BLOCKSIZE=CHUNK, PREDICTOR="STANDARD",
                            OVERVIEWS="IGNORE_EXISTING", RESAMPLING="AVERAGE",
                            BIGTIFF="IF_SAFER", NUM_THREADS="2")
                validate(source, candidate)
                if signature(source) != before or digest(source) != source_hash:
                    raise ValueError("Source changed during COG generation")
                if signature(source) != before:
                    raise ValueError("Source changed during hashing")
                os.chmod(candidate, 0o640)
                with candidate.open("rb") as stream:
                    os.fsync(stream.fileno())
                try:
                    os.link(candidate, target)
                except FileExistsError:
                    # Another publisher won; validate its artifact below.
                    pass
        target_before = signature(safe_file(target))
        spatial = validate(source, target)
        target_hash = digest(target)
        if (signature(source) != before or signature(target) != target_before):
            raise ValueError("Raster changed during validation")
        # Flush directory metadata after the no-replace publication.
        fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return {"schema_version": 1, "policy_version": 1, "format": "cog",
            "relative_path": rel, "sha256": target_hash,
            "size_bytes": target_before[2],
            "source": {"relative_path": SOURCE, "sha256": source_hash,
                       "size_bytes": before[2], "mtime_ns": str(before[3])},
            "spatial": spatial,
            "validated_at": datetime.now(timezone.utc).isoformat()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flight-root", required=True, type=Path)
    parser.add_argument("--apply", action="store_true",
                        help="Create or revalidate the COG; no database writes")
    args = parser.parse_args()
    print(json.dumps(prepare(args.flight_root, apply=args.apply), indent=2))


if __name__ == "__main__":
    main()
