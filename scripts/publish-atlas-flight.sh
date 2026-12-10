#!/bin/bash -l
# Dedicated Atlas sandbox publication worker. Invoked only through Slurm.
set +x
set -euo pipefail
umask 027

[[ $# -eq 9 ]] || { echo "Expected publication attempt arguments" >&2; exit 2; }
data_root="$1"
repo="$2"
sif="$3"
sif_hash="$4"
revision="$5"
org="$6"
flight="$7"
odm_job="$8"
attempt="$9"

[[ $(hostname -s) == atlas-devel-* && ${SLURM_JOB_ID:-} =~ ^[0-9]+$ ]] || {
    echo "Publication requires an Atlas development Slurm allocation" >&2
    exit 2
}
[[ "$org" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
   "$flight" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
   "$odm_job" =~ ^[0-9]+$ && "$revision" =~ ^[0-9a-f]{40}$ &&
   "$sif_hash" =~ ^[0-9a-f]{64}$ ]] || exit 2

expected="$data_root/site-id/$org/flights/$flight/publication-jobs/odm-$odm_job"
[[ "$attempt" == "$expected" && "$(realpath -e "$attempt")" == "$attempt" &&
   -f "$attempt/submitting.json" && ! -L "$attempt/submitting.json" ]] || exit 2

# Serialize duplicate manual launches and refuse to replace completion receipts.
exec 9>"$attempt/.worker.lock"
flock -n 9 || { echo "Publication worker already active" >&2; exit 1; }
completion="$attempt/completed-$SLURM_JOB_ID.json"
[[ ! -e "$completion" && ! -L "$completion" ]] || exit 2

# Jobs queued against a changed checkout must fail closed.
[[ "$(git -C "$repo" rev-parse HEAD)" == "$revision" ]] || exit 2
git -C "$repo" diff --exit-code HEAD -- scripts/publish-atlas-flight.sh \
    scripts/orthophoto_publication.py scripts/register_orthophoto_publication.py

printf '%s  %s\n' "$sif_hash" "$sif" | sha256sum -c -
module load apptainer/1.4.3
source "$HOME/.config/drone-pilot-upload/atlas-sandbox/secrets.env"
export APPTAINERENV_DPU_MONGODB_CONNECTION_STRING="$DPU_MONGODB_CONNECTION_STRING"
export APPTAINERENV_DPU_MONGODB_DATABASE=drone-pilot-atlas-sandbox
export APPTAINERENV_DPU_MONGODB_COLLECTION=flight-information
unset DPU_MONGODB_CONNECTION_STRING

tmp=$(mktemp "$attempt/.result-XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
cd "$repo"
apptainer exec --cleanenv --bind /project:/project "$sif" python \
    scripts/register_orthophoto_publication.py \
    --data-root "$data_root" --organization-id "$org" \
    --flight-id "$flight" --job-id "$odm_job" --apply > "$tmp"
unset APPTAINERENV_DPU_MONGODB_CONNECTION_STRING

# A successful DB registration may precede receipt creation. If interrupted
# there, the claim remains and an operator can reconcile without regenerating.
python3 - "$tmp" "$completion" "$org" "$flight" "$odm_job" "$SLURM_JOB_ID" "$revision" "$sif_hash" <<'PY'
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "scripts"))
from submit_atlas_publication import write_once

raw, destination, org, flight, odm_job, worker_job, revision, sif_hash = sys.argv[1:]
result = json.loads(Path(raw).read_text())
if (result.get("flight_id") != flight or result.get("slurm_job_id") != odm_job or
        result.get("mode") not in ("registered", "current", "verified-current")):
    raise ValueError("Unexpected publication result")
write_once(Path(destination), {
    "schema_version": 1, "organization_id": org, "flight_id": flight,
    "odm_job_id": odm_job, "publication_job_id": worker_job,
    "repository_revision": revision, "sif_sha256": sif_hash,
    "completed_at": datetime.now(timezone.utc).isoformat(), "result": result,
})
PY
cat "$completion"
