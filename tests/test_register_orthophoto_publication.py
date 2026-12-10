import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from register_orthophoto_publication import register


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.query = {"flight_id": "flight", "processing.slurm_job_id": "123"}
        self.collection = MagicMock()
        self.collection.find.return_value.limit.return_value = [{"_id": "id"}]
        self.collection.update_one.return_value.acknowledged = True
        self.collection.update_one.return_value.matched_count = 1
        self.path = self.root / "source"
        self.path.write_bytes(b"source")
        self.addCleanup(patch.stopall)
        patch("register_orthophoto_publication.aligned_paths",
              return_value={"orthophoto": self.path}).start()
        self.prepare = patch("register_orthophoto_publication.prepare").start()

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
            {"publication": {"products": {"orthophoto": {"sha256": "old"}}}}]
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
        fields = update["$set"]
        self.assertEqual(fields["publication.state"], "ready")
        self.assertIsNotNone(fields["publication.products.orthophoto"]["validated_at"].tzinfo)
        self.assertEqual(result["mode"], "registered")


if __name__ == "__main__":
    unittest.main()
