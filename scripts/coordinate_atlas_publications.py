"""Atlas coordinator publication phase, disabled without explicit local policy.

MongoDB credentials remain in the discovery child process. Scheduling is
host-side, uses durable claims, and never waits for publication workers.
"""
import argparse
import json
import os
import socket
import subprocess
from pathlib import Path
from uuid import UUID

from submit_atlas_publication import HASH, JOB, canonical, submit

DEFAULT_POLICY = Path.home() / ".config/drone-pilot-upload/atlas-sandbox/publication-policy.json"

# The child gets credentials from the usual local secret file, not argv.
DISCOVERY = r"""
set +x
set -e
module load apptainer/1.4.3
source "$HOME/.config/drone-pilot-upload/atlas-sandbox/secrets.env"
export APPTAINERENV_DPU_MONGODB_CONNECTION_STRING="${DPU_MONGODB_CONNECTION_STRING:?missing MongoDB credential}"
export APPTAINERENV_DPU_MONGODB_DATABASE=drone-pilot-atlas-sandbox
export APPTAINERENV_DPU_MONGODB_COLLECTION=flight-information
unset DPU_MONGODB_CONNECTION_STRING
sif="$1"
shift
exec apptainer exec --cleanenv --bind /project:/project "$sif" python "$@"
"""


