#!/usr/bin/env python3
"""Plan and describe the standalone macOS app releases.

Two kinds of build exist (see docs/content/manual/overview/file-locations.md):

* release: upstream's stable release X.Y.Z plus our app code, from the branch
  release/X.Y.Z. Tag v<X.Y.Z>-mac.
* main: the newest upstream main merged into mac-app. Tag
  v<latest stable upstream release>-main.<N>, published as a pre-release.

The decisions are plain functions so tests/packaging/test_release_plan.py can
run them without a network. Only the `plan`, `next-number`, `merge` and
`verify-merge` commands talk to GitHub or git.
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SEMVER = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
RELEASE_TAG = re.compile(rf"^v({SEMVER})-mac\Z")
MAIN_TAG = re.compile(rf"^v({SEMVER})-main\.(0|[1-9][0-9]*)\Z")
UPSTREAM_TAG = re.compile(rf"^v({SEMVER})\Z")
SHA = re.compile(r"^[0-9a-f]{40}\Z")
MARKER = re.compile(r"<!-- orion2re-main-build upstream=([0-9a-f]{40}) app=([0-9a-f]{40}) -->")
# Job names carry what the job is about, so later runs can tell what happened to it. A main build is
# keyed by the upstream commit, a release request by the upstream tag and its commit. Prepare jobs
# also carry the mac-app commit, because a conflict depends on both.
STEPS = ("Prepare", "Approve", "Build", "Sign", "Publish")
JOB_NAME = re.compile(
    r"^(?:.* / )?(Prepare|Approve|Build|Sign|Publish) "
    rf"(?:main(?: build)? ([0-9a-f]{{40}})|upstream release (v{SEMVER}) ([0-9a-f]{{40}}))(?: ([0-9a-f]{{40}}))?\Z")
ENVIRONMENT = "main-release"
BRANCH = "mac-app"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
WORKFLOW_DIR = ".github/workflows"


class PlanError(Exception):
    """A problem the run must stop on, with a message for the person reading the log."""


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def parse_tag(tag):
    """('release', version), ('main', version, number) or None."""
    match = RELEASE_TAG.match(tag)
    if match:
        return ("release", match.group(1))
    match = MAIN_TAG.match(tag)
    if match:
        return ("main", match.group(1), int(match.group(2)))
    return None


def latest_stable(upstream_releases):
    """Highest published stable upstream release as (version, tag); drafts, pre-releases and odd tags are ignored."""
    best = None
    for release in upstream_releases:
        if release.get("draft") or release.get("prerelease"):
            continue
        tag = release.get("tag_name", "")
        match = UPSTREAM_TAG.match(tag)
        if match and (best is None or version_key(match.group(1)) > version_key(best[0])):
            best = (match.group(1), tag)
    return best


def next_main_number(base, tags):
    """0 for the first build of a base version, otherwise one more than any tag ever used."""
    used = [parsed[2] for parsed in map(parse_tag, tags) if parsed and parsed[0] == "main" and parsed[1] == base]
    return max(used) + 1 if used else 0


def release_is_latest(version, tags):
    """A release build is marked Latest unless a newer version already has a release build."""
    return not any(parsed and parsed[0] == "release" and version_key(parsed[1]) > version_key(version)
                   for parsed in map(parse_tag, tags))


def marker(upstream, app):
    return f"<!-- orion2re-main-build upstream={upstream} app={app} -->"


def main_builds(releases):
    """Published main builds, oldest first: dicts with tag, base, number, upstream, app."""
    builds = []
    for release in releases:
        if release.get("draft"):
            continue
        parsed = parse_tag(release.get("tag_name", ""))
        found = MARKER.search(release.get("body") or "")
        if parsed and parsed[0] == "main" and found:
            builds.append({"tag": release["tag_name"], "base": parsed[1], "number": parsed[2],
                           "upstream": found.group(1), "app": found.group(2)})
    return sorted(builds, key=lambda b: (version_key(b["base"]), b["number"]))


def job_names(kind, dry_run, upstream_sha, app_sha, version="", tag="", scheduled_release=False):
    """The names of the jobs of one run, as a dict keyed by lower-case step.

    Tracked (real main builds and requested upstream releases): "<Step> main <sha>" or
    "<Step> upstream release <tag> <tag commit>", Prepare followed by the mac-app commit.
    Dry runs and manual release builds use other names, so they never block anything.
    """
    names = {}
    for step in STEPS:
        if kind == "main" and not dry_run:
            name = f"{step} main {upstream_sha}"
        elif kind == "main":
            name = f"Dry run {step.lower()} main {upstream_sha}"
        elif scheduled_release:
            name = f"{step} upstream release {tag} {upstream_sha}"
        else:
            name = f"{step} release {version}"
        if step == "Prepare" and JOB_NAME.match(name):
            name += f" {app_sha}"
        names[step.lower()] = name
    return names


def run_states(runs, exclude_run_id=None):
    """What earlier runs of the workflow did with each upstream commit or release tag.

    runs: dicts with id, status, jobs [{name, conclusion}]. Returns
    {key: {"state": "pending" | "blocked" | "ok", "waiting": [run ids], "prepare_failed": {mac-app shas}}}
    with key ("main", sha) or ("release", tag, tag commit). A pending run is not finished; one with
    status "waiting" is still at the approval gate, so nothing has been built or signed. Blocked: a
    job after the preparation failed, was cancelled or timed out, which includes an approval that was
    rejected or expired. A failed Prepare job (a merge conflict) only blocks the same mac-app commit.
    """
    bad = ("failure", "cancelled", "timed_out")
    states = {}
    for run in runs:
        if run.get("id") == exclude_run_id:
            continue
        for job in run.get("jobs", []):
            match = JOB_NAME.match(job.get("name", ""))
            if not match:
                continue
            step, main_sha, tag, tag_sha, app = match.groups()
            key = ("main", main_sha) if main_sha else ("release", tag, tag_sha)
            entry = states.setdefault(key, {"state": "ok", "waiting": [], "prepare_failed": set()})
            if run.get("status") != "completed":
                entry["state"] = "pending"
                if run.get("status") == "waiting" and run["id"] not in entry["waiting"]:
                    entry["waiting"].append(run["id"])
            elif job.get("conclusion") in bad:
                if step == "Prepare":
                    if app:
                        entry["prepare_failed"].add(app)
                elif entry["state"] != "pending":
                    entry["state"] = "blocked"
    return states


def waiting_runs(states, kind, keep_key):
    """Runs of this kind still waiting for approval for any key but this one."""
    return sorted({run for key, entry in states.items() if key[0] == kind and key != keep_key
                   for run in entry["waiting"]})


def decide_main(event, dry_run, upstream_main, app_sha, builds, states, is_ancestor, release_commit):
    """Whether a main build is due: {"todo": bool, "reason": str, "cancel": [run ids]}.

    is_ancestor(a, b): a is b or an ancestor of b (commits in the local clone).
    """
    manual = event == "workflow_dispatch"
    key = ("main", upstream_main)
    entry = states.get(key, {})
    state = entry.get("state")
    if state == "pending":
        return {"todo": False, "cancel": [], "reason": "A run for this upstream commit is already waiting or running."}
    if is_ancestor(upstream_main, release_commit):
        return {"todo": False, "cancel": [],
                "reason": "Upstream main has nothing newer than the latest stable release."}
    if not any(is_ancestor(upstream_main, build["upstream"]) for build in builds):
        if not manual and (state == "blocked" or app_sha in entry.get("prepare_failed", ())):
            return {"todo": False, "cancel": [],
                    "reason": "A build of this upstream commit failed, was rejected, or did not merge into this "
                              "mac-app commit before. It waits for a newer upstream commit or a manual start."}
        todo, reason = True, "Upstream main has commits that no published main build has."
    elif manual and builds and builds[-1]["app"] != app_sha:
        todo, reason = True, "mac-app has changed since the last main build (manual start)."
    elif manual and dry_run:
        todo, reason = True, "Dry run of the current state."
    else:
        return {"todo": False, "cancel": [],
                "reason": "Upstream main has no commit that a published main build lacks."}
    # A newer request replaces runs still waiting for approval; never one that has started.
    return {"todo": todo, "reason": reason, "cancel": [] if dry_run else waiting_runs(states, "main", key)}


def decide_release(stable, fork_tags, tag_sha, app_sha, states):
    """Whether the daily check should ask to build upstream's latest stable release.

    stable: (version, tag). Only a release newer than the newest -mac release on the fork counts, and
    never one that already has one. Returns {"todo", "reason", "cancel"}.
    """
    version, tag = stable
    done = [parsed[1] for parsed in map(parse_tag, fork_tags) if parsed and parsed[0] == "release"]
    if f"v{version}-mac" in fork_tags:
        return {"todo": False, "cancel": [], "reason": f"v{version}-mac already exists."}
    if done and version_key(version) <= max(version_key(v) for v in done):
        return {"todo": False, "cancel": [],
                "reason": f"{tag} is not newer than the newest release build; older releases are not backfilled."}
    key = ("release", tag, tag_sha)
    entry = states.get(key, {})
    if entry.get("state") == "pending":
        return {"todo": False, "cancel": [], "reason": f"A request for {tag} ({tag_sha[:10]}) is already waiting or running."}
    if entry.get("state") == "blocked":
        return {"todo": False, "cancel": [],
                "reason": f"A build of {tag} ({tag_sha[:10]}) failed or was rejected before. It waits for a manual start."}
    if app_sha in entry.get("prepare_failed", ()):
        return {"todo": False, "cancel": [],
                "reason": f"{tag} did not merge with this mac-app commit before. It waits for a new mac-app commit or a manual start."}
    return {"todo": True, "reason": f"Upstream has a new stable release {tag} without a release build.",
            "cancel": waiting_runs(states, "release", key)}


CI_WORKFLOW_FILE = "ci.yml"
CI_WORKFLOW_PATH = ".github/workflows/ci.yml"


def release_ci_status(runs, sha):
    """The state of the CI workflow for a push of exactly this commit: (state, message).

    runs: workflow runs as the API lists them. Only runs of the workflow file ci.yml (by path, not by
    display name) for a push with this head commit count. The newest such run decides, and a rerun of
    a failed run replaces its result. state: "success", "failure", "running" or "missing".
    """
    mine = [r for r in runs if r.get("event") == "push" and r.get("head_sha") == sha
            and str(r.get("path", "")).split("@")[0] == CI_WORKFLOW_PATH]
    if not mine:
        return "missing", f"No CI run of {CI_WORKFLOW_PATH} for a push of {sha[:10]}. Push the release branch and wait for CI."
    run = max(mine, key=lambda r: (r.get("created_at", ""), r.get("id", 0)))
    url = run.get("html_url", "")
    if run.get("status") != "completed":
        return "running", f"CI for {sha[:10]} is still {run.get('status')}: {url}"
    if run.get("conclusion") != "success":
        return "failure", f"CI for {sha[:10]} finished as {run.get('conclusion')}: {url}"
    return "success", f"CI passed for {sha[:10]}: {url}"


def environment_problems(environment, policies):
    """Why the approval environment cannot be trusted to hold a run. environment: the REST
    answer (None when it does not exist), policies: its deployment branch names."""
    if environment is None:
        return [f"The environment '{ENVIRONMENT}' does not exist, and GitHub would create it without protection."]
    problems = []
    rules = environment.get("protection_rules") or []
    reviewers = [r for rule in rules if rule.get("type") == "required_reviewers"
                 for r in (rule.get("reviewers") or [])]
    if not reviewers:
        problems.append(f"The environment '{ENVIRONMENT}' has no required reviewer, so nothing would wait for approval.")
    branch_policy = environment.get("deployment_branch_policy")
    if not branch_policy or not branch_policy.get("custom_branch_policies"):
        problems.append(f"The environment '{ENVIRONMENT}' must allow only the selected branch {BRANCH}.")
    elif sorted(policies) != [BRANCH]:
        problems.append(f"The deployment branches of '{ENVIRONMENT}' must be exactly {BRANCH}, not {sorted(policies)}.")
    return problems


def build_notes(kind, repo, upstream_repo, version, upstream_sha, app_sha, min_os, previous, source_sha,
                app_version=None, source_kind="existing"):
    """Release notes. previous: for a main build, the upstream commit of the previous
    main build of this version, or None for the first one (compared with the upstream release)."""
    site = f"https://github.com/{upstream_repo}"
    if kind == "release":
        built = (f"[release/{version}](https://github.com/{repo}/tree/release/{version})" if source_kind == "existing"
                 else "merged automatically from mac-app, see the source commit below")
        lines = [f"Unofficial build of Orion2 Redone {version} with changes. It is not made or endorsed by the upstream project.",
                 "",
                 f"- Build: upstream release v{version} plus the standalone macOS app code ({built}).",
                 f"- Upstream release: {site}/releases/tag/v{version}"]
    else:
        old = previous or f"v{version}"
        since = "the previous main build" if previous else f"upstream release v{version}"
        lines = ["Unofficial development build of Orion2 Redone with changes. It is not made or endorsed by the upstream project, "
                 "and it may be unfinished.",
                 "",
                 f"- Build: upstream main at commit [`{upstream_sha[:10]}`]({site}/commit/{upstream_sha}), newer than "
                 f"upstream release v{version}, merged with our standalone macOS app code "
                 f"([mac-app `{app_sha[:10]}`](https://github.com/{repo}/commit/{app_sha})).",
                 f"- Upstream changes since {since}: {site}/compare/{old}...{upstream_sha}"]
        if app_version:
            lines.append(f"- The app may show upstream's next version number ({app_version}), because upstream main "
                         f"has already moved past v{version}.")
    lines += ["- You need your own original Master of Orion II game files. They are not included.",
              "- To install, open the disk image and drag Orion2 Redone to Applications.",
              "- Apple Silicon Macs only.",
              f"- Requires macOS {min_os} or later.",
              "- Signed with a Developer ID and notarized by Apple.",
              "",
              f"Source commit (exactly what was built): https://github.com/{repo}/commit/{source_sha}",
              "",
              f"Upstream project (GPL source): {site}"]
    if kind == "main":
        lines += ["", marker(upstream_sha, app_sha)]
    return "\n".join(lines) + "\n"


# --- GitHub and git access -------------------------------------------------------------

def run(command, env=None, check=True):
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise PlanError(f"{' '.join(command[:3])} failed: {(result.stderr or result.stdout).strip()}")
    return result


def gh_json(path, paginate=False):
    result = run(["gh", "api", path] + (["--paginate", "--slurp"] if paginate else []))
    data = json.loads(result.stdout or "null")
    if paginate:
        data = [item for page in data for item in (page if isinstance(page, list) else [page])]
    return data


def gh_json_or_none(path):
    result = run(["gh", "api", path], check=False)
    if result.returncode != 0:
        if "404" in result.stderr or "Not Found" in result.stderr:
            return None
        raise PlanError(f"gh api {path} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def git(*args, check=True):
    return run(["git", *args], check=check)


def is_ancestor(a, b):
    """a is b or an ancestor of b; false when b is not in the clone."""
    if a == b:
        return True
    if git("cat-file", "-e", f"{b}^{{commit}}", check=False).returncode != 0:
        return False
    return git("merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def write_output(name, value):
    value = str(value)
    if "\n" in value or "\r" in value:
        raise PlanError(f"output {name} must be one line")
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")
    print(f"{name}={value}")


def write_summary(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    print(text)


def collect_run_history(repo, workflow_file):
    runs = []
    data = gh_json(f"repos/{repo}/actions/workflows/{workflow_file}/runs?per_page=60")
    for item in data.get("workflow_runs", []):
        # Finished runs that succeeded or were skipped cannot block anything.
        if item["status"] == "completed" and item.get("conclusion") not in ("failure", "cancelled", "timed_out"):
            continue
        jobs = gh_json(f"repos/{repo}/actions/runs/{item['id']}/jobs?per_page=100&filter=latest")["jobs"]
        runs.append({"id": item["id"], "status": item["status"],
                     "jobs": [{"name": j["name"], "conclusion": j.get("conclusion")} for j in jobs]})
    return runs


def check_environment(repo):
    environment = gh_json_or_none(f"repos/{repo}/environments/{ENVIRONMENT}")
    policies = []
    if environment is not None:
        data = gh_json_or_none(f"repos/{repo}/environments/{ENVIRONMENT}/deployment-branch-policies") or {}
        policies = [p["name"] for p in data.get("branch_policies", [])]
    problems = environment_problems(environment, policies)
    if problems:
        raise PlanError("Builds that need approval cannot run, because approval is not set up: " + " ".join(problems))


def fork_state(repo):
    releases = gh_json(f"repos/{repo}/releases?per_page=100", paginate=True)
    refs = gh_json(f"repos/{repo}/git/matching-refs/tags/v", paginate=True)
    tags = [r["ref"].removeprefix("refs/tags/") for r in refs] + [r.get("tag_name", "") for r in releases]
    return releases, sorted(set(tags))


def emit_plan(kind, names, **values):
    """Write every output the workflow reads; whatever is not given is empty or false."""
    defaults = {"todo": "false", "version": "", "tag": "", "source_sha": "", "upstream_sha": "", "upstream_tag": "",
                "gate": "false", "cancel": "", "prepare": "false", "derive": "false", "run_tests": "false",
                "source_kind": ""}
    defaults.update({k: str(v).lower() if isinstance(v, bool) else v for k, v in values.items()})
    write_output("kind", kind)
    for name, value in defaults.items():
        write_output(name, value)
    for step, name in (names or {}).items():
        write_output(f"name_{step}", name)


def existing_release_branch(repo, version, upstream_url):
    """(branch sha, upstream tag commit) of release/<version> on the fork, checked; None if absent."""
    branch = f"release/{version}"
    ref = f"refs/remotes/origin/{branch}"
    git("fetch", "--no-tags", "--quiet", upstream_url, f"+refs/tags/v{version}:refs/upstream/tags/v{version}")
    upstream_commit = git("rev-parse", f"refs/upstream/tags/v{version}^{{commit}}").stdout.strip()
    if git("rev-parse", "--verify", "--quiet", ref, check=False).returncode != 0:
        return None, upstream_commit
    source = git("rev-parse", ref).stdout.strip()
    if not is_ancestor(upstream_commit, source):
        raise PlanError(f"{branch} ({source[:10]}) does not contain upstream v{version} ({upstream_commit[:10]})")
    file_version = git("show", f"{source}:VERSION").stdout.strip()
    if file_version != version:
        raise PlanError(f"VERSION on {branch} is {file_version}, expected {version}")
    return source, upstream_commit


def branch_ci(repo, source):
    runs = gh_json(f"repos/{repo}/actions/workflows/{CI_WORKFLOW_FILE}/runs"
                   f"?head_sha={source}&event=push&per_page=30").get("workflow_runs", [])
    return release_ci_status(runs, source)


def plan_release(args, upstream_url):
    """A release build started by hand, from the existing branch release/<version>."""
    version = args.version
    if not re.fullmatch(SEMVER, version or ""):
        raise PlanError(f"Version '{version}' must look like 2.0.3 (major.minor.patch, no leading v or zeroes)")
    tag = f"v{version}-mac"
    _, tags = fork_state(args.repo)
    if not args.dry_run and tag in tags:
        raise PlanError(f"Tag or release {tag} already exists; nothing will be replaced")
    upstream_releases = gh_json(f"repos/{args.upstream_repo}/releases?per_page=100", paginate=True)
    if not any(r.get("tag_name") == f"v{version}" and not r.get("draft") and not r.get("prerelease")
               for r in upstream_releases):
        raise PlanError(f"{args.upstream_repo} has no published stable release v{version}")
    source, upstream_commit = existing_release_branch(args.repo, version, upstream_url)
    if source is None:
        raise PlanError(f"The branch release/{version} does not exist on {args.repo}. Create it from upstream's "
                        f"v{version} plus the app code first (see the release documentation), or let the daily "
                        f"check derive it.")
    ci_state, ci_message = branch_ci(args.repo, source)
    if ci_state != "success" and not args.dry_run:
        raise PlanError(f"The tests of release/{version} have not passed. {ci_message}")
    emit_plan("release", job_names("release", args.dry_run, upstream_commit, args.app_sha, version=version),
              todo=True, version=version, tag=tag, source_sha=source, upstream_sha=upstream_commit,
              upstream_tag=f"v{version}", source_kind="existing")
    write_summary(f"### Release build {tag}\n\nSource: `release/{version}` at `{source}`, which contains upstream "
                  f"v{version} at `{upstream_commit}`.\n\nCI ({ci_state}): {ci_message}")


def plan_release_auto(args, upstream_url):
    """The daily check for a new upstream release: ask for approval to build it."""
    releases_upstream = gh_json(f"repos/{args.upstream_repo}/releases?per_page=100", paginate=True)
    stable = latest_stable(releases_upstream)
    if stable is None:
        raise PlanError(f"{args.upstream_repo} has no published stable release")
    version, tag = stable
    _, fork_tags = fork_state(args.repo)
    git("fetch", "--no-tags", "--quiet", upstream_url,
        "+refs/heads/main:refs/upstream/main", f"+refs/tags/{tag}:refs/upstream/tags/{tag}")
    tag_sha = git("rev-parse", f"refs/upstream/tags/{tag}^{{commit}}").stdout.strip()
    states = run_states(collect_run_history(args.repo, args.workflow_file), args.run_id)
    decision = decide_release((version, tag), fork_tags, tag_sha, args.app_sha, states)
    if not decision["todo"]:
        emit_plan("release", None)
        write_summary(f"### Upstream release build: nothing to do\n\n{decision['reason']}")
        return
    source, tag_sha = existing_release_branch(args.repo, version, upstream_url)
    run_tests, ci_message = True, ""
    if source is not None:
        ci_state, ci_message = branch_ci(args.repo, source)
        if ci_state != "success":
            emit_plan("release", None)
            write_summary(f"### Upstream release build: not ready\n\n`release/{version}` exists but its tests have not "
                         f"passed. {ci_message}")
            print(f"::warning::release/{version} is not ready: {ci_message}")
            return
        run_tests = False
    check_environment(args.repo)
    names = job_names("release", False, tag_sha, args.app_sha, tag=tag, scheduled_release=True)
    emit_plan("release", names, todo=True, version=version, tag=f"v{version}-mac", source_sha=source or "",
              upstream_sha=tag_sha, upstream_tag=tag, gate=True, cancel=" ".join(map(str, decision["cancel"])),
              prepare=source is None, derive=source is None, run_tests=run_tests,
              source_kind="existing" if source else "derived")
    where = (f"The branch `release/{version}` already exists on the fork, so it is used unchanged "
             f"(`{source}`). {ci_message}" if source else
             f"The branch `release/{version}` does not exist, so the source is derived: upstream `{tag}` plus our app "
             f"changes, by a three-way merge with mac-app (`{args.app_sha}`). The derivation was checked in the "
             f"preparation job before this approval.")
    write_summary("\n".join([
        f"### UPSTREAM RELEASE build proposed: `v{version}-mac`", "",
        f"This is a build of upstream's stable release **{tag}**, not of upstream main.", "",
        f"- Upstream release: `{tag}` at `{tag_sha}`",
        f"- mac-app: `{args.app_sha}`",
        f"- {where}",
        "- It will be marked Latest.", ""]))


def plan_main(args, upstream_url):
    releases, tags = fork_state(args.repo)
    stable = latest_stable(gh_json(f"repos/{args.upstream_repo}/releases?per_page=100", paginate=True))
    if stable is None:
        raise PlanError(f"{args.upstream_repo} has no published stable release")
    base, base_tag = stable
    git("fetch", "--no-tags", "--quiet", upstream_url,
        "+refs/heads/main:refs/upstream/main", f"+refs/tags/{base_tag}:refs/upstream/tags/{base_tag}")
    upstream_main = git("rev-parse", "refs/upstream/main").stdout.strip()
    release_commit = git("rev-parse", f"refs/upstream/tags/{base_tag}^{{commit}}").stdout.strip()
    builds = main_builds(releases)
    for build in builds:
        if git("cat-file", "-e", f"{build['upstream']}^{{commit}}", check=False).returncode != 0:
            git("fetch", "--no-tags", "--quiet", upstream_url, build["upstream"], check=False)
    states = run_states(collect_run_history(args.repo, args.workflow_file), args.run_id)
    decision = decide_main(args.event, args.dry_run, upstream_main, args.app_sha, builds, states,
                           is_ancestor, release_commit)
    if not decision["todo"]:
        emit_plan("main", None, version=base, upstream_sha=upstream_main)
        write_summary(f"### Main build: nothing to do\n\n{decision['reason']}")
        return
    tag = f"v{base}-main.{next_main_number(base, tags)}"
    if not args.dry_run:
        check_environment(args.repo)
    emit_plan("main", job_names("main", args.dry_run, upstream_main, args.app_sha), todo=True, version=base, tag=tag,
              upstream_sha=upstream_main, upstream_tag=base_tag, gate=not args.dry_run,
              cancel=" ".join(map(str, decision["cancel"])), prepare=True, run_tests=True, source_kind="merge")
    earlier = [b for b in builds if b["base"] == base]
    since = earlier[-1]["upstream"] if earlier else release_commit
    log = git("log", "--max-count=40", "--no-merges", "--format=%h %an: %s", f"{since}..{upstream_main}",
              check=False).stdout.splitlines() if is_ancestor(since, upstream_main) else []
    lines = [f"### Main build proposed: `{tag}`", "", decision["reason"], "",
             "This is a build of upstream MAIN merged into mac-app, published as a pre-release.", "",
             f"- Upstream main: `{upstream_main}`",
             f"- mac-app: `{args.app_sha}`",
             f"- Latest upstream release: `{base_tag}`", "",
             f"Upstream commits since {'the previous main build' if earlier else base_tag} (at most 40):", "", "```"]
    lines += [line.replace("`", "'") for line in log] + ["```", "",
                                                         "The final number is checked again when the release is published."]
    write_summary("\n".join(lines))


def cmd_plan(args):
    if args.event not in ("schedule", "workflow_dispatch"):
        raise PlanError(f"Unexpected event {args.event}")
    if args.ref != f"refs/heads/{BRANCH}":
        raise PlanError(f"Start this workflow on the branch {BRANCH}, not {args.ref}: the signing environment "
                        f"only admits that branch, and the workflow's own scripts come from it.")
    upstream_url = f"https://github.com/{args.upstream_repo}"
    if args.kind == "main":
        plan_main(args, upstream_url)
    elif args.event == "schedule":
        plan_release_auto(args, upstream_url)
    else:
        plan_release(args, upstream_url)


def cmd_next_number(args):
    """At publish time: the final tag, from the live tags."""
    releases, tags = fork_state(args.repo)
    if args.kind == "release":
        tag = f"v{args.version}-mac"
        if tag in tags:
            raise PlanError(f"Tag or release {tag} already exists; nothing will be replaced")
    else:
        tag = f"v{args.version}-main.{next_main_number(args.version, tags)}"
    earlier = [b for b in main_builds(releases) if b["base"] == args.version]
    write_output("tag", tag)
    write_output("latest", str(args.kind == "release" and release_is_latest(args.version, tags)).lower())
    write_output("previous_upstream", earlier[-1]["upstream"] if earlier else "")


def commit_env(date):
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": BOT_NAME, "GIT_AUTHOR_EMAIL": BOT_EMAIL,
                "GIT_COMMITTER_NAME": BOT_NAME, "GIT_COMMITTER_EMAIL": BOT_EMAIL,
                "GIT_AUTHOR_DATE": f"{date} +0000", "GIT_COMMITTER_DATE": f"{date} +0000"})
    return env


def cmd_merge(args):
    """Merge the pinned upstream commit into the checked-out mac-app commit, with mac-app's workflows.

    If mac-app already contains the commit, nothing is merged and the build is of mac-app itself.
    Only .github/workflows is taken from mac-app, so the commit changes no workflow file relative to
    its first parent (GitHub refuses workflow changes pushed with GITHUB_TOKEN) and upstream's
    workflows, which never run here, are not part of the built source. Any other conflict stops the
    run. The result is committed as github-actions[bot].
    """
    for name in ("app_sha", "upstream_sha"):
        if not SHA.match(getattr(args, name)):
            raise PlanError(f"{name} must be a full lowercase commit hash")
    if not re.fullmatch(r"[0-9]{9,11}", args.date):
        raise PlanError("date must be a unix timestamp")
    head = git("rev-parse", "HEAD").stdout.strip()
    if head != args.app_sha:
        raise PlanError(f"The checkout is {head}, not the planned mac-app commit {args.app_sha}")
    git("fetch", "--no-tags", "--quiet", f"https://github.com/{args.upstream_repo}", args.upstream_sha)
    if git("rev-parse", "FETCH_HEAD").stdout.strip() != args.upstream_sha:
        raise PlanError("The fetched upstream commit is not the pinned one")
    if git("merge-base", "--is-ancestor", args.upstream_sha, "HEAD", check=False).returncode == 0:
        # mac-app already contains that upstream commit: it is built and tagged as it is.
        print("mac-app already contains the upstream commit; nothing to merge")
        write_output("commit", head)
        write_output("tree", git("rev-parse", "HEAD^{tree}").stdout.strip())
        return
    env = commit_env(args.date)
    merged = run(["git", "merge", "--no-commit", "--no-ff", "--quiet", args.upstream_sha], env=env, check=False)
    unmerged = git("diff", "--name-only", "--diff-filter=U").stdout.splitlines()
    outside = [name for name in unmerged if not name.startswith(WORKFLOW_DIR + "/")]
    if merged.returncode != 0 and (outside or not unmerged):
        raise PlanError("Merging upstream main into mac-app failed. " + (merged.stdout + merged.stderr).strip()
                        + (" Conflicts: " + ", ".join(outside) if outside else ""))
    git("rm", "-r", "-f", "-q", "--cached", "--ignore-unmatch", "--", WORKFLOW_DIR)
    run(["rm", "-rf", WORKFLOW_DIR])
    git("checkout", "HEAD", "--", WORKFLOW_DIR)
    if git("ls-files", "-u").stdout.strip():
        raise PlanError("Unresolved conflicts remain")
    run(["git", "commit", "--quiet", "-m",
         f"Build mac-app {args.app_sha[:10]} with upstream main {args.upstream_sha[:10]}",
         "-m", "Automated merge for a main build. Workflow files are those of mac-app."], env=env)
    verify_merge(args.app_sha, args.upstream_sha, "HEAD", clean=True)
    git("update-ref", "refs/heads/prepared", "HEAD")
    write_output("commit", git("rev-parse", "HEAD").stdout.strip())
    write_output("tree", git("rev-parse", "HEAD^{tree}").stdout.strip())


def verify_merge(app_sha, upstream_sha, commit, clean=False):
    """The commit merges exactly these two parents, with mac-app's workflows. With clean, the
    working tree is also exactly the committed tree, so what is built is what is tagged."""
    parents = git("rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
    if parents != [app_sha, upstream_sha]:
        raise PlanError(f"Unexpected parents {parents} for {commit}")
    if git("rev-parse", f"{commit}:{WORKFLOW_DIR}").stdout != git("rev-parse", f"{app_sha}:{WORKFLOW_DIR}").stdout:
        raise PlanError("The workflow files differ from mac-app's")
    if clean and git("status", "--porcelain", "--untracked-files=all", "--ignored=no").stdout.strip():
        raise PlanError("The working tree differs from the committed tree")


def replace_workflows(tree, source_commit):
    """The tree with .github/workflows exactly as in source_commit."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmp, "index")}
        run(["git", "read-tree", tree], env=env)
        run(["git", "rm", "-r", "-f", "-q", "--cached", "--ignore-unmatch", "--", WORKFLOW_DIR], env=env)
        if git("rev-parse", "--verify", "--quiet", f"{source_commit}:{WORKFLOW_DIR}", check=False).returncode == 0:
            run(["git", "read-tree", f"--prefix={WORKFLOW_DIR}/", f"{source_commit}:{WORKFLOW_DIR}"], env=env)
        return run(["git", "write-tree"], env=env).stdout.strip()


