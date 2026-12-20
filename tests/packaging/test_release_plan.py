"""Tests for tools/release_plan.py: numbering, detection and the merge. No network."""

import importlib.util
import io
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


def rjob(step, tag, tag_sha, conclusion=None, app=None):
    name = f"{step} upstream release {tag} {tag_sha}" + (f" {app}" if app else "")
    return {"name": name, "conclusion": conclusion}


class History(unittest.TestCase):
    def test_pending_waiting_and_blocked(self):
        runs = [
            {"id": 1, "status": "waiting", "jobs": [job("Approve main", A)]},
            {"id": 2, "status": "in_progress", "jobs": [job("Approve main", B, "success"), job("Build main", B)]},
            {"id": 3, "status": "completed", "jobs": [job("Approve main", C, "failure")]},
            {"id": 4, "status": "completed", "jobs": [job("Approve main", D, "success"), job("Build main", D, "failure")]},
            {"id": 5, "status": "completed", "jobs": [{"name": "Dry run build main " + A, "conclusion": "failure"}]},
            {"id": 6, "status": "completed", "jobs": [{"name": "Approve main build ${{ x }}", "conclusion": "skipped"}]},
        ]
        states = plan.run_states(runs)
        self.assertEqual((states[("main", A)]["state"], states[("main", A)]["waiting"]), ("pending", [1]))
        self.assertEqual(states[("main", B)]["state"], "pending")
        self.assertEqual(states[("main", B)]["waiting"], [])
        self.assertEqual(states[("main", C)]["state"], "blocked")
        self.assertEqual(states[("main", D)]["state"], "blocked")
        self.assertEqual(set(states), {("main", s) for s in (A, B, C, D)})

    def test_own_run_is_ignored(self):
        runs = [{"id": 7, "status": "in_progress", "jobs": [job("Approve main", A)]}]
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
        states = {("main", C): {"state": "blocked", "waiting": []}}
        self.assertFalse(decide(main=C, builds=[self.BUILD0], states=states)["todo"])
        self.assertTrue(decide(main=C, builds=[self.BUILD0], states=states, event="workflow_dispatch")["todo"])

    def test_a_newer_commit_after_a_failure_builds(self):
        states = {("main", B): {"state": "blocked", "waiting": []}}
        self.assertTrue(decide(main=C, builds=[], states=states, release_commit=A)["todo"])

    def test_a_waiting_run_for_the_same_commit_is_not_duplicated(self):
        states = {("main", C): {"state": "pending", "waiting": [9]}}
        for event in ("schedule", "workflow_dispatch"):
            self.assertFalse(decide(event=event, main=C, states=states, release_commit=A)["todo"])

    def test_a_newer_commit_replaces_only_waiting_runs(self):
        states = {("main", B): {"state": "pending", "waiting": [9]}, ("main", A): {"state": "pending", "waiting": []}}
        result = decide(main=C, states=states, release_commit="0" * 40, chain=("0" * 40, A, B, C))
        self.assertTrue(result["todo"])
        self.assertEqual(result["cancel"], [9])

    def test_dry_run_cancels_nothing(self):
        states = {("main", B): {"state": "pending", "waiting": [9]}}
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

class JobNames(unittest.TestCase):
    def test_tracked_names_round_trip(self):
        names = plan.job_names("main", False, A, APP)
        self.assertEqual(names["prepare"], f"Prepare main {A} {APP}")
        runs = [{"id": 1, "status": "waiting", "jobs": [{"name": n, "conclusion": None} for n in names.values()]}]
        self.assertEqual(set(plan.run_states(runs)), {("main", A)})
        rel = plan.job_names("release", False, B, APP, tag="v2.0.4", scheduled_release=True)
        self.assertEqual(rel["approve"], f"Approve upstream release v2.0.4 {B}")
        runs = [{"id": 1, "status": "waiting", "jobs": [{"name": n, "conclusion": None} for n in rel.values()]}]
        self.assertEqual(set(plan.run_states(runs)), {("release", "v2.0.4", B)})

    def test_dry_runs_and_manual_release_builds_are_not_tracked(self):
        for names in (plan.job_names("main", True, A, APP), plan.job_names("release", False, B, APP, version="2.0.3")):
            runs = [{"id": 1, "status": "completed", "jobs": [{"name": n, "conclusion": "failure"} for n in names.values()]}]
            self.assertEqual(plan.run_states(runs), {})

    def test_names_of_the_first_version_of_the_workflow_still_count(self):
        runs = [{"id": 1, "status": "waiting", "jobs": [{"name": f"Approve main build {A}", "conclusion": None}]}]
        self.assertEqual(plan.run_states(runs)[("main", A)]["waiting"], [1])

    def test_reusable_workflow_prefix_is_accepted(self):
        runs = [{"id": 1, "status": "waiting", "jobs": [{"name": f"lane / Approve main {A}", "conclusion": None}]}]
        self.assertEqual(plan.run_states(runs)[("main", A)]["waiting"], [1])


