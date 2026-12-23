"""Tests for tools/release_plan.py: numbering, detection and the merge. No network."""

import importlib.util
import io
import os
import re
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
        self.assertEqual(plan.parse_tag("v2.0.3-pre-release.12"), ("main", "2.0.3", 12))
        for bad in ("v2.0.3", "2.0.3-mac", "v2.0-mac", "v02.0.3-mac", "v2.0.3-pre-release.01", "v2.0.3-pre-release.",
                    "v2.0.3-pre-release.0x", "v2.0.3-mac\n", "v2.0.3-pre-release.0-rc", "signing-test-1"):
            self.assertIsNone(plan.parse_tag(bad), bad)

    def test_latest_stable_ignores_drafts_prereleases_and_odd_tags(self):
        releases = [release("v2.0.3"), release("v2.0.10"), release("v2.0.9"), release("v2.1.0", draft=True),
                    release("v3.0.0", prerelease=True), release("v2.9.9-beta"), release("nightly"),
                    release("v2.0.4-mac")]
        self.assertEqual(plan.latest_stable(releases), ("2.0.10", "v2.0.10"))
        self.assertIsNone(plan.latest_stable([release("v1.0.0", draft=True)]))

    def test_first_number_is_zero_then_next_unused(self):
        self.assertEqual(plan.next_main_number("2.0.3", []), 0)
        self.assertEqual(plan.next_main_number("2.0.3", ["v2.0.3-pre-release.0", "v2.0.3-pre-release.1"]), 2)
        # A gap is never reused.
        self.assertEqual(plan.next_main_number("2.0.3", ["v2.0.3-pre-release.0", "v2.0.3-pre-release.4"]), 5)

    def test_number_restarts_for_a_new_upstream_release(self):
        tags = ["v2.0.3-pre-release.0", "v2.0.3-pre-release.1"]
        self.assertEqual(plan.next_main_number("2.0.4", tags), 0)

    def test_release_builds_do_not_confuse_main_numbering(self):
        tags = ["v2.0.4-mac", "v2.0.3-mac", "v2.0.3", "v2.0.3-pre-release.2", "v2.0.3-main", "v2.0.3-pre-release.x"]
        self.assertEqual(plan.next_main_number("2.0.4", tags), 0)
        self.assertEqual(plan.next_main_number("2.0.3", tags), 3)

    def test_latest_flag_only_when_no_newer_release_build(self):
        self.assertTrue(plan.release_is_latest("2.0.3", []))
        self.assertTrue(plan.release_is_latest("2.0.4", ["v2.0.3-mac"]))
        self.assertFalse(plan.release_is_latest("2.0.3", ["v2.0.4-mac"]))
        self.assertTrue(plan.release_is_latest("2.0.3", ["v2.0.4-pre-release.0"]))