def tag_position(tag_sha, base):
    """Where upstream's release is compared with the newest upstream main commit mac-app contains."""
    if tag_sha == base:
        return "equal"
    if is_ancestor(tag_sha, base):
        return "older"
    return "newer" if is_ancestor(base, tag_sha) else "diverged"


def derive_tree(app_sha, tag_sha, upstream_main="refs/upstream/main"):
    """Upstream's release plus our app changes: a three-way merge of mac-app into the release commit.

    base: the newest upstream main commit that mac-app contains. ours: the release. theirs: mac-app.
    What upstream changed between base and the release comes from the release, and what mac-app
    changed since base comes from mac-app, so the result has no upstream code newer than the release
    whatever the position of the release (newer than, equal to or older than base). Returns
    (tree, base, conflicted files outside .github/workflows).
    """
    found = git("merge-base", app_sha, upstream_main, check=False)
    if found.returncode != 0:
        raise PlanError("mac-app contains no commit of upstream main, so there is nothing to derive from")
    base = found.stdout.strip()
    merged = run(["git", "merge-tree", "--write-tree", "--name-only", "--merge-base", base, tag_sha, app_sha],
                 check=False)
    if merged.returncode not in (0, 1):
        raise PlanError(f"git merge-tree failed: {merged.stderr.strip()}")
    lines = merged.stdout.split("\n")
    conflicts = []
    if merged.returncode == 1:
        for line in lines[1:]:
            if not line:
                break
            conflicts.append(line)
    outside = [name for name in conflicts if not name.startswith(WORKFLOW_DIR + "/")]
    return lines[0], base, outside


