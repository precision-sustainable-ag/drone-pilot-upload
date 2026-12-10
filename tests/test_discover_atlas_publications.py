import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from discover_atlas_publications import discover, eligible_query, INDICES, SOURCE


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.org = "b31408b9-b0d9-4437-962e-10a1bdd30688"
        self.flight = "c6c28d80-e1b2-4434-b660-53e005e7a481"
        self.job = "123"
        self.folder = self.root / "site-id" / self.org / "flights" / self.flight
        self.folder.mkdir(parents=True)
        self.attempt = self.folder / "publication-jobs" / "odm-123"
        self.evidence = {"organization_id": self.org, "flight_id": self.flight,
                         "slurm_job_id": self.job, "state": "COMPLETED", "exit_code": "0:0"}
        for name in ("odm-submission.submitted.json", "odm-slurm-accounting.json"):
            (self.folder / name).write_text(json.dumps(self.evidence))
        for rel in (SOURCE, *INDICES.values()):
            path = self.folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"raster")
        self.row = {"organization_id": self.org, "flight_id": self.flight,
                    "processing": {"slurm_job_id": self.job},
                    "artifacts": {"orthophoto": SOURCE, "vegetation_indices": INDICES}}
        self.col = MagicMock()
        self.col.count_documents.return_value = 1
        self.cursor = self.col.find.return_value.sort.return_value.limit.return_value
        self.cursor.max_time_ms.return_value = [self.row]

    def test_discovery_only_selects_missing_descriptors(self):
        query = eligible_query()
        self.assertEqual(query["publication.products.orthophoto"], {"$exists": False})
        self.assertEqual(query["status"], "processed")
        self.assertEqual(query["$or"], [{"publication": {"$exists": False}},
                                       {"publication.state": "pending"}])

    def test_scope_is_applied_before_query_limit(self):
        discover(self.col, self.root, flight_ids=[self.flight])
        self.assertEqual(self.col.find.call_args.args[0]["flight_id"],
                         {"$in": [self.flight]})

    def test_empty_explicit_scope_rejected(self):
        with self.assertRaises(ValueError):
            discover(self.col, self.root, flight_ids=[])
        self.col.find.assert_not_called()

    def test_eligible_read_only(self):
        plan = discover(self.col, self.root)
        self.assertEqual(plan["candidates"], [{"organization_id": self.org,
                         "flight_id": self.flight, "odm_job_id": self.job}])
        self.assertFalse(self.attempt.parent.exists())
        self.col.update_one.assert_not_called()

    def test_uncertain_claim_is_not_resubmitted(self):
        self.attempt.mkdir(parents=True)
        plan = discover(self.col, self.root)
        self.assertEqual(plan["candidates"], [])
        self.assertEqual(plan["observations"][0]["state"], "uncertain")

    def test_submitted_claim_is_not_resubmitted(self):
        self.attempt.mkdir(parents=True)
        (self.attempt / "submitted.json").write_text(json.dumps({
            "organization_id": self.org, "flight_id": self.flight,
            "odm_job_id": self.job, "publication_job_id": "456"}))
        plan = discover(self.col, self.root)
        self.assertEqual(plan["candidates"], [])
        self.assertEqual(plan["observations"][0]["publication_job_id"], "456")

    def test_mismatched_receipt_requires_review(self):
        self.evidence["slurm_job_id"] = "999"
        (self.folder / "odm-slurm-accounting.json").write_text(json.dumps(self.evidence))
        plan = discover(self.col, self.root)
        self.assertEqual(plan["candidates"], [])
        self.assertEqual(plan["observations"][0]["state"], "review-required")

    def test_duplicate_record_requires_review(self):
        self.col.count_documents.return_value = 2
        plan = discover(self.col, self.root)
        self.assertEqual(plan["candidates"], [])
        self.assertEqual(plan["observations"][0]["state"], "review-required")

    def test_bounded_scan_reports_overflow(self):
        self.cursor.max_time_ms.return_value = [self.row, self.row]
        plan = discover(self.col, self.root, scan_limit=1, submission_limit=1)
        self.assertTrue(plan["scan_limit_reached"])
        self.assertEqual(plan["scanned"], 1)


if __name__ == "__main__":
    unittest.main()