class ReleaseRequests(unittest.TestCase):
    STABLE = ("2.0.4", "v2.0.4")

    def decide(self, tags=("v2.0.3-mac",), states=None, app=APP, stable=STABLE, tag_sha=B):
        return plan.decide_release(stable, list(tags), tag_sha, app, states or {})

    def test_new_release_is_requested(self):
        result = self.decide()
        self.assertTrue(result["todo"])

    def test_existing_or_older_release_builds_are_never_backfilled(self):
        self.assertFalse(self.decide(tags=("v2.0.4-mac",))["todo"])
        self.assertFalse(self.decide(tags=("v2.0.5-mac",))["todo"])
        self.assertFalse(self.decide(tags=("v2.0.4-mac", "v2.0.3-mac"))["todo"])

    def test_main_tags_and_other_tags_do_not_count_as_release_builds(self):
        self.assertTrue(self.decide(tags=("v2.0.3-mac", "v2.0.9-main.3", "v2.0.4", "junk"))["todo"])

    def test_first_release_ever(self):
        self.assertTrue(self.decide(tags=())["todo"])

    def test_pending_and_blocked_requests_are_not_repeated(self):
        key = ("release", "v2.0.4", B)
        self.assertFalse(self.decide(states={key: {"state": "pending", "waiting": [3], "prepare_failed": set()}})["todo"])
        self.assertFalse(self.decide(states={key: {"state": "blocked", "waiting": [], "prepare_failed": set()}})["todo"])

    def test_a_conflict_blocks_only_the_same_mac_app_commit(self):
        key = ("release", "v2.0.4", B)
        states = {key: {"state": "ok", "waiting": [], "prepare_failed": {APP}}}
        self.assertFalse(self.decide(states=states, app=APP)["todo"])
        self.assertTrue(self.decide(states=states, app=APP2)["todo"])

    def test_a_different_tag_commit_is_a_new_request(self):
        key = ("release", "v2.0.4", C)
        states = {key: {"state": "blocked", "waiting": [], "prepare_failed": set()}}
        self.assertTrue(self.decide(states=states, tag_sha=B)["todo"])

    def test_waiting_requests_are_replaced_but_only_of_the_same_kind(self):
        states = {("release", "v2.0.3", A): {"state": "pending", "waiting": [4], "prepare_failed": set()},
                  ("release", "v2.0.3", C): {"state": "pending", "waiting": [], "prepare_failed": set()},
                  ("main", D): {"state": "pending", "waiting": [5], "prepare_failed": set()}}
        self.assertEqual(self.decide(states=states)["cancel"], [4])
        # And a main request never cancels a release request.
        result = decide(main=B, states={("release", "v2.0.4", A): {"state": "pending", "waiting": [4], "prepare_failed": set()}},
                        release_commit="0" * 40, chain=("0" * 40, A, B))
        self.assertEqual(result["cancel"], [])

    def test_main_conflict_blocks_only_the_same_mac_app_commit(self):
        states = {("main", B): {"state": "ok", "waiting": [], "prepare_failed": {APP}}}
        self.assertFalse(decide(main=B, states=states, release_commit="0" * 40, chain=("0" * 40, A, B))["todo"])
        self.assertTrue(decide(main=B, states=states, app=APP2, release_commit="0" * 40, chain=("0" * 40, A, B))["todo"])
        self.assertTrue(decide(main=B, states=states, event="workflow_dispatch", release_commit="0" * 40,
                               chain=("0" * 40, A, B))["todo"])

    def test_main_equal_to_the_new_release_commit_is_not_requested(self):
        # Upstream main is the release commit: only the release is asked for.
        self.assertFalse(decide(main=B, release_commit=B, chain=(A, B))["todo"])

    def test_numbering_restarts_after_a_new_release(self):
        self.assertEqual(plan.next_main_number("2.0.4", ["v2.0.3-main.5", "v2.0.4-mac"]), 0)