def cmd_derive(args):
    """Make the source of an upstream release that has no release/<version> branch.

    One commit on top of upstream's tag. Its tree is derive_tree, with .github/workflows exactly as in
    the tag: so the commit changes no workflow file relative to its parent (GitHub refuses workflow
    changes pushed with GITHUB_TOKEN), release-macos-app.yml stays out, and the workflows are upstream's.
    The commit is made as github-actions[bot] and stored as refs/heads/prepared.
    """
    for name in ("app_sha", "tag_sha"):
        if not SHA.match(getattr(args, name)):
            raise PlanError(f"{name} must be a full lowercase commit hash")
    if not re.fullmatch(SEMVER, args.version) or not re.fullmatch(r"[0-9]{9,11}", args.date):
        raise PlanError("bad version or date")
    head = git("rev-parse", "HEAD").stdout.strip()
    if head != args.app_sha:
        raise PlanError(f"The checkout is {head}, not the planned mac-app commit {args.app_sha}")
    url = f"https://github.com/{args.upstream_repo}"
    git("fetch", "--no-tags", "--quiet", url, "+refs/heads/main:refs/upstream/main")
    git("fetch", "--no-tags", "--quiet", url, args.tag_sha)
    if git("rev-parse", "FETCH_HEAD").stdout.strip() != args.tag_sha:
        raise PlanError("The fetched upstream release commit is not the pinned one")
    tree, base, conflicts = derive_tree(args.app_sha, args.tag_sha)
    position = tag_position(args.tag_sha, base)
    if conflicts:
        raise PlanError(f"Deriving v{args.version} failed (position of the release against upstream {base[:10]}, "
                        f"which mac-app contains: {position}). Conflicting files: {', '.join(conflicts)}. Make release/{args.version} by hand.")
    tree = replace_workflows(tree, args.tag_sha)
    version = git("show", f"{tree}:VERSION", check=False).stdout.strip()
    if version != args.version:
        raise PlanError(f"VERSION in the derived source is '{version}', expected {args.version}")
    commit = run(["git", "commit-tree", tree, "-p", args.tag_sha, "-m",
                  f"Add the standalone macOS app to upstream {args.version}",
                  "-m", f"Automated derivation from mac-app {args.app_sha[:10]} onto the upstream release "
                        f"commit {args.tag_sha[:10]}. Workflow files are upstream's."],
                 env=commit_env(args.date)).stdout.strip()
    git("update-ref", "refs/heads/prepared", commit)
    verify_derived(commit, args.tag_sha, args.version)
    print(f"position of the release against upstream {base[:10]}, which mac-app contains: {position}")
    write_output("commit", commit)
    write_output("tree", tree)
    write_output("position", position)


