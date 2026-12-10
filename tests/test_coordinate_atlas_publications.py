import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from coordinate_atlas_publications import coordinate, load_policy


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / "policy.json"
        self.sif = self.root / "runtime.sif"
        self.sif.touch()
        self.flight = "acdc1193-ed5a-409d-a3cd-123e2fa05142"
        self.policy = {"enabled": True, "sif": str(self.sif),
                       "sif_sha256": "a" * 64, "flight_ids": [self.flight],
                       "submission_limit": 1}
        self.candidate = {"organization_id": "b31408b9-b0d9-4437-962e-10a1bdd30688",
                          "flight_id": self.flight, "odm_job_id": "123"}
        self.plan = {"mode": "plan", "mongodb_unchanged": True,
                     "candidates": [self.candidate], "observations": []}
        self.addCleanup(patch.stopall)
        patch("coordinate_atlas_publications.socket.gethostname",
              return_value="atlas-devel-1").start()
        patch("coordinate_atlas_publications.subprocess.check_output",
              return_value="b" * 40 + "\n").start()
        self.read = patch("coordinate_atlas_publications.read_plan",
                          return_value=self.plan).start()
        self.submit = patch("coordinate_atlas_publications.submit",
                            return_value={"mode": "submitted"}).start()

    def write_policy(self):
        self.config.write_text(json.dumps(self.policy))

    def test_missing_policy_is_disabled(self):
        result = coordinate(self.root, self.root, self.config, apply=True)
        self.assertEqual(result["mode"], "disabled")
        self.read.assert_not_called()
        self.submit.assert_not_called()

    def test_disabled_policy_is_noop(self):
        self.config.write_text('{"enabled":false}')
        self.assertEqual(coordinate(self.root, self.root, self.config)["mode"], "disabled")
        self.read.assert_not_called()

    def test_empty_scope_refused(self):
        self.policy["flight_ids"] = []
        self.write_policy()
        with self.assertRaises(ValueError):
            load_policy(self.config)

    def test_dry_run_passes_apply_false(self):
        self.write_policy()
        result = coordinate(self.root, self.root, self.config)
        self.assertEqual(result["mode"], "plan")
        self.assertFalse(self.submit.call_args.kwargs["apply"])

    def test_apply_submits_one_scoped_candidate(self):
        self.write_policy()
        result = coordinate(self.root, self.root, self.config, apply=True)
        self.assertEqual(len(result["submissions"]), 1)
        self.assertTrue(self.submit.call_args.kwargs["apply"])
        self.assertEqual(self.submit.call_args.args[-2], self.flight)

    def test_out_of_scope_candidate_rejected(self):
        self.write_policy()
        self.candidate["flight_id"] = "c6c28d80-e1b2-4434-b660-53e005e7a481"
        with self.assertRaises(ValueError):
            coordinate(self.root, self.root, self.config, apply=True)
        self.submit.assert_not_called()

    def test_no_candidates_no_submission(self):
        self.write_policy()
        self.plan["candidates"] = []
        result = coordinate(self.root, self.root, self.config, apply=True)
        self.assertEqual(result["submissions"], [])
        self.submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