class MainBuilds(unittest.TestCase):
    def test_only_published_marked_main_builds_count(self):
        releases = [build("v2.0.3-pre-release.1", B), build("v2.0.3-pre-release.0", A),
                    release("v2.0.3-pre-release.2", draft=True, body=plan.marker(C, APP)),
                    release("v2.0.3-pre-release.3", prerelease=True, body="no marker"),
                    release("v2.0.4-mac", body=plan.marker(D, APP)),
                    release("v2.0.3-pre-release.4", prerelease=True, body="<!-- orion2re-main-build upstream=abc app=def -->")]
        self.assertEqual([b["tag"] for b in plan.main_builds(releases)], ["v2.0.3-pre-release.0", "v2.0.3-pre-release.1"])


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
    BUILD0 = {"tag": "v2.0.3-pre-release.0", "base": "2.0.3", "number": 0, "upstream": B, "app": APP}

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
        values = dict(kind=kind, repo="me/orion2re", upstream_repo="orion2re/orion2re", version="2.0.4",
                      upstream_sha=B, app_sha=APP, min_os_intel="10.15", min_os_arm="11.0", previous=None, source_sha=C, upstream_tag="v2.0.3")
        values.update(extra)
        return plan.build_notes(**values)

    def test_pre_release_notes(self):
        text = self.args("main")
        self.assertIn(f"https://github.com/orion2re/orion2re/compare/v2.0.3...{B}", text)
        self.assertIn("on the way to 2.0.4", text)
        self.assertIn("newer than upstream's latest release, [v2.0.3](https://github.com/orion2re/orion2re/releases/tag/v2.0.3).", text)
        self.assertNotIn("may show", text)
        self.assertIn(f"commit/{C}", text)
        self.assertIn("drag Orion2 Redone to Applications", text)
        self.assertIn(f"https://github.com/me/orion2re/blob/{C}/{plan.SAVES_HELP}", text)
        self.assertEqual(plan.MARKER.search(text).groups(), (B, APP))
        self.assertIn(f"compare/{A}...{B}", self.args("main", previous=A))
        self.assertIn("since the previous pre-release", self.args("main", previous=A))

    def test_pre_release_that_still_says_the_released_version(self):
        text = self.args("main", version="2.0.3")
        self.assertIn("and still says 2.0.3.", text)

    def test_release_notes_have_no_marker(self):
        text = self.args("release", version="2.0.3")
        self.assertIsNone(plan.MARKER.search(text))
        self.assertIn("release/2.0.3", text)
        self.assertIn("Requires macOS 10.15 or later on Intel Macs, or macOS 11.0 or later on Apple Silicon Macs.", text)

    def test_install_comes_first_then_whats_new_then_about_this_build(self):
        text = self.args("main", whats_new="## What's new\n\n- x\n", workflow_note="Workflows differ.")
        order = [text.index(part) for part in ("Unofficial development build", "## Install", "drag Orion2 Redone",
                                               "You need your own", "Requires macOS", "notarized",
                                               "## What's new", "## About this build", "Build:", "newer than",
                                               "compare/", "Workflows differ.", "Source commit", "Upstream project",
                                               "<!-- orion2re-main-build")]
        self.assertEqual(order, sorted(order))
        self.assertIn("\n- Workflows differ.\n", text)
        release = self.args("release", version="2.0.3", whats_new="## What's new\n\n- x\n")
        self.assertLess(release.index("## Install"), release.index("## What's new"))
        self.assertLess(release.index("## What's new"), release.index("## About this build"))

    def test_a_summary_goes_above_the_mac_app_changes(self):
        news = "## What's new\n\n### Upstream changes\n\n- u\n\n### Mac app changes\n\n- m\n"
        self.assertEqual(plan.add_summary(news, "\n- s\n"), news.replace("- m", "- s\n\n- m"))
        self.assertEqual(plan.add_summary("## What's new\n\n- u\n", "- s"), "## What's new\n\n- s\n\n- u\n")
        self.assertEqual(plan.add_summary(news, " \n"), news)
        with self.assertRaises(plan.PlanError):
            plan.add_summary("", "- s")

    def test_only_whats_new_is_shortened_to_fit_the_body_limit(self):
        news = ["## What's new", ""] + [f"- change {n} " + "x" * 200 for n in range(1000)]
        for kind in ("main", "release"):
            text = self.args(kind, version="2.0.3", whats_new="\n".join(news) + "\n", workflow_note="Workflows differ.")
            self.assertLessEqual(len(text), plan.BODY_LIMIT)
            self.assertIn("The rest of the list was left out", text)
            self.assertIn("- change 0 ", text)
            self.assertNotIn("- change 999 ", text)
            for part in ("## Install", "notarized by Apple.", "## About this build", "Workflows differ.",
                         "Source commit", "Upstream project (GPL source)"):
                self.assertIn(part, text)
            self.assertEqual(bool(plan.MARKER.search(text)), kind == "main")
            self.assertTrue(text.rstrip().endswith("-->" if kind == "main" else "orion2re/orion2re"))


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
        self.assertTrue(self.decide(tags=("v2.0.3-mac", "v2.0.9-pre-release.3", "v2.0.4", "junk"))["todo"])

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
        self.assertEqual(plan.next_main_number("2.0.4", ["v2.0.3-pre-release.5", "v2.0.4-mac"]), 0)


