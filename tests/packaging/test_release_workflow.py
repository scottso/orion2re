import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "release-macos-app.yml"


def job_conditions(workflow=WORKFLOW):
    """The `if:` line of each job, by job id."""
    if not WORKFLOW.is_file():
        raise unittest.SkipTest("this source has no release workflow")
    jobs = workflow.read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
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

    def test_ci_skips_the_mac_app_releases(self):
        # Otherwise CI rejects their tags, or adds upstream's packages to them. The packaging
        # and publishing jobs need these jobs, so they are skipped too.
        conditions = job_conditions(WORKFLOWS / "ci.yml")
        for job in ("tests", "linux-system-libs", "documentation"):
            with self.subTest(job=job):
                self.assertIn("!contains(github.event.release.tag_name, '-pre-release.')", conditions[job])
                self.assertIn("!endsWith(github.event.release.tag_name, '-mac')", conditions[job])
        for job in ("package", "attest-build", "publish-release"):
            with self.subTest(job=job):
                self.assertNotRegex(conditions.get(job, ""), r"always\(\)|cancelled\(\)|failure\(\)")


if __name__ == "__main__":
    unittest.main()
