#!/usr/bin/env python3
"""Plan and describe the standalone macOS app releases.

Two kinds of build exist (see docs/content/manual/overview/file-locations.md):

* release: upstream's stable release X.Y.Z plus our release tooling, from the branch
  release/X.Y.Z. Tag v<X.Y.Z>-mac.
* main (called pre-release in user-facing text): the newest upstream main merged into mac-app. Tag
  v<VERSION of upstream main>-pre-release.<N>, published as a GitHub pre-release.

The decisions are plain functions so tests/packaging/test_release_plan.py can
run them without a network. Only the `plan`, `next-number`, `merge` and
`verify-merge` commands talk to GitHub or git.
"""

import argparse
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
import tempfile

SEMVER = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
RELEASE_TAG = re.compile(rf"^v({SEMVER})-mac\Z")
MAIN_TAG = re.compile(rf"^v({SEMVER})-pre-release\.(0|[1-9][0-9]*)\Z")
# The first name of pre-releases. Such a release still counts as built (through its marker), but its
# number is never used for numbering.
OLD_MAIN_TAG = re.compile(rf"^v({SEMVER})-main\.(0|[1-9][0-9]*)\Z")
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
    """Published pre-releases (also under their old -main.N names), oldest first: dicts with tag, base,
    number, upstream, app. The newest one is the one the next build is compared with."""
    builds = []
    for release in releases:
        if release.get("draft"):
            continue
        tag = release.get("tag_name", "")
        parsed = parse_tag(tag)
        old = OLD_MAIN_TAG.match(tag)
        if old:
            parsed = ("main", old.group(1), int(old.group(2)))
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
                    "reason": "A pre-release of this upstream commit failed, was rejected, or did not merge into this "
                              "mac-app commit before. It waits for a newer upstream commit or a manual start."}
        todo, reason = True, "Upstream main has commits that no published pre-release has."
    elif manual and builds and builds[-1]["app"] != app_sha:
        todo, reason = True, "mac-app has changed since the last pre-release (manual start)."
    elif manual and dry_run:
        todo, reason = True, "Dry run of the current state."
    else:
        return {"todo": False, "cancel": [],
                "reason": "Upstream main has no commit that a published pre-release lacks."}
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


SAVES_HELP = "docs/content/manual/overview/file-locations.md#updating-from-an-earlier-signed-mac-app"


def build_notes(kind, repo, upstream_repo, version, upstream_sha, app_sha, min_os_intel, min_os_arm, previous, source_sha,
                source_kind="existing", whats_new="", workflow_note="", upstream_tag=None):
    """Release notes.

    version: for a release build the upstream release; for a pre-release the VERSION of upstream main,
    which is also the number in the tag. upstream_tag: for a pre-release, upstream's latest release,
    which the build is newer than. previous: for a pre-release, the upstream commit of the newest
    earlier pre-release, or None (then changes are counted from upstream_tag).
    whats_new: the "What's new" section from whats_new_text (the run summary shows the same text).
    workflow_note: one line on how the source's workflow files differ from upstream's.
    """
    site = f"https://github.com/{upstream_repo}"
    if kind == "release":
        built = (f"[release/{version}](https://github.com/{repo}/tree/release/{version})" if source_kind == "existing"
                 else "merged automatically from mac-app, see the source commit below")
        lines = [f"Unofficial build of Orion2 Redone {version} with changes. It is not made or endorsed by the upstream project.",
                 "",
                 f"- Build: upstream release v{version} plus this fork's release tooling ({built}).",
                 f"- Upstream release: {site}/releases/tag/v{version}"]
    else:
        release = upstream_tag or f"v{version}"
        old = previous or release
        since = "the previous pre-release" if previous else f"upstream release {release}"
        lines = ["Unofficial development build of Orion2 Redone with changes. It is not made or endorsed by the upstream project, "
                 "and it may be unfinished.",
                 "",
                 f"- Build: a pre-release of upstream's main on the way to {version}: upstream main at commit "
                 f"[`{upstream_sha[:10]}`]({site}/commit/{upstream_sha}), merged with this fork's release tooling "
                 f"([mac-app `{app_sha[:10]}`](https://github.com/{repo}/commit/{app_sha})).",
                 f"- It is newer than upstream's latest release, [{release}]({site}/releases/tag/{release})"
                 + (f", and still says {version}." if release == f"v{version}" else "."),
                 f"- Upstream changes since {since}: {site}/compare/{old}...{upstream_sha}"]
    intro, lines = lines[0], lines[2:]
    if workflow_note:
        lines.append(f"- {workflow_note}")
    install = ["## Install", "",
               "- To install, open the disk image and drag Orion2 Redone to Applications.",
               "- You need your own original Master of Orion II game files. They are not included.",
               f"- Requires macOS {min_os_intel} or later on Intel Macs, or macOS {min_os_arm} or later on Apple Silicon Macs.",
               "- Signed with a Developer ID and notarized by Apple.",
               "- Updating from v2.0.3-mac or v2.0.4-pre-release.0? Your old saves will not appear until you "
               f"[move them to the new folder](https://github.com/{repo}/blob/{source_sha}/{SAVES_HELP})."]
    about = ["## About this build", ""] + lines + [
        "", f"Source commit (exactly what was built): https://github.com/{repo}/commit/{source_sha}",
        "", f"Upstream project (GPL source): {site}"]
    tail = ["", marker(upstream_sha, app_sha)] if kind == "main" else []

    def assemble(news_lines):
        news = news_lines + [""] if news_lines else []
        return "\n".join([intro, ""] + install + [""] + news + about + tail) + "\n"

    news_lines = whats_new.rstrip("\n").split("\n") if whats_new else []
    notes = assemble(news_lines)
    if len(notes) > BODY_LIMIT and news_lines:
        # Only "What's new" is shortened: the rest is short and always kept whole.
        more = "The rest of the list was left out. See the links above."
        budget = BODY_LIMIT - len(assemble([])) - len(more) - 100
        full = news_lines
        while True:
            news_lines = limit_lines(full, max(budget, 0), more)
            notes = assemble(news_lines)
            if len(notes) <= BODY_LIMIT or budget <= 0:
                break
            budget -= 1000
    return notes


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
    """To the run summary as it is. The log gets every line prefixed, so that text from commits or
    changelogs can never act as a workflow command."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    print("\n".join("summary| " + line for line in text.splitlines()))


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


def release_context(repo, upstream_repo, kind, version):
    """What the notes compare with, from the live releases: the newest earlier pre-release (its
    upstream commit and its mac-app commit), and for a release build the previous release build and
    upstream's previous stable release."""
    releases, tags = fork_state(repo)
    builds = main_builds(releases)
    context = {"previous_upstream": builds[-1]["upstream"] if builds else "",
               "previous_app": builds[-1]["app"] if builds else "",
               "previous_release": "", "previous_tag": ""}
    if kind == "release":
        context["previous_release"] = previous_release_version(version, tags) or ""
        upstream_releases = gh_json(f"repos/{upstream_repo}/releases?per_page=100", paginate=True)
        context["previous_tag"] = previous_stable_tag(version, upstream_releases) or ""
    return releases, tags, context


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


