# Atlas sandbox RGB publication scheduling

The publication phase is disabled if the local policy file is absent or explicitly disabled. The scheduled coordinator calls the phase after ODM reconciliation and preview generation, before existing metrics publication. Do not enable it until the publication runtime and worker have been validated.

Policy: `~/.config/drone-pilot-upload/atlas-sandbox/publication-policy.json`. Example for a narrowly scoped development test (replace path, digest and UUID):

```json
{
  "enabled": true,
  "sif": "/absolute/path/to/orthophoto-publication.sif",
  "sif_sha256": "<64-character SHA-256>",
  "flight_ids": ["<canonical flight UUID>"],
  "submission_limit": 1
}
```

An explicit `"flight_ids": "all"` enables eligible flights without a UUID restriction; do not use this for the historical development backlog. Limits are provisional (maximum four submissions and 100 records inspected per pass). The phase does not wait for workers. Claims are durable per ODM attempt; uncertain or failed work requires operator reconciliation, not automatic resubmission. Scan overflow is reported as an error; pagination and failed-job recovery remain release work.

Run the same phase independently from an allocated Atlas development node:

```sh
python3 scripts/coordinate_atlas_publications.py --data-root /absolute/data/root --repo "$PWD" --policy /absolute/test-policy.json
```

Without `--apply` this is a read-only plan. Add `--apply` only after checking scope. The scheduled entry uses the default policy and apply mode. Keep the exact checkout unchanged while any submitted publication job is queued or running. No legacy descriptor migration is supported; clean pre-production storage and database are separate deployment tasks.

## Validated Atlas evidence (December 10, 2026)

- Publication runtime built on Atlas; SIF digest `7e2d688b706d62c22f9ac620ca6e9b94b06fdb9e76e01e04b2d14173a9daf567`.
- Job `21462407`, ODM attempt `21453096`: existing publication reconciled in 19 seconds; exit 0:0, batch MaxRSS 161744 KiB, no MongoDB write, original dates preserved.
- Job `21462443`, ODM attempt `21332516`, flight `acdc1193-ed5a-409d-a3cd-123e2fa05142`: scoped coordinator discovered and submitted a new publication. Exit 0:0, elapsed 134 seconds, batch MaxRSS 1566080 KiB. Source 718917460 bytes; verified COG 819566414 bytes; MongoDB registration and completion receipt succeeded.
- A subsequent scoped apply pass took 2.557 seconds and returned no candidates, submissions or errors.
- All 34 publication-related tests passed at revision `19edeba`. The recurring coordinator was not activated during these tests.

## Operational safeguards

For unpublished attempts with a confirmed submission, the coordinator reads allocation-level Slurm accounting in one bounded query. Active jobs are reported separately from failed, unknown or completed-but-not-observed-ready jobs. The latter three conditions produce a nonzero coordinator phase result, retaining claims for review. A just-completed job may briefly appear not ready because discovery precedes accounting; confirm against the next pass and the completion receipt. There is no automatic resubmission. Jobs whose descriptor is already present are outside this discovery query; failures after readiness registration and missing completion receipts require separate auditing.

Until release-specific worker checkouts are implemented, disable publication scheduling and drain outstanding publication jobs before changing the active checkout or SIF. Do not replace a SIF in place. The sandbox worker checks the revision and SIF digest and fails closed if either differs. Production deployment should use a release-specific immutable code path and retain it for all queued and running jobs.

The 16 GiB / 30-minute allocation remains provisional; the small-flight run does not establish a safe bound for larger flights. No additional historical flights or ODM jobs are required to validate this accounting change.
