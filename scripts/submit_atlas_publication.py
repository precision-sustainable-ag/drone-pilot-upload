"""Submit one attempt-scoped Atlas publication job.

No automatic retry after uncertain submission or worker failure. A subsequent
coordinator can discover eligible attempts and call this same submitter.
Dry run does not write receipts or submit to Slurm.
"""
import argparse
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

JOB = re.compile(r"[0-9]+")
HASH = re.compile(r"[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")


def canonical(path, *, directory=False):
    path = Path(path).absolute()
    if path.resolve(strict=True) != path or not (
            path.is_dir() if directory else path.is_file()):
        raise ValueError(f"Noncanonical path: {path}")
    return path


def write_once(path, payload):
    """Durably publish a JSON receipt without replacing an existing one."""
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent,
                                         prefix=".receipt-", delete=False) as stream:
            temp = Path(stream.name)
            json.dump(payload, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def inspect(root, org, flight, odm_job):
    if str(UUID(org)) != org or str(UUID(flight)) != flight or not JOB.fullmatch(odm_job):
        raise ValueError("Invalid processing identity")
    folder = canonical(root / "site-id" / org / "flights" / flight, directory=True)
    for name in ("odm-submission.submitted.json", "odm-slurm-accounting.json"):
        receipt = json.loads(canonical(folder / name).read_text())
        if (receipt.get("organization_id"), receipt.get("flight_id"),
                str(receipt.get("slurm_job_id"))) != (org, flight, odm_job):
            raise ValueError("ODM receipt identity mismatch")
        if name == "odm-slurm-accounting.json" and (
                receipt.get("state"), receipt.get("exit_code")) != ("COMPLETED", "0:0"):
            raise ValueError("ODM has not completed successfully")
    return folder


def submit(root, repo, sif, sif_hash, revision, org, flight, odm_job, *,
           apply=False):
    root, repo = canonical(root, directory=True), canonical(repo, directory=True)
    sif = canonical(sif)
    if not HASH.fullmatch(sif_hash) or not REVISION.fullmatch(revision):
        raise ValueError("Expected exact SIF SHA-256 and repository commit")
    folder = inspect(root, org, flight, odm_job)
    worker = canonical(repo / "scripts" / "publish-atlas-flight.sh")
    attempt = folder / "publication-jobs" / f"odm-{odm_job}"
    if attempt.resolve() != attempt:
        raise ValueError("Noncanonical publication job directory")
    if attempt.exists():
        canonical(attempt, directory=True)
        # Directory itself is a durable claim, even if writing intent failed.
        state = "submitted" if (attempt / "submitted.json").is_file() else "uncertain"
        return {"mode": "already-claimed", "state": state, "directory": str(attempt)}
    command = ["sbatch", "--parsable", "--account=dash_drone",
               "--partition=development", "--nodes=1", "--ntasks=1",
               "--cpus-per-task=2", "--mem=16G", "--time=00:30:00",
               "--no-requeue", "--export=NONE",
               f"--job-name=dpu-pub-{flight}", f"--chdir={folder}",
               f"--output={attempt}/slurm-%j.out", f"--error={attempt}/slurm-%j.err",
               str(worker), str(root), str(repo), str(sif), sif_hash, revision,
               org, flight, odm_job, str(attempt)]
    intent = {"schema_version": 1, "organization_id": org, "flight_id": flight,
              "odm_job_id": odm_job, "repository_revision": revision,
              "sif_sha256": sif_hash, "command": command}
    if not apply:
        return dict(intent, mode="plan", directory=str(attempt))
    # Refuse to submit from an unexpectedly changed checkout.
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                   text=True).strip()
    if head != revision:
        raise ValueError("Publication checkout revision changed")
    subprocess.run(["git", "-C", str(repo), "diff", "--exit-code", "HEAD", "--",
                    "scripts/publish-atlas-flight.sh", "scripts/orthophoto_publication.py",
                    "scripts/register_orthophoto_publication.py"], check=True)
    attempt.parent.mkdir(exist_ok=True)
    canonical(attempt.parent, directory=True)
    # Atomic mkdir prevents competing submitters from claiming this attempt.
    try:
        attempt.mkdir()
    except FileExistsError:
        return {"mode": "already-claimed", "state": "concurrent",
                "directory": str(attempt)}
    fd = os.open(attempt.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    write_once(attempt / "submitting.json", dict(
        intent, requested_at=datetime.now(timezone.utc).isoformat()))
    # No credentials in command arguments, receipts or exported job environment.
    env = {key: value for key, value in os.environ.items()
           if "MONGODB" not in key.upper() and key != "DPU_SECRETS_FILE"
           and not key.startswith("SBATCH_")}
    result = subprocess.run(command, env=env, capture_output=True, text=True,
                            timeout=60, check=False)
    match = re.fullmatch(r"([0-9]+)(?:;[A-Za-z0-9_.-]+)?", result.stdout.strip())
    if result.returncode != 0 or match is None:
        raise RuntimeError("Submission outcome requires review; claim retained")
    receipt = dict(intent, publication_job_id=match.group(1),
                   submitted_at=datetime.now(timezone.utc).isoformat())
    write_once(attempt / "submitted.json", receipt)
    return dict(receipt, mode="submitted", directory=str(attempt))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data-root", "repo", "sif"):
        parser.add_argument("--" + key, required=True, type=Path)
    for key in ("sif-sha256", "revision", "organization-id", "flight-id", "odm-job-id"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(submit(args.data_root, args.repo, args.sif, args.sif_sha256,
                            args.revision, args.organization_id, args.flight_id,
                            args.odm_job_id, apply=args.apply), indent=2))


if __name__ == "__main__":
    main()