def summary_whats_new(kind, args, version, upstream_sha, source_sha, upstream_tag=""):
    """The text of the release notes' "What's new" section, for the run summary."""
    _, _, context = release_context(args.repo, args.upstream_repo, kind, version)
    return whats_new_text(kind, args.repo, args.upstream_repo, version, upstream_sha, args.app_sha, source_sha,
                          upstream_tag, context["previous_upstream"], context["previous_app"],
                          context["previous_release"], context["previous_tag"])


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
                        f"v{version} plus our release tooling first (see the release documentation), or let the daily "
                        f"check derive it.")
    ci_state, ci_message = branch_ci(args.repo, source)
    if ci_state != "success" and not args.dry_run:
        raise PlanError(f"The tests of release/{version} have not passed. {ci_message}")
    emit_plan("release", job_names("release", args.dry_run, upstream_commit, args.app_sha, version=version),
              todo=True, version=version, tag=tag, source_sha=source, upstream_sha=upstream_commit,
              upstream_tag=f"v{version}", source_kind="existing")
    write_summary(f"### Release build {tag}\n\nSource: `release/{version}` at `{source}`, which contains upstream "
                  f"v{version} at `{upstream_commit}`.\n\nCI ({ci_state}): {ci_message}\n\n"
                  + summary_whats_new("release", args, version, upstream_commit, source))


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
        "- It will be marked Latest.", "",
        summary_whats_new("release", args, version, tag_sha, source) if source else
        "The list of changes follows in the summary of the preparation job."]))


def upstream_version(upstream_sha):
    """VERSION of the pinned upstream main commit: the number the app reports and the tag uses."""
    shown = git("show", f"{upstream_sha}:VERSION", check=False)
    version = shown.stdout.strip()
    if shown.returncode != 0 or not re.fullmatch(SEMVER, version):
        raise PlanError(f"VERSION at upstream main {upstream_sha[:10]} is {version!r}, not major.minor.patch "
                        f"(for example 2.0.4); a pre-release cannot be named.")
    return version