class Derive(unittest.TestCase):
    """Deriving an upstream release plus our release tooling, in throwaway repositories.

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

    def check_result(self, commit, tag_sha, expected_files, version, app):
        self.assertEqual(self.g("rev-list", "--parents", "-n", "1", commit).split()[1:], [tag_sha])
        # The workflow files are mac-app's, which exist unchanged on a branch (GitHub's rule for the token).
        self.assertEqual(self.g("rev-parse", f"{commit}:.github/workflows"), self.g("rev-parse", f"{app}:.github/workflows"))
        self.assertEqual(self.g("show", f"{commit}:VERSION"), version)
        self.assertEqual(sorted(self.g("ls-tree", "-r", "--name-only", commit).split()), sorted(expected_files))
        self.assertEqual(self.g("log", "-1", "--format=%an <%ae>|%cn|%ad", "--date=unix", commit),
                         f"{plan.BOT_NAME} <{plan.BOT_EMAIL}>|{plan.BOT_NAME}|1700000000")

    def test_release_older_than_the_upstream_commit_in_mac_app(self):
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.release, "1.0.1"), 0)
        commit = self.g("rev-parse", "refs/heads/prepared")
        # No upstream code newer than the release: m.txt is gone, VERSION and workflows are the release's.
        self.check_result(commit, self.release, [".github/workflows/ci.yml", ".github/workflows/release-macos-app.yml",
                                                 "VERSION", "app.txt", "r.txt", "src.txt"], "1.0.1", app)
        self.assertEqual(self.g("show", f"{commit}:.github/workflows/ci.yml"), "our ci")

    def test_release_equal_to_the_upstream_commit_in_mac_app(self):
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.main, "1.0.2"), 0)
        commit = self.g("rev-parse", "refs/heads/prepared")
        self.check_result(commit, self.main, [".github/workflows/ci.yml", ".github/workflows/release-macos-app.yml",
                                              "VERSION", "app.txt", "m.txt", "r.txt", "src.txt"], "1.0.2", app)
        # Nothing differs from mac-app, not even the workflow folder.
        self.assertEqual(self.g("diff", "--name-only", app, commit).split(), [])

    def test_release_newer_than_the_upstream_commit_in_mac_app(self):
        app = self.app_on(self.release)
        self.assertEqual(self.derive(app, self.main, "1.0.2"), 0)
        commit = self.g("rev-parse", "refs/heads/prepared")
        self.check_result(commit, self.main, [".github/workflows/ci.yml", ".github/workflows/release-macos-app.yml",
                                              "VERSION", "app.txt", "m.txt", "r.txt", "src.txt"], "1.0.2", app)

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

    def test_a_conflict_only_in_workflow_files_is_resolved_to_mac_app(self):
        # ci.yml differs on both sides (the release and mac-app); mac-app's workflows win, all of them.
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.release, "1.0.1"), 0)
        self.assertEqual(self.g("show", "refs/heads/prepared:.github/workflows/ci.yml"), "our ci")
        self.assertEqual(self.g("ls-tree", "-r", "--name-only", "refs/heads/prepared", ".github/workflows").split(),
                         [".github/workflows/ci.yml", ".github/workflows/release-macos-app.yml"])

    def test_wrong_version_is_refused(self):
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.release, "1.0.9"), 1)

    def test_verify_derived_rejects_a_tampered_commit(self):
        app = self.app_on(self.main)
        self.assertEqual(self.derive(app, self.release, "1.0.1"), 0)
        good = self.g("rev-parse", "refs/heads/prepared")
        os.chdir(self.dir)
        self.addCleanup(os.chdir, os.getcwd())
        plan.verify_derived(good, self.release, "1.0.1", app)
        # A commit that changes a workflow file, or has another parent, or another VERSION.
        tree = self.g("rev-parse", f"{good}^{{tree}}")
        bad_parent = self.g("commit-tree", tree, "-p", self.main, "-m", "x")
        with self.assertRaises(plan.PlanError):
            plan.verify_derived(bad_parent, self.release, "1.0.1", app)
        with self.assertRaises(plan.PlanError):
            plan.verify_derived(good, self.release, "1.0.2", app)
        self.g("checkout", "-q", "--detach", good)
        self.commit({".github/workflows/ci.yml": "tampered\n"}, "tamper")
        with self.assertRaises(plan.PlanError):
            plan.verify_derived(self.g("rev-parse", "HEAD"), self.release, "1.0.1", app)
        # Upstream's workflows instead of mac-app's are refused too.
        self.g("checkout", "-q", "--detach", self.release)
        theirs = self.g("commit-tree", self.g("rev-parse", f"{self.release}^{{tree}}"), "-p", self.release, "-m", "x")
        with self.assertRaises(plan.PlanError):
            plan.verify_derived(theirs, self.release, "1.0.1", app)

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


class WhatsNewRepo(unittest.TestCase):
    """Base: a throwaway repository, the current directory for the code under test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "repo"
        self.dir.mkdir()
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        self.g("init", "-q", "-b", "main")
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Nothing may reach the network: the commits and tags are all local.
        real = plan.git

        def offline(*args, check=True):
            if args[:1] == ("fetch",):
                return subprocess.CompletedProcess(args, 1, "", "offline")
            return real(*args, check=check)

        patcher = mock.patch.object(plan, "git", offline)
        patcher.start()
        self.addCleanup(patcher.stop)

    def g(self, *args):
        return git(self.dir, *args, env=self.env)

    def commit(self, message, files=None):
        for name, text in (files or {"f.txt": message}).items():
            path = self.dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.g("add", "-A")
        self.g("commit", "-q", "-m", message)
        return self.g("rev-parse", "HEAD")

    def tag(self, name, sha=None):
        self.g("update-ref", f"refs/upstream/tags/{name}", sha or self.g("rev-parse", "HEAD"))


