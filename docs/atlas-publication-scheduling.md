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
