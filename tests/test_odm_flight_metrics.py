"""Synthetic flight metrics, crash recovery and retention tests."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import flight_metrics as m


class FlightMetricsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.folder = self.root / "site-id" / "org" / "flights" / "flight"
        self.folder.mkdir(parents=True)
        self.time = m.now().replace(microsecond=0)
        self.log_dir = self.root / "logs" / "ceres-sandbox" / "coordinator"
        self.active = self.log_dir / "flight-metrics.jsonl"
        self.receipt = dict(organization_id="org", flight_id="flight", slurm_job_id="123",
                            flight_metrics_version=1, metrics_cluster="ceres",
                            upload_queued_at=(self.time - timedelta(minutes=31)).isoformat(),
                            image_inventory={"image_count": 48, "total_image_bytes": 1000},
                            requested_resources={"cpus_per_task": 16, "memory": "128G"})
        self.status = dict(organization_id="org", flight_id="flight", slurm_job_id="123",
                           state="COMPLETED", exit_code="0:0", allocated_cpus=16,
                           submitted_at=(self.time - timedelta(minutes=30)).isoformat(),
                           started_at=(self.time - timedelta(minutes=29)).isoformat(),
                           ended_at=(self.time - timedelta(minutes=5)).isoformat())
        self.write(m.RECEIPT, self.receipt)
        self.write(m.ACCOUNTING, self.status)
        for product in m.PRODUCTS:
            path = self.folder / product
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"product")

    def write(self, name, data):
        (self.folder / name).write_text(json.dumps(data))

    def complete(self):
        for stage in m.STAGES:
            m.observe_stage(self.folder, "ceres", stage, "test verification")

    def test_complete_once_and_durable(self):
        self.complete()
        self.assertEqual(m.export(self.root, "ceres"), 1)
        self.assertEqual(m.export(self.root, "ceres"), 0)
        record = json.loads(self.active.read_text())
        self.assertEqual(record["queue_seconds"], 60)
        self.assertEqual(record["job_elapsed_seconds"], 1440)
        self.assertEqual(record["allocated_cpus"], 16)
        self.assertEqual(record["requested_memory_bytes"], 128 * 1024**3)
        self.assertIsNone(record["end_to_end_seconds"])
        self.assertEqual(record, m.read(m.stage_path(self.folder, "123", "complete")))

    def test_no_partial_or_historical_flight(self):
        m.observe_stage(self.folder, "ceres", "indices", "test")
        self.assertEqual(m.export(self.root, "ceres"), 0)
        self.receipt.pop("flight_metrics_version")
        self.write(m.RECEIPT, self.receipt)
        self.complete()
        self.assertEqual(m.export(self.root, "ceres"), 0)
        self.assertFalse(self.active.exists())

    def test_append_recovery_and_partial_tail(self):
        self.complete()
        self.assertEqual(m.export(self.root, "ceres"), 1)
        m.stage_path(self.folder, "123", "published").unlink()
        with self.active.open("ab") as handle:
            handle.write(b'{"incomplete":')
        self.assertEqual(m.export(self.root, "ceres"), 0)
        self.assertEqual(len(self.active.read_text().splitlines()), 1)

    def test_daily_rotation_retention_and_no_replay(self):
        self.complete()
        m.export(self.root, "ceres")
        yesterday = self.time - timedelta(days=1)
        with self.active.open("ab") as handle:
            handle.write(b'{"interrupted":')
        os.utime(self.active, (yesterday.timestamp(), yesterday.timestamp()))
        expired = self.log_dir / f"flight-metrics.{(self.time.date() - timedelta(days=30)).isoformat()}.jsonl"
        expired.write_text("")
        self.assertEqual(m.export(self.root, "ceres"), 0)
        archive = self.log_dir / f"flight-metrics.{yesterday.date().isoformat()}.jsonl"
        self.assertTrue(archive.is_file())
        self.assertFalse(expired.exists())
        self.assertFalse(self.active.exists())
        m.stage_path(self.folder, "123", "published").unlink()
        self.assertEqual(m.export(self.root, "ceres"), 0)
        self.assertFalse(self.active.exists())

    def test_failed_and_wrong_job_do_not_publish(self):
        self.complete()
        self.status["state"] = "FAILED"
        self.write(m.ACCOUNTING, self.status)
        self.assertEqual(m.export(self.root, "ceres"), 0)
        self.status.update(state="COMPLETED", slurm_job_id="456")
        self.write(m.ACCOUNTING, self.status)
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            m.export(self.root, "ceres")


if __name__ == "__main__":
    unittest.main()
