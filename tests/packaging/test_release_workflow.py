import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release-macos-app.yml"


def job_conditions():
    """The `if:` line of each job, by job id."""
    if not WORKFLOW.is_file():
        raise unittest.SkipTest("this source has no release workflow")
    jobs = WORKFLOW.read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
    conditions = {}
    job = None
    for line in jobs.splitlines():
        if match := re.fullmatch(r"  ([a-z][a-z0-9_-]*):", line):
            job = match[1]
        elif job and (match := re.fullmatch(r"    if: (.+)", line)):
            conditions[job] = match[1]
    return conditions


class ReleaseWorkflowTests(unittest.TestCase):
    def test_jobs_after_a_skippable_job_still_run(self):
        # GitHub skips a job if any earlier job in its chain was skipped, unless its condition
        # has a status function. Release builds skip the approval, so every later job needs one.
        conditions = job_conditions()
        for job in ("gate", "build", "sign", "publish", "finished"):
            with self.subTest(job=job):
                self.assertIn("!cancelled()", conditions[job])


if __name__ == "__main__":
    unittest.main()
