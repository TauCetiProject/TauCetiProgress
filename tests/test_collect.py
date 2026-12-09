"""Tests for the collector's parsing, which runs on attacker-influenced GitHub responses.

`collect.py` is not importable as a package module (it lives under .github/scripts and is invoked as
a script), so it is loaded by path here.
"""

import importlib.util
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location("collect", ROOT / ".github" / "scripts" / "collect.py")
collect = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(collect)

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failures.append(name)
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


class FakeProc:
    def __init__(self, out, rc=0):
        self.returncode, self.stdout, self.stderr = rc, out, ""


def with_output(payload, rc=0):
    """Run gh_api_paged against a canned `gh` response."""
    orig = subprocess.run
    subprocess.run = lambda *a, **k: FakeProc(payload, rc)
    try:
        return collect.gh_api_paged("x")
    finally:
        subprocess.run = orig


class FakeBytesProc:
    def __init__(self, out=b"", rc=0, err=b""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def file_at_with(proc):
    """Run file_at against a canned `gh` response, returning (result, argv)."""
    seen = {}
    orig = subprocess.run

    def fake(argv, **kwargs):
        seen["argv"] = argv
        return proc

    subprocess.run = fake
    try:
        return collect.file_at("o/r", "a" * 40, "TauCetiRoadmap/X/README.md"), seen["argv"]
    finally:
        subprocess.run = orig


def test_file_at_reads_a_file_over_one_megabyte():
    big = ("# A roadmap\n" + "x" * (1 << 21)).encode()
    text, argv = file_at_with(FakeBytesProc(big))
    assert text is not None and len(text) == len(big), "a 2 MB README must read as present"
    assert "Accept: application/vnd.github.raw+json" in argv


def test_file_at_reads_an_empty_file_as_present():
    assert file_at_with(FakeBytesProc(b""))[0] == ""


def test_file_at_missing_file_is_none():
    assert file_at_with(FakeBytesProc(rc=1, err=b"gh: Not Found (HTTP 404)"))[0] is None


def test_file_at_other_failures_fail_closed():
    try:
        file_at_with(FakeBytesProc(rc=1, err=b"gh: Bad credentials (HTTP 401)"))
    except collect.CollectError:
        return
    raise AssertionError("a non-404 failure must raise")


def test_the_head_is_written_out_before_collection_can_fail():
    """The pull request moves to another head while the first is collected, and collection fails."""
    import tempfile

    out = pathlib.Path(tempfile.mkdtemp()) / "head.txt"
    orig = collect.gh_api

    def fake(path):
        if "/pulls/" in path:
            return {"head": {"sha": "a" * 40, "ref": "progress/x"}}
        if "/commits/" in path:
            return {"sha": "b" * 40}
        assert "/compare/" in path and ("a" * 40) in path, path
        return {"files": [{}] * collect.MAX_COMPARE_FILES}

    collect.gh_api = fake
    try:
        collect.main(["--repo", "o/r", "--pr", "1", "--out", str(out.with_name("bundle.json")), "--head-out", str(out)])
        raise AssertionError("collection should have failed")
    except collect.CollectError:
        pass
    finally:
        collect.gh_api = orig
    assert out.read_text() == "a" * 40 + "\n" and not out.with_name("bundle.json").exists()


def test_single_page():
    assert with_output(json.dumps([{"filename": "a.md"}])) == [{"filename": "a.md"}]


def test_empty_output():
    assert with_output("") == []


def test_concatenated_pages_are_flattened():
    payload = json.dumps([{"n": 1}]) + json.dumps([{"n": 2}]) + json.dumps([{"n": 3}])
    assert with_output(payload) == [{"n": 1}, {"n": 2}, {"n": 3}]


def test_pages_separated_by_whitespace():
    payload = json.dumps([{"n": 1}]) + "\n" + json.dumps([{"n": 2}])
    assert with_output(payload) == [{"n": 1}, {"n": 2}]


def test_bracket_pair_inside_a_string_value_survives():
    """The regression this file exists for.

    `gh api --paginate` concatenates one array per page, and the old code spliced them by replacing
    the literal `][`. That sequence can occur inside a STRING -- the files endpoint carries a `patch`
    field holding the diff, and generated prose may contain brackets -- so the replacement silently
    rewrote data instead of failing. A filename containing it would have been mangled into a path
    that no longer matched, and a `patch` into something that was never sent.
    """
    payload = (json.dumps([{"filename": "a.md", "patch": "prose containing ][ brackets"}])
               + json.dumps([{"filename": "b.md"}]))
    got = with_output(payload)
    assert got[0]["patch"] == "prose containing ][ brackets", got[0]["patch"]
    assert [g["filename"] for g in got] == ["a.md", "b.md"], got


def test_bracket_pair_inside_a_filename_survives():
    payload = json.dumps([{"filename": "weird][name.md"}])
    assert with_output(payload)[0]["filename"] == "weird][name.md"


def test_malformed_output_fails_closed():
    try:
        with_output("not json at all")
    except SystemExit as exc:
        assert "could not parse" in str(exc), str(exc)
        return
    raise AssertionError("expected SystemExit")


def test_non_list_page_fails_closed():
    try:
        with_output(json.dumps({"message": "Not Found"}))
    except SystemExit as exc:
        assert "expected a list" in str(exc), str(exc)
        return
    raise AssertionError("expected SystemExit")


def test_gh_failure_fails_closed():
    try:
        with_output("", rc=1)
    except SystemExit as exc:
        assert "failed" in str(exc)
        return
    raise AssertionError("expected SystemExit")


# ----- where a section's pull requests landed (#58) -----------------------------------------------


def citation_history(tmp):
    """init, #1, #2 cited by Source-PR alone, #3, #4. Returns the five SHAs, oldest first."""
    import os
    subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
    env = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@e",
           "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@e"}
    shas = []
    for message in ("init", "feat: a (#1)", "feat: queue landed\n\nSource-PR: TauCetiProject/TauCeti#2\n",
                    "feat: b (#3)", "feat: c (#4)"):
        subprocess.run(["git", "-C", tmp, "commit", "-q", "--allow-empty", "-F", "-"],
                       input=message, text=True, check=True, capture_output=True, env=env)
        shas.append(subprocess.run(["git", "-C", tmp, "rev-parse", "HEAD"], text=True, check=True,
                                   capture_output=True).stdout.strip())
    return shas


