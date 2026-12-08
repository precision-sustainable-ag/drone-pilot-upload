#!/usr/bin/env python3
"""Preview or apply spatial metadata for exactly one existing sandbox flight."""
import argparse
import os
import sys
from uuid import UUID

from bson import json_util
from pymongo import MongoClient

from spatial_analysis import derive_spatial_analysis, SCHEMA_VERSION, METHOD_VERSION

DATABASES = {
    "atlas": "drone-pilot-atlas-sandbox",
    "ceres": "drone-pilot-ceres-sandbox",
}
COLLECTION = "flight-information"


def canonical_guid(value):
    try:
        if str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("expected canonical GUID")


def plan(document):
    proposed = derive_spatial_analysis(document.get("flight_polygon"))
    if "spatial_analysis" not in document:
        return proposed, {"$exists": False}
    existing = document["spatial_analysis"]
    if (not isinstance(existing, dict) or
            existing.get("schema_version") != SCHEMA_VERSION or
            not isinstance(existing.get("orientation"), dict) or
            existing["orientation"].get("method") != "camera-position-pca" or
            existing["orientation"].get("method_version") != METHOD_VERSION):
        raise ValueError("unrecognized existing spatial_analysis; refusing replacement")
    # Compare all owned content except the timestamp, preserving idempotence.
    if ({k: v for k, v in existing.items() if k != "derived_at"} ==
            {k: v for k, v in proposed.items() if k != "derived_at"} and
            existing.get("derived_at") is not None):
        return None, None
    # Do not silently replace manually altered or stale metadata in v1.
    raise ValueError("existing spatial_analysis differs; explicit migration required")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sandbox", required=True, choices=tuple(DATABASES))
    parser.add_argument("--organization-id", required=True, type=canonical_guid)
    parser.add_argument("--flight-id", required=True, type=canonical_guid)
    parser.add_argument("--apply", action="store_true",
                        help="Persist new metadata; default is read-only preview")
    args = parser.parse_args()
    database = DATABASES[args.sandbox]
    if (os.environ.get("DPU_MONGODB_DATABASE") != database or
            os.environ.get("DPU_MONGODB_COLLECTION") != COLLECTION):
        parser.error(f"Refusing access outside {database}.{COLLECTION}")
    uri = os.environ.get("DPU_MONGODB_CONNECTION_STRING")
    if not uri:
        parser.error("DPU_MONGODB_CONNECTION_STRING is missing")

    identity = {"organization_id": args.organization_id, "flight_id": args.flight_id}
    try:
        with MongoClient(uri, serverSelectionTimeoutMS=10000) as client:
            col = client[database][COLLECTION]
            rows = list(col.find(identity, {
                "flight_id": 1, "organization_id": 1,
                "flight_polygon": 1, "spatial_analysis": 1,
            }).limit(2))
            if len(rows) != 1:
                raise ValueError("expected exactly one matching flight")
            document = rows[0]
            proposed, guard = plan(document)
            if proposed is None:
                print("CURRENT: spatial_analysis already matches source and method")
                return 0
            print(json_util.dumps(proposed, indent=2))
            if not args.apply:
                print("PREVIEW: no database writes")
                return 0
            result = col.update_one(
                {**identity, "_id": document["_id"],
                 "flight_polygon": document["flight_polygon"],
                 "spatial_analysis": guard},
                {"$set": {"spatial_analysis": proposed}},
                upsert=False,
            )
            if not result.acknowledged or result.matched_count != 1 or result.modified_count != 1:
                raise RuntimeError("flight or metadata changed; no confirmed write")
            print("UPDATED: spatial_analysis")
            return 0
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        # Database errors may contain connection details; do not echo them.
        print(f"ERROR: {type(exc).__name__}; check configuration and connectivity",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
