"""Read-only, bounded discovery of Atlas RGB publication work.

Only completed, registered processing attempts without a published descriptor
are candidates. Existing claims are never automatically resubmitted.
"""
import argparse
import json
import os
from pathlib import Path
from uuid import UUID

import certifi
from pymongo import MongoClient

from register_orthophoto_publication import COLLECTION, DATABASE, INDICES, SOURCE
from submit_atlas_publication import JOB, canonical, inspect

SCAN_LIMIT = 100
SUBMISSION_LIMIT = 4


def eligible_query():
    return {
        "status": "processed",
        "stages.odm.state": "succeeded",
        "stages.ortho_intel.state": "succeeded",
        "artifacts.orthophoto": SOURCE,
        **{f"artifacts.vegetation_indices.{key}": path
           for key, path in INDICES.items()},
        "publication.products.orthophoto": {"$exists": False},
        "$or": [{"publication": {"$exists": False}},
                {"publication.state": "pending"}],
    }


def classify(collection, root, row):
    org = row["organization_id"]
    flight = row["flight_id"]
    job = row["processing"]["slurm_job_id"]
    if not isinstance(job, str) or not JOB.fullmatch(job):
        raise ValueError("Invalid ODM job identity")
    if row["artifacts"]["vegetation_indices"] != INDICES:
        raise ValueError("Unexpected RGB artifact mapping")
    if collection.count_documents({"organization_id": org, "flight_id": flight},
                                  limit=2, maxTimeMS=10000) != 1:
        raise ValueError("Expected exactly one flight record")
    publication = row.get("publication", {})
    if not isinstance(publication, dict) or (
            publication.get("slurm_job_id") not in (None, job)):
        raise ValueError("Publication attempt mismatch")
    products = publication.get("products", {})
    if not isinstance(products, dict) or "orthophoto" in products:
        raise ValueError("Unexpected existing publication descriptor")
    folder = inspect(root, org, flight, job)
    attempt = folder / "publication-jobs" / f"odm-{job}"
    if attempt.resolve() != attempt:
        raise ValueError("Noncanonical publication claim")
    identity = {"organization_id": org, "flight_id": flight, "odm_job_id": job}
    if attempt.exists():
        canonical(attempt, directory=True)
        receipt = attempt / "submitted.json"
        if not receipt.exists() and not receipt.is_symlink():
            return dict(identity, state="uncertain")
        submitted = json.loads(canonical(receipt).read_text())
        if any(submitted.get(key) != value for key, value in identity.items()):
            raise ValueError("Publication submission receipt identity mismatch")
        worker = submitted.get("publication_job_id")
        if not isinstance(worker, str) or not JOB.fullmatch(worker):
            raise ValueError("Invalid publication job identity")
        return dict(identity, state="claimed", publication_job_id=worker)
    for rel in (SOURCE, *INDICES.values()):
        if canonical(folder / rel).stat().st_size <= 0:
            raise ValueError("Required RGB artifact is empty")
    return dict(identity, state="eligible")


def discover(collection, root, *, scan_limit=SCAN_LIMIT,
             submission_limit=SUBMISSION_LIMIT, flight_ids=None):
    root = canonical(root, directory=True)
    if not 1 <= submission_limit <= scan_limit <= SCAN_LIMIT:
        raise ValueError("Invalid discovery limits")
    projection = {"organization_id": 1, "flight_id": 1, "processing.slurm_job_id": 1,
                  "artifacts": 1, "publication": 1}
    query = eligible_query()
    if flight_ids is not None:
        if not flight_ids or any(str(UUID(value)) != value for value in flight_ids):
            raise ValueError("Invalid discovery flight scope")
        query["flight_id"] = {"$in": list(flight_ids)}
    rows = list(collection.find(query, projection)
                .sort("_id", 1).limit(scan_limit + 1).max_time_ms(10000))
    candidates, observations = [], []
    for row in rows[:scan_limit]:
        try:
            item = classify(collection, root, row)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            item = {"organization_id": row.get("organization_id"),
                    "flight_id": row.get("flight_id"),
                    "state": "review-required", "reason": str(exc)}
        if item["state"] == "eligible":
            if len(candidates) < submission_limit:
                candidates.append({key: value for key, value in item.items()
                                   if key != "state"})
            else:
                item["state"] = "deferred"
        observations.append(item)
    return {"mode": "plan", "candidates": candidates, "observations": observations,
            "scanned": min(len(rows), scan_limit),
            "scan_limit_reached": len(rows) > scan_limit,
            "mongodb_unchanged": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--submission-limit", type=int, default=SUBMISSION_LIMIT)
    parser.add_argument("--flight-id", action="append")
    args = parser.parse_args()
    if (os.environ.get("DPU_MONGODB_DATABASE") != DATABASE or
            os.environ.get("DPU_MONGODB_COLLECTION") != COLLECTION):
        parser.error("Refusing access outside the Atlas sandbox")
    with MongoClient(os.environ["DPU_MONGODB_CONNECTION_STRING"], tls=True,
                     tlsCAFile=certifi.where(), serverSelectionTimeoutMS=10000) as client:
        print(json.dumps(discover(client[DATABASE][COLLECTION], args.data_root,
                                  submission_limit=args.submission_limit,
                                  flight_ids=args.flight_id), indent=2))


if __name__ == "__main__":
    main()