def section_prs_for(prs, labelled=None, reported=(1, 3), first=False):
    """`resolve_section_prs` for a new section `shas[3]..shas[4]` listing `prs`, after an old one
    `shas[0]..shas[3]` listing `reported`. `labelled=None` makes a label read fail the test."""
    import tempfile
    from progress import files
    with tempfile.TemporaryDirectory() as tmp:
        shas = citation_history(tmp)
        old = None if first else files.new_progress_file("PDE") + files.render_section(
            "PDE", shas[0], shas[3], list(reported), "w", "Body.")
        new = (old or files.new_progress_file("PDE")) + files.render_section(
            "PDE", shas[3], shas[4], list(prs), "w", "Body.")

        def labels(area, repo=None):
            if isinstance(labelled, Exception):
                raise labelled
            if labelled is None:
                raise AssertionError("labels read for a section entirely in its window")
            return {n: None for n in labelled}
        orig = collect.gh_mod.closed_prs_for_area
        collect.gh_mod.closed_prs_for_area = labels
        try:
            return shas, collect.resolve_section_prs(tmp, "PDE", new, old)
        finally:
            collect.gh_mod.closed_prs_for_area = orig


def test_section_prs_in_the_window_need_no_labels():
    shas, got = section_prs_for([4])
    assert got == {"from_sha": shas[3], "to_sha": shas[4], "window": [4], "carriable": []}, got


def test_a_labelled_citation_only_pr_behind_the_cursor_is_carriable():
    _, got = section_prs_for([4, 2], labelled=[2, 4])
    assert got["carriable"] == [2], got


def test_an_unlabelled_or_reported_pr_is_not_carriable():
    assert section_prs_for([4, 2], labelled=[4])[1]["carriable"] == []
    assert section_prs_for([4, 2], labelled=[2, 4], reported=(1, 2, 3))[1]["carriable"] == []


def test_a_labelled_pr_with_a_numbered_subject_that_no_section_lists_is_carriable():
    assert section_prs_for([4, 3], labelled=[3, 4], reported=(1,))[1]["carriable"] == [3]


def test_a_failed_label_read_is_a_crash_not_a_refusal():
    try:
        section_prs_for([4, 2], labelled=collect.gh_mod.GhError("HTTP 502 Bad Gateway after retries"))
    except collect.CollectError as exc:
        assert "502" in str(exc), exc
    else:
        raise AssertionError("expected CollectError")


def test_a_first_report_carries_nothing():
    assert section_prs_for([4, 2], labelled=[2, 4], first=True)[1]["carriable"] == []


def test_a_window_off_the_history_is_unresolved():
    import tempfile
    from progress import files
    with tempfile.TemporaryDirectory() as tmp:
        shas = citation_history(tmp)
        backwards = files.new_progress_file("PDE") + files.render_section(
            "PDE", shas[4], shas[3], [4], "w", "Body.")
        assert collect.resolve_section_prs(tmp, "PDE", backwards, None) is None
        unknown = files.new_progress_file("PDE") + files.render_section(
            "PDE", shas[3], "e" * 40, [4], "w", "Body.")
        assert collect.resolve_section_prs(tmp, "PDE", unknown, None) is None


for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        check(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    sys.exit(1)
print("all tests passed")