class Escaping(unittest.TestCase):
    def test_hostile_subjects_render_as_plain_text(self):
        hostile = ["@everyone and @octocat please see #123 and org/repo#9 and GH-5",
                   "<script>alert(1)</script> <img src=x onerror=y>",
                   "[click](http://evil.example) ![x](http://evil.example/a.png) https://evil.example www.evil.example",
                   "**bold** _it_ `code` ~~s~~ | table | \\ back",
                   "::set-output name=x::y\n::add-mask::z",
                   "fixes deadbeef1234 and a@b.example"]
        for text in hostile:
            out = plan.escape_markdown(text)
            self.assertNotIn("\n", out)
            self.assertFalse(re.search(r"(?<!\\)[<>`*_\[\]]", out), out)
            self.assertNotRegex(out, r"@[A-Za-z]")
            self.assertNotRegex(out, r"#\d")
            self.assertNotRegex(out, r"(?i)https?://|www\.")
            self.assertNotRegex(out, r"[0-9a-f]{7}")

    def test_control_characters_and_length(self):
        out = plan.escape_markdown("a\r\nb\x00c\u202ed" + "x" * 500)
        self.assertNotRegex(out, r"[\r\n\x00\u202e]")
        self.assertLessEqual(len(out), 205)
        self.assertTrue(out.endswith("\u2026"))

    def test_summary_log_lines_are_prefixed(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            plan.write_summary("a\n::error::boom")
        self.assertEqual(out.getvalue().splitlines(), ["summary| a", "summary| ::error::boom"])


class Changelog(unittest.TestCase):
    TEXT = ("# Changelog\n\n## 2.0.10\n\nten\n\n## 2.0.3\n\n### Fixes\n\n- three\n\n### macOS\n\n- mac three\n\n"
            "### Other\n\n- other three\n\n```\n## 9.9.9\n```\n\n## 2.0.1\n\none\n\n## Notes\n\nnot a version\n")

    def sections(self):
        return dict((v, trim) for v, trim in plan.changelog_sections(self.TEXT))

    def test_exact_versions_first_middle_last(self):
        found = self.sections()
        self.assertEqual(list(found), ["2.0.10", "2.0.3", "2.0.1"])
        self.assertEqual(plan.trim_blank(found["2.0.10"]), ["ten"])
        self.assertEqual(plan.trim_blank(found["2.0.1"]), ["one"])
        self.assertIn("- three", found["2.0.3"])
        self.assertIn("## 9.9.9", found["2.0.3"])  # inside a code block
        self.assertNotIn("not a version", "\n".join(found["2.0.1"]))

    def test_missing_version_and_empty_text(self):
        self.assertNotIn("2.0.2", self.sections())
        self.assertEqual(plan.changelog_sections(""), [])

    def test_macos_split(self):
        upstream, mac = plan.split_macos(self.sections()["2.0.3"])
        self.assertEqual(mac, ["- mac three"])
        self.assertIn("- three", upstream)
        self.assertIn("- other three", upstream)
        self.assertNotIn("- mac three", upstream)
        self.assertEqual(plan.split_macos(["- a"]), (["- a"], []))


class RenderLinks(unittest.TestCase):
    def render(self, line, kind_of=None, shift=1, repo="orion2re/orion2re", ref="v2.0.3"):
        links = plan.LinkContext(repo, ref, kind_of)
        return plan.render_changelog([line], links, f"https://github.com/{repo}/issues", shift)[0]

    def test_relative_links_become_absolute_at_the_tag(self):
        out = self.render("See [Interface](manual/user-facing-changes/interface.md#auto-backup).")
        self.assertIn("(https://github.com/orion2re/orion2re/blob/v2.0.3/docs/content/manual/user-facing-changes/interface.md#auto-backup)", out)
        self.assertIn("(https://github.com/orion2re/orion2re/blob/v2.0.3/docs/content/x.md)", self.render("[x](./a/../x.md)"))
        self.assertIn("(https://github.com/orion2re/orion2re/blob/v2.0.3/README.md)", self.render("[x](/README.md)"))

    def test_images_use_raw_urls_and_own_anchors_the_changelog(self):
        self.assertIn("![shot](https://raw.githubusercontent.com/orion2re/orion2re/v2.0.3/docs/content/img/a.png)",
                      self.render("![shot](img/a.png)"))
        self.assertIn("(https://github.com/orion2re/orion2re/blob/v2.0.3/docs/content/changelog.md#fixes)", self.render("[f](#fixes)"))

    def test_unresolvable_links_become_plain_text(self):
        for dest in ("../../../outside.md", "javascript:alert(1)", "weird$name.md", "page.md?x=1"):
            self.assertEqual(self.render(f"see [the text]({dest}) now"), "see the text now", dest)
        gone = self.render("[x](missing.md) ![y](missing.png)", kind_of=lambda path: None)
        self.assertEqual(gone, "x y")
        self.assertIn("https://github.com/o/r/blob/v2.0.3/docs/content/a.md", self.render("[x](a.md)", kind_of=lambda p: "?", repo="o/r"))
        self.assertIn("/tree/", self.render("[x](dir)", kind_of=lambda p: "tree"))

    def test_absolute_links_stay(self):
        self.assertEqual(self.render("[x](https://example.com/a?b=1 \"t\")"), '[x](https://example.com/a?b=1 "t")')

    def test_mentions_and_issue_references_are_neutralized(self):
        out = self.render("Thanks @octocat, fixes #123 and other/repo#4, GH-7. Code `@keep #1` stays.")
        self.assertNotRegex(out.replace("`@keep #1`", ""), r"@[A-Za-z]")
        self.assertIn("[#123](https://github.com/orion2re/orion2re/issues/123)", out)
        self.assertNotRegex(out, r"repo#\d")
        self.assertNotRegex(out, r"GH-\d")
        self.assertIn("`@keep #1`", out)
        self.assertIn("(https://github.com/me/fork/issues/5)", self.render("fix #5", repo="me/fork"))

    def test_html_is_escaped_but_autolinks_stay(self):
        out = self.render("<b>x</b> <script>y</script> <https://example.com/a>")
        self.assertNotIn("<b>", out)
        self.assertNotIn("<script>", out)
        self.assertIn("<https://example.com/a>", out)

    def test_headings_move_down_and_code_blocks_are_left_alone(self):
        links = plan.LinkContext("o/r", "v1")
        out = plan.render_changelog(["### Fixes", "```", "### not a heading", "@x #1 [a](b.md)", "```", "#### Deep"], links, "u", 1)
        self.assertEqual(out, ["#### Fixes", "```", "### not a heading", "@x #1 [a](b.md)", "```", "##### Deep"])
        self.assertEqual(plan.render_changelog(["##### Deep"], links, "u", 3), ["###### Deep"])

    def test_the_rest_of_upstream_wording_is_unchanged(self):
        line = "- Fixed a bug (it was bad), \"quoted\" & more -- really."
        self.assertEqual(self.render(line), line)

    def test_limit_cuts_at_a_bullet_boundary(self):
        lines = [f"- item {i} " + "x" * 50 for i in range(100)]
        out = plan.limit_lines(lines, 500, "MORE")
        self.assertEqual(out[-1], "MORE")
        self.assertTrue(all(line.startswith("- item") for line in out[:-2]))
        self.assertLess(len(out), 20)
        self.assertEqual(plan.limit_lines(lines[:3], 500, "MORE"), lines[:3])
        fenced = ["- a", "```", "x" * 100, "", "- inside", "```", "- b", "- c"]
        cut = plan.limit_lines(fenced, 10, "MORE")
        self.assertEqual(cut, ["- a", "```", "x" * 100, "", "- inside", "```", "", "MORE"])


class WhatsNewMain(WhatsNewRepo):
    URL = "https://github.com/orion2re/orion2re"

    def make(self, count=3):
        """release R, then upstream commits u1.. on main, then a mac-app branch."""
        self.release = self.commit("release")
        self.tag("v2.0.3", self.release)
        self.ups = [self.commit(f"upstream {i}") for i in range(count)]
        return self.ups[-1] if self.ups else self.release

    def text(self, upstream, app=None, previous="", previous_app=""):
        app = app or upstream
        return plan.whats_new_text("main", "me/orion2re", "orion2re/orion2re", "2.0.4", upstream, app, app, "v2.0.3",
                                   previous, previous_app)

    def test_first_pre_release_counts_from_the_release_newest_first(self):
        tip = self.make()
        text = self.text(tip)
        self.assertTrue(text.startswith("## What's new\n\n### Upstream changes\n"))
        bullets = [line for line in text.splitlines() if line.startswith("- ")]
        self.assertEqual([b.split(" (")[0] for b in bullets], ["- upstream 2", "- upstream 1", "- upstream 0"])
        self.assertIn(f"([`{self.ups[2][:7]}`]({self.URL}/commit/{self.ups[2]}))", bullets[0])
        self.assertIn(f"since upstream release v2.0.3 ([compare]({self.URL}/compare/v2.0.3...{tip}))", text)
        self.assertNotIn("Mac app changes", text)

    def test_counts_from_the_newest_earlier_pre_release_whatever_its_version(self):
        tip = self.make()
        text = self.text(tip, previous=self.ups[0])
        bullets = [line for line in text.splitlines() if line.startswith("- ")]
        self.assertEqual(len(bullets), 2)
        self.assertIn("since the previous pre-release", text)
        self.assertIn(f"compare/{self.ups[0]}...{tip}", text)

    def test_a_previous_build_older_than_the_release_is_ignored(self):
        old = self.commit("old")
        tip = self.make()
        text = self.text(tip, previous=old)
        self.assertIn("since upstream release v2.0.3", text)
        self.assertEqual(len([line for line in text.splitlines() if line.startswith("- ")]), 3)

    def test_nothing_new_and_unknown_previous(self):
        tip = self.make()
        self.assertIn("No new upstream commits.", self.text(tip, previous=tip))
        self.assertIn("could not be made here", self.text(tip, previous="9" * 40))

    def test_cap_and_the_more_line(self):
        tip = self.make(count=0)
        for i in range(60):
            tip = self.commit(f"c{i}")
        text = self.text(tip)
        bullets = [line for line in text.splitlines() if line.startswith("- ")]
        self.assertEqual(len(bullets), 51)
        self.assertTrue(bullets[0].startswith("- c59"))
        self.assertEqual(bullets[-1], f"- \u2026and 10 more: [all changes]({self.URL}/compare/v2.0.3...{tip})")
        self.assertLess(len(text), plan.WHATS_NEW_BUDGET)

    def test_hostile_subjects_cannot_notify_or_link(self):
        self.make(count=0)
        tip = self.commit("@everyone fix #12 <script>x</script> [a](http://evil) deadbeef123")
        text = self.text(tip)
        line = next(line for line in text.splitlines() if line.startswith("- "))
        self.assertNotRegex(line, r"@[A-Za-z]|#\d|<script>|\]\(http://evil|deadbeef")
        self.assertEqual(sum(line.startswith("- ") for line in text.splitlines()), 1)

    def test_merge_commits_are_not_listed(self):
        self.make(count=1)
        self.g("checkout", "-q", "-b", "side", self.release)
        self.commit("side work", {"side.txt": "s"})
        self.g("checkout", "-q", "main")
        self.g("merge", "-q", "--no-ff", "-m", "Merge side", "side")
        tip = self.g("rev-parse", "HEAD")
        text = self.text(tip)
        self.assertNotIn("Merge side", text)
        self.assertIn("side work", text)

    def test_mac_app_changes_exclude_upstream_and_the_previous_build(self):
        tip = self.make(count=1)
        self.g("checkout", "-q", "-b", "mac-app", tip)
        old_app = self.commit("mac old")
        self.g("merge", "-q", "--no-ff", "-m", "Merge main", "main")
        new_upstream = self.g("rev-parse", "HEAD")  # a merge: only for ancestry
        self.commit("mac new 1")
        app = self.commit("mac new 2")
        text = self.text(tip, app=app, previous=tip, previous_app=old_app)
        section = text.split("### Mac app changes", 1)[1]
        bullets = [line.split(" (")[0] for line in section.splitlines() if line.startswith("- ")]
        self.assertEqual(bullets, ["- mac new 2", "- mac new 1"])
        self.assertIn(f"https://github.com/me/orion2re/commit/{app}", section)
        self.assertIn(f"compare/{old_app}...{app}", section)
        self.assertNotIn("upstream 0", section)

    def test_no_mac_section_for_the_first_build_when_unchanged_or_rewritten(self):
        tip = self.make(count=1)
        self.g("checkout", "-q", "-b", "mac-app", tip)
        app = self.commit("mac work")
        self.assertNotIn("Mac app", self.text(tip, app=app))
        self.assertNotIn("Mac app", self.text(tip, app=app, previous_app=app))
        self.assertNotIn("Mac app", self.text(tip, app=app, previous_app="9" * 40))
        other = self.g("commit-tree", f"{tip}^{{tree}}", "-m", "unrelated")
        self.assertNotIn("Mac app", self.text(tip, app=app, previous_app=other))

    def test_failure_falls_back_to_a_note(self):
        with mock.patch.object(plan, "whats_new_main", side_effect=plan.PlanError("boom")), \
                mock.patch("sys.stderr", io.StringIO()):
            text = plan.whats_new_text("main", "me/r", "o/r", "2.0.4", A, APP, APP)
        self.assertIn("could not be made", text)


class WhatsNewRelease(WhatsNewRepo):
    SITE = "https://github.com/orion2re/orion2re"

    CHANGELOG = """# Changelog

## 2.0.3

### Fixes

- Fixed a thing, see [Interface](manual/overview/a.md#x). Thanks @octocat (#42).

### macOS

- Added the standalone app. See [Standalone](manual/overview/file-locations.md#standalone-macos-app).

## 2.0.2

### Fixes

- Two fix.

## 2.0.1

### Fixes

- One fix.

## 2.0.0

- Zero.
"""

    def setup_repo(self, changelog=None, mac=True):
        self.commit("zero", {"docs/content/changelog.md": "# Changelog\n\n## 2.0.0\n\n- Zero.\n",
                             "docs/content/manual/overview/a.md": "a\n"})
        self.tag("v2.0.2", self.commit("two"))
        self.commit("three a")
        tag = self.commit("three b")
        self.tag("v2.0.3", tag)
        text = changelog if changelog is not None else self.CHANGELOG
        if not mac:
            text = text.replace("### macOS\n\n- Added the standalone app. See [Standalone](manual/overview/file-locations.md#standalone-macos-app).\n\n", "")
        self.source = self.commit("app", {"docs/content/changelog.md": text,
                                          "docs/content/manual/overview/file-locations.md": "f\n"})

    def text(self, previous_release="", previous_tag="v2.0.2"):
        return plan.whats_new_text("release", "me/orion2re", "orion2re/orion2re", "2.0.3", B, APP, self.source,
                                   previous_release=previous_release, previous_tag=previous_tag)

    def test_first_release_has_only_its_own_section_and_the_macos_split(self):
        self.setup_repo()
        text = self.text()
        up, mac = text.split("### Mac app changes")
        self.assertIn("### Upstream changes", up)
        self.assertIn(f"[upstream's changelog at v2.0.3]({self.SITE}/blob/v2.0.3/docs/content/changelog.md)", up)
        self.assertIn(f"[v2.0.3]({self.SITE}/releases/tag/v2.0.3)", up)
        self.assertIn("#### Fixes", up)
        self.assertNotIn("Added the standalone app", up)
        self.assertNotIn("Two fix", up)
        self.assertIn(f"({self.SITE}/blob/v2.0.3/docs/content/manual/overview/a.md#x)", up)
        self.assertNotRegex(up, r"@[A-Za-z]")
        self.assertIn(f"[#42]({self.SITE}/issues/42)", up)
        self.assertIn("- Added the standalone app.", mac)
        # Our own link points at the fork, at the built source.
        self.assertIn(f"(https://github.com/me/orion2re/blob/{self.source}/docs/content/manual/overview/file-locations.md#standalone-macos-app)", mac)

    def test_skipped_versions_are_included_newest_first(self):
        self.setup_repo()
        text = self.text(previous_release="2.0.0")
        self.assertLess(text.index("#### 2.0.3"), text.index("#### 2.0.2"))
        self.assertLess(text.index("#### 2.0.2"), text.index("#### 2.0.1"))
        self.assertNotIn("Zero", text)
        self.assertIn("##### Fixes", text)
        self.assertIn(f"[v2.0.2]({self.SITE}/releases/tag/v2.0.2)", text)
        self.assertIn("Two fix", text)
        # Only the one right after the previous release build: nothing is skipped.
        self.assertNotIn("#### 2.0.2", self.text(previous_release="2.0.2"))

    def test_no_mac_section_without_macos_entries(self):
        self.setup_repo(mac=False)
        self.assertNotIn("Mac app changes", self.text())

    def fallback(self, changelog):
        self.setup_repo(changelog=changelog)
        text = self.text()
        self.assertIn("has no entry for 2.0.3", text)
        self.assertIn(f"[compare]({self.SITE}/compare/v2.0.2...v2.0.3)", text)
        self.assertEqual([line.split(" (")[0] for line in text.splitlines() if line.startswith("- ") and "[`" in line],
                         ["- three b", "- three a"])
        return text

    def test_missing_section_falls_back_to_the_commit_list(self):
        self.fallback("# Changelog\n\n## 2.0.2\n\n- x\n")

    def test_section_with_only_our_entries_falls_back_for_upstream_and_keeps_ours(self):
        text = self.fallback("# Changelog\n\n## 2.0.3\n\n### macOS\n\n- only ours\n")
        self.assertIn("### Mac app changes\n\n- only ours", text)

    def test_empty_section_falls_back(self):
        self.fallback("# Changelog\n\n## 2.0.3\n\n\n## 2.0.2\n\n- x\n")

    def test_no_changelog_at_all_falls_back(self):
        self.commit("bare", {"x": "1"})
        self.tag("v2.0.3")
        self.source = self.g("rev-parse", "HEAD")
        self.assertIn("has no entry for 2.0.3", self.text(previous_tag=""))

    def test_similar_numbers_are_not_confused(self):
        self.setup_repo(changelog="# Changelog\n\n## 2.0.30\n\n- thirty\n\n## 2.0.3\n\n- three\n\n## 2.0.1\n\n- one\n")
        text = self.text()
        self.assertIn("- three", text)
        self.assertNotIn("thirty", text)
        self.assertNotIn("- one", text)

    def test_size_stays_within_the_limit(self):
        big = "# Changelog\n\n## 2.0.3\n\n### Fixes\n\n" + "\n".join(f"- bullet {i} " + "y" * 200 for i in range(2000)) + "\n"
        self.setup_repo(changelog=big)
        text = self.text()
        self.assertLessEqual(len(text), plan.WHATS_NEW_BUDGET)
        self.assertIn("The list continues in [upstream's changelog]", text)
        self.assertNotIn("bullet 1999", text)


class ReleaseHistory(unittest.TestCase):
    def test_previous_release_build_and_upstream_release(self):
        tags = ["v2.0.1-mac", "v2.0.3-mac", "v2.0.4-pre-release.0", "v2.0.5-mac", "v2.0.3-main.0"]
        self.assertEqual(plan.previous_release_version("2.0.4", tags), "2.0.3")
        self.assertEqual(plan.previous_release_version("2.0.10", tags), "2.0.5")
        self.assertIsNone(plan.previous_release_version("2.0.1", tags))
        upstream = [release("v2.0.2"), release("v2.0.3"), release("v2.0.4", draft=True), release("v2.0.1-rc", prerelease=True),
                    release("v2.0.1")]
        self.assertEqual(plan.previous_stable_tag("2.0.3", upstream), "v2.0.2")
        self.assertEqual(plan.previous_stable_tag("2.0.10", upstream), "v2.0.3")
        self.assertIsNone(plan.previous_stable_tag("2.0.1", upstream))


class PreReleaseNames(unittest.TestCase):
    def test_old_main_names_are_ignored_for_numbering_but_still_count_as_built(self):
        self.assertIsNone(plan.parse_tag("v2.0.3-main.0"))
        self.assertEqual(plan.next_main_number("2.0.3", ["v2.0.3-main.0"]), 0)
        self.assertEqual(plan.next_main_number("2.0.4", ["v2.0.3-main.0"]), 0)
        old = build("v2.0.3-main.0", B)
        found = plan.main_builds([old])
        self.assertEqual((found[0]["tag"], found[0]["base"], found[0]["upstream"]), ("v2.0.3-main.0", "2.0.3", B))
        # After the rename (or before it) planning sees the same build.
        renamed = build("v2.0.4-pre-release.0", B)
        self.assertEqual(plan.main_builds([renamed])[0]["upstream"], B)
        self.assertEqual(plan.next_main_number("2.0.4", ["v2.0.4-pre-release.0"]), 1)
        self.assertFalse(decide(main=B, builds=plan.main_builds([old]), release_commit="0" * 40, chain=("0" * 40, A, B))["todo"])
        self.assertFalse(decide(main=B, builds=plan.main_builds([renamed]), release_commit="0" * 40, chain=("0" * 40, A, B))["todo"])

    def test_the_newest_build_across_versions_is_the_previous_one(self):
        builds = plan.main_builds([build("v2.0.3-main.5", A), build("v2.0.4-pre-release.0", B, APP2), build("v2.0.4-pre-release.1", C)])
        self.assertEqual([b["tag"] for b in builds][-1], "v2.0.4-pre-release.1")
        self.assertEqual(builds[-1]["upstream"], C)

    def test_version_comes_from_upstream_main_and_is_checked(self):
        with mock.patch.object(plan, "git") as fake:
            for text, ok in (("2.0.4\n", True), ("2.0\n", False), ("v2.0.4\n", False), ("2.0.4-beta\n", False), ("", False),
                             ("02.0.4\n", False)):
                fake.return_value = subprocess.CompletedProcess([], 0, text, "")
                if ok:
                    self.assertEqual(plan.upstream_version(A), "2.0.4")
                else:
                    with self.assertRaises(plan.PlanError):
                        plan.upstream_version(A)
            fake.return_value = subprocess.CompletedProcess([], 128, "", "missing")
            with self.assertRaises(plan.PlanError):
                plan.upstream_version(A)

    def test_main_equal_to_the_release_is_nothing_to_do_whatever_the_version(self):
        self.assertFalse(decide(main=B, release_commit=B, chain=(A, B))["todo"])


class MergeVersion(Merge):
    def test_the_merged_source_must_have_the_tag_version(self):
        self.write("VERSION", "2.0.3\n")
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "version")
        self.g("branch", "-f", "app", "main")
        self.g("checkout", "-q", "app")
        self.write("app.txt", "ours\n")
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "app")
        app = self.g("rev-parse", "HEAD")
        self.g("checkout", "-q", "main")
        self.write("VERSION", "2.0.4\n")
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "upstream")
        up = self.g("rev-parse", "HEAD")
        self.g("checkout", "-q", "--detach", app)
        previous = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, previous)
        real = plan.git

        def fake(*args, check=True):
            if args[:1] == ("fetch",):
                return subprocess.CompletedProcess(args, 0, "", "")
            if args == ("rev-parse", "FETCH_HEAD"):
                return subprocess.CompletedProcess(args, 0, up + "\n", "")
            return real(*args, check=check)

        def run_merge(version):
            with mock.patch.object(plan, "git", fake), mock.patch.dict(os.environ, self.env), \
                    mock.patch("sys.stderr", io.StringIO()):
                return plan.main(["merge", "--app-sha", app, "--upstream-sha", up, "--date", "1700000000", "--version", version])

        self.assertEqual(run_merge("2.0.3"), 1)
        self.g("reset", "-q", "--hard", app)
        self.assertEqual(run_merge("2.0.4"), 0)


