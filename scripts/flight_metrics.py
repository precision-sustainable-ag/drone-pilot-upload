"""Durable, per-job completion observations and a rotating JSONL projection."""
import argparse
import fcntl
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

RECEIPT = "odm-submission.submitted.json"
ACCOUNTING = "odm-slurm-accounting.json"
STAGES = ("indices", "previews", "mongodb")
PRODUCTS = (
    "odm/code/odm_orthophoto/odm_orthophoto.tif",
    "odm/veg_indices/vari_image.tif", "odm/veg_indices/gli_image.tif",
    "previews/orthophoto.png", "previews/vari.png", "previews/gli.png",
)
ARCHIVE_RE = re.compile(r"flight-metrics\.(\d{4}-\d{2}-\d{2})\.jsonl")


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Metrics timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def seconds(start, end, signed=False):
    if not start or not end:
        return None
    delta = (timestamp(end) - timestamp(start)).total_seconds()
    return round(delta, 3) if signed or delta >= 0 else None


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def durable_once(path, value):
    """Atomically publish an immutable record; never overwrite first evidence."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(value, handle, sort_keys=True, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def eligible(folder, cluster):
    receipt = read(folder / RECEIPT)
    # Do not retrospectively claim timestamps for earlier completed jobs.
    if receipt.get("flight_metrics_version") != 1:
        return None
    if receipt.get("metrics_cluster") != cluster:
        return None
    job = str(receipt.get("slurm_job_id", ""))
    if (not job.isdigit() or receipt.get("flight_id") != folder.name
            or receipt.get("organization_id") != folder.parent.parent.name):
        raise ValueError("Metrics submission identity mismatch")
    snapshot = folder / ACCOUNTING
    if not snapshot.is_file():
        return None
    status = read(snapshot)
    if any(str(status.get(k)) != str(receipt.get(k))
           for k in ("flight_id", "organization_id", "slurm_job_id")):
        raise ValueError("Metrics accounting identity mismatch")
    if status.get("state") != "COMPLETED" or status.get("exit_code") != "0:0":
        return None
    return receipt, status, job


def stage_path(folder, job, stage):
    return folder / ("flight-metrics." + job + "." + stage + ".json")


def observe_stage(folder, cluster, stage, source):
    """Called only after successful stage verification; metrics cannot fail a flight."""
    try:
        if stage not in STAGES:
            raise ValueError("Unknown metrics stage")
        evidence = eligible(folder, cluster)
        if evidence is None:
            return
        _, _, job = evidence
        durable_once(stage_path(folder, job, stage),
                     {"at": now().isoformat(), "source": source})
    except Exception as exc:
        print(f"METRICS WARNING: {folder.name} {stage}: {exc}",
              file=sys.stderr, flush=True)


def memory_bytes(value):
    match = re.fullmatch(r"(\d+)([KMGT])", value or "", flags=re.IGNORECASE)
    if not match:
        return None
    return int(match[1]) * 1024 ** ("KMGT".index(match[2].upper()) + 1)


def make_record(folder, cluster, receipt, status, job):
    paths = [stage_path(folder, job, s) for s in STAGES]
    if not all(p.is_file() for p in paths):
        return None
    if not all((folder / p).is_file() and (folder / p).stat().st_size > 0
               for p in PRODUCTS):
        return None
    stages = dict(zip(STAGES, map(read, paths)))
    ready = max(timestamp(s["at"]) for s in stages.values()).isoformat()
    selection = receipt.get("queue_aware_selection") or {}
    selected = next((a for a in selection.get("alternatives", [])
                     if a.get("name") == selection.get("selected")), {})
    resources = receipt.get("requested_resources") or {}
    inventory = receipt.get("image_inventory") or {}
    provenance = receipt.get("processing_provenance") or {}
    submitted = status.get("submitted_at")
    started, ended = status.get("started_at"), status.get("ended_at")
    upload_queued = receipt.get("upload_queued_at")
    predicted = selected.get("estimated_completion")
    return {
        "schema_version": 1, "event": "flight.completed",
        "record_id": f"{cluster}:{receipt['organization_id']}:{folder.name}:{job}",
        "cluster": cluster, "organization_id": receipt["organization_id"],
        "flight_id": folder.name, "slurm_job_id": job,
        "image_count": inventory.get("image_count"),
        "total_image_bytes": inventory.get("total_image_bytes"),
        "resource_profile": (receipt.get("resource_profile") or {}).get("name"),
        "selected_resource": selection.get("selected"),
        "partition": status.get("partition") or receipt.get("partition"),
        "gres": receipt.get("gres"),
        "requested_cpus": resources.get("cpus_per_task"),
        "allocated_cpus": status.get("allocated_cpus"),
        "requested_memory_bytes": memory_bytes(resources.get("memory")),
        "requested_memory": status.get("requested_memory"),
        "requested_walltime": resources.get("walltime"),
        "max_rss_by_step": status.get("max_rss_by_step"),
        "git_commit": provenance.get("git_commit"),
        "working_tree": provenance.get("working_tree"),
        "odm_image_version_hint": (provenance.get("odm_image") or {}).get("version_hint"),
        "job_script_sha256": provenance.get("job_script_sha256"),
        "upload_finalized_at": None,
        "upload_queued_at": upload_queued,
        "upload_queued_source": "registration marker mtime" if upload_queued else None,
        "odm_requested_at": receipt.get("created_at"),
        "submission_receipt_at": receipt.get("submitted_at"),
        "job_submitted_at": submitted, "job_started_at": started,
        "job_finished_at": ended,
        "indices_verified_at": stages["indices"]["at"],
        "previews_verified_at": stages["previews"]["at"],
        "mongodb_verified_at": stages["mongodb"]["at"],
        "stage_sources": {k: v["source"] for k, v in stages.items()},
        "results_ready_at": ready,
        "prediction_model": selection.get("model"),
        "predicted_start_at": selected.get("estimated_start"),
        "predicted_completion_at": predicted,
        "predicted_runtime_minutes": selected.get("estimated_runtime_minutes"),
        "queue_seconds": seconds(submitted, started),
        "job_elapsed_seconds": seconds(started, ended),
        "post_job_elapsed_seconds": seconds(ended, ready),
        "submission_to_ready_seconds": seconds(submitted, ready),
        "upload_queue_to_ready_seconds": seconds(upload_queued, ready),
        "end_to_end_seconds": None,
        "prediction_error_seconds": seconds(predicted, ready, signed=True),
    }


def repair_tail(path):
    """Discard only an incomplete final line left by an interrupted append."""
    if not path.exists():
        return
    with path.open("r+b") as handle:
        content = handle.read()
        if content and not content.endswith(b"\n"):
            handle.truncate(content.rfind(b"\n") + 1)
            handle.flush()
            os.fsync(handle.fileno())


def rotate(log_dir, today):
    active = log_dir / "flight-metrics.jsonl"
    # Capture the original day before a crash-tail repair can change mtime.
    date = (datetime.fromtimestamp(active.stat().st_mtime, timezone.utc).date()
            if active.exists() else today)
    repair_tail(active)
    if active.exists() and active.stat().st_size:
        if date < today:
            archive = log_dir / f"flight-metrics.{date.isoformat()}.jsonl"
            if archive.exists():
                raise ValueError(f"Metrics archive already exists: {archive.name}")
            active.rename(archive)
    cutoff = today - timedelta(days=29)
    for archive in log_dir.glob("flight-metrics.*.jsonl"):
        match = ARCHIVE_RE.fullmatch(archive.name)
        if match and datetime.strptime(match[1], "%Y-%m-%d").date() < cutoff:
            archive.unlink()
    return active, cutoff


def published_ids(log_dir, active):
    ids = set()
    for path in [active, *sorted(log_dir.glob("flight-metrics.*.jsonl"))]:
        if not path.is_file():
            continue
        if path != active and not ARCHIVE_RE.fullmatch(path.name):
            continue
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                ids.add(json.loads(line)["record_id"])
    return ids


def export(root, cluster, clock=None):
    """Project immutable receipts once; coordinator and metrics locks serialize writers."""
    log_dir = root / "logs" / f"{cluster}-sandbox" / "coordinator"
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / ".flight-metrics.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        today = (clock or now()).date()
        active, cutoff = rotate(log_dir, today)
        ids = None
        emitted = 0
        for path in sorted((root / "site-id").glob(f"*/flights/*/{RECEIPT}")):
            folder = path.parent
            evidence = eligible(folder, cluster)
            if evidence is None:
                continue
            receipt, status, job = evidence
            durable = stage_path(folder, job, "complete")
            published = stage_path(folder, job, "published")
            if published.exists():
                continue
            if not durable.exists():
                record = make_record(folder, cluster, receipt, status, job)
                if record is None:
                    continue
                durable_once(durable, record)
            record = read(durable)
            if timestamp(record["results_ready_at"]).date() < cutoff:
                # Expired unpublished history remains durable, not reintroduced.
                continue
            if ids is None:
                ids = published_ids(log_dir, active)
            if record["record_id"] not in ids:
                with active.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, sort_keys=True, allow_nan=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                ids.add(record["record_id"])
                emitted += 1
            # Recovery after append but before marker creation finds the same ID.
            durable_once(published, {"record_id": record["record_id"]})
        return emitted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--sandbox", choices=("atlas", "ceres"), required=True)
    args = parser.parse_args()
    root = args.data_root.resolve(strict=True)
    if not (root / "site-id").is_dir():
        parser.error("Flight storage unavailable")
    try:
        print(f"Flight metrics: {export(root, args.sandbox)} new records", flush=True)
    except Exception as exc:
        print(f"METRICS ERROR: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
