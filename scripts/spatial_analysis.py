"""Derive versioned flight orientation from existing WGS84 camera positions."""
import hashlib
import json
import math
from datetime import datetime, timezone
from numbers import Real

import numpy as np
from pyproj import Geod

SCHEMA_VERSION = 1
METHOD_VERSION = 1
GEOD = Geod(ellps="WGS84")
# This method is intended for local agricultural flight footprints.
MAX_RADIUS_METERS = 100_000


def camera_positions(geometry):
    """Return validated lon/lat pairs in stored order, not verified time order."""
    if not isinstance(geometry, dict) or geometry.get("type") != "GeometryCollection":
        raise ValueError("expected flight_polygon GeometryCollection")
    items = geometry.get("geometries")
    if not isinstance(items, list) or len(items) < 2:
        raise ValueError("at least two camera positions required")
    points = []
    for item in items:
        if not isinstance(item, dict) or item.get("type") != "Point":
            raise ValueError("expected Point geometry")
        coords = item.get("coordinates")
        if not isinstance(coords, (list, tuple)) or len(coords) != 2:
            raise ValueError("expected two-dimensional lon/lat coordinates")
        if any(isinstance(v, bool) or not isinstance(v, Real) or
               not math.isfinite(v) for v in coords):
            raise ValueError("invalid camera coordinate")
        lon, lat = map(float, coords)
        if not (-180 <= lon <= 180 and -90 < lat < 90):
            raise ValueError("camera coordinates out of range")
        points.append([lon or 0.0, lat or 0.0])
    return points


def source_digest(points):
    encoded = json.dumps(points, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def principal_axis(x, y):
    """Axis clockwise from true/local north, modulo 180; local metric inputs."""
    points = np.column_stack((x, y))
    if len(points) < 2 or not np.isfinite(points).all():
        raise ValueError("invalid metric positions")
    centered = points - points.mean(axis=0)
    covariance = centered.T @ centered / (len(points) - 1)
    eigenvalues, vectors = np.linalg.eigh(covariance)
    minor, major = (max(0.0, float(v)) for v in eigenvalues)
    total = major + minor
    if total <= 0:
        raise ValueError("camera positions have no spatial variance")
    strength = (major - minor) / total
    # An isotropic footprint has no mathematically meaningful preferred axis.
    if strength <= 1e-12:
        axis = None
    else:
        east, north = vectors[:, 1]
        axis = math.degrees(math.atan2(float(east), float(north))) % 180.0
        if math.isclose(axis, 180.0, rel_tol=0, abs_tol=1e-10):
            axis = 0.0
    return {
        "dominant_axis_degrees": axis,
        "axis_strength": strength,
        "eigenvalues_m2": [major, minor],
    }


def horizontal_rotation_degrees(x, y):
    """Counterclockwise Cartesian display rotation, keeping grid north upward."""
    axis = principal_axis(x, y)["dominant_axis_degrees"]
    return 0.0 if axis is None else axis - 90.0


def derive_spatial_analysis(geometry, *, derived_at=None):
    points = camera_positions(geometry)
    lon, lat = np.asarray(points, dtype=float).T
    # Circular longitude mean avoids a spurious center at the antimeridian.
    radians = np.radians(lon)
    center_lon = math.degrees(math.atan2(float(np.sin(radians).mean()),
                                         float(np.cos(radians).mean())))
    center_lat = float(lat.mean())
    azimuth, _, distance = GEOD.inv(
        np.full(len(points), center_lon), np.full(len(points), center_lat),
        lon, lat,
    )
    if not np.isfinite(distance).all() or np.max(distance) > MAX_RADIUS_METERS:
        raise ValueError("camera positions exceed local flight analysis domain")
    angle = np.radians(azimuth)
    # Local azimuthal equidistant coordinates: east/north at the chosen center.
    x, y = distance * np.sin(angle), distance * np.cos(angle)
    orientation = principal_axis(x, y)
    return {
        "schema_version": SCHEMA_VERSION,
        "orientation": {
            "method": "camera-position-pca",
            "method_version": METHOD_VERSION,
            "coordinate_system": "WGS84-local-azimuthal-equidistant",
            "axis_convention": "clockwise-from-true-north-at-center-modulo-180",
            "center": {"type": "Point", "coordinates": [center_lon, center_lat]},
            "sample_count": len(points),
            **orientation,
        },
        "source": {
            "field": "flight_polygon.geometries",
            "sha256": source_digest(points),
        },
        "derived_at": derived_at if derived_at is not None else datetime.now(timezone.utc),
    }