class StaleWorkflows(unittest.TestCase):
    LISTING = "100644 blob " + A + "\tci.yml\n100644 blob " + B + "\trelease-macos-app.yml\n"
    REMOTE = [{"name": "ci.yml", "sha": A}, {"name": "release-macos-app.yml", "sha": B}]

    def test_same_folder_is_not_stale_whatever_the_order(self):
        self.assertFalse(plan.workflows_differ(list(reversed(self.REMOTE)), self.LISTING))

    def test_changed_added_removed_or_missing_folder_is_stale(self):
        self.assertTrue(plan.workflows_differ([dict(self.REMOTE[0], sha=C), self.REMOTE[1]], self.LISTING))
        self.assertTrue(plan.workflows_differ(self.REMOTE + [{"name": "new.yml", "sha": C}], self.LISTING))
        self.assertTrue(plan.workflows_differ(self.REMOTE[:1], self.LISTING))
        self.assertTrue(plan.workflows_differ([], self.LISTING))
        self.assertFalse(plan.workflows_differ([], ""))

    def check(self, remote, listing, ok):
        args = mock.Mock(repo="me/orion2re", app_sha=APP)
        out = io.StringIO()
        with mock.patch.object(plan, "git", return_value=subprocess.CompletedProcess([], 0, listing, "")), \
                mock.patch.object(plan, "gh_json_or_none", return_value=remote), mock.patch("sys.stdout", out):
            if ok:
                plan.cmd_check_workflows(args)
            else:
                with self.assertRaises(plan.PlanError) as caught:
                    plan.cmd_check_workflows(args)
                self.assertIn("mac-app's workflow files changed since this run was started; start a new one", str(caught.exception))

    def test_command_stops_with_a_clear_message(self):
        self.check(self.REMOTE, self.LISTING, True)
        self.check([dict(self.REMOTE[0], sha=C), self.REMOTE[1]], self.LISTING, False)


