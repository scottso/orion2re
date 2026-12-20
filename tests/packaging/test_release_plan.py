"""Tests for tools/release_plan.py: numbering, detection and the merge. No network."""

import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "release_plan", Path(__file__).resolve().parents[2] / "tools/release_plan.py")
plan = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(plan)

A, B, C, D = "a" * 40, "b" * 40, "c" * 40, "d" * 40
APP, APP2 = "1" * 40, "2" * 40


def release(tag, draft=False, prerelease=False, body=""):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "body": body}


def build(tag, upstream, app=APP):
    return release(tag, prerelease=True, body=plan.marker(upstream, app))


def ancestry(*chain):
    """is_ancestor over one linear history, oldest first (unknown commits are not in it)."""
    order = {sha: i for i, sha in enumerate(chain)}
    return lambda a, b: a in order and b in order and order[a] <= order[b]


class Tags(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(plan.parse_tag("v2.0.3-mac"), ("release", "2.0.3"))
        self.assertEqual(plan.parse_tag("v2.0.3-main.12"), ("main", "2.0.3", 12))
        for bad in ("v2.0.3", "2.0.3-mac", "v2.0-mac", "v02.0.3-mac", "v2.0.3-main.01", "v2.0.3-main.",
                    "v2.0.3-main.0x", "v2.0.3-mac\n", "v2.0.3-main.0-rc", "signing-test-1"):
            self.assertIsNone(plan.parse_tag(bad), bad)

    def test_latest_stable_ignores_drafts_prereleases_and_odd_tags(self):
        releases = [release("v2.0.3"), release("v2.0.10"), release("v2.0.9"), release("v2.1.0", draft=True),
                    release("v3.0.0", prerelease=True), release("v2.9.9-beta"), release("nightly"),
                    release("v2.0.4-mac")]
        self.assertEqual(plan.latest_stable(releases), ("2.0.10", "v2.0.10"))
        self.assertIsNone(plan.latest_stable([release("v1.0.0", draft=True)]))

    def test_first_number_is_zero_then_next_unused(self):
        self.assertEqual(plan.next_main_number("2.0.3", []), 0)
        self.assertEqual(plan.next_main_number("2.0.3", ["v2.0.3-main.0", "v2.0.3-main.1"]), 2)
        # A gap is never reused.
        self.assertEqual(plan.next_main_number("2.0.3", ["v2.0.3-main.0", "v2.0.3-main.4"]), 5)

    def test_number_restarts_for_a_new_upstream_release(self):
        tags = ["v2.0.3-main.0", "v2.0.3-main.1"]
        self.assertEqual(plan.next_main_number("2.0.4", tags), 0)

    def test_release_builds_do_not_confuse_main_numbering(self):
        tags = ["v2.0.4-mac", "v2.0.3-mac", "v2.0.3", "v2.0.3-main.2", "v2.0.3-main", "v2.0.3-main.x"]
        self.assertEqual(plan.next_main_number("2.0.4", tags), 0)
        self.assertEqual(plan.next_main_number("2.0.3", tags), 3)

    def test_latest_flag_only_when_no_newer_release_build(self):
        self.assertTrue(plan.release_is_latest("2.0.3", []))
        self.assertTrue(plan.release_is_latest("2.0.4", ["v2.0.3-mac"]))
        self.assertFalse(plan.release_is_latest("2.0.3", ["v2.0.4-mac"]))
        self.assertTrue(plan.release_is_latest("2.0.3", ["v2.0.4-main.0"]))


class MainBuilds(unittest.TestCase):
    def test_only_published_marked_main_builds_count(self):
        releases = [build("v2.0.3-main.1", B), build("v2.0.3-main.0", A),
                    release("v2.0.3-main.2", draft=True, body=plan.marker(C, APP)),
                    release("v2.0.3-main.3", prerelease=True, body="no marker"),
                    release("v2.0.4-mac", body=plan.marker(D, APP)),
                    release("v2.0.3-main.4", prerelease=True, body="<!-- orion2re-main-build upstream=abc app=def -->")]
        self.assertEqual([b["tag"] for b in plan.main_builds(releases)], ["v2.0.3-main.0", "v2.0.3-main.1"])


def job(kind, sha, conclusion=None):
    return {"name": f"{kind} {sha}", "conclusion": conclusion}


class History(unittest.TestCase):
    def test_pending_waiting_and_blocked(self):
        runs = [
            {"id": 1, "status": "waiting", "jobs": [job("Approve main build", A)]},
            {"id": 2, "status": "in_progress", "jobs": [job("Approve main build", B, "success"), job("Build main", B)]},
            {"id": 3, "status": "completed", "jobs": [job("Approve main build", C, "failure")]},
            {"id": 4, "status": "completed", "jobs": [job("Approve main build", D, "success"), job("Build main", D, "failure")]},
            {"id": 5, "status": "completed", "jobs": [{"name": "Dry run build main " + A, "conclusion": "failure"}]},
            {"id": 6, "status": "completed", "jobs": [{"name": "Approve main build ${{ x }}", "conclusion": "skipped"}]},
        ]
        states = plan.run_states(runs)
        self.assertEqual(states[A], {"state": "pending", "waiting": [1]})
        self.assertEqual(states[B], {"state": "pending", "waiting": []})
        self.assertEqual(states[C]["state"], "blocked")
        self.assertEqual(states[D]["state"], "blocked")
        self.assertEqual(set(states), {A, B, C, D})

    def test_own_run_is_ignored(self):
        runs = [{"id": 7, "status": "in_progress", "jobs": [job("Approve main build", A)]}]
        self.assertEqual(plan.run_states(runs, exclude_run_id=7), {})


def decide(event="schedule", dry=False, main=B, app=APP, builds=(), states=None, chain=(A, B, C), release_commit=A):
    return plan.decide_main(event, dry, main, app, list(builds), states or {}, ancestry(*chain), release_commit)


class Decide(unittest.TestCase):
    BUILD0 = {"tag": "v2.0.3-main.0", "base": "2.0.3", "number": 0, "upstream": B, "app": APP}

    def test_first_build(self):
        result = decide(chain=("0" * 40, A, B), release_commit="0" * 40)
        self.assertTrue(result["todo"])

    def test_nothing_newer_than_the_release(self):
        self.assertFalse(decide(main=A, release_commit=A)["todo"])

    def test_already_built_is_skipped(self):
        self.assertFalse(decide(builds=[self.BUILD0], release_commit="0" * 40, chain=("0" * 40, A, B, C))["todo"])

    def test_new_commit_after_a_build(self):
        result = decide(main=C, builds=[self.BUILD0], release_commit=A)
        self.assertTrue(result["todo"])

    def test_several_commits_make_one_build(self):
        # B and C both arrived since the last build; one decision covers both.
        build0 = dict(self.BUILD0, upstream=A)
        self.assertTrue(decide(main=C, builds=[build0], release_commit="0" * 40, chain=("0" * 40, A, B, C))["todo"])

    def test_a_failed_commit_is_not_retried_by_the_schedule(self):
        states = {C: {"state": "blocked", "waiting": []}}
        self.assertFalse(decide(main=C, builds=[self.BUILD0], states=states)["todo"])
        self.assertTrue(decide(main=C, builds=[self.BUILD0], states=states, event="workflow_dispatch")["todo"])

    def test_a_newer_commit_after_a_failure_builds(self):
        states = {B: {"state": "blocked", "waiting": []}}
        self.assertTrue(decide(main=C, builds=[], states=states, release_commit=A)["todo"])

    def test_a_waiting_run_for_the_same_commit_is_not_duplicated(self):
        states = {C: {"state": "pending", "waiting": [9]}}
        for event in ("schedule", "workflow_dispatch"):
            self.assertFalse(decide(event=event, main=C, states=states, release_commit=A)["todo"])

    def test_a_newer_commit_replaces_only_waiting_runs(self):
        states = {B: {"state": "pending", "waiting": [9]}, A: {"state": "pending", "waiting": []}}
        result = decide(main=C, states=states, release_commit="0" * 40, chain=("0" * 40, A, B, C))
        self.assertTrue(result["todo"])
        self.assertEqual(result["cancel"], [9])

    def test_dry_run_cancels_nothing(self):
        states = {B: {"state": "pending", "waiting": [9]}}
        result = decide(event="workflow_dispatch", dry=True, main=C, states=states, release_commit=A)
        self.assertEqual(result["cancel"], [])

    def test_manual_start_after_mac_app_changed(self):
        args = dict(main=B, builds=[self.BUILD0], release_commit="0" * 40, chain=("0" * 40, A, B))
        self.assertFalse(decide(event="schedule", app=APP2, **args)["todo"])
        self.assertTrue(decide(event="workflow_dispatch", app=APP2, **args)["todo"])
        self.assertFalse(decide(event="workflow_dispatch", app=APP, **args)["todo"])
        self.assertTrue(decide(event="workflow_dispatch", dry=True, app=APP, **args)["todo"])


def ci_run(sha=A, status="completed", conclusion="success", created="2026-12-01T10:00:00Z", run_id=1,
           event="push", path=".github/workflows/ci.yml"):
    return {"id": run_id, "head_sha": sha, "status": status, "conclusion": conclusion, "created_at": created,
            "event": event, "path": path, "html_url": f"https://example.invalid/runs/{run_id}"}


class ReleaseCi(unittest.TestCase):
    def state(self, *runs, sha=A):
        return plan.release_ci_status(list(runs), sha)[0]

    def test_success(self):
        self.assertEqual(self.state(ci_run()), "success")

    def test_failure_and_cancelled(self):
        self.assertEqual(self.state(ci_run(conclusion="failure")), "failure")
        self.assertEqual(self.state(ci_run(conclusion="cancelled")), "failure")

    def test_in_progress_and_queued(self):
        self.assertEqual(self.state(ci_run(status="in_progress", conclusion=None)), "running")
        self.assertEqual(self.state(ci_run(status="queued", conclusion=None)), "running")

    def test_missing(self):
        self.assertEqual(self.state(), "missing")

    def test_success_on_a_different_commit_does_not_count(self):
        self.assertEqual(self.state(ci_run(sha=B)), "missing")

    def test_other_workflows_events_and_paths_do_not_count(self):
        self.assertEqual(self.state(ci_run(event="pull_request")), "missing")
        self.assertEqual(self.state(ci_run(path=".github/workflows/other.yml")), "missing")
        self.assertEqual(self.state(ci_run(path=".github/workflows/ci.yml@refs/heads/release/2.0.3")), "success")

    def test_rerun_after_failure_replaces_the_result(self):
        # A rerun updates the same run: first the API says failure, then success.
        self.assertEqual(self.state(ci_run(conclusion="failure")), "failure")
        self.assertEqual(self.state(ci_run(conclusion="success")), "success")
        self.assertEqual(self.state(ci_run(status="in_progress", conclusion=None)), "running")

    def test_the_newest_run_for_the_commit_decides(self):
        old_fail = ci_run(conclusion="failure", created="2026-12-01T10:00:00Z", run_id=1)
        new_ok = ci_run(created="2026-12-02T10:00:00Z", run_id=2)
        self.assertEqual(self.state(old_fail, new_ok), "success")
        old_ok = ci_run(created="2026-12-01T10:00:00Z", run_id=1)
        new_running = ci_run(status="in_progress", conclusion=None, created="2026-12-02T10:00:00Z", run_id=2)
        self.assertEqual(self.state(old_ok, new_running), "running")


class Environment(unittest.TestCase):
    GOOD = {"protection_rules": [{"type": "required_reviewers", "reviewers": [{"type": "User"}]}],
            "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}}

    def test_good(self):
        self.assertEqual(plan.environment_problems(self.GOOD, ["mac-app"]), [])

    def test_missing_environment(self):
        self.assertEqual(len(plan.environment_problems(None, [])), 1)

    def test_no_reviewer_or_wrong_branches(self):
        bare = {"protection_rules": [], "deployment_branch_policy": None}
        self.assertEqual(len(plan.environment_problems(bare, [])), 2)
        self.assertEqual(len(plan.environment_problems(self.GOOD, ["mac-app", "main"])), 1)
        timer = {"protection_rules": [{"type": "wait_timer"}], "deployment_branch_policy": self.GOOD["deployment_branch_policy"]}
        self.assertEqual(len(plan.environment_problems(timer, ["mac-app"])), 1)


class Notes(unittest.TestCase):
    def args(self, kind, **extra):
        values = dict(kind=kind, repo="me/orion2re", upstream_repo="orion2re/orion2re", version="2.0.3",
                      upstream_sha=B, app_sha=APP, min_os="15.0", previous=None, source_sha=C, app_version="2.0.4")
        values.update(extra)
        return plan.build_notes(**values)

    def test_main_notes(self):
        text = self.args("main")
        self.assertIn(f"https://github.com/orion2re/orion2re/compare/v2.0.3...{B}", text)
        self.assertIn("2.0.4", text)
        self.assertIn(f"commit/{C}", text)
        self.assertIn("drag Orion2 Redone to Applications", text)
        self.assertEqual(plan.MARKER.search(text).groups(), (B, APP))
        self.assertIn(f"compare/{A}...{B}", self.args("main", previous=A))

    def test_release_notes_have_no_marker(self):
        text = self.args("release")
        self.assertIsNone(plan.MARKER.search(text))
        self.assertIn("release/2.0.3", text)
        self.assertIn("Requires macOS 15.0", text)


def git(cwd, *args, env=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


class Merge(unittest.TestCase):
    """The merge on a throwaway repository: mac-app plus a moving upstream."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "repo"
        self.dir.mkdir()
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        self.g("init", "-q", "-b", "main")
        self.write("src.txt", "one\ntwo\nthree\n")
        self.write(".github/workflows/ci.yml", "upstream ci\n")
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "base")
        self.g("branch", "app")

    def g(self, *args):
        return git(self.dir, *args, env=self.env)

    def write(self, name, text):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def merge(self, app, up, check=True):
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)
        # The fetch of the pinned commit needs a network; the commit is already local here.
        real = plan.git

        def fake(*args, check=True):
            if args[:1] == ("fetch",):
                return subprocess.CompletedProcess(args, 0, "", "")
            if args == ("rev-parse", "FETCH_HEAD"):
                return subprocess.CompletedProcess(args, 0, up + "\n", "")
            return real(*args, check=check)

        with mock.patch.object(plan, "git", fake), mock.patch.dict(os.environ, self.env):
            return plan.main(["merge", "--app-sha", app, "--upstream-sha", up, "--date", "1700000000"])

    def test_clean_merge_keeps_mac_app_workflows_and_tree_equals_commit(self):
        self.g("checkout", "-q", "app")
        self.write("app.txt", "ours\n")
        self.write(".github/workflows/release.yml", "our release\n")
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "app")
        app = self.g("rev-parse", "HEAD")
        self.g("checkout", "-q", "main")
        self.write("src.txt", "one\ntwo\nthree\nfour\n")
        self.write(".github/workflows/ci.yml", "upstream ci changed\n")
        self.write(".github/workflows/new.yml", "new upstream workflow\n")
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "upstream")
        up = self.g("rev-parse", "HEAD")
        self.g("checkout", "-q", "--detach", app)
        self.assertEqual(self.merge(app, up), 0)
        head = self.g("rev-parse", "HEAD")
        self.assertEqual(self.g("rev-list", "--parents", "-n", "1", head).split()[1:], [app, up])
        self.assertEqual(self.g("rev-parse", f"{head}:.github/workflows"), self.g("rev-parse", f"{app}:.github/workflows"))
        self.assertEqual((self.dir / "src.txt").read_text(), "one\ntwo\nthree\nfour\n")
        self.assertFalse((self.dir / ".github/workflows/new.yml").exists())
        self.assertEqual(self.g("status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(self.g("log", "-1", "--format=%an <%ae>|%cn|%ad", "--date=unix"),
                         f"{plan.BOT_NAME} <{plan.BOT_EMAIL}>|{plan.BOT_NAME}|1700000000")

    def test_workflow_conflicts_resolve_to_mac_app_but_source_conflicts_stop(self):
        self.g("checkout", "-q", "app")
        self.write(".github/workflows/ci.yml", "our ci\n")
        self.write("src.txt", "one\nTWO\nthree\n")
        self.g("commit", "-q", "-am", "app")
        app = self.g("rev-parse", "HEAD")
        self.g("checkout", "-q", "main")
        self.write(".github/workflows/ci.yml", "their ci\n")
        self.g("commit", "-q", "-am", "upstream workflow")
        up = self.g("rev-parse", "HEAD")
        self.g("checkout", "-q", "--detach", app)
        self.assertEqual(self.merge(app, up), 0)
        self.assertEqual((self.dir / ".github/workflows/ci.yml").read_text(), "our ci\n")
        # Now a real source conflict.
        self.g("checkout", "-q", "main")
        self.write("src.txt", "one\n2\nthree\n")
        self.g("commit", "-q", "-am", "upstream source")
        up2 = self.g("rev-parse", "HEAD")
        self.g("checkout", "-q", "--detach", app)
        self.assertEqual(self.merge(app, up2), 1)

    def test_upstream_already_in_mac_app_is_built_as_is(self):
        self.g("checkout", "-q", "app")
        self.write("app.txt", "ours\n")
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "app")
        app = self.g("rev-parse", "HEAD")
        up = self.g("rev-parse", "main")
        self.assertEqual(self.merge(app, up), 0)
        self.assertEqual(self.g("rev-parse", "HEAD"), app)

    def test_wrong_checkout_is_refused(self):
        self.g("checkout", "-q", "app")
        head = self.g("rev-parse", "HEAD")
        self.assertEqual(self.merge(head.replace(head[0], "f" if head[0] != "f" else "e", 1), head), 1)


if __name__ == "__main__":
    unittest.main()