def plan_main(args, upstream_url):
    releases, tags = fork_state(args.repo)
    stable = latest_stable(gh_json(f"repos/{args.upstream_repo}/releases?per_page=100", paginate=True))
    if stable is None:
        raise PlanError(f"{args.upstream_repo} has no published stable release")
    release_version, base_tag = stable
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
        emit_plan("main", None, version=release_version, upstream_sha=upstream_main)
        write_summary(f"### Pre-release: nothing to do\n\n{decision['reason']}")
        return
    # Named after the version the app reports: VERSION at the pinned upstream commit.
    version = upstream_version(upstream_main)
    tag = f"v{version}-pre-release.{next_main_number(version, tags)}"
    if not args.dry_run:
        check_environment(args.repo)
    emit_plan("main", job_names("main", args.dry_run, upstream_main, args.app_sha), todo=True, version=version, tag=tag,
              upstream_sha=upstream_main, upstream_tag=base_tag, gate=not args.dry_run,
              cancel=" ".join(map(str, decision["cancel"])), prepare=True, run_tests=True, source_kind="merge")
    newer = f" It still says {version}, like the release." if version == release_version else ""
    lines = [f"### Pre-release proposed: `{tag}`", "", decision["reason"], "",
             "This is a build of upstream MAIN merged into mac-app, published as a pre-release.", "",
             f"- Upstream main: `{upstream_main}` (VERSION {version})",
             f"- mac-app: `{args.app_sha}`",
             f"- Newer than upstream's latest release: `{base_tag}`.{newer}", "",
             summary_whats_new("main", args, version, upstream_main, args.app_sha, base_tag), "",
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
    """At publish time: the final tag and what the notes compare with, from the live releases."""
    _, tags, context = release_context(args.repo, args.upstream_repo, args.kind, args.version)
    if args.kind == "release":
        tag = f"v{args.version}-mac"
        if tag in tags:
            raise PlanError(f"Tag or release {tag} already exists; nothing will be replaced")
    else:
        tag = f"v{args.version}-pre-release.{next_main_number(args.version, tags)}"
    write_output("tag", tag)
    write_output("latest", str(args.kind == "release" and release_is_latest(args.version, tags)).lower())
    for name, value in context.items():
        write_output(name, value)


def commit_env(date):
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": BOT_NAME, "GIT_AUTHOR_EMAIL": BOT_EMAIL,
                "GIT_COMMITTER_NAME": BOT_NAME, "GIT_COMMITTER_EMAIL": BOT_EMAIL,
                "GIT_AUTHOR_DATE": f"{date} +0000", "GIT_COMMITTER_DATE": f"{date} +0000"})
    return env


def check_source_version(commit, version):
    """The built app reports VERSION of its source, and the tag says the same number."""
    if not version:
        return
    found = git("show", f"{commit}:VERSION", check=False).stdout.strip()
    if found != version:
        raise PlanError(f"VERSION in the merged source is '{found}', but the pre-release is named after {version}.")


def cmd_merge(args):
    """Merge the pinned upstream commit into the checked-out mac-app commit, with mac-app's workflows.

    If mac-app already contains the commit, nothing is merged and the build is of mac-app itself.
    Only .github/workflows is taken from mac-app, so the commit has exactly mac-app's workflow files
    (GitHub refuses a push with GITHUB_TOKEN of workflow files that are not on a branch unchanged) and
    upstream's workflows, which never run here, are not part of the built source. Any other conflict stops the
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
        check_source_version(head, args.version)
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
    check_source_version("HEAD", args.version)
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

    One commit on top of upstream's tag. Its tree is derive_tree, with .github/workflows exactly as on
    mac-app at app_sha. GitHub refuses a push with the workflow token of workflow files that do not exist
    with the same path and content on a branch of the repository, and mac-app's are on a branch, while
    upstream's may not be. The commit is made as github-actions[bot] and stored as refs/heads/prepared.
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
    tree = replace_workflows(tree, args.app_sha)
    version = git("show", f"{tree}:VERSION", check=False).stdout.strip()
    if version != args.version:
        raise PlanError(f"VERSION in the derived source is '{version}', expected {args.version}")
    commit = run(["git", "commit-tree", tree, "-p", args.tag_sha, "-m",
                  f"Add the signed macOS release tooling to upstream {args.version}",
                  "-m", f"Automated derivation from mac-app {args.app_sha[:10]} onto the upstream release "
                        f"commit {args.tag_sha[:10]}. Workflow files are those of mac-app."],
                 env=commit_env(args.date)).stdout.strip()
    git("update-ref", "refs/heads/prepared", commit)
    verify_derived(commit, args.tag_sha, args.version, args.app_sha)
    print(f"position of the release against upstream {base[:10]}, which mac-app contains: {position}")
    write_output("commit", commit)
    write_output("tree", tree)
    write_output("position", position)


def verify_derived(commit, tag_sha, version, app_sha):
    """One parent, the upstream release commit; its workflows are mac-app's; VERSION is right."""
    parents = git("rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
    if parents != [tag_sha]:
        raise PlanError(f"Unexpected parents {parents} for {commit}")
    if git("rev-parse", f"{commit}:{WORKFLOW_DIR}").stdout != git("rev-parse", f"{app_sha}:{WORKFLOW_DIR}").stdout:
        raise PlanError("The workflow files differ from mac-app's")
    found = git("show", f"{commit}:VERSION").stdout.strip()
    if found != version:
        raise PlanError(f"VERSION is {found}, expected {version}")


def cmd_verify_derived(args):
    verify_derived(args.commit, args.tag_sha, args.version, args.app_sha)
    print(f"{args.commit} is upstream {args.version} ({args.tag_sha[:10]}) plus our release tooling")


def cmd_bundle(args):
    """Bundle refs/heads/prepared without its parents, which the receiver has or fetches."""
    parents = git("rev-list", "--parents", "-n", "1", "prepared").stdout.split()[1:]
    git("bundle", "create", args.output, "prepared", *[f"^{p}" for p in parents])


def cmd_verify_merge(args):
    verify_merge(args.app_sha, args.upstream_sha, args.commit)
    print(f"{args.commit} merges mac-app {args.app_sha[:10]} and upstream {args.upstream_sha[:10]}")


# --- "What's new" -------------------------------------------------------------------------
# One piece of code makes the text, for the run summary (approval) and for the release notes.
# Commit subjects and changelog text are untrusted: they are escaped, never passed to a shell, and
# only ever written to files; the summary printed to the log has every line prefixed.

ZWSP = "\u200b"
COMMIT_CAP = 50
SUBJECT_MAX = 200
WHATS_NEW_BUDGET = 60000
BODY_LIMIT = 125000
CHANGELOG_PATH = "docs/content/changelog.md"
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
VERSION_HEADING = re.compile(rf"^## ({SEMVER})[ \t]*$")
MAC_HEADING = re.compile(r"^### macOS[ \t]*$")
LINK = re.compile(r"(!?)\[([^\]\n]*)\]\(\s*(<[^>\n]*>|(?:[^()\s]|\([^()\s]*\))+)((?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?)\s*\)")
REVISION = re.compile(r"\^?[0-9a-f]{40}(\.\.[0-9a-f]{40})?")


def clean_text(text, limit=SUBJECT_MAX):
    """One line of plain printable characters, at most limit long."""
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "\u2026"


def escape_markdown(text, limit=SUBJECT_MAX):
    """Text that renders as itself: no markup, no HTML, no mention, no issue or commit link."""
    text = clean_text(text, limit)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"[0-9a-fA-F]{7,40}", lambda m: m.group(0)[:6] + ZWSP + m.group(0)[6:], text)
    text = re.sub(r"([\\`*_\[\]()#+!|~$])", lambda m: "\\" + m.group(1) + (ZWSP if m.group(1) == "#" else ""), text)
    text = text.replace("@", "@" + ZWSP).replace("://", ":" + ZWSP + "//").replace("www.", "www" + ZWSP + ".")
    return re.sub(r"(?i)\bGH-", "GH-" + ZWSP, text)