class WorkflowNotes(WhatsNewRepo):
    def test_differences_from_upstream_workflows_are_stated(self):
        up = self.commit("up", {".github/workflows/ci.yml": "up\n", ".github/workflows/upstream-only.yml": "x\n", "a": "1"})
        ours = self.commit("ours", {".github/workflows/ci.yml": "ours\n", ".github/workflows/release.yml": "r\n"})
        self.g("rm", "-q", ".github/workflows/upstream-only.yml")
        self.g("commit", "-q", "-m", "drop")
        ours = self.g("rev-parse", "HEAD")
        note = plan.workflow_difference(up, ours)
        self.assertIn("this fork's, not upstream's", note)
        for name in ("ci.yml", "release.yml", "upstream-only.yml"):
            self.assertIn(f"`{name}`", note)
        self.assertEqual(plan.workflow_difference(up, up), "")
        same = self.commit("same tree", {"b": "2"})
        self.assertEqual(plan.workflow_difference(ours, same), "")


class WorkflowFile(unittest.TestCase):
    TEXT = (Path(__file__).resolve().parents[2] / ".github/workflows/release-macos-app.yml")

    def setUp(self):
        if not self.TEXT.is_file():
            self.skipTest("this source has no release workflow")
        self.text = self.TEXT.read_text(encoding="utf-8")

    def test_the_stale_check_runs_early_before_signing_and_before_the_tag(self):
        self.assertEqual(self.text.count("release_plan.py check-workflows"), 3)
        jobs = self.text.split("\njobs:\n", 1)[1]
        for job in ("build", "sign", "publish"):
            body = re.split(r"\n  [a-z]+:\n", "\n" + jobs.split(f"\n  {job}:\n", 1)[1])[0]
            first = body.index("check-workflows")
            self.assertIn("env.KIND == 'main' || env.SOURCE_KIND == 'derived'", body)
            if job == "sign":
                self.assertLess(first, body.index("Check the signing secrets"))
            if job == "publish":
                self.assertLess(first, body.index("git -c"))
            if job == "build":
                self.assertLess(first, body.index("Set up Apple Clang"))

    def test_tags_are_pre_releases(self):
        self.assertIn("-pre-release\\.[0-9]+", self.text)
        self.assertNotIn("-main\\.", self.text)
        self.assertIn("pre-release ${TAG##*.}", self.text)


if __name__ == "__main__":
    unittest.main()