def load_policy(path):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return None
    obj = json.loads(canonical(path).read_text())
    if not isinstance(obj, dict) or type(obj.get("enabled")) is not bool:
        raise ValueError("Publication policy must explicitly specify enabled")
    if not obj["enabled"]:
        return None
    if set(obj) != {"enabled", "sif", "sif_sha256", "flight_ids", "submission_limit"}:
        raise ValueError("Unexpected publication policy fields")
    ids = obj["flight_ids"]
    if ids != "all" and (
            not isinstance(ids, list) or not ids or len(ids) > 100 or
            any(not isinstance(value, str) or str(UUID(value)) != value for value in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Explicit flight UUID list or 'all' required")
    if type(obj["submission_limit"]) is not int or not 1 <= obj["submission_limit"] <= 4:
        raise ValueError("Publication submission limit must be 1 through 4")
    if not isinstance(obj["sif_sha256"], str) or not HASH.fullmatch(obj["sif_sha256"]):
        raise ValueError("Expected SIF SHA-256")
    if not isinstance(obj["sif"], str) or not Path(obj["sif"]).is_absolute():
        raise ValueError("Expected absolute SIF path")
    obj["sif"] = canonical(obj["sif"])
    return obj


def read_plan(root, repo, policy):
    command = ["bash", "-l", "-c", DISCOVERY, "publication-discovery",
               str(policy["sif"]), str(repo / "scripts/discover_atlas_publications.py"),
               "--data-root", str(root), "--submission-limit",
               str(policy["submission_limit"])]
    if policy["flight_ids"] != "all":
        for flight in policy["flight_ids"]:
            command.extend(("--flight-id", flight))
    # Keep the secret out of the host scheduler's environment.
    env = {key: value for key, value in os.environ.items()
           if "MONGODB" not in key.upper()}
    result = subprocess.run(command, env=env, capture_output=True, text=True,
                            timeout=180, check=False)
    if result.returncode:
        raise RuntimeError(f"Publication discovery failed (exit {result.returncode}); inspect runtime configuration")
    return json.loads(result.stdout)


ACTIVE_STATES = frozenset({
    "PENDING", "RUNNING", "CONFIGURING", "COMPLETING", "SUSPENDED",
    "RESIZING", "REQUEUED", "REQUEUE_FED", "REQUEUE_HOLD",
    "RESV_DEL_HOLD", "SIGNALING", "STAGE_OUT", "STOPPED",
})
FAILED_STATES = frozenset({
    "BOOT_FAIL", "CANCELLED", "DEADLINE", "FAILED", "NODE_FAIL",
    "OUT_OF_MEMORY", "PREEMPTED", "REVOKED", "TIMEOUT",
})


def observe_claims(observations):
    """Report Slurm state for unpublished claimed attempts without retrying."""
    claims = [item for item in observations if item["state"] == "claimed"]
    if not claims:
        return
    jobs = sorted({item["publication_job_id"] for item in claims})
    if any(not isinstance(job, str) or not JOB.fullmatch(job) for job in jobs):
        raise ValueError("Invalid claimed Slurm job identity")
    records = {}
    try:
        result = subprocess.run(
            ["sacct", "--allocations", "--noheader", "--parsable2",
             "--jobs=" + ",".join(jobs), "--format=JobIDRaw,State%40,ExitCode"],
            capture_output=True, text=True, timeout=30, check=True)
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            fields = line.split("|")
            if len(fields) != 3:
                raise ValueError("Unexpected Slurm accounting row")
            job, raw_state, exit_code = (field.strip() for field in fields)
            if job not in jobs:
                continue
            if job in records or not raw_state:
                raise ValueError("Ambiguous Slurm accounting")
            records[job] = (raw_state.split()[0], exit_code)
    except (OSError, ValueError, subprocess.SubprocessError):
        records = {}
    for item in claims:
        job = item["publication_job_id"]
        state, code = records.get(job, ("UNKNOWN", ""))
        item["slurm_state"] = state
        item["slurm_exit_code"] = code
        if state in ACTIVE_STATES:
            item["state"] = "active"
        elif state in FAILED_STATES or (state == "COMPLETED" and code != "0:0"):
            item["state"] = "failed"
        elif state == "COMPLETED":
            # Discovery happened before accounting. A just-completed worker
            # can become visible in MongoDB on the next coordinator pass.
            item["state"] = "completed-not-observed-ready"
        else:
            item["state"] = "accounting-unknown"


def coordinate(root, repo, policy_path, *, apply=False):
    policy = load_policy(policy_path)
    if policy is None:
        return {"mode": "disabled", "submissions": [], "errors": []}
    if not socket.gethostname().split(".")[0].startswith("atlas-devel-"):
        raise ValueError("Publication coordination requires Atlas development node")
    root, repo = canonical(root, directory=True), canonical(repo, directory=True)
    revision = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                       text=True).strip()
    plan = read_plan(root, repo, policy)
    candidates = plan["candidates"]
    if (plan.get("mode") != "plan" or plan.get("mongodb_unchanged") is not True or
            not isinstance(candidates, list) or len(candidates) > policy["submission_limit"]):
        raise ValueError("Invalid publication discovery result")
    # Validate the full scope before claiming any attempt.
    seen = set()
    for item in candidates:
        if set(item) != {"organization_id", "flight_id", "odm_job_id"}:
            raise ValueError("Invalid publication candidate fields")
        flight = item["flight_id"]
        if (policy["flight_ids"] != "all" and flight not in policy["flight_ids"]):
            raise ValueError("Publication candidate outside configured scope")
        key = (item["organization_id"], flight, item["odm_job_id"])
        if key in seen:
            raise ValueError("Duplicate publication candidate")
        seen.add(key)
    observe_claims(plan.get("observations", []))
    submissions, errors = [], []
    for item in candidates:
        try:
            submissions.append(submit(root, repo, policy["sif"], policy["sif_sha256"],
                                      revision, item["organization_id"], item["flight_id"],
                                      item["odm_job_id"], apply=apply))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            errors.append({"flight_id": item["flight_id"], "reason": type(exc).__name__})
    return {"mode": "apply" if apply else "plan", "discovery": plan,
            "submissions": submissions, "errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    result = coordinate(args.data_root, args.repo, args.policy, apply=args.apply)
    print(json.dumps(result, indent=2))
    review = any(item["state"] in (
        "uncertain", "review-required", "failed", "completed-not-observed-ready",
        "accounting-unknown") for item in result.get("discovery", {}).get("observations", []))
    return int(bool(result["errors"] or review or
                    result.get("discovery", {}).get("scan_limit_reached")))


if __name__ == "__main__":
    raise SystemExit(main())