def commit_bullets(entries, total, commit_url, compare_url):
    """One bullet per commit (subject, short hash linked to the commit), then 'and N more'."""
    lines = [f"- {escape_markdown(subject)} ([`{sha[:7]}`]({commit_url}/{sha}))" for sha, subject in entries]
    if total > len(entries):
        lines.append(f"- \u2026and {total - len(entries)} more: [all changes]({compare_url})")
    return lines


def commit_entries(*range_args, limit=COMMIT_CAP):
    """(newest first [(sha, subject)], total) of the non-merge commits in a git range."""
    for arg in range_args:
        if not REVISION.fullmatch(arg):
            raise PlanError(f"Unexpected revision {arg!r}")
    total = int(git("rev-list", "--count", "--no-merges", *range_args, "--").stdout.strip())
    out = git("log", "--no-merges", "-z", f"--max-count={limit}", "--format=%H%x1f%s", *range_args, "--").stdout
    entries = []
    for record in out.split("\0"):
        sha, _, subject = record.strip("\n").partition("\x1f")
        if SHA.match(sha):
            entries.append((sha, subject))
    return entries, total


def have_commit(sha):
    return bool(SHA.match(sha or "")) and git("cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0


def ensure_commit(url, sha):
    if SHA.match(sha or "") and not have_commit(sha):
        git("fetch", "--no-tags", "--quiet", url, sha, check=False)
    return have_commit(sha)


def ensure_tag(url, tag):
    """The commit of an upstream release tag (fetched when it is not here yet), or None."""
    ref = f"refs/upstream/tags/{tag}"
    found = git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
    if found.returncode != 0:
        git("fetch", "--no-tags", "--quiet", url, f"+refs/tags/{tag}:{ref}", check=False)
        found = git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
    return found.stdout.strip() if found.returncode == 0 else None


def previous_release_version(version, tags):
    """The newest release build (-mac tag) older than version, or None."""
    older = [parsed[1] for parsed in map(parse_tag, tags)
             if parsed and parsed[0] == "release" and version_key(parsed[1]) < version_key(version)]
    return max(older, key=version_key) if older else None


def previous_stable_tag(version, upstream_releases):
    """Upstream's newest stable release tag older than version, or None."""
    older = []
    for release in upstream_releases:
        match = UPSTREAM_TAG.match(release.get("tag_name", ""))
        if match and not release.get("draft") and not release.get("prerelease") \
                and version_key(match.group(1)) < version_key(version):
            older.append((match.group(1), release["tag_name"]))
    return max(older, key=lambda item: version_key(item[0]))[1] if older else None


# Changelog sections

def closes_fence(line, fence):
    marker_line = FENCE.match(line)
    return bool(marker_line and marker_line.group(1)[0] == fence[0] and len(marker_line.group(1)) >= len(fence)
                and not line.strip().strip(fence[0]))


def changelog_sections(text):
    """[(version, [lines])]: each '## X.Y.Z' section of a changelog without its heading, up to the next
    level-1 or level-2 heading. Exact versions only (2.0.1 is not 2.0.10). Fenced code is never a heading."""
    sections, current, fence = [], None, None
    for line in text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "").split("\n"):
        if fence:
            if closes_fence(line, fence):
                fence = None
        elif FENCE.match(line):
            fence = FENCE.match(line).group(1)
        elif line.startswith("# ") or line.startswith("## "):
            match = VERSION_HEADING.match(line)
            current = [] if match else None
            if match:
                sections.append((match.group(1), current))
            continue
        if current is not None:
            current.append(line)
    return sections


