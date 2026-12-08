# Flight spatial analysis (schema v1)

App 1 derives orientation from existing WGS84 Point geometries in
`flight_polygon.geometries`. This increment is opt-in, sandbox-only and does
not run ODM, read raster pixels, alter imagery, or change the coordinator.

## Contract

The optional `spatial_analysis` flight subdocument contains:

- `schema_version`: integer 1.
- `orientation.method`: `camera-position-pca`.
- `orientation.method_version`: integer 1.
- `orientation.coordinate_system`: WGS84 local azimuthal equidistant
  coordinates in meters, calculated with ellipsoidal geodesics.
- `orientation.axis_convention`: clockwise from true north at the center,
  modulo 180 degrees. Zero is north/south, 90 is east/west. This is an
  undirected spatial axis, NOT a map-library rotation or a flight heading.
- `orientation.center`: GeoJSON Point (longitude, latitude), using circular
  mean longitude and arithmetic mean latitude as the local frame origin.
- `orientation.sample_count`: number of stored camera positions.
- `orientation.dominant_axis_degrees`: angle in [0, 180), or null for an
  isotropic covariance matrix (numerical tolerance 1e-12).
- `orientation.axis_strength`: (major - minor) / (major + minor), in [0, 1].
  It measures geometric anisotropy, not confidence in crop-row alignment.
- `orientation.eigenvalues_m2`: sample covariance eigenvalues, major first.
- `source.field`: `flight_polygon.geometries`.
- `source.sha256`: SHA-256 of ordered, normalized floating-point lon/lat
  pairs serialized as compact JSON. This identifies the input, not imagery.
- `derived_at`: UTC BSON date.

The local analysis accepts at least two finite, valid 2-D positions with
nonzero spatial variance and at most 100 km from the computed origin. Invalid
input is rejected, not silently filtered. The radius is an explicit domain
guard for this version, not an empirically determined scientific threshold.
Near-isotropic footprints may have an unstable axis; the viewer should
fall back to north up where orientation is absent or insufficiently useful.
A practical axis-strength threshold requires validation across datasets.

The input geometry array is preserved in stored order. Registration does not
establish that this is acquisition-time order for every flight. The existing
map-flight-images.py utility checks a one-to-one EXIF GPS match and reports
timestamp/order differences. A future App 2 overlay must distinguish stored
camera positions and sampled connecting lines from verified flight telemetry.
No duplicate coordinate array is introduced here.

## Sandbox validation and backfill

Run using the existing upload container's Python with NumPy, pyproj and
PyMongo. Use an authorized compute/development allocation. Configure
`DPU_MONGODB_CONNECTION_STRING`, `DPU_MONGODB_DATABASE` and
`DPU_MONGODB_COLLECTION` with the established protected environment.
Database must be drone-pilot-atlas-sandbox or drone-pilot-ceres-sandbox,
matching the explicit sandbox argument; collection must be flight-information.

Run the unit tests from the repository:

    python -m unittest discover -s tests -p test_spatial_analysis.py -v

Preview exactly one existing flight:

    python scripts/backfill-spatial-analysis.py --sandbox atlas \
        --organization-id <org-guid> --flight-id <flight-guid>

Review the proposed metadata and compare its angle to the existing plotting
utility, accounting for the different reference frames and angle conventions.
Only after validation, repeat with --apply. The update matches both flight
identifiers, _id, unchanged source geometry and absence of spatial_analysis;
it does not upsert. Repeating a successful backfill should report CURRENT.
Differing or unknown metadata is refused, pending an explicit migration policy.

Next increment: reuse the module in the automatic registration workflow without
blocking uploads on optional metadata, test retry behavior, and refactor the
presentation script to share the mathematics. App 2 API exposure and interactive
view rotation/overlay are separate work. No database-wide migration or schema
validator changes are required by this increment, but existing validation rules
must permit the new subdocument.
