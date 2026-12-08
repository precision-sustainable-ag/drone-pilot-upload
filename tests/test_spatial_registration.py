"""Test optional registration enrichment without a live MongoDB or Slurm."""
import copy
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from spatial_analysis import derive_spatial_analysis

spec = importlib.util.spec_from_file_location(
    "registration", Path(__file__).resolve().parents[1] / "scripts" /
    "register-pending-flights.py")
registration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registration)

ORG = "b31408b9-b0d9-4437-962e-10a1bdd30688"
FLIGHT = "3b2ed4b1-18ba-46fd-9d14-3fb0d09622ed"
GEOMETRY = {"type": "GeometryCollection", "geometries": [
    {"type": "Point", "coordinates": [-79.69, 35.18]},
    {"type": "Point", "coordinates": [-79.689, 35.18]},
]}


def record():
    return {"flight_id": FLIGHT, "organization_id": ORG, "num_files": 2,
            "flight_polygon": copy.deepcopy(GEOMETRY)}


class RegistrationTest(unittest.TestCase):
    def setUp(self):
        self.collection = Mock()
        self.collection.update_one.return_value = SimpleNamespace(
            acknowledged=True, matched_count=1, modified_count=1)
        self.existing = dict(record(), _id="test-id", status="registered")

    def test_initial_record_does_not_accept_client_derived_metadata(self):
        supplied = dict(record(), spatial_analysis={"schema_version": 999})
        initial = registration.initial_registration_document(supplied)
        self.assertNotIn("spatial_analysis", initial)
        self.assertEqual(initial["status"], "registered")
        self.assertEqual(initial["stages"]["odm"]["state"], "pending")
        self.assertIn("spatial_analysis", supplied)

    def test_enrich_uses_guarded_update(self):
        self.assertEqual(registration.enrich_spatial_analysis(
            self.collection, self.existing), "updated")
        args, kwargs = self.collection.update_one.call_args
        self.assertEqual(args[0], {
            "_id": "test-id", "organization_id": ORG, "flight_id": FLIGHT,
            "flight_polygon": GEOMETRY, "spatial_analysis": {"$exists": False},
        })
        self.assertEqual(kwargs, {"upsert": False})
        proposed = args[1]["$set"]["spatial_analysis"]
        self.assertEqual(proposed["schema_version"], 1)
        self.assertEqual(proposed["orientation"]["sample_count"], 2)
        self.assertNotIn("spatial_analysis", self.existing)

    def test_retry_preserves_metadata_and_timestamp(self):
        self.existing["spatial_analysis"] = derive_spatial_analysis(GEOMETRY)
        before = copy.deepcopy(self.existing)
        self.assertEqual(registration.enrich_spatial_analysis(
            self.collection, self.existing), "preserved")
        self.collection.update_one.assert_not_called()
        self.assertEqual(self.existing, before)

    def test_unknown_metadata_not_overwritten(self):
        self.existing["spatial_analysis"] = {"schema_version": 99}
        self.assertEqual(registration.enrich_spatial_analysis(
            self.collection, self.existing), "preserved")
        self.collection.update_one.assert_not_called()

    def test_invalid_geometry_does_not_write(self):
        self.existing.pop("flight_polygon")
        self.assertEqual(registration.enrich_spatial_analysis(
            self.collection, self.existing), "unavailable")
        self.collection.update_one.assert_not_called()

    def test_concurrent_change_does_not_upsert(self):
        self.collection.update_one.return_value = SimpleNamespace(
            acknowledged=True, matched_count=0, modified_count=0)
        self.assertEqual(registration.enrich_spatial_analysis(
            self.collection, self.existing), "unconfirmed")
        self.assertFalse(self.collection.update_one.call_args.kwargs["upsert"])

    def test_optional_database_failure_does_not_propagate(self):
        self.collection.update_one.side_effect = RuntimeError("simulated failure")
        self.assertEqual(registration.enrich_spatial_analysis(
            self.collection, self.existing), "unavailable")

    def run_registration(self, sandbox, invalid=False, fail_optional=False):
        """Exercise main, real queue receipt creation, mocked Mongo operations."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "site-id" / ORG / "flights" / FLIGHT
            images = folder / "images"
            images.mkdir(parents=True)
            for name in ("one.jpg", "two.jpg"):
                (images / name).write_bytes(b"test")
            pending = folder / registration.PENDING_NAME
            incoming = record()
            if invalid:
                incoming.pop("flight_polygon")
            pending.write_text(json.dumps(incoming))
            existing = dict(incoming, _id="test-id", status="registered")
            self.collection.find_one.return_value = existing
            success = SimpleNamespace(acknowledged=True, matched_count=1,
                                      modified_count=1)
            self.collection.update_one.side_effect = (
                [success, RuntimeError("optional write failed")] if fail_optional
                else None
            )
            self.collection.update_one.return_value = success
            client = Mock()
            client.__getitem__ = Mock(return_value=client)
            client.__getitem__.side_effect = lambda name: (
                self.collection if name == registration.SANDBOX_COLLECTION else client)
            with patch.object(registration, "MongoClient", return_value=client), \
                 patch.dict(os.environ, {
                     "DPU_MONGODB_DATABASE": registration.SANDBOX_DATABASES[sandbox],
                     "DPU_MONGODB_COLLECTION": registration.SANDBOX_COLLECTION,
                     "DPU_MONGODB_CONNECTION_STRING": "mongodb://unused",
                 }), patch.object(sys, "argv", ["register", "--data-root", directory,
                                                "--sandbox", sandbox, "--queue-odm"]):
                self.assertEqual(registration.main(), 0)
            self.assertFalse(pending.exists())
            self.assertTrue((folder / registration.DONE_NAME).exists())
            request = json.loads((folder / registration.ODM_REQUEST_NAMES[0]).read_text())
            self.assertEqual(request["flight_id"], FLIGHT)
            self.assertEqual(request["organization_id"], ORG)
            self.assertEqual(self.collection.update_one.call_count, 1 if invalid else 2)

    def test_atlas_registration_and_queue(self):
        self.run_registration("atlas")

    def test_ceres_invalid_geometry_still_queues(self):
        self.run_registration("ceres", invalid=True)

    def test_optional_write_failure_still_queues(self):
        self.run_registration("atlas", fail_optional=True)


if __name__ == "__main__":
    unittest.main()
