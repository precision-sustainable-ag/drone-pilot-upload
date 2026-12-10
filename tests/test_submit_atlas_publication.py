import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from submit_atlas_publication import submit


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.org = "b31408b9-b0d9-4437-962e-10a1bdd30688"
        self.flight = "c6c28d80-e1b2-4434-b660-53e005e7a481"
        self.job = "123"
        self.rev = "a" * 40
        self.folder = self.root / "site-id" / self.org / "flights" / self.flight
        self.folder.mkdir(parents=True)
        self.attempt = self.folder / "publication-jobs" / "odm-123"
        self.repo = self.root / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        (self.repo / "scripts/publish-atlas-flight.sh").touch()
        self.sif = self.root / "runtime.sif"
        self.sif.touch()
        self.evidence = {"organization_id": self.org, "flight_id": self.flight,
                         "slurm_job_id": self.job, "state": "COMPLETED", "exit_code": "0:0"}
        for name in ("odm-submission.submitted.json", "odm-slurm-accounting.json"):
            (self.folder / name).write_text(json.dumps(self.evidence))

    def invoke(self, apply=False):
        return submit(self.root, self.repo, self.sif, "b" * 64, self.rev,
                      self.org, self.flight, self.job, apply=apply)

    def test_dry_run_no_writes_or_slurm(self):
        with patch("submit_atlas_publication.subprocess.run") as run:
            result = self.invoke()
        self.assertEqual(result["mode"], "plan")
        self.assertIn("--partition=development", result["command"])
        self.assertIn("--export=NONE", result["command"])
        self.assertFalse(self.attempt.parent.exists())
        run.assert_not_called()

    def test_incomplete_odm_rejected(self):
        self.evidence["state"] = "FAILED"
        (self.folder / "odm-slurm-accounting.json").write_text(json.dumps(self.evidence))
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertFalse(self.attempt.parent.exists())

    def test_submit_once_and_preserve_receipts(self):
        def fake_run(command, **kwargs):
            if command[0] == "sbatch":
                self.assertTrue((self.attempt / "submitting.json").is_file())
                return subprocess.CompletedProcess(command, 0, "456;atlas\n", "")
            return subprocess.CompletedProcess(command, 0)
        with patch("submit_atlas_publication.subprocess.check_output",
                   return_value=self.rev + "\n"), patch(
                       "submit_atlas_publication.subprocess.run", side_effect=fake_run) as run:
            result = self.invoke(True)
            self.assertEqual(result["publication_job_id"], "456")
            self.assertEqual(self.invoke(True)["mode"], "already-claimed")
        self.assertEqual(sum(call.args[0][0] == "sbatch" for call in run.call_args_list), 1)
        self.assertEqual(json.loads((self.attempt / "submitted.json").read_text())[
            "publication_job_id"], "456")

    def test_ambiguous_submission_never_automatically_retried(self):
        def fake_run(command, **kwargs):
            if command[0] == "sbatch":
                raise subprocess.TimeoutExpired(command, 60)
            return subprocess.CompletedProcess(command, 0)
        with patch("submit_atlas_publication.subprocess.check_output",
                   return_value=self.rev + "\n"), patch(
                       "submit_atlas_publication.subprocess.run", side_effect=fake_run) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                self.invoke(True)
            self.assertEqual(self.invoke(True)["state"], "uncertain")
        self.assertEqual(sum(call.args[0][0] == "sbatch" for call in run.call_args_list), 1)
        self.assertTrue((self.attempt / "submitting.json").exists())
        self.assertFalse((self.attempt / "submitted.json").exists())


if __name__ == "__main__":
    unittest.main()