def verify_derived(commit, tag_sha, version):
    """One parent, the upstream release commit; its workflows are upstream's; VERSION is right."""
    parents = git("rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
    if parents != [tag_sha]:
        raise PlanError(f"Unexpected parents {parents} for {commit}")
    if git("rev-parse", f"{commit}:{WORKFLOW_DIR}").stdout != git("rev-parse", f"{tag_sha}:{WORKFLOW_DIR}").stdout:
        raise PlanError("The workflow files differ from the upstream release's")
    found = git("show", f"{commit}:VERSION").stdout.strip()
    if found != version:
        raise PlanError(f"VERSION is {found}, expected {version}")


def cmd_verify_derived(args):
    verify_derived(args.commit, args.tag_sha, args.version)
    print(f"{args.commit} is upstream {args.version} ({args.tag_sha[:10]}) plus the app code")


def cmd_bundle(args):
    """Bundle refs/heads/prepared without its parents, which the receiver has or fetches."""
    parents = git("rev-list", "--parents", "-n", "1", "prepared").stdout.split()[1:]
    git("bundle", "create", args.output, "prepared", *[f"^{p}" for p in parents])


def cmd_verify_merge(args):
    verify_merge(args.app_sha, args.upstream_sha, args.commit)
    print(f"{args.commit} merges mac-app {args.app_sha[:10]} and upstream {args.upstream_sha[:10]}")


def cmd_notes(args):
    for name in ("upstream_sha", "app_sha", "source_sha"):
        if not SHA.match(getattr(args, name)):
            raise PlanError(f"{name} must be a full lowercase commit hash")
    notes = build_notes(args.kind, args.repo, args.upstream_repo, args.version, args.upstream_sha, args.app_sha,
                        args.min_os, args.previous or None, args.source_sha, args.app_version or None,
                        args.source_kind)
    Path(args.output).write_text(notes, encoding="utf-8")


def parser():
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = top.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--event", required=True)
    plan.add_argument("--ref", required=True)
    plan.add_argument("--kind", default="release", choices=["release", "main"],
                      help="for a scheduled run, the lane (the two cron entries are one lane each)")
    plan.add_argument("--version", default="")
    plan.add_argument("--dry-run", action="store_true")
    plan.add_argument("--repo", required=True)
    plan.add_argument("--upstream-repo", default="orion2re/orion2re")
    plan.add_argument("--app-sha", required=True)
    plan.add_argument("--run-id", type=int, default=None)
    plan.add_argument("--workflow-file", default="release-macos-app.yml")
    number = sub.add_parser("next-number")
    number.add_argument("--repo", required=True)
    number.add_argument("--kind", required=True, choices=["release", "main"])
    number.add_argument("--version", required=True)
    merge = sub.add_parser("merge")
    merge.add_argument("--app-sha", required=True)
    merge.add_argument("--upstream-sha", required=True)
    merge.add_argument("--upstream-repo", default="orion2re/orion2re")
    merge.add_argument("--date", required=True, help="unix timestamp for the commit")
    verify = sub.add_parser("verify-merge")
    verify.add_argument("--app-sha", required=True)
    verify.add_argument("--upstream-sha", required=True)
    verify.add_argument("--commit", default="HEAD")
    notes = sub.add_parser("notes")
    for name in ("kind", "repo", "version", "upstream-sha", "app-sha", "min-os", "source-sha", "output"):
        notes.add_argument(f"--{name}", required=True)
    notes.add_argument("--upstream-repo", default="orion2re/orion2re")
    notes.add_argument("--previous", default="")
    notes.add_argument("--app-version", default="")
    notes.add_argument("--source-kind", default="existing", choices=["existing", "derived", "merge"])
    derive = sub.add_parser("derive")
    derive.add_argument("--app-sha", required=True)
    derive.add_argument("--tag-sha", required=True)
    derive.add_argument("--version", required=True)
    derive.add_argument("--upstream-repo", default="orion2re/orion2re")
    derive.add_argument("--date", required=True, help="unix timestamp for the commit")
    check = sub.add_parser("verify-derived")
    check.add_argument("--tag-sha", required=True)
    check.add_argument("--version", required=True)
    check.add_argument("--commit", required=True)
    bundle = sub.add_parser("bundle")
    bundle.add_argument("--output", required=True)
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    handlers = {"plan": cmd_plan, "next-number": cmd_next_number, "merge": cmd_merge,
                "verify-merge": cmd_verify_merge, "notes": cmd_notes, "derive": cmd_derive,
                "verify-derived": cmd_verify_derived, "bundle": cmd_bundle}
    try:
        handlers[args.command](args)
    except PlanError as error:
        print(f"::error::{error}" if os.environ.get("GITHUB_ACTIONS") else f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
