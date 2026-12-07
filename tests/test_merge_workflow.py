"""The gate workflows' own shell: judging a list of reports, landing those allowed in one commit, and
landing an allowed assessment update and closing its pull request.

The `run:` blocks of `merge.yml` and `assess-merge.yml` are taken from the files and run as they stand, with `gh` and the
validator's interpreter replaced by stand-ins on a repository held in a JSON file: commits, trees,
`main` and the merge queue. Nothing here reaches the network.
"""

import json
import os
import pathlib
import hashlib
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/merge.yml").read_text(encoding="utf-8").split("\n")
ASSESS_WORKFLOW = (ROOT / ".github/workflows/assess-merge.yml").read_text(encoding="utf-8").split("\n")

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - a plain-script suite reports every failure
        failures.append(name)
        print(f"FAIL {name}: {exc!r}")
    else:
        print(f"ok   {name}")


def run_block(step_name, workflow=WORKFLOW):
    """The `run: |` script of the step with this name, unindented."""
    start = next(i for i, line in enumerate(workflow) if line.strip() == f"- name: {step_name}")
    run = next(i for i in range(start, len(workflow)) if workflow[i].strip() == "run: |")
    indent = len(workflow[run]) - len(workflow[run].lstrip()) + 2
    body = []
    for line in workflow[run + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        body.append(line[indent:])
    return "\n".join(body) + "\n"


FAKE_GH = r'''#!/usr/bin/env python3
import hashlib, json, os, subprocess, sys, urllib.parse

STATE = os.environ["FAKE_STATE"]
s = json.load(open(STATE))
args = sys.argv[1:]


def save():
    json.dump(s, open(STATE, "w"))


def new_id(kind):
    s["n"] += 1
    return hashlib.sha1(f"{kind}{s['n']}".encode()).hexdigest()


def flag(name, default=None, every=False):
    found = [args[i + 1] for i, a in enumerate(args[:-1]) if a == name]
    return found if every else (found[-1] if found else default)


def fields():
    return dict(f.split("=", 1) for f in flag("-f", every=True) + flag("-F", every=True))


def out(value):
    jq = flag("--jq")
    text = json.dumps(value)
    if jq:
        text = subprocess.run(["jq", "-r", jq], input=text, capture_output=True, text=True, check=True).stdout
    sys.stdout.write(text)
    save()
    sys.exit(0)


def fail(message):
    save()
    sys.stderr.write(message + "\n")
    sys.exit(1)


def history(sha):
    while sha:
        yield sha
        sha = (s["commits"][sha]["parents"] or [None])[0]


def blob(sha, path):
    sha = s["main"] if sha == "main" else sha
    return s["trees"][s["commits"][sha]["tree"]].get(path)


def pull(n):
    """A pull request: open on `main` at the head `Repo.report` validated, unless the state says otherwise."""
    found = {"number": int(n), "state": "open", "draft": False,
             "head": {"sha": hashlib.sha1(f"head{n}".encode()).hexdigest(), "ref": "progress/x"},
             "base": {"ref": "main", "repo": {"full_name": "TauCetiProject/TauCetiRoadmap"}}}
    for key, value in s.get("pulls", {}).get(str(n), {}).items():
        found[key] = dict(found[key], **value) if isinstance(value, dict) else value
    if s["prs"].get(str(n)) == "CLOSED":
        found["state"] = "closed"
    return found


def push(n):
    """A new head arrives on pull request `n`, as when its author pushes."""
    s.setdefault("pulls", {}).setdefault(str(n), {})["head"] = {"sha": "1" * 40}


if args[0] == "pr":
    s["calls"].append(args[:3])
    if args[1] == "close" and s.get("push_on_close") == args[2]:
        push(args[2])
    if args[1] == "reopen":
        if s.get("reopen_fails"):
            fail("gh: Could not reopen (HTTP 422)")
        s["prs"][args[2]] = "OPEN"
    if args[1] == "view":
        out({"state": s["prs"].get(args[2], "OPEN"), "headRepositoryOwner": {"login": "fork"},
             "headRepository": {"name": "TauCetiRoadmap"}, "headRefName": "progress/x",
             "headRefOid": "e" * 40})
    if args[1] == "comment":
        s.setdefault("comments", {})[args[2]] = open(flag("--body-file")).read()
    if args[1] == "close":
        s["prs"][args[2]] = "CLOSED"
    save()
    sys.exit(0)

assert args[0] == "api", args
method = flag("-X", "GET")
url = next(a for a in args[1:] if a == "graphql" or a.startswith("repos/"))
s["calls"].append([method, url])
path, _, query = url.partition("?")
query = dict(urllib.parse.parse_qsl(query))
if url == "graphql":
    q = s["queue"]
    if q == "unreadable":
        fail("gh: Bad Gateway (HTTP 502)")
    out({"data": {"repository": {"mergeQueue": {"entries": {
        "totalCount": q["total"], "nodes": [{"enqueuedAt": q["oldest"]}] if q["total"] else []}}}}})
rest = path.split("/", 3)[3]
if rest == "pulls":
    out([[pull(n) for n in s.get("open", [])]])
if rest.startswith("pulls/") and rest.endswith("/files"):
    out([[{"filename": f} for f in s["files"][rest.split("/")[1]]]])
if rest.startswith("pulls/"):
    if s.get("pulls", {}).get(rest.split("/")[1]) == "unreadable":
        fail("gh: Bad Gateway (HTTP 502)")
    out(pull(rest.split("/")[1]))
if rest.startswith("contents/"):
    found = blob(query["ref"], rest[len("contents/"):])
    if not found:
        fail("gh: Not Found (HTTP 404)")
    if any("vnd.github.raw" in a for a in args):
        save()
        sys.stdout.write(s["texts"][found])
        sys.exit(0)
    out({"sha": found})
if rest == "commits" and "path" in query:
    for sha in history(query["sha"]):
        parent = (s["commits"][sha]["parents"] or [None])[0]
        if blob(sha, query["path"]) != (blob(parent, query["path"]) if parent else None):
            out([{"commit": {"committer": {"date": s["commits"][sha]["date"]}}}])
    out([])
if rest == "commits/main":
    out({"sha": s["main"]})
if rest.startswith("compare/"):
    a, b = rest[len("compare/"):].split("...")
    ta, tb = (s["trees"][s["commits"][c]["tree"]] for c in (a, b))
    files = [{"filename": f} for f in sorted(set(ta) | set(tb)) if ta.get(f) != tb.get(f)]
    out({"status": "ahead" if a in history(b) else "diverged", "files": files})
if rest.startswith("git/commits/"):
    found = s["commits"].get(rest.rsplit("/", 1)[1])
    if not found:
        fail("gh: Not Found (HTTP 404)")
    out({"tree": {"sha": found["tree"]}, "parents": [{"sha": p} for p in found["parents"]]})
if rest == "git/trees":
    body = json.load(sys.stdin)
    tree = dict(s["trees"][body["base_tree"]])
    tree.update({e["path"]: e["sha"] for e in body["tree"]})
    sha = new_id("tree")
    s["trees"][sha] = tree
    out({"sha": sha})
if rest == "git/commits":
    f = fields()
    sha = new_id("commit")
    s["commits"][sha] = {"tree": f["tree"], "parents": [f["parents[]"]], "message": f["message"],
                         "date": "2026-11-29T12:00:00Z"}
    out({"sha": sha})
if rest == "git/refs/heads/main":
    f = fields()
    assert f["force"] == "false", f
    if s.get("push_on_swap"):  # after the last check of the head, before the swap
        push(s.pop("push_on_swap"))
    if s.get("race"):  # something else lands first, once
        s["main"] = s.pop("race")
    if f["sha"] == s["main"] or s["main"] not in history(f["sha"]):
        fail("gh: Update is not a fast forward (HTTP 422)")
    s["main"] = f["sha"]
    s["moves"] += 1
    out({})
fail(f"fake gh: unhandled {args}")
'''

# GNU `date -d`, which the workflow's runner has and macOS does not.
FAKE_DATE = r'''#!/usr/bin/env python3
import datetime, sys, time
a = sys.argv[1:]
if "-d" in a:
    when = datetime.datetime.fromisoformat(a[a.index("-d") + 1].replace("Z", "+00:00"))
    print(int(when.timestamp()))
else:
    print(int(time.time()))
'''

# Stands in for the validator's interpreter: `collect.py` and the gate, told what to do per report.
FAKE_VALIDATOR = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
plan = json.load(open(os.environ["FAKE_VERDICTS"]))
if "--pr" in a:
    pr = a[a.index("--pr") + 1]
    if plan[pr] == "unreadable":
        sys.exit(1)
    # The head that was collected; the fake `gh` answers `e...` to anyone asking afterwards.
    open(a[a.index("--head-out") + 1], "w").write("a" * 40 + "\n")
    if plan[pr] == "uncollectable":
        sys.exit(1)
    json.dump({"pr": pr, "head_sha": "a" * 40, "main_sha": "b" * 40, "area": "Area" + pr},
              open(a[a.index("--out") + 1], "w"))
    sys.exit(0)
bundle = json.load(open(a[a.index("--bundle") + 1]))
verdict = plan[bundle["pr"]]
if verdict == "allow":
    d = "TauCetiRoadmap/" + bundle["area"]
    json.dump({"parent": "TauCetiRoadmap", "blobs": {d + "/PROGRESS.md": "c" * 40, d + "/STATUS.md": "d" * 40}},
              open(a[a.index("--result") + 1], "w"))
    sys.exit(0)
if verdict == "refuse":
    print("REFUSED: `evil.yml` is not one of the two files")
    sys.exit(3)
raise RuntimeError("the gate fell over")
'''


def iso(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds_ago))


class Repo:
    """A repository whose `main` holds a README for each area, and reports validated against it."""

    def __init__(self, areas=("Alpha", "Beta", "Gamma")):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="merge-workflow-"))
        (self.tmp / "bin").mkdir()
        for name, text in (("gh", FAKE_GH), ("date", FAKE_DATE), ("validator", FAKE_VALIDATOR)):
            (self.tmp / "bin" / name).write_text(text)
            (self.tmp / "bin" / name).chmod(0o755)
        self.m0 = self.sha("m0")
        tree = {f"TauCetiRoadmap/{a}/README.md": self.sha(f"readme{a}") for a in areas}
        self.state = {
            "n": 0, "calls": [], "prs": {}, "moves": 0,
            "queue": {"total": 0, "oldest": ""},
            "trees": {"t0": tree},
            "commits": {self.m0: {"tree": "t0", "parents": [], "message": "base", "date": "2026-11-01T00:00:00Z"}},
            "main": self.m0,
        }

    @staticmethod
    def sha(text):
        return hashlib.sha1(text.encode()).hexdigest()

    def report(self, pr, area, parent="TauCetiRoadmap"):
        """A report as `validate` hands it over, judged against the first `main`."""
        d = f"{parent}/{area}"
        return {"pr": pr, "head_sha": self.sha(f"head{pr}"), "main_sha": self.m0, "area": area, "parent": parent,
                "blobs": {f"{d}/PROGRESS.md": self.sha(f"progress{pr}"), f"{d}/STATUS.md": self.sha(f"status{pr}")}}

    def commit_on_main(self, files):
        """Something else lands on `main`: returns the new commit, without moving `main` to it."""
        s = self.state
        tree = dict(s["trees"][s["commits"][s["main"]]["tree"]], **files)
        sha = self.sha(f"other{len(s['commits'])}")
        s["trees"]["t" + sha] = tree
        s["commits"][sha] = {"tree": "t" + sha, "parents": [s["main"]], "message": "other", "date": "2026-11-29T11:00:00Z"}
        return sha

    def run(self, step, workflow=WORKFLOW, **env):
        (self.tmp / "state.json").write_text(json.dumps(self.state))
        work = self.tmp / "work"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        (work / "validator").symlink_to(ROOT)
        output = work / "output"
        output.touch()
        # `-e` as Actions runs a step that names no shell: a command whose status the block reads
        # afterwards ends the step there unless the block guards it.
        proc = subprocess.run(
            ["bash", "-e", "-c", run_block(step, workflow)], cwd=work, capture_output=True, text=True,
            env={"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "FAKE_STATE": str(self.tmp / "state.json"),
                 "GITHUB_OUTPUT": str(output), "REPO": "TauCetiProject/TauCetiRoadmap", "GH_TOKEN": "t",
                 "QUEUE_TOKEN": "q", "ROADMAP_DIR": "TauCetiRoadmap", "COMPLETED_DIR": "Completed",
                 "HOLD_WHILE_QUEUE_BUSY": "false", "QUEUE_STALE_SECONDS": "7200", "ONTO": "",
                 "PROGRESS_VALIDATOR_PYTHON": sys.executable,
                 **{k: v if isinstance(v, str) else json.dumps(v) for k, v in env.items()}})
        self.state = json.loads((self.tmp / "state.json").read_text())
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines() if "=" in line)
        return proc, outputs

    def land(self, reports, **env):
        return self.run("Land the validated blobs by compare-and-swap on refs/heads/main", REPORTS=reports, **env)

    def assessment(self, pr, area, parent="TauCetiRoadmap"):
        """An assessment update as `assess-merge.yml`'s `validate` hands it over, judged against the first `main`."""
        return {"pr": pr, "area": area, "parent": parent, "path": f"{parent}/{area}/ASSESSMENTS.md",
                "head_sha": self.sha(f"head{pr}"), "main_sha": self.m0, "blob": self.sha(f"assessments{pr}")}

    def land_assessment(self, allowed, **env):
        return self.run("Land the validated blob by compare-and-swap on refs/heads/main", ASSESS_WORKFLOW,
                        ALLOWED=allowed, **env)

    def tip(self):
        commit = self.state["commits"][self.state["main"]]
        return commit, self.state["trees"][commit["tree"]]


def test_one_report_lands_with_the_message_it_always_had():
    repo = Repo()
    m0 = repo.m0
    r = repo.report(7, "Alpha")
    proc, out = repo.land([r])
    assert proc.returncode == 0 and out["landed"] == "true", proc.stdout + proc.stderr
    commit, tree = repo.tip()
    assert commit["message"] == (f"progress: Alpha report\n\nValidated head {r['head_sha']} against main {m0}.\n"
                                 "Closes #7."), commit["message"]
    assert commit["parents"] == [m0] and repo.state["moves"] == 1
    assert tree["TauCetiRoadmap/Alpha/STATUS.md"] == r["blobs"]["TauCetiRoadmap/Alpha/STATUS.md"]
    assert tree["TauCetiRoadmap/Beta/README.md"] == Repo.sha("readmeBeta")


def test_several_reports_land_as_one_commit_and_one_move_of_main():
    repo = Repo()
    m0 = repo.m0
    reports = [repo.report(1, "Alpha"), repo.report(2, "Beta"), repo.report(3, "Gamma")]
    proc, out = repo.land(reports)
    assert out["landed"] == "true", proc.stdout + proc.stderr
    commit, tree = repo.tip()
    assert repo.state["moves"] == 1 and commit["parents"] == [m0]
    assert commit["message"].startswith("progress: 3 reports\n\nAlpha: validated head "), commit["message"]
    assert all(f"Closes #{n}." in commit["message"] for n in (1, 2, 3))
    for r in reports:
        assert all(tree[path] == sha for path, sha in r["blobs"].items())
    assert [r["pr"] for r in json.loads(out["reports"])] == [1, 2, 3] and out["commit"] == repo.state["main"]


def test_of_two_reports_for_one_directory_only_the_first_lands():
    repo = Repo()
    first, second = repo.report(1, "Alpha"), repo.report(2, "Alpha")
    _, out = repo.land([first, second, repo.report(3, "Beta")])
    _, tree = repo.tip()
    assert [r["pr"] for r in json.loads(out["reports"])] == [1, 3]
    assert tree["TauCetiRoadmap/Alpha/STATUS.md"] == first["blobs"]["TauCetiRoadmap/Alpha/STATUS.md"]


def test_a_report_whose_area_changed_since_it_was_validated_is_left_out():
    repo = Repo()
    moved = repo.commit_on_main({"TauCetiRoadmap/Alpha/README.md": Repo.sha("rewritten")})
    repo.state["main"] = moved
    proc, out = repo.land([repo.report(1, "Alpha"), repo.report(2, "Beta")])
    assert [r["pr"] for r in json.loads(out["reports"])] == [2], proc.stdout + proc.stderr
    assert "area changed::#1" in proc.stdout
    commit, tree = repo.tip()
    assert commit["parents"] == [moved] and "TauCetiRoadmap/Alpha/STATUS.md" not in tree


def test_main_moving_before_the_swap_rebuilds_the_commit_on_it():
    repo = Repo()
    repo.state["race"] = repo.commit_on_main({"README.md": Repo.sha("unrelated")})
    race = repo.state["race"]
    proc, out = repo.land([repo.report(1, "Alpha"), repo.report(2, "Beta")])
    assert out["landed"] == "true", proc.stdout + proc.stderr
    commit, tree = repo.tip()
    assert commit["parents"] == [race] and tree["README.md"] == Repo.sha("unrelated")
    assert len(json.loads(out["reports"])) == 2 and repo.state["moves"] == 1


def test_a_busy_queue_holds_everything_until_it_is_stale():
    repo = Repo()
    m0 = repo.m0
    sync = repo.commit_on_main({"README.md": Repo.sha("regenerated")})
    repo.state["queue"] = {"total": 4, "oldest": iso(600)}
    for reports in ([repo.report(1, "Alpha")], []):
        proc, out = repo.land(reports, ONTO=sync, HOLD_WHILE_QUEUE_BUSY="true")
        assert out["landed"] == "false" and repo.state["main"] == m0, proc.stdout + proc.stderr
        assert "held for the merge queue" in proc.stdout
    repo.state["queue"]["oldest"] = iso(7300)
    _, out = repo.land([repo.report(1, "Alpha")], HOLD_WHILE_QUEUE_BUSY="true")
    assert out["landed"] == "true" and repo.state["moves"] == 1


def test_the_callers_commit_lands_beneath_the_reports_in_one_move_of_main():
    repo = Repo()
    m0 = repo.m0
    sync = repo.commit_on_main({"README.md": Repo.sha("regenerated")})
    r = repo.report(1, "Alpha")
    proc, out = repo.land([r, repo.report(2, "Beta")], ONTO=sync)
    assert out["landed"] == "true" and repo.state["moves"] == 1, proc.stdout + proc.stderr
    commit, tree = repo.tip()
    assert commit["parents"] == [sync] and repo.state["commits"][sync]["parents"] == [m0]
    assert tree["README.md"] == Repo.sha("regenerated")
    assert tree["TauCetiRoadmap/Alpha/STATUS.md"] == r["blobs"]["TauCetiRoadmap/Alpha/STATUS.md"]
    assert [x["pr"] for x in json.loads(out["reports"])] == [1, 2]


def test_the_callers_commit_lands_alone_when_no_report_does():
    for reports in ("", "[]"):
        repo = Repo()
        sync = repo.commit_on_main({"README.md": Repo.sha("regenerated")})
        proc, out = repo.land(reports, ONTO=sync)
        assert out["landed"] == "true" and repo.state["main"] == sync, proc.stdout + proc.stderr
        assert out["reports"] == "[]" and out["commit"] == sync and repo.state["moves"] == 1
    # And with nothing at all to land, `main` stays.
    repo = Repo()
    proc, out = repo.land("[]")
    assert proc.returncode == 0 and out["landed"] == "false" and repo.state["moves"] == 0


def test_the_callers_commit_is_left_out_once_main_has_moved():
    repo = Repo()
    sync = repo.commit_on_main({"README.md": Repo.sha("regenerated")})
    repo.state["race"] = repo.commit_on_main({"docs.md": Repo.sha("unrelated")})
    race = repo.state["race"]
    proc, out = repo.land([repo.report(1, "Alpha")], ONTO=sync)
    assert out["landed"] == "true" and "onto left out" in proc.stdout, proc.stdout + proc.stderr
    commit, tree = repo.tip()
    assert commit["parents"] == [race] and "README.md" not in tree and repo.state["moves"] == 1
    # Alone, it does not land at all.
    repo = Repo()
    sync = repo.commit_on_main({"README.md": Repo.sha("regenerated")})
    repo.state["main"] = moved = repo.commit_on_main({"docs.md": Repo.sha("unrelated")})
    _, out = repo.land("[]", ONTO=sync)
    assert out["landed"] == "false" and repo.state["main"] == moved


def test_a_report_waits_when_the_callers_commit_changes_its_directory():
    repo = Repo()
    sync = repo.commit_on_main({"TauCetiRoadmap/Alpha/README.md": Repo.sha("rewritten")})
    proc, out = repo.land([repo.report(1, "Alpha"), repo.report(2, "Beta")], ONTO=sync)
    assert [x["pr"] for x in json.loads(out["reports"])] == [2], proc.stdout + proc.stderr
    assert "#1: " in proc.stdout and "this report waits" in proc.stdout
    commit, tree = repo.tip()
    assert commit["parents"] == [sync] and "TauCetiRoadmap/Alpha/STATUS.md" not in tree


def test_the_callers_commit_must_be_a_full_commit_id():
    repo = Repo()
    m0 = repo.m0
    for bad in ("main", "abc1234", "f" * 40 + " x"):
        proc, out = repo.land([repo.report(1, "Alpha")], ONTO=bad)
        assert proc.returncode != 0 and "landed" not in out and repo.state["main"] == m0, bad
    # A full id that names no commit is left out, and the report lands without it.
    proc, out = repo.land([repo.report(1, "Alpha")], ONTO="f" * 40)
    assert out["landed"] == "true" and repo.tip()[0]["parents"] == [m0], proc.stdout + proc.stderr


def test_the_write_job_refuses_reports_that_are_not_one_area_and_its_two_files():
    repo = Repo()
    m0 = repo.m0
    good = repo.report(1, "Alpha")
    for bad in (
        dict(good, area="../Alpha"),
        dict(good, parent="docs"),
        repo.report(3, "Alpha", parent="docs"),
        dict(good, blobs=dict(good["blobs"], **{".github/workflows/x.yml": "e" * 40})),
        dict(good, blobs={"TauCetiRoadmap/Beta/PROGRESS.md": "e" * 40, "TauCetiRoadmap/Beta/STATUS.md": "e" * 40}),
        dict(good, main_sha="main"),
    ):
        proc, out = repo.land([repo.report(2, "Beta"), bad])
        assert proc.returncode != 0 and "landed" not in out and repo.state["main"] == m0, (bad, proc.stdout)
    proc, _ = repo.land([repo.report(n, "Alpha") for n in range(51)])
    assert proc.returncode != 0 and repo.state["main"] == m0


def test_each_report_is_judged_and_a_crash_on_one_does_not_drop_the_others():
    repo = Repo()
    verdicts = repo.tmp / "verdicts.json"
    verdicts.write_text(json.dumps({"11": "allow", "12": "refuse", "13": "crash", "14": "uncollectable", "15": "allow", "16": "unreadable"}))
    env = {"FAKE_VERDICTS": str(verdicts), "PROGRESS_VALIDATOR_PYTHON": str(repo.tmp / "bin/validator"), "PR": "0",
           "RUN_URL": "https://github.com/TauCetiProject/TauCetiRoadmap/actions/runs/7"}
    proc, out = repo.run("Collect and judge each report, pinned to immutable SHAs", PRS="[11, 12, 13, 14, 16, 15, 11]", **env)
    reports = json.loads(out["reports"])
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert [r["pr"] for r in reports] == [11, 15] and reports[0]["area"] == "Area11", reports
    assert sorted(reports[0]["blobs"]) == ["TauCetiRoadmap/Area11/PROGRESS.md", "TauCetiRoadmap/Area11/STATUS.md"]
    # A refusal and a crash each leave a note ending with the head that was collected, also when
    # the pull request has another by then. A report whose head was never read gets none.
    notes = repo.state["comments"]
    assert sorted(notes) == ["12", "13", "14"], repo.state["calls"]
    assert notes["12"].endswith("\n<!-- progress-gate-refused-head: " + "a" * 40 + " -->\n")
    assert notes["13"].startswith("The automated progress gate could not judge this pull request")
    assert notes["13"].endswith("/runs/7) has the error.\n\n<!-- progress-gate-failed-head: " + "a" * 40 + " -->\n")
    assert notes["14"].endswith("\n<!-- progress-gate-failed-head: " + "a" * 40 + " -->\n")
    assert ["pr", "view", "14"] not in repo.state["calls"], repo.state["calls"]
    assert out["roadmap_dir"] == "TauCetiRoadmap"
    # A single `pr` is a list of one, and a run with no crash succeeds.
    proc, out = repo.run("Collect and judge each report, pinned to immutable SHAs", PRS="", **dict(env, PR="12"))
    assert proc.returncode == 0 and out["reports"] == "[]", proc.stdout + proc.stderr
    for bad in ("[]", "[0]", "[1.5]", '["1"]', "7", json.dumps(list(range(1, 52)))):
        proc, out = repo.run("Collect and judge each report, pinned to immutable SHAs", PRS=bad, **env)
        assert proc.returncode == 1 and "reports" not in out, bad


def test_every_landed_pull_request_is_closed():
    repo = Repo()
    landed = [{"pr": 21, "area": "Alpha"}, {"pr": 22, "area": "Beta"}]
    proc, _ = repo.run("Close the pull requests now their content has landed", LANDED=landed, COMMIT="f" * 40)
    assert proc.returncode == 0 and repo.state["prs"] == {"21": "CLOSED", "22": "CLOSED"}, proc.stdout + proc.stderr



def test_a_pull_request_withdrawn_after_validation_is_left_out():
    for change, says in (({"state": "closed"}, "is now 'closed "),
                         ({"head": {"sha": "f" * 40}}, "f" * 40),
                         ({"base": {"ref": "dev"}}, " dev false'"),
                         ({"base": {"repo": {"full_name": "someone/TauCetiRoadmap"}}}, " someone/"),
                         ({"draft": True}, " main true'"),
                         ("unreadable", "could not re-read the pull request")):
        repo = Repo()
        repo.state["pulls"] = {"1": change}
        proc, out = repo.land([repo.report(1, "Alpha"), repo.report(2, "Beta")])
        assert out["landed"] == "true" and [r["pr"] for r in json.loads(out["reports"])] == [2], proc.stdout
        assert "not landed::#1" in proc.stdout and says in proc.stdout, (change, proc.stdout)
        assert "TauCetiRoadmap/Alpha/STATUS.md" not in repo.tip()[1]
    # Alone, nothing moves `main`, and the run is still a clean one.
    repo = Repo()
    repo.state["pulls"] = {"1": {"state": "closed"}}
    proc, out = repo.land([repo.report(1, "Alpha")])
    assert proc.returncode == 0 and out["landed"] == "false" and repo.state["moves"] == 0, proc.stdout


def test_only_reports_main_has_spent_are_retired():
    from progress import files

    A, B, C, D, E = (Repo.sha(x) for x in "ABCDE")

    def log(*windows):
        text = files.new_progress_file("Alpha")
        for n, (start, end) in enumerate(windows, 1):
            text += files.render_section("Alpha", start, end, [n], "a window", "Prose.")
        return text

    repo = Repo(areas=("Alpha", "Beta"))
    s = repo.state
    s["texts"] = {}

    def commit(files_):
        tree = dict(s["trees"][s["commits"][s["main"]]["tree"]])
        for path, text in files_.items():
            sha = Repo.sha(text)
            s["texts"][sha] = text
            tree[path] = sha
        sha = Repo.sha(json.dumps(tree, sort_keys=True))
        s["trees"]["t" + sha] = tree
        s["commits"][sha] = {"tree": "t" + sha, "parents": [s["main"]], "message": "", "date": ""}
        return sha

    # `TauCetiRoadmap/Alpha` has a log; `Completed/Alpha` exists but has had no report yet.
    s["main"] = commit({"Completed/Alpha/README.md": "# Alpha\n"})
    landed = commit({"TauCetiRoadmap/Alpha/PROGRESS.md": log((A, B), (B, C))})
    heads = {
        31: ("TauCetiRoadmap/Alpha", (B, D), [(A, B), (B, D)]),     # lost the race to #30: spent
        32: ("TauCetiRoadmap/Alpha", (C, E), [(A, B), (B, C), (C, E)]),  # at the cursor: live
        33: ("Completed/Alpha", (B, C), [(B, C)]),                   # the sibling's first report: live
        34: ("TauCetiRoadmap/Beta", (A, B), [(A, B)]),               # another area
    }
    s["pulls"], s["files"], s["open"] = {}, {}, [30, 31, 32, 33, 34]
    for n, (d, (start, end), windows) in heads.items():
        head = commit({f"{d}/PROGRESS.md": log(*windows), f"{d}/STATUS.md": f"status {n}"})
        area = d.split("/")[1]
        s["pulls"][str(n)] = {"head": {"sha": head, "ref": f"progress/{start[:7]}-{end[:7]}/{area}"}}
        s["files"][str(n)] = [f"{d}/PROGRESS.md", f"{d}/STATUS.md"]
    s["main"] = landed
    proc, _ = repo.run("Close reports that can no longer land", LANDED=[{"pr": 30, "area": "Alpha"}], COMMIT=landed)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert repo.state["prs"] == {"31": "CLOSED"}, proc.stdout + proc.stderr
    assert "#32: leaving it: it starts at the current cursor" in proc.stdout, proc.stdout
    assert "#33: leaving it: main records no section" in proc.stdout, proc.stdout


# ----- assess-merge.yml -------------------------------------------------------------------------


def test_an_assessment_lands_by_compare_and_swap():
    repo = Repo()
    m0 = repo.m0
    a = repo.assessment(7, "Alpha")
    proc, out = repo.land_assessment(a)
    assert proc.returncode == 0 and out["landed"] == "true", proc.stdout + proc.stderr
    commit, tree = repo.tip()
    assert commit["parents"] == [m0] and repo.state["moves"] == 1 and out["commit"] == repo.state["main"]
    assert commit["message"] == f"assessments: Alpha\n\nValidated head {a['head_sha']} of #7 against main {m0}.", \
        commit["message"]
    assert tree["TauCetiRoadmap/Alpha/ASSESSMENTS.md"] == a["blob"] and out["pr"] == "7"
    assert out["head"] == a["head_sha"]
    assert tree["TauCetiRoadmap/Beta/README.md"] == Repo.sha("readmeBeta")


def test_an_assessment_for_an_archived_roadmap_lands():
    repo = Repo()
    repo.state["main"] = repo.commit_on_main({"Completed/Delta/README.md": Repo.sha("readmeDelta")})
    a = dict(repo.assessment(8, "Delta", parent="Completed"), main_sha=repo.state["main"])
    proc, out = repo.land_assessment(a)
    assert out["landed"] == "true", proc.stdout + proc.stderr
    assert repo.tip()[1]["Completed/Delta/ASSESSMENTS.md"] == a["blob"]


def test_an_assessment_lands_on_a_main_that_moved_elsewhere():
    # Moved before the landing step read it.
    repo = Repo()
    repo.state["main"] = moved = repo.commit_on_main({"TauCetiRoadmap/Beta/STATUS.md": Repo.sha("beta")})
    proc, out = repo.land_assessment(repo.assessment(1, "Alpha"))
    assert out["landed"] == "true", proc.stdout + proc.stderr
    commit, tree = repo.tip()
    assert commit["parents"] == [moved] and tree["TauCetiRoadmap/Beta/STATUS.md"] == Repo.sha("beta")
    # Moved between the read and the swap: the swap is refused and the commit rebuilt on the new `main`.
    repo = Repo()
    repo.state["race"] = race = repo.commit_on_main({"README.md": Repo.sha("unrelated")})
    proc, out = repo.land_assessment(repo.assessment(1, "Alpha"))
    assert out["landed"] == "true" and repo.state["moves"] == 1, proc.stdout + proc.stderr
    commit, tree = repo.tip()
    assert commit["parents"] == [race] and tree["README.md"] == Repo.sha("unrelated")
    assert tree["TauCetiRoadmap/Alpha/ASSESSMENTS.md"] == Repo.sha("assessments1")


def test_an_assessment_is_not_landed_once_what_it_was_judged_against_changed():
    for files in ({"TauCetiRoadmap/Alpha/ASSESSMENTS.md": Repo.sha("another update")},
                  {"TauCetiRoadmap/Alpha/README.md": Repo.sha("rewritten")}):
        repo = Repo()
        repo.state["main"] = moved = repo.commit_on_main(files)
        proc, out = repo.land_assessment(repo.assessment(1, "Alpha"))
        assert proc.returncode == 0 and out["landed"] == "false", proc.stdout + proc.stderr
        assert "not what #1 was validated against" in proc.stdout
        assert repo.state["main"] == moved and repo.state["moves"] == 0
    # Also when the change lands between the read and the swap.
    repo = Repo()
    repo.state["race"] = race = repo.commit_on_main({"TauCetiRoadmap/Alpha/ASSESSMENTS.md": Repo.sha("x")})
    proc, out = repo.land_assessment(repo.assessment(1, "Alpha"))
    assert out["landed"] == "false" and repo.state["main"] == race and repo.state["moves"] == 0, proc.stdout


def test_an_assessment_is_not_landed_once_its_pull_request_changed():
    for change in ({"state": "closed"}, {"head": {"sha": "f" * 40}}, {"draft": True}, {"base": {"ref": "dev"}}):
        repo = Repo()
        repo.state["pulls"] = {"1": change}
        proc, out = repo.land_assessment(repo.assessment(1, "Alpha"))
        assert out["landed"] == "false" and "changed after validation" in proc.stdout, (change, proc.stdout)
        assert repo.state["moves"] == 0


def test_a_busy_queue_holds_an_assessment_until_it_is_stale():
    repo = Repo()
    m0 = repo.m0
    repo.state["queue"] = {"total": 3, "oldest": iso(600)}
    proc, out = repo.land_assessment(repo.assessment(1, "Alpha"), HOLD_WHILE_QUEUE_BUSY="true")
    assert proc.returncode == 0 and out["landed"] == "false", proc.stdout + proc.stderr
    assert "held for the merge queue" in proc.stdout and "#1 stays open" in proc.stdout
    assert repo.state["main"] == m0 and repo.state["moves"] == 0
    # Without the hold, or once the queue's oldest entry is stale, it lands.
    _, out = repo.land_assessment(repo.assessment(1, "Alpha"))
    assert out["landed"] == "true"
    repo = Repo()
    repo.state["queue"] = {"total": 3, "oldest": iso(7300)}
    _, out = repo.land_assessment(repo.assessment(1, "Alpha"), HOLD_WHILE_QUEUE_BUSY="true")
    assert out["landed"] == "true" and repo.state["moves"] == 1
    # A queue that cannot be read fails the run, and nothing moves.
    repo = Repo()
    repo.state["queue"] = "unreadable"
    proc, out = repo.land_assessment(repo.assessment(1, "Alpha"), HOLD_WHILE_QUEUE_BUSY="true")
    assert proc.returncode != 0 and "landed" not in out and repo.state["moves"] == 0, proc.stdout


def test_the_assessment_write_job_refuses_what_is_not_one_assessments_file():
    repo = Repo()
    good = repo.assessment(1, "Alpha")
    for bad in (dict(good, path="TauCetiRoadmap/Alpha/STATUS.md"),
                dict(good, parent="docs", path="docs/Alpha/ASSESSMENTS.md"),
                dict(good, area="../Alpha", path="TauCetiRoadmap/../Alpha/ASSESSMENTS.md"),
                dict(good, path="TauCetiRoadmap/Beta/ASSESSMENTS.md"),
                dict(good, blob="main"),
                dict(good, pr="1")):
        proc, out = repo.land_assessment(bad)
        assert proc.returncode != 0 and "landed" not in out and repo.state["moves"] == 0, (bad, proc.stdout)


CLOSE_ASSESSMENT = "Close the pull request if the head that landed is still its head"


def land_and_close(repo, allowed):
    """The landing step, then the closing step on its outputs, as the `merge` job runs them."""
    proc, out = repo.land_assessment(allowed)
    assert proc.returncode == 0 and out["landed"] == "true", proc.stdout + proc.stderr
    return repo.run(CLOSE_ASSESSMENT, ASSESS_WORKFLOW, PR=out["pr"], COMMIT=out["commit"],
                    VALIDATED_HEAD=out["head"])


def test_a_landed_assessment_pull_request_is_closed():
    repo = Repo()
    proc, _ = land_and_close(repo, repo.assessment(9, "Alpha"))
    assert proc.returncode == 0 and repo.state["prs"] == {"9": "CLOSED"}, proc.stdout + proc.stderr
    assert repo.state["comments"]["9"].startswith(f"Landed on `main` as {repo.state['main']} ")
    # Closed already, at the head that landed: nothing to do but say so.
    repo.state["calls"] = []
    proc, _ = repo.run(CLOSE_ASSESSMENT, ASSESS_WORKFLOW, PR="9", COMMIT="f" * 40, VALIDATED_HEAD=Repo.sha("head9"))
    assert proc.returncode == 0 and not any(c[:2] == ["pr", "close"] for c in repo.state["calls"]), proc.stdout


def test_a_head_that_moved_after_the_last_check_is_left_open():
    """The head moves after the landing step's last look at it and before `main` moves: the
    validated blob lands, and the pull request holding the newer head stays open."""
    repo = Repo()
    a = repo.assessment(9, "Alpha")
    repo.state["push_on_swap"] = "9"
    proc, _ = land_and_close(repo, a)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert repo.tip()[1]["TauCetiRoadmap/Alpha/ASSESSMENTS.md"] == a["blob"]
    assert repo.state["prs"].get("9") != "CLOSED" and not any(c[:2] == ["pr", "close"] for c in repo.state["calls"])
    assert "left open::#9 moved to 1111111" in proc.stdout, proc.stdout
    note = repo.state["comments"]["9"]
    assert f"validated at head {a['head_sha']}" in note and "stays open" in note and "Landed" not in note, note


def test_a_head_that_moves_while_closing_is_reopened():
    repo = Repo()
    a = repo.assessment(9, "Alpha")
    repo.state["push_on_close"] = "9"
    proc, _ = land_and_close(repo, a)
    assert proc.returncode == 0 and repo.state["prs"]["9"] == "OPEN", proc.stdout + proc.stderr
    assert ["pr", "reopen", "9"] in repo.state["calls"] and "reopened::#9 moved to 1111111" in proc.stdout
    assert "stays open" in repo.state["comments"]["9"]
    # A reopen that is refused leaves a closed newer head, which needs a human.
    repo = Repo()
    repo.state.update(push_on_close="9", reopen_fails=True)
    proc, _ = land_and_close(repo, repo.assessment(9, "Alpha"))
    assert proc.returncode == 1 and "newer head closed::#9" in proc.stdout, proc.stdout
    assert "9" not in repo.state.get("comments", {})


def test_a_pull_request_closed_elsewhere_at_another_head_is_left_alone():
    repo = Repo()
    repo.state["prs"] = {"9": "CLOSED"}
    repo.state["pulls"] = {"9": {"head": {"sha": "1" * 40}}}
    proc, _ = repo.run(CLOSE_ASSESSMENT, ASSESS_WORKFLOW, PR="9", COMMIT="f" * 40, VALIDATED_HEAD=Repo.sha("head9"))
    assert proc.returncode == 0 and "by someone else" in proc.stdout, proc.stdout
    assert repo.state["prs"]["9"] == "CLOSED" and "comments" not in repo.state


for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        check(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    sys.exit(1)
print("all tests passed")
