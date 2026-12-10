"""Register a verified RGB publication for one completed Atlas sandbox flight.

Dry run reads metadata and raster headers only (plus source digest).
Apply revalidates the COG before atomically registering readiness in MongoDB.
No ODM submission, source modification, or production database access.
"""
import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import certifi
import rasterio
from pymongo import MongoClient

from orthophoto_publication import (SOURCE, check_source, digest, prepare,
                                    safe_file, signature, validate)

DATABASE = "drone-pilot-atlas-sandbox"
COLLECTION = "flight-information"
INDICES = {"gli": "odm/veg_indices/gli_image.tif",
           "vari": "odm/veg_indices/vari_image.tif"}
PRODUCT_FIELD = "publication.products.orthophoto"


def identity(data_root, org, flight, job):
    if str(UUID(org)) != org or str(UUID(flight)) != flight or not job.isdigit():
        raise ValueError("Noncanonical flight identity")
    root = Path(data_root).resolve(strict=True) / "site-id" / org / "flights" / flight
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("Noncanonical flight directory")
    for name in ("odm-submission.submitted.json", "odm-slurm-accounting.json"):
        receipt = json.loads(safe_file(root / name).read_text())
        if (receipt.get("organization_id"), receipt.get("flight_id"),
                str(receipt.get("slurm_job_id"))) != (org, flight, job):
            raise ValueError("Processing receipt identity mismatch")
        if name == "odm-slurm-accounting.json" and (
                receipt.get("state"), receipt.get("exit_code")) != ("COMPLETED", "0:0"):
            raise ValueError("ODM has not completed successfully")
    query = {"organization_id": org, "flight_id": flight, "status": "processed",
             "processing.slurm_job_id": job, "stages.odm.state": "succeeded",
             "stages.ortho_intel.state": "succeeded",
             "artifacts.orthophoto": SOURCE,
             **{f"artifacts.vegetation_indices.{key}": path
                for key, path in INDICES.items()}}
    return root, query


def aligned_paths(root):
    paths = {key: safe_file(root / value) for key, value in
             {"orthophoto": SOURCE, **INDICES}.items()}
    with rasterio.open(paths["orthophoto"]) as src:
        check_source(src)
        for key in INDICES:
            with rasterio.open(paths[key]) as ds:
                if (ds.count != 1 or ds.dtypes != ("float32",) or
                        ds.crs != src.crs or ds.transform != src.transform or
                        ds.shape != src.shape or len(ds.files) != 1):
                    raise ValueError("RGB index raster alignment or format mismatch")
    return paths


def fingerprints(paths):
    """Cheap change detection, not a substitute for content hashing."""
    result = {}
    for key, path in paths.items():
        _, _, size, mtime, ctime = signature(safe_file(path))
        result[key] = {"size_bytes": size, "mtime_ns": str(mtime),
                       "ctime_ns": str(ctime)}
    return result