class Derive(unittest.TestCase):
    """Deriving an upstream release plus our app code, in throwaway repositories.

    History: base commit, then R (the release), then M (later upstream main). mac-app contains M, or
    only R, or (equal case) the release is M itself.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "repo"
        self.dir.mkdir()
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                    "GIT_AUTHOR_NAME": "You", "GIT_AUTHOR_EMAIL": "you@example.com",
                    "GIT_COMMITTER_NAME": "You", "GIT_COMMITTER_EMAIL": "you@example.com"}
        self.g("init", "-q", "-b", "main")
        self.commit({"VERSION": "1.0.0\n", "src.txt": "one\ntwo\nthree\n", ".github/workflows/ci.yml": "ci 0\n"}, "base")
        self.commit({"VERSION": "1.0.1\n", "r.txt": "release\n", ".github/workflows/ci.yml": "ci 1\n"}, "release")
        self.release = self.g("rev-parse", "HEAD")
        self.commit({"VERSION": "1.0.2\n", "m.txt": "newer upstream\n", ".github/workflows/ci.yml": "ci 2\n"}, "main")
        self.main = self.g("rev-parse", "HEAD")
        self.g("update-ref", "refs/upstream/main", self.main)

    def g(self, *args):
        return git(self.dir, *args, env=self.env)

    def commit(self, files, message):
        for name, text in files.items():
            path = self.dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.g("add", "-A")
        self.g("commit", "-q", "-m", message)

    def app_on(self, parent, **extra):
        """A mac-app commit on top of parent (a detached checkout)."""
        self.g("checkout", "-q", "--detach", parent)
        files = {"app.txt": "app\n", ".github/workflows/ci.yml": "our ci\n",
                 ".github/workflows/release-macos-app.yml": "our release workflow\n"}
        files.update(extra)
        self.commit(files, "app")
        return self.g("rev-parse", "HEAD")

    def derive(self, app, tag_sha, version):
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)
        real = plan.git

        def fake(*args, check=True):
            if args[:1] == ("fetch",):
                return subprocess.CompletedProcess(args, 0, "", "")
            if args == ("rev-parse", "FETCH_HEAD"):
                return subprocess.CompletedProcess(args, 0, tag_sha + "\n", "")
            return real(*args, check=check)

        with mock.patch.object(plan, "git", fake), mock.patch.dict(os.environ, self.env):
            return plan.main(["derive", "--app-sha", app, "--tag-sha", tag_sha, "--version", version,
                              "--date", "1700000000"])

    def check_result(self, commit, tag_sha, expected_files, version):
        self.assertEqual(self.g("rev-list", "--parents", "-n", "1", commit).split()[1:], [tag_sha])
        self.assertEqual(self.g("rev-parse", f"{commit}:.github/workflows"), self.g("rev-parse", f"{tag_sha}:.github/workflows"))
        self.assertEqual(self.g("show", f"{commit}:VERSION"), version)
        self.assertEqual(sorted(self.g("ls-tree", "-r", "--name-only", commit).split()), sorted(expected_files))
        self.assertEqual(self.g("log", "-1", "--format=%an <%ae>|%cn|%ad", "--date=unix", commit),
                         f"{plan.BOT_NAME} <{plan.BOT_EMAIL}>|{plan.BOT_NAME}|1700000000")

    def test_release_older_than_the_upstream_commit_in_mac_app(self):
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.release, "1.0.1"), 0)
        commit = self.g("rev-parse", "refs/heads/prepared")
        # No upstream code newer than the release: m.txt is gone, VERSION and workflows are the release's.
        self.check_result(commit, self.release, [".github/workflows/ci.yml", "VERSION", "app.txt", "r.txt", "src.txt"], "1.0.1")
        self.assertEqual(self.g("show", f"{commit}:.github/workflows/ci.yml"), "ci 1")

    def test_release_equal_to_the_upstream_commit_in_mac_app(self):
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.main, "1.0.2"), 0)
        commit = self.g("rev-parse", "refs/heads/prepared")
        self.check_result(commit, self.main, [".github/workflows/ci.yml", "VERSION", "app.txt", "m.txt", "r.txt", "src.txt"], "1.0.2")
        # Only the workflow folder differs from mac-app.
        self.assertEqual(self.g("diff", "--name-only", app, commit).split(),
                         [".github/workflows/ci.yml", ".github/workflows/release-macos-app.yml"])

    def test_release_newer_than_the_upstream_commit_in_mac_app(self):
        app = self.app_on(self.release)
        self.assertEqual(self.derive(app, self.main, "1.0.2"), 0)
        commit = self.g("rev-parse", "refs/heads/prepared")
        self.check_result(commit, self.main, [".github/workflows/ci.yml", "VERSION", "app.txt", "m.txt", "r.txt", "src.txt"], "1.0.2")

    def test_our_changes_to_shared_files_are_kept(self):
        app = self.app_on(self.main, **{"src.txt": "one\ntwo\nthree\nours\n"})
        self.assertEqual(self.derive(app, self.release, "1.0.1"), 0)
        self.assertEqual(self.g("show", "refs/heads/prepared:src.txt"), "one\ntwo\nthree\nours")

    def test_a_conflict_outside_the_workflows_stops_and_names_the_files(self):
        # mac-app edits a file the release lacks (upstream added it later).
        app = self.app_on(self.main, **{"m.txt": "ours\n"})
        out = io.StringIO()
        with mock.patch("sys.stderr", out):
            self.assertEqual(self.derive(app, self.release, "1.0.1"), 1)
        self.assertIn("m.txt", out.getvalue())
        self.assertNotIn("refs/heads/prepared", self.g("for-each-ref", "refs/heads/prepared"))

    def test_a_conflict_only_in_workflow_files_is_resolved_to_the_release(self):
        # ci.yml differs on both sides (the release and mac-app); the release's workflows win.
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.release, "1.0.1"), 0)
        self.assertEqual(self.g("show", "refs/heads/prepared:.github/workflows/ci.yml"), "ci 1")
        self.assertEqual(self.g("ls-tree", "-r", "--name-only", "refs/heads/prepared", ".github/workflows").split(),
                         [".github/workflows/ci.yml"])

    def test_wrong_version_is_refused(self):
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.release, "1.0.9"), 1)

    def test_verify_derived_rejects_a_tampered_commit(self):
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.release, "1.0.1"), 0)
        good = self.g("rev-parse", "refs/heads/prepared")
        os.chdir(self.dir)
        self.addCleanup(os.chdir, os.getcwd())
        plan.verify_derived(good, self.release, "1.0.1")
        # A commit that changes a workflow file, or has another parent, or another VERSION.
        tree = self.g("rev-parse", f"{good}^{{tree}}")
        bad_parent = self.g("commit-tree", tree, "-p", self.main, "-m", "x")
        with self.assertRaises(plan.PlanError):
            plan.verify_derived(bad_parent, self.release, "1.0.1")
        with self.assertRaises(plan.PlanError):
            plan.verify_derived(good, self.release, "1.0.2")
        self.g("checkout", "-q", "--detach", good)
        self.commit({".github/workflows/ci.yml": "tampered\n"}, "tamper")
        with self.assertRaises(plan.PlanError):
            plan.verify_derived(self.g("rev-parse", "HEAD"), self.release, "1.0.1")

    def test_bundle_holds_only_the_new_commit(self):
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.release, "1.0.1"), 0)
        path = Path(self.tmp.name) / "source.bundle"
        self.assertEqual(plan.main(["bundle", "--output", str(path)]), 0)
        info = git(self.dir, "bundle", "list-heads", str(path), env=self.env)
        self.assertIn("refs/heads/prepared", info)
        # A repository that has the release commit can take it.
        other = Path(self.tmp.name) / "other"
        git(Path(self.tmp.name), "clone", "-q", "--no-checkout", str(self.dir), str(other), env=self.env)
        git(other, "fetch", "-q", str(path), "refs/heads/prepared:refs/heads/got", env=self.env)
        self.assertEqual(git(other, "rev-parse", "got^{tree}", env=self.env), self.g("rev-parse", "prepared^{tree}"))

    def test_tag_positions(self):
        self._cd()
        self.assertEqual(plan.tag_position(self.release, self.main), "older")
        self.assertEqual(plan.tag_position(self.main, self.main), "equal")
        self.assertEqual(plan.tag_position(self.main, self.release), "newer")

    def _cd(self):
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)
        return True


if __name__ == "__main__":
    unittest.main()