def split_macos(lines):
    """(upstream's lines, our '### macOS' lines) of one version's section."""
    upstream, mac, fence = [], [], None
    target = upstream
    for line in lines:
        if fence:
            if closes_fence(line, fence):
                fence = None
        elif FENCE.match(line):
            fence = FENCE.match(line).group(1)
        elif MAC_HEADING.match(line):
            target = mac
            continue
        elif re.match(r"^#{1,3}[ \t]", line):
            target = upstream
        target.append(line)
    return trim_blank(upstream), trim_blank(mac)


def trim_blank(lines):
    lines = list(lines)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


class LinkContext:
    """Where the links of a piece of changelog point: files of repo at ref.

    kind_of(path): 'blob', 'tree', None when the path does not exist at ref, or '?' when that is unknown."""

    def __init__(self, repo, ref, kind_of=None, page=CHANGELOG_PATH):
        self.repo, self.ref, self.page = repo, ref, page
        self.base_dir = posixpath.dirname(page)
        self.kind_of = kind_of or (lambda path: "?")

    def resolve(self, dest, image=False):
        """An absolute URL, or None when the target cannot be resolved (the text stays, the link goes)."""
        dest = dest.strip("<>")
        scheme = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", dest)
        if scheme:
            return dest if scheme.group(1).lower() in ("http", "https", "mailto") and " " not in dest else None
        path, _, fragment = dest.partition("#")
        if "?" in path:
            return None
        if not path:
            path = posixpath.basename(self.page)
        joined = path.lstrip("/") if path.startswith("/") else posixpath.join(self.base_dir, path)
        norm = posixpath.normpath(joined)
        if norm in (".", "..") or norm.startswith("../") or not re.fullmatch(r"[\w./@+~%=,-]+", norm):
            return None
        kind = self.kind_of(norm)
        if kind is None:
            return None
        suffix = "#" + re.sub(r"[^A-Za-z0-9_.%-]", "", fragment) if fragment else ""
        if image and kind != "tree":
            return f"https://raw.githubusercontent.com/{self.repo}/{self.ref}/{norm}"
        return f"https://github.com/{self.repo}/{'tree' if kind == 'tree' else 'blob'}/{self.ref}/{norm}{suffix}"


def git_kind_of(ref):
    """kind_of for a commit or tag ref of the local clone."""
    def kind_of(path):
        found = git("cat-file", "-t", f"{ref}:{path}", check=False)
        if found.returncode == 0:
            return "tree" if found.stdout.strip() == "tree" else "blob"
        return None if git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False).returncode == 0 else "?"
    return kind_of


def render_inline(line, links, issues_url):
    """Neutralize one line of changelog markdown: absolute links, no HTML, no mention, issue refs linked."""
    stash = []

    def keep(text):
        stash.append(text)
        return f"\0{len(stash) - 1}\0"

    line = line.replace("\0", "")
    line = re.sub(r"(`+)(.+?)\1", lambda m: keep(m.group(0)), line)

    def link(match):
        bang, text, dest, title = match.groups()
        url = links.resolve(dest, image=bool(bang))
        return keep(f"{bang}[{text}]({url}{title})") if url else text

    line = LINK.sub(link, line)
    line = re.sub(r"<(https?://[^\s<>]+)>", lambda m: keep(m.group(0)), line)
    line = re.sub(r"<(?=[A-Za-z/!?])", "&lt;", line)
    line = re.sub(r"@(?=[A-Za-z0-9])", "@" + ZWSP, line)
    line = re.sub(r"(?i)\bGH-(?=\d)", "GH-" + ZWSP, line)
    line = re.sub(r"([\w.-]+/[\w.-]+)#(?=\d)", lambda m: m.group(1) + "#" + ZWSP, line)
    line = re.sub(r"(?<![\w&/#\\])#(\d+)\b", lambda m: keep(f"[#{m.group(1)}]({issues_url}/{m.group(1)})"), line)
    while "\0" in line:
        line = re.sub(r"\0(\d+)\0", lambda m: stash[int(m.group(1))], line)
    return line


def render_changelog(lines, links, issues_url, shift):
    """Changelog lines for a release body: headings moved down by shift levels (at most h6), links
    absolute, text neutralized. Fenced code stays as it is. Everything else is upstream's wording."""
    out, fence = [], None
    for line in lines:
        line = line.replace("\0", "")
        if fence:
            if closes_fence(line, fence):
                fence = None
            out.append(line)
            continue
        if FENCE.match(line):
            fence = FENCE.match(line).group(1)
            out.append(line)
            continue
        heading = re.match(r"^(#{1,6})([ \t].*)$", line)
        if heading:
            line = "#" * min(6, len(heading.group(1)) + shift) + heading.group(2)
        out.append(render_inline(line, links, issues_url))
    return out