def current_publication(collection, root, query, row, publication, indices, *,
                        apply, adopt_legacy=False):
    """Never replace a published raster or reset existing publication dates."""
    product = publication["products"]["orthophoto"]
    # Explicitly accept only the original descriptor-only envelope. A partial
    # or inconsistent readiness record is not a legacy record.
    legacy = (set(publication) == {"products"} and
              set(publication["products"]) == {"orthophoto"})
    if legacy and not adopt_legacy:
        raise ValueError("Legacy publication requires --adopt-legacy")
    if (not legacy and (publication.get("schema_version") != 1 or
            publication.get("state") != "ready" or
            publication.get("slurm_job_id") != query["processing.slurm_job_id"] or
            not isinstance(publication.get("ready_at"), datetime))):
        raise ValueError("Existing publication state requires explicit reconciliation")
    if (not isinstance(product, dict) or product.get("schema_version") != 1 or
            product.get("policy_version") != 1 or product.get("format") != "cog" or
            not isinstance(product.get("validated_at"), datetime) or
            not isinstance(product.get("published_at"), datetime)):
        raise ValueError("Existing publication state requires explicit reconciliation")
    source = product.get("source")
    if (not isinstance(source, dict) or source.get("relative_path") != SOURCE or
            not re.fullmatch(r"[0-9a-f]{64}", str(source.get("sha256", ""))) or
            not re.fullmatch(r"[0-9a-f]{64}", str(product.get("sha256", "")))):
        raise ValueError("Invalid published raster identity")
    expected = f"publication/orthophoto/v1/{source['sha256']}/odm_orthophoto_cog.tif"
    if product.get("relative_path") != expected:
        raise ValueError("Invalid published raster path")
    paths = aligned_paths(root)
    paths["cog"] = safe_file(root / expected)
    before = fingerprints(paths)
    if (before["cog"]["size_bytes"] != product.get("size_bytes") or
            any((not legacy or key in source) and
                before["orthophoto"][key] != source.get(key)
                for key in ("size_bytes", "mtime_ns"))):
        raise ValueError("Published raster size or source timestamp changed")
    recorded = publication.get("validation_signatures")
    result = {"flight_id": query["flight_id"],
              "slurm_job_id": query["processing.slurm_job_id"],
              "product": product}
    if recorded is not None:
        if recorded != before:
            raise ValueError("Published artifact signature changed; explicit review required")
        if fingerprints(paths) != before:
            raise ValueError("Published artifacts changed during inspection")
        return dict(result, mode="current", mongodb_unchanged=True,
                    verification="file signatures and raster headers")
    if not apply:
        return dict(result, mode="plan-adopt-legacy" if legacy else
                    "plan-validate-current", mongodb_unchanged=True)
    # Upgrade an existing ready record only after rechecking native pixels,
    # masks, both raster digests and spatial metadata. Preserve dates.
    with rasterio.Env(GDAL_CACHEMAX=128 * 1024 * 1024, GDAL_NUM_THREADS="2"):
        spatial = validate(paths["orthophoto"], paths["cog"])
    if (digest(paths["orthophoto"]) != source["sha256"] or
            digest(paths["cog"]) != product["sha256"] or
            ((not legacy or "spatial" in product) and
             spatial != product.get("spatial")) or fingerprints(paths) != before):
        raise ValueError("Existing published raster failed revalidation")
    guard = dict(query, _id=row["_id"], publication=publication)
    guard["artifacts.vegetation_indices"] = indices
    fields = {"publication.validation_signatures": before}
    if legacy:
        # Preserve original validation/publication dates and hashes. Readiness
        # is established under the new contract now, not retroactively.
        fields.update({
            "publication.schema_version": 1,
            "publication.state": "ready",
            "publication.slurm_job_id": query["processing.slurm_job_id"],
            "publication.ready_at": datetime.now(timezone.utc),
            f"{PRODUCT_FIELD}.source.size_bytes": before["orthophoto"]["size_bytes"],
            f"{PRODUCT_FIELD}.source.mtime_ns": before["orthophoto"]["mtime_ns"],
            f"{PRODUCT_FIELD}.spatial": spatial,
        })
    if fingerprints(paths) != before:
        raise ValueError("Published artifacts changed before registration")
    update = collection.update_one(guard, {"$set": fields})
    if not update.acknowledged or update.matched_count != 1:
        raise RuntimeError("Publication signature registration did not match flight")
    if legacy:
        result["product"] = dict(product, source=dict(source,
            size_bytes=before["orthophoto"]["size_bytes"],
            mtime_ns=before["orthophoto"]["mtime_ns"]), spatial=spatial)
        result["ready_at"] = fields["publication.ready_at"]
    return dict(result, mode="adopted-legacy" if legacy else "verified-current",
                mongodb_unchanged=False,
                verification="native pixels, masks, hashes and raster headers")


