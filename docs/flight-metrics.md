# Flight performance metrics (Issue #38)

The five-minute coordinator schedule and existing operational log rotation
remain unchanged. New successful initial ODM attempts produce one JSON object
per line in logs/<atlas|ceres>-sandbox/coordinator/flight-metrics.jsonl.
No records are emitted on idle passes or for older uninstrumented submissions.
No SIF rebuild is required.

The active file is rotated on the next successful metrics invocation after
midnight UTC into flight-metrics.YYYY-MM-DD.jsonl (the UTC day of its last
append). Empty days have no archive. Retention is 30 UTC calendar dates
including today, uncompressed. Rotation and appends are serialized under
the coordinator and dedicated metrics locks. Do not modify these files
while a coordinator is running.

The authoritative records are immutable flight-metrics.<job>.{indices,
previews,mongodb,complete,published}.json sidecars in the flight directory.
The completion receipt survives log expiration. First verification times
are preserved across subsequent coordinator passes. An interrupted append
is recovered by checking the stable cluster/organization/flight/job ID
in retained logs; only an incomplete trailing line is truncated.
An expired unpublished receipt is retained but not replayed.

## Interpretation

- Slurm Submit, Start, End and AllocCPUS are read from accounting in UTC.
- upload_queued_at is the filesystem modification time of the original
  registration queue marker, captured when the ODM request is created.
  It is a proxy for when uploaded data became available, not a browser
  request or explicit finalization timestamp. upload_finalized_at and
  end_to_end_seconds remain null until an authoritative event exists.
- upload_queue_to_ready_seconds and submission_to_ready_seconds are
  comparable workflow measures. results_ready_at is the first recorded
  verification of all required stages, not a client download timestamp.
- Atlas indices are verified during reconciliation after the Slurm job
  (which includes generating them). Ceres verifies indices and previews
  during postprocessing. Exact Atlas index generation time is not inferred.
  stage_sources distinguish generated products from already existing ones,
  and an acknowledged MongoDB update from verification of current state.
- prediction_error_seconds is actual verified readiness minus predicted
  completion; positive means later than predicted. Missing measurements
  remain null. Model estimates are provisional.
- Requested resources and accounting evidence are distinct; no credentials
  or upload metadata such as pilot names are included.

The initial implementation instruments new primary submissions only.
Isolated retries and eventual reprocessing publication need their own
attempt lifecycle integration (Issue #36). Failed attempts do not create
a successful completion record.

## Inspect

On either cluster (substitute the sandbox):

    metrics="/project/dash_drone/user/$USER/dpu-data/logs/ceres-sandbox/coordinator/flight-metrics.jsonl"
    jq -c '{flight_id,selected_resource,queue_seconds,job_elapsed_seconds,post_job_elapsed_seconds,submission_to_ready_seconds,prediction_error_seconds}' "$metrics"

Run the dependency-free regression tests:

    python3 -m unittest discover -s tests -p 'test_odm_*.py' -v

After deployment, upload one new representative flight per cluster,
verify a single metrics line and durable completion receipt, and verify
subsequent coordinator passes do not add a duplicate. Keep alternative
hardware and retry validation separate from this instrumentation test.