def limit_lines(lines, budget, more):
    """At most about budget characters, cut where a bullet, heading or paragraph starts (never inside
    a code block), with the 'more' line added when something was left out."""
    out, size, fence = [], 0, None
    for line in lines:
        start = (not line.strip()) or re.match(r"^(\s*[-*+] |#{1,6} |\d+\. )", line)
        if size > budget and fence is None and start:
            return out + ["", more]
        if fence:
            if closes_fence(line, fence):
                fence = None
        elif FENCE.match(line):
            fence = FENCE.match(line).group(1)
        out.append(line)
        size += len(line) + 1
    return out


def fallback_commits(upstream_repo, version, previous_tag):
    """Lines for when the changelog has no entry: upstream's commits since the previous release."""
    site = f"https://github.com/{upstream_repo}"
    lines = [f"Upstream's changelog has no entry for {version}, so this is the list of its commits. "
             f"See also [upstream's release notes for v{version}]({site}/releases/tag/v{version})."]
    if not previous_tag:
        return lines
    compare = f"{site}/compare/{previous_tag}...v{version}"
    new, old = ensure_tag(site, f"v{version}"), ensure_tag(site, previous_tag)
    lines += ["", f"Commits since {previous_tag} ([compare]({compare})):", ""]
    if new and old and is_ancestor(old, new):
        entries, total = commit_entries(f"{old}..{new}")
        lines += commit_bullets(entries, total, f"{site}/commit", compare) if entries else ["No new commits."]
    else:
        lines.append(f"The list could not be made here. See the [comparison]({compare}).")
    return lines


def whats_new_release(repo, upstream_repo, version, source_sha, previous_release, previous_tag):
    """The "What's new" section of an upstream release build, from the changelog at the built source:
    upstream's part and, apart from it, our own '### macOS' entries. Versions that the fork skipped since
    the previous release build are included, newest first."""
    site = f"https://github.com/{upstream_repo}"
    shown = git("show", f"{source_sha}:{CHANGELOG_PATH}", check=False)
    sections = changelog_sections(shown.stdout) if shown.returncode == 0 else []
    wanted = {}
    for found, lines in sections:
        if found in wanted or version_key(found) > version_key(version):
            continue
        if found == version or (previous_release is not None and version_key(found) > version_key(previous_release)):
            wanted[found] = split_macos(lines)
    ordered = sorted(wanted, key=version_key, reverse=True)
    many = len(ordered) > 1
    shift = 2 if many else 1
    upstream_lines, mac_lines = [], []
    for found in ordered:
        theirs, ours = wanted[found]
        tag = f"v{found}"
        ensure_tag(site, tag)
        if theirs:
            upstream_lines += ([f"#### {found}", ""] if many else []) + render_changelog(
                theirs, LinkContext(upstream_repo, tag, git_kind_of(f"refs/upstream/tags/{tag}")),
                f"{site}/issues", shift) + [""]
        if ours:
            mac_lines += ([f"#### {found}", ""] if many else []) + render_changelog(
                ours, LinkContext(repo, source_sha, git_kind_of(source_sha)), f"{repo_url(repo)}/issues", shift) + [""]
    out = ["## What's new", "", "### Upstream changes", ""]
    changelog_url = f"{site}/blob/v{version}/{CHANGELOG_PATH}"
    releases = ", ".join(f"[v{found}]({site}/releases/tag/v{found})" for found in ordered or [version])
    if version in wanted and wanted[version][0]:
        out += [f"From [upstream's changelog at v{version}]({changelog_url}). Upstream's release notes: {releases}.", ""]
        out += limit_lines(trim_blank(upstream_lines), WHATS_NEW_BUDGET - 12000,
                           f"_The list continues in [upstream's changelog]({changelog_url})._")
    else:
        out += fallback_commits(upstream_repo, version, previous_tag)
    if trim_blank(mac_lines):
        out += ["", "### Mac app changes", ""]
        out += limit_lines(trim_blank(mac_lines), 8000,
                           f"_The list continues in [the changelog]({repo_url(repo)}/blob/{source_sha}/{CHANGELOG_PATH})._")
    return "\n".join(out) + "\n"


def repo_url(repo):
    return f"https://github.com/{repo}"