def register(collection, root, query, *, apply=False, adopt_legacy=False):
    rows = list(collection.find(query).limit(2))
    if len(rows) != 1:
        raise ValueError("Expected exactly one eligible MongoDB flight")
    row = rows[0]
    # BSON document equality is order-sensitive; Python dict equality is not.
    # Retain the exact RGB artifact contract independently of stored key order.
    indices = row.get("artifacts", {}).get("vegetation_indices")
    if indices != INDICES:
        raise ValueError("Unexpected RGB index artifact mapping")
    publication = row.get("publication", {})
    if not isinstance(publication, dict):
        raise ValueError("Invalid existing publication metadata")
    products = publication.get("products", {})
    if not isinstance(products, dict):
        raise ValueError("Invalid existing publication products")
    existing = products.get("orthophoto")
    if existing is not None:
        return current_publication(collection, root, query, row, publication,
                                   indices, apply=apply, adopt_legacy=adopt_legacy)
    if adopt_legacy:
        raise ValueError("Legacy adoption requires an existing orthophoto descriptor")
    if "orthophoto" in products:
        raise ValueError("Unexpected null publication descriptor")
    if publication.get("state") not in (None, "pending") or (
            publication.get("slurm_job_id") not in (None, query["processing.slurm_job_id"])):
        raise ValueError("Existing publication state requires reconciliation")
    paths = aligned_paths(root)
    before = {key: signature(path) for key, path in paths.items()}
    product = prepare(root, apply=apply)
    if before != {key: signature(path) for key, path in paths.items()}:
        raise ValueError("Scientific source changed during publication")
    if not apply:
        return {"mode": "plan", "flight_id": query["flight_id"],
                "slurm_job_id": query["processing.slurm_job_id"],
                "indices_aligned": True, "cog": product, "mongodb_unchanged": True}
    product["validated_at"] = datetime.fromisoformat(product["validated_at"])
    product["published_at"] = datetime.now(timezone.utc)
    target = safe_file(root / product["relative_path"])
    if target.stat().st_size != product["size_bytes"]:
        raise ValueError("COG changed after validation")
    # Capture cheap fingerprints for repeat reconciliation. Native index
    # values are not hashed here; their headers/alignment were checked.
    checks = fingerprints(dict(paths, cog=target))
    if before != {key: signature(path) for key, path in paths.items()}:
        raise ValueError("Scientific source changed before registration")
    # Match the same attempt and exact prior publication state. Never upsert.
    guard = dict(query, _id=row["_id"])
    # Use the actual stored order for this compare-and-set condition.
    guard["artifacts.vegetation_indices"] = indices
    guard["publication"] = (publication if "publication" in row
                            else {"$exists": False})
    result = collection.update_one(guard, {"$set": {
        PRODUCT_FIELD: product,
        "publication.schema_version": 1,
        "publication.state": "ready",
        "publication.slurm_job_id": query["processing.slurm_job_id"],
        "publication.ready_at": product["published_at"],
        "publication.validation_signatures": checks,
    }})
    if not result.acknowledged or result.matched_count != 1:
        raise RuntimeError("Publication registration did not match the verified flight")
    return {"mode": "registered", "flight_id": query["flight_id"],
            "slurm_job_id": query["processing.slurm_job_id"], "product": product}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True)
    parser.add_argument("--organization-id", required=True)
    parser.add_argument("--flight-id", required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--adopt-legacy", action="store_true",
                        help="Explicitly upgrade a verified descriptor-only publication")
    args = parser.parse_args()
    if (os.environ.get("DPU_MONGODB_DATABASE") != DATABASE or
            os.environ.get("DPU_MONGODB_COLLECTION") != COLLECTION):
        parser.error("Refusing access outside the Atlas sandbox")
    root, query = identity(args.data_root, args.organization_id, args.flight_id, args.job_id)
    with MongoClient(os.environ["DPU_MONGODB_CONNECTION_STRING"], tls=True,
                     tlsCAFile=certifi.where(), serverSelectionTimeoutMS=10000) as client:
        result = register(client[DATABASE][COLLECTION], root, query,
                          apply=args.apply, adopt_legacy=args.adopt_legacy)
    print(json.dumps(result, default=str, indent=2))


if __name__ == "__main__":
    main()
