import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from register_orthophoto_publication import INDICES, identity, register


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.query = {"flight_id": "flight", "processing.slurm_job_id": "123"}
        self.collection = MagicMock()
        self.row = {"_id": "id", "artifacts": {
            "vegetation_indices": dict(reversed(list(INDICES.items()))) }}
        self.collection.find.return_value.limit.return_value = [self.row]
        self.collection.update_one.return_value.acknowledged = True
        self.collection.update_one.return_value.matched_count = 1
        self.path = self.root / "source"
        self.path.write_bytes(b"source")
        self.addCleanup(patch.stopall)
        patch("register_orthophoto_publication.aligned_paths",
              return_value={"orthophoto": self.path}).start()
        self.prepare = patch("register_orthophoto_publication.prepare").start()

    def test_query_matches_individual_index_paths(self):
        org = "b31408b9-b0d9-4437-962e-10a1bdd30688"
        flight = "c6c28d80-e1b2-4434-b660-53e005e7a481"
        folder = self.root / "site-id" / org / "flights" / flight
        folder.mkdir(parents=True)
        receipt = {"organization_id": org, "flight_id": flight,
                   "slurm_job_id": "123", "state": "COMPLETED", "exit_code": "0:0"}
        for name in ("odm-submission.submitted.json", "odm-slurm-accounting.json"):
            (folder / name).write_text(json.dumps(receipt))
        _, query = identity(self.root, org, flight, "123")
        self.assertNotIn("artifacts.vegetation_indices", query)
        for key, path in INDICES.items():
            self.assertEqual(query[f"artifacts.vegetation_indices.{key}"], path)

    def test_unexpected_index_mapping_rejected(self):
        self.row["artifacts"]["vegetation_indices"]["extra"] = "extra.tif"
        with self.assertRaises(ValueError):
            register(self.collection, self.root, self.query, apply=True)
        self.prepare.assert_not_called()
        self.collection.update_one.assert_not_called()

    def test_dry_run_does_not_write(self):
        self.prepare.return_value = {"exists": True}
        result = register(self.collection, self.root, self.query)
        self.assertTrue(result["mongodb_unchanged"])
        self.prepare.assert_called_once_with(self.root, apply=False)
        self.collection.update_one.assert_not_called()

    def test_duplicate_records_rejected(self):
        self.collection.find.return_value.limit.return_value = [{}, {}]
        with self.assertRaises(ValueError):
            register(self.collection, self.root, self.query, apply=True)
        self.prepare.assert_not_called()
        self.collection.update_one.assert_not_called()

    def test_existing_product_preserved(self):
        self.collection.find.return_value.limit.return_value = [
            dict(self.row, publication={"products": {"orthophoto": {"sha256": "old"}}})]
        with self.assertRaises(ValueError):
            register(self.collection, self.root, self.query, apply=True)
        self.prepare.assert_not_called()
        self.collection.update_one.assert_not_called()

    def test_apply_registers_bson_dates_and_attempt_guard(self):
        target = self.root / "target"
        target.write_bytes(b"cog")
        self.prepare.return_value = {"relative_path": "target", "size_bytes": 3,
                                     "validated_at": "2026-12-10T18:43:56+00:00"}
        result = register(self.collection, self.root, self.query, apply=True)
        guard, update = self.collection.update_one.call_args.args
        self.assertEqual(guard["publication"], {"$exists": False})
        self.assertEqual(guard["processing.slurm_job_id"], "123")
        self.assertEqual(list(guard["artifacts.vegetation_indices"]), ["vari", "gli"])
        fields = update["$set"]
        self.assertEqual(fields["publication.state"], "ready")
        self.assertIsNotNone(fields["publication.products.orthophoto"]["validated_at"].tzinfo)
        self.assertEqual(result["mode"], "registered")


if __name__ == "__main__":
    unittest.main()