def whats_new_main(repo, upstream_repo, upstream_sha, app_sha, upstream_tag, previous, previous_app):
    """The "What's new" section of a pre-release: upstream commits since the newest earlier pre-release
    (or the latest upstream release), and the Mac app's own commits since that build."""
    site = f"https://github.com/{upstream_repo}"
    release_commit = ensure_tag(site, upstream_tag)
    if previous and release_commit and ensure_commit(site, previous) and is_ancestor(previous, release_commit):
        previous = None  # nothing since the release: count from the release
    since = previous or release_commit
    label = "the previous pre-release" if previous else f"upstream release {upstream_tag}"
    compare = f"{site}/compare/{previous or upstream_tag}...{upstream_sha}"
    out = ["## What's new", "", "### Upstream changes", "",
           f"Upstream commits since {label} ([compare]({compare})):", ""]
    entries = None
    if since and ensure_commit(site, since) and ensure_commit(site, upstream_sha) and is_ancestor(since, upstream_sha):
        entries, total = commit_entries(f"{since}..{upstream_sha}")
    if entries is None:
        out.append(f"The list could not be made here. See the [comparison]({compare}).")
    elif not entries:
        out.append("No new upstream commits.")
    else:
        out += commit_bullets(entries, total, f"{site}/commit", compare)
    if previous_app and previous_app != app_sha and have_commit(previous_app) and have_commit(app_sha) \
            and have_commit(upstream_sha) and is_ancestor(previous_app, app_sha):
        mine, total = commit_entries(f"{previous_app}..{app_sha}", f"^{upstream_sha}")
        if mine:
            compare_app = f"{repo_url(repo)}/compare/{previous_app}...{app_sha}"
            out += ["", "### Mac app changes", "",
                    f"Changes to the Mac app since the previous pre-release ([compare]({compare_app})):", ""]
            out += commit_bullets(mine, total, f"{repo_url(repo)}/commit", compare_app)
    return "\n".join(out) + "\n"


def whats_new_text(kind, repo, upstream_repo, version, upstream_sha, app_sha, source_sha, upstream_tag="",
                   previous="", previous_app="", previous_release="", previous_tag=""):
    """The "What's new" section for the notes and for the run summary. It never fails the run: when it
    cannot be made it says where to look instead."""
    try:
        if kind == "main":
            text = whats_new_main(repo, upstream_repo, upstream_sha, app_sha, upstream_tag or f"v{version}",
                                  previous or None, previous_app or None)
        else:
            text = whats_new_release(repo, upstream_repo, version, source_sha, previous_release or None,
                                     previous_tag or None)
    except (PlanError, ValueError, OSError) as error:
        print(f"warning: the list of changes could not be made: {clean_text(str(error), 300)}", file=sys.stderr)
        text = "## What's new\n\nThe list of changes could not be made. See the links above.\n"
    if len(text) > WHATS_NEW_BUDGET:
        text = text[:WHATS_NEW_BUDGET].rsplit("\n", 1)[0] + "\n\n_The rest is left out._\n"
    return text


def workflow_difference(upstream_sha, source_sha):
    """One sentence on how the source's workflow files differ from upstream's, or ''."""
    if not (have_commit(upstream_sha) and have_commit(source_sha)) or upstream_sha == source_sha:
        return ""
    names = git("diff", "--name-only", "-z", upstream_sha, source_sha, "--", WORKFLOW_DIR, check=False).stdout
    changed = sorted(name.removeprefix(WORKFLOW_DIR + "/") for name in names.split("\0") if name)
    if not changed:
        return ""
    shown = ", ".join("`" + clean_text(name, 80).replace("`", "'") + "`" for name in changed[:10])
    more = f" and {len(changed) - 10} more" if len(changed) > 10 else ""
    return ("The workflow files in the source (`.github/workflows`) are this fork's, not upstream's. They differ in: "
            f"{shown}{more}.")


# --- is mac-app's workflow folder still the run's? ---------------------------------------------

def workflows_differ(remote_entries, local_listing):
    """Whether mac-app's current .github/workflows differs from the run's.

    remote_entries: the REST contents listing of the folder ([{name, sha}], [] if it is gone).
    local_listing: `git ls-tree` output of the run's folder."""
    remote = sorted((entry["name"], entry["sha"]) for entry in remote_entries)
    local = sorted((line.split("\t", 1)[1], line.split()[2]) for line in local_listing.splitlines() if "\t" in line)
    return remote != local


def cmd_check_workflows(args):
    listing = git("ls-tree", f"{args.app_sha}:{WORKFLOW_DIR}", check=False)
    local = listing.stdout if listing.returncode == 0 else ""
    remote = gh_json_or_none(f"repos/{args.repo}/contents/{WORKFLOW_DIR}?ref={BRANCH}") or []
    if not isinstance(remote, list):
        raise PlanError(f"{WORKFLOW_DIR} on {BRANCH} is not a folder")
    if workflows_differ(remote, local):
        raise PlanError(f"{BRANCH}'s workflow files changed since this run was started; start a new one. GitHub only lets "
                        f"the workflow token push a tag whose workflow files exist unchanged on a branch.")
    print(f"The workflow files of {BRANCH} are those of this run ({args.app_sha[:10]})")


def add_summary(whats_new, summary):
    """Put a handwritten summary above the generated list of Mac app changes, or first if there is none.
    The list has no merge commits, so it can miss a change that was made in a merge."""
    summary = summary.strip()
    if not summary:
        return whats_new
    for heading in ("### Mac app changes\n\n", "## What's new\n\n"):
        before, found, after = whats_new.partition(heading)
        if found:
            return f"{before}{heading}{summary}\n\n{after}"
    raise PlanError("The release notes have no place for the summary")


def whats_new_from(args, context):
    return whats_new_text(args.kind, args.repo, args.upstream_repo, args.version, args.upstream_sha, args.app_sha,
                          args.source_sha, args.upstream_tag, context["previous_upstream"], context["previous_app"],
                          context["previous_release"], context["previous_tag"])


def check_shas(args, names):
    for name in names:
        if not SHA.match(getattr(args, name) or ""):
            raise PlanError(f"{name} must be a full lowercase commit hash")


def cmd_notes(args):
    check_shas(args, ("upstream_sha", "app_sha", "source_sha"))
    context = {"previous_upstream": args.previous, "previous_app": args.previous_app,
               "previous_release": args.previous_release, "previous_tag": args.previous_tag}
    text = whats_new_from(args, context)
    if args.summary_file:
        text = add_summary(text, Path(args.summary_file).read_text(encoding="utf-8"))
    note = workflow_difference(args.upstream_sha, args.source_sha) if args.source_kind != "existing" else ""
    notes = build_notes(args.kind, args.repo, args.upstream_repo, args.version, args.upstream_sha, args.app_sha,
                        args.min_os_intel, args.min_os_arm, args.previous or None, args.source_sha, args.source_kind, text, note,
                        args.upstream_tag or None)
    if len(notes) > BODY_LIMIT:
        raise PlanError(f"The release notes are {len(notes)} characters long, more than GitHub allows")
    Path(args.output).write_text(notes, encoding="utf-8")


def cmd_whats_new(args):
    """The 'What's new' section for the run summary: the same text the release notes get."""
    check_shas(args, ("upstream_sha", "app_sha", "source_sha"))
    _, _, context = release_context(args.repo, args.upstream_repo, args.kind, args.version)
    write_summary(whats_new_from(args, context))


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
    number.add_argument("--upstream-repo", default="orion2re/orion2re")
    merge = sub.add_parser("merge")
    merge.add_argument("--app-sha", required=True)
    merge.add_argument("--upstream-sha", required=True)
    merge.add_argument("--upstream-repo", default="orion2re/orion2re")
    merge.add_argument("--date", required=True, help="unix timestamp for the commit")
    merge.add_argument("--version", default="", help="VERSION the merged source must have (the pre-release's number)")
    verify = sub.add_parser("verify-merge")
    verify.add_argument("--app-sha", required=True)
    verify.add_argument("--upstream-sha", required=True)
    verify.add_argument("--commit", default="HEAD")
    notes = sub.add_parser("notes")
    for name in ("kind", "repo", "version", "upstream-sha", "app-sha", "min-os-intel", "min-os-arm", "source-sha", "output"):
        notes.add_argument(f"--{name}", required=True)
    notes.add_argument("--upstream-repo", default="orion2re/orion2re")
    notes.add_argument("--previous", default="", help="pre-release: upstream commit of the newest earlier one")
    notes.add_argument("--previous-app", default="", help="pre-release: mac-app commit of the newest earlier one")
    notes.add_argument("--previous-release", default="", help="release: version of the previous release build")
    notes.add_argument("--previous-tag", default="", help="release: upstream's previous stable release tag")
    notes.add_argument("--upstream-tag", default="", help="pre-release: upstream's latest release tag")
    notes.add_argument("--source-kind", default="existing", choices=["existing", "derived", "merge"])
    notes.add_argument("--summary-file", default="", help="handwritten Markdown to put above the list of Mac app changes")
    news = sub.add_parser("whats-new")
    for name in ("kind", "repo", "version", "upstream-sha", "app-sha", "source-sha"):
        news.add_argument(f"--{name}", required=True)
    news.add_argument("--upstream-repo", default="orion2re/orion2re")
    news.add_argument("--upstream-tag", default="")
    check_flows = sub.add_parser("check-workflows")
    check_flows.add_argument("--repo", required=True)
    check_flows.add_argument("--app-sha", required=True)
    derive = sub.add_parser("derive")
    derive.add_argument("--app-sha", required=True)
    derive.add_argument("--tag-sha", required=True)
    derive.add_argument("--version", required=True)
    derive.add_argument("--upstream-repo", default="orion2re/orion2re")
    derive.add_argument("--date", required=True, help="unix timestamp for the commit")
    check = sub.add_parser("verify-derived")
    check.add_argument("--tag-sha", required=True)
    check.add_argument("--version", required=True)
    check.add_argument("--app-sha", required=True)
    check.add_argument("--commit", required=True)
    bundle = sub.add_parser("bundle")
    bundle.add_argument("--output", required=True)
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    handlers = {"plan": cmd_plan, "next-number": cmd_next_number, "merge": cmd_merge,
                "verify-merge": cmd_verify_merge, "notes": cmd_notes, "derive": cmd_derive,
                "verify-derived": cmd_verify_derived, "bundle": cmd_bundle,
                "whats-new": cmd_whats_new, "check-workflows": cmd_check_workflows}
    try:
        handlers[args.command](args)
    except PlanError as error:
        print(f"::error::{error}" if os.environ.get("GITHUB_ACTIONS") else f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
