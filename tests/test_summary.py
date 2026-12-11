"""Tests for Zulip summaries: the block's format and the gate's checks on it, when the planner asks
for one, how `apply` carries it or leaves it out, what `check` says, and what `announce` posts.

Run with `python tests/test_summary.py` from the repo root, or via `tests/run`.
"""

import contextlib
import datetime
import io
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from progress import announce, apply as apply_mod, check, cli, files, gate, summary  # noqa: E402
from progress.files import FormatError, SummaryError  # noqa: E402

failures = []


def run_test(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - a test harness reports rather than propagates
        failures.append(name)
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


def raises(kind, fn, needle=None):
    try:
        fn()
    except kind as exc:
        if needle and needle not in str(exc):
            raise AssertionError(f"wrong {kind.__name__}: expected {needle!r} in {str(exc)!r}") from None
        return exc
    raise AssertionError(f"expected a {kind.__name__}, none raised")


SHAS = [f"{i:07x}" + "0" * 33 for i in range(1, 12)]
AREA = "PDE"
PROSE = ("Harnack's inequality landed for nonnegative harmonic functions on a disc, in the two-sided "
         "comparison with the centre value and in the pairwise form on a closed subdisc. The mean-value "
         "machinery it rests on was restated for closed discs along the way.")
SUMMARY = ("Over these reports the roadmap reached Harnack's inequality for nonnegative harmonic "
           "functions on a disc, in both of its usual forms, and restated the mean-value machinery "
           "behind it for closed discs. The homological Cauchy theorem has not begun.")


def section(i, prs, d0="2026-12-01", d1="2026-12-02", body=PROSE):
    """The section for window `i`, from SHAS[i] to SHAS[i + 1]."""
    return files.render_section(AREA, SHAS[i], SHAS[i + 1], prs, f"{d0} to {d1}", body)


def log(*sections):
    return files.new_progress_file(AREA) + "".join(sections)


def status(i):
    return files.render_status(AREA, SHAS[i], "t", PROSE)


def block(from_i, to_i, prs, reports, date="2026-12-10", body=SUMMARY, d0="2026-12-01", d1="2026-12-09"):
    return files.render_summary(AREA, SHAS[from_i], SHAS[to_i], date, prs, reports, d0, d1, body)


def validate(old_log, added, to_i):
    return files.validate_update(AREA, status(to_i - 1), status(to_i), old_log, old_log + added)


# ----- the block and the gate's checks ----------------------------------------------------------


def test_a_first_summary_over_the_whole_log_validates():
    old = log(section(0, [1, 2]), section(1, [3]))
    header = validate(old, section(2, [4, 5]) + block(0, 3, 5, 3), 3)
    assert header["prs"] == [4, 5] and header["summary"]["from_sha"] == SHAS[0], header


def test_a_first_summary_may_start_at_any_section_boundary():
    old = log(section(0, [1, 2]), section(1, [3]))
    header = validate(old, section(2, [4, 5]) + block(2, 3, 2, 1), 3)
    assert header["summary"]["from_sha"] == SHAS[2]
    header = validate(old, section(2, [4, 5]) + block(1, 3, 3, 2), 3)
    assert header["summary"]["from_sha"] == SHAS[1]


def test_a_report_without_a_summary_returns_none():
    old = log(section(0, [1]))
    assert "summary" not in validate(old, section(1, [2]), 2)


def test_a_summary_must_start_at_a_boundary():
    old = log(section(0, [1, 2]))
    added = section(1, [3]) + files.render_summary(AREA, "f" * 40, SHAS[2], "2026-12-10", 3, 2,
                                                   "2026-12-01", "2026-12-09", SUMMARY)
    raises(SummaryError, lambda: validate(old, added, 2), "which no report ends at")


def test_a_summary_must_continue_from_the_previous_one():
    old = log(section(0, [1, 2]), block(0, 1, 2, 1, date="2026-12-01"), section(1, [3]), section(2, [4]))
    validate(old, section(3, [5]) + block(1, 4, 3, 3), 4)
    raises(SummaryError, lambda: validate(old, section(3, [5]) + block(0, 4, 5, 4), 4),
           "the previous one ended at")


def test_a_summary_may_not_predate_the_previous_one():
    old = log(section(0, [1]), block(0, 1, 1, 1, date="2026-12-10"), section(1, [2]))
    raises(SummaryError, lambda: validate(old, section(2, [3]) + block(1, 3, 2, 2, date="2026-12-09"), 3),
           "before the previous one")


def test_a_summary_ends_where_its_report_does():
    old = log(section(0, [1]))
    raises(SummaryError, lambda: validate(old, section(1, [2]) + block(0, 1, 1, 1), 2), "ends at")


def test_the_headings_counts_are_the_logs():
    old = log(section(0, [1, 2]), section(1, [2, 3]))  # a pull request reported twice counts once
    validate(old, section(2, [4]) + block(0, 3, 4, 3), 3)
    raises(SummaryError, lambda: validate(old, section(2, [4]) + block(0, 3, 5, 3), 3),
           "the log records 4 in 3")
    raises(SummaryError, lambda: validate(old, section(2, [4]) + block(0, 3, 4, 2), 3))


def test_the_summary_length_counts_links_as_their_text():
    link = "[the Harnack inequality](https://taucetiproject.org/docs/" + "x" * 300 + ".html#H)"
    near = "word " * (files.MAX_SUMMARY_CHARS // 5 - 40) + link
    assert files.visible_length(near) <= files.MAX_SUMMARY_CHARS < len(near)
    old = log(section(0, [1]))
    validate(old, section(1, [2]) + block(0, 2, 2, 2, body=near), 2)
    long = "word " * (files.MAX_SUMMARY_CHARS // 5 + 10)
    raises(SummaryError, lambda: validate(old, section(1, [2]) + block(0, 2, 2, 2, body=long), 2),
           "reads as")


def test_the_summary_is_held_to_the_prose_rules():
    old = log(section(0, [1]))
    for body, needle in ((SUMMARY + "\n<!-- hidden", "HTML comment"),
                         (SUMMARY + "\n<!--tauceti-status:v1 {}-->", "reserved marker"),
                         ("Too short.", "characters of prose")):
        raises(SummaryError, lambda b=body: validate(old, section(1, [2]) + block(0, 2, 2, 2, body=b), 2),
               needle)


def test_the_section_word_cap_leaves_the_summary_out():
    old = log(section(0, [1]))
    long_section = section(1, [2], body="word " * (files.MAX_SECTION_WORDS - 20))
    validate(old, long_section + block(0, 2, 2, 2, body=SUMMARY + " more" * 200), 2)


def test_two_summary_headers_fail_the_report_itself():
    old = log(section(0, [1]))
    added = section(1, [2]) + block(0, 2, 2, 2) + block(0, 2, 2, 2)
    exc = raises(FormatError, lambda: validate(old, added, 2), "reserved marker")
    assert not isinstance(exc, SummaryError)


def test_a_corrupt_earlier_summary_holds_back_only_summaries():
    broken = '\n<!--tauceti-summary:v1 {"roadmap":"PDE"}-->\n'
    old = log(section(0, [1]), broken, section(1, [2]))
    validate(old, section(2, [3]), 3)
    raises(SummaryError, lambda: validate(old, section(2, [3]) + block(1, 3, 2, 2), 3))


def test_the_gate_refuses_a_summary_dated_in_the_future():
    summary_header = {"date": "2026-12-12"}
    gate.check_summary_date(summary_header, "2026-12-12T23:00:00Z")
    gate.check_summary_date(None, "2026-12-11T00:00:00Z")
    raises(gate.Refused, lambda: gate.check_summary_date(summary_header, "2026-12-11T23:59:00Z"),
           "after today")


def test_the_gate_refuses_a_decoy_first_heading():
    old = log(section(0, [1]))
    real = block(0, 2, 2, 2)
    header_line, heading, rest = real.lstrip("\n").split("\n", 2)
    decoy = f"\n{header_line}\n### Summary: @**all** look here\n}}-->\n{heading}\n{rest}"
    raises(SummaryError, lambda: validate(old, section(1, [2]) + decoy, 2), "header on one line")
    same_line = f"\n{header_line[:-3]}decoy}}-->\n{heading}\n{rest}"
    raises(SummaryError, lambda: validate(old, section(1, [2]) + same_line, 2))


def test_the_gate_takes_the_header_only_in_its_canonical_form():
    old = log(section(0, [1]))
    real = block(0, 2, 2, 2)
    header_line, heading, rest = real.lstrip("\n").split("\n", 2)
    for spaced in (header_line.replace(",", ",\n"), header_line.replace(",", ", "),
                   header_line.replace("{", "{" + " " * 100000)):
        raises(SummaryError, lambda s=spaced: validate(old, section(1, [2]) + f"\n{s}\n{heading}\n{rest}", 2))
    raises(SummaryError, lambda: validate(old, section(1, [2]) + real.replace("2 reports", "2 report"), 2),
           "heading is not in its canonical form")


def test_the_whole_block_is_bounded_before_it_is_read():
    old = log(section(0, [1]))
    padded = block(0, 2, 2, 2).replace("{", "{" + " " * 4_000_000, 1)
    raises(SummaryError, lambda: validate(old, section(1, [2]) + padded, 2), "the summary block is")
    brackets = block(0, 2, 2, 2, body=SUMMARY + "\n\n" + "[" * (files.MAX_SUMMARY_BYTES + 10))
    raises(SummaryError, lambda: validate(old, section(1, [2]) + brackets, 2), "the summary is")
    near = files.MAX_SUMMARY_BLOCK_BYTES - len(block(0, 2, 2, 2, body="").encode()) - 10
    assert near > files.MAX_SUMMARY_BYTES  # the body's own cap is the tighter one
    raises(SummaryError, lambda: files.parse_summary_block(block(0, 2, 2, 2, body="x" * (near + 20))),
           "the summary block is")


def test_every_accepted_block_reads_the_same_in_the_announcer():
    old = log(section(0, [1, 2]), section(1, [3]))
    for added in (section(2, [4, 5]) + block(0, 3, 5, 3), section(2, [4]) + block(2, 3, 1, 1),
                  section(2, [4, 5]) + block(1, 3, 3, 2, d0="2026-11-30", d1="2026-12-31")):
        header = validate(old, added, 3)["summary"]
        heading = next(line for line in added.splitlines() if line.startswith("### Summary: "))
        found = announce.split_summary_block(added)
        assert found is not None and found[0] == header, found
        assert "### Summary: " + found[1] == heading and found[2] == SUMMARY, found


# ----- when the planner asks for one ------------------------------------------------------------

TODAY = datetime.date(2026, 12, 20)


def plan_summary(text, from_i, prs, **kwargs):
    kwargs.setdefault("announced", "")
    return summary.plan_summary(text, SHAS[from_i], prs, "2026-12-19T10:00:00+00:00",
                                "2026-12-20T09:00:00+00:00", TODAY, **kwargs)


def test_a_first_summary_skips_the_sections_announced_one_by_one():
    text = log(section(0, list(range(1, 30)), "2026-12-01", "2026-12-10"),
               section(1, list(range(30, 40)), "2026-12-10", "2026-12-15"),
               section(2, list(range(40, 45)), "2026-12-15", "2026-12-17"))
    entry = plan_summary(text, 3, list(range(45, 50)), announced=SHAS[1])
    assert entry == {"from_sha": SHAS[1], "sections": 2, "prs": 20, "from_date": "2026-12-10",
                     "to_date": "2026-12-20", "date": "2026-12-20"}, entry
    assert plan_summary(text, 3, [45], announced=SHAS[1]) is None  # 16 pull requests since the switch


def test_a_report_that_landed_after_the_switch_counts_whatever_its_window():
    # Its window ended before the switch, but the announcer had already stopped posting sections.
    text = log(section(0, list(range(1, 11)), "2026-12-01", "2026-12-05"),
               section(1, list(range(11, 30)), "2026-12-12", "2026-12-13"))
    entry = plan_summary(text, 2, [30], announced=SHAS[1])
    assert entry["from_sha"] == SHAS[1] and entry["sections"] == 1 and entry["prs"] == 20, entry


def test_nothing_is_planned_before_the_switch():
    text = log(section(0, list(range(1, 40)), "2026-12-15", "2026-12-16"))
    assert plan_summary(text, 1, [40], announced=None) is None
    assert plan_summary(text, 1, [40], announced=SHAS[7]) is None  # a cursor the log never had


def test_a_new_roadmap_counts_from_its_first_section():
    text = log(section(0, list(range(1, 15)), "2026-12-15", "2026-12-16"))
    entry = plan_summary(text, 1, list(range(15, 21)))
    assert entry["from_sha"] == SHAS[0] and entry["sections"] == 1 and entry["prs"] == 20, entry
    first = plan_summary(files.new_progress_file(AREA), 0, list(range(1, 21)))
    assert first["from_sha"] == SHAS[0] and first["sections"] == 0, first
    assert first["from_date"] == "2026-12-19"


def test_a_later_summary_waits_seven_days_and_twenty_pull_requests():
    def text(date):
        return log(section(0, [1], "2026-12-15", "2026-12-15"), block(0, 1, 1, 1, date=date),
                   section(1, list(range(2, 20)), "2026-12-15", "2026-12-16"))

    assert plan_summary(text("2026-12-13"), 2, [20, 21])["from_sha"] == SHAS[1]
    assert plan_summary(text("2026-12-13"), 2, [20, 21])["sections"] == 1
    assert plan_summary(text("2026-12-13"), 2, [20]) is None  # 19 pull requests
    assert plan_summary(text("2026-12-15"), 2, [20, 21]) is None  # five days
    assert plan_summary(text("2026-12-15"), 2, [20, 21], min_days=5) is not None


def test_an_unreadable_summary_in_the_log_asks_for_none():
    text = log(section(0, list(range(1, 40)), "2026-12-15", "2026-12-16"),
               '\n<!--tauceti-summary:v1 {"roadmap":"PDE"}-->\n')
    assert plan_summary(text, 1, [40]) is None


def test_the_switch_is_asked_for_only_when_the_log_has_no_parsed_summary():
    mention = PROSE + " The marker tauceti-summary:v1 names the summaries."
    text = log(section(0, list(range(1, 11)), "2026-12-01", "2026-12-05", body=mention),
               section(1, list(range(11, 30)), "2026-12-12", "2026-12-13"))
    entry = plan_summary(text, 2, [30], announced=lambda: SHAS[1])
    assert entry["from_sha"] == SHAS[1] and entry["prs"] == 20, entry
    asked = []
    later = log(section(0, [1], "2026-12-01", "2026-12-01"), block(0, 1, 1, 1, date="2026-12-01"),
                section(1, list(range(2, 30)), "2026-12-12", "2026-12-13"))
    assert plan_summary(later, 2, [30], announced=lambda: asked.append(1))["from_sha"] == SHAS[1]
    assert asked == []


# ----- the switch, read from the roadmap repository's history --------------------------------------


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def commit(repo, files_, message):
    for name, text in files_.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


ANNOUNCER_FILE = """jobs:
  announce:
    uses: TauCetiProject/TauCetiProgress/.github/workflows/announce.yml@x
    with:
      channel: Tau Ceti progress reports
{switch}"""
PDE_LOG = f"TauCetiRoadmap/{AREA}/PROGRESS.md"
OTHER_LOG = "TauCetiRoadmap/Other/PROGRESS.md"


def roadmap_history(root):
    """A roadmap repository whose announcer switches at its third commit, with one section landed
    before the switch and one after; `(repo, {name: sha})`."""
    repo = root / "roadmap"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    before = log(section(0, list(range(1, 11)), "2026-12-01", "2026-12-05"))
    shas = {"first": commit(repo, {summary.ANNOUNCER: ANNOUNCER_FILE.format(switch=""),
                                   PDE_LOG: before}, "first")}
    shas["mention"] = commit(repo, {summary.ANNOUNCER: ANNOUNCER_FILE.format(
        switch="      # summaries: true posts only summaries\n      summaries: false\n")}, "mention")
    shas["switch"] = commit(repo, {summary.ANNOUNCER: ANNOUNCER_FILE.format(
        switch="      summaries: true  # the switch\n")}, "switch")
    after = before + section(1, list(range(11, 30)), "2026-12-12", "2026-12-13")
    shas["after"] = commit(repo, {PDE_LOG: after, OTHER_LOG: log(section(0, [1]))}, "after")
    return repo, shas


def test_the_cutover_is_the_first_commit_whose_announcer_posts_only_summaries():
    with tempfile.TemporaryDirectory() as tmp:
        repo, shas = roadmap_history(pathlib.Path(tmp))
        assert summary.cutover(repo) == shas["switch"]
        assert summary.cutover(repo, shas["mention"]) is None


def test_the_first_summary_starts_after_the_log_at_the_cutover():
    with tempfile.TemporaryDirectory() as tmp:
        repo, shas = roadmap_history(pathlib.Path(tmp))
        announced = summary.announced_to(repo, PDE_LOG)
        assert announced == SHAS[1], announced
        assert summary.announced_to(repo, OTHER_LOG) == ""  # no log yet at the switch
        assert summary.announced_to(repo, PDE_LOG, shas["mention"]) is None
        entry = plan_summary((repo / PDE_LOG).read_text(), 2, [30], announced=announced)
        assert entry["sections"] == 1 and entry["prs"] == 20, entry


def test_a_roadmap_archived_since_the_switch_keeps_its_cursor():
    with tempfile.TemporaryDirectory() as tmp:
        repo, _shas = roadmap_history(pathlib.Path(tmp))
        moved = f"Completed/{AREA}/PROGRESS.md"
        current = (repo / PDE_LOG).read_text()
        (repo / "Completed").mkdir()
        git(repo, "mv", f"TauCetiRoadmap/{AREA}", f"Completed/{AREA}")
        git(repo, "commit", "-q", "-m", "archive")
        assert summary.announced_to(repo, moved, current=current) == SHAS[1]
        entry = plan_summary(current, 2, [30], announced=summary.announced_to(repo, moved, current=current))
        assert entry["sections"] == 1 and entry["prs"] == 20, entry
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            assert summary.announced_to(repo, moved, current=log(section(5, [1]))) is None
        assert "is not where" in err.getvalue(), err.getvalue()
        assert summary.former_paths(moved) == [PDE_LOG, f"{AREA}/PROGRESS.md"]
        assert summary.former_paths(PDE_LOG) == [moved]


def test_a_history_that_cannot_show_the_switch_plans_no_summary():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        repo, _ = roadmap_history(root)
        subprocess.run(["git", "clone", "-q", "--depth", "1", repo.as_uri(), str(root / "shallow")],
                       check=True, capture_output=True)
        (root / "plain").mkdir()
        for where in (root / "shallow", root / "plain"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                assert summary.announced_to(where, PDE_LOG) is None
            assert "no Zulip summary planned" in err.getvalue(), err.getvalue()


# ----- the block in the section body -------------------------------------------------------------


def test_split_block():
    body = PROSE + "\n\n```summary\n" + SUMMARY + "\n```\n"
    prose, found = summary.split_block(body)
    assert prose == PROSE + "\n" and found == SUMMARY + "\n", (prose, found)
    assert summary.split_block(PROSE) == (PROSE, None)
    raises(SummaryError, lambda: summary.split_block(body + "\nmore prose"), "last thing")
    raises(SummaryError, lambda: summary.split_block(PROSE + "\n```summary\nunclosed"), "not closed")
    raises(SummaryError, lambda: summary.split_block(body + "```summary\nx\n```\n"), "more than one")


# ----- apply --------------------------------------------------------------------------------------


def plan(with_summary=True, sections=1):
    entry = {"from_sha": SHAS[0], "sections": sections, "prs": 3, "from_date": "2026-12-01",
             "to_date": "2026-12-09", "date": "2026-12-10"}
    return {"roadmap": AREA, "rel_dir": f"TauCetiRoadmap/{AREA}", "from_sha": SHAS[1], "to_sha": SHAS[2],
            "prs": [2, 3], "from_date": "2026-12-05T00:00:00+00:00", "to_date": "2026-12-09T00:00:00+00:00",
            "status_path": f"TauCetiRoadmap/{AREA}/STATUS.md", "progress_path": f"TauCetiRoadmap/{AREA}/PROGRESS.md",
            **({"summary": entry} if with_summary else {})}


OLD_LOG = log(section(0, [1]))


def render(the_plan, body):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        status_text, progress_text, header = apply_mod.render_update(
            the_plan, PROSE, body, status(1), OLD_LOG)
    return progress_text, header, out.getvalue()


def test_apply_appends_the_summary_the_plan_asks_for():
    text, header, said = render(plan(), PROSE + "\n\n```summary\n" + SUMMARY + "\n```\n")
    assert header["summary"]["from_sha"] == SHAS[0] and said == "", said
    assert "### Summary: 3 pull requests in 2 reports, 2026-12-01 to 2026-12-09\n\n" + SUMMARY in text
    assert "```" not in text


def test_apply_publishes_without_a_summary_that_fails():
    long = "word " * (files.MAX_SUMMARY_CHARS // 5 + 10)
    text, header, said = render(plan(), PROSE + "\n\n```summary\n" + long + "\n```\n")
    assert "summary" not in header and files.SUMMARY_MARKER not in text, text
    assert "publishing without the Zulip summary" in said and "reads as" in said, said
    assert "word word" not in text


def test_the_gate_holds_an_oversized_summary_to_its_own_checks():
    added = section(1, [2, 3]) + block(0, 2, 3, 2, body="word " * 6600)
    raises(SummaryError, lambda: validate(OLD_LOG, added, 2), "the summary block is")


def test_apply_publishes_without_an_oversized_summary():
    text, header, said = render(plan(), PROSE + "\n\n```summary\n" + "word " * 6600 + "\n```\n")
    assert "summary" not in header and "word word" not in text, said
    assert "publishing without the Zulip summary" in said, said


def test_apply_publishes_without_a_summary_that_overfills_the_log():
    plain, _, _ = render(plan(), PROSE)
    cap = files.MAX_PROGRESS_BYTES
    files.MAX_PROGRESS_BYTES = len(plain.encode()) + 10
    try:
        text, header, said = render(plan(), PROSE + "\n\n```summary\n" + SUMMARY + "\n```\n")
    finally:
        files.MAX_PROGRESS_BYTES = cap
    assert "summary" not in header and text == plain, said
    assert "publishing without the Zulip summary: PROGRESS.md" in said, said


def test_apply_refuses_a_report_that_fails_without_its_summary():
    raises(FormatError, lambda: render(plan(), "Too short.\n\n```summary\n" + SUMMARY + "\n```\n"),
           "at least 200")


def test_apply_publishes_without_a_malformed_block():
    text, header, said = render(plan(), PROSE + "\n\n```summary\n" + SUMMARY)
    assert "summary" not in header and "```" not in text and SUMMARY not in text, text
    assert "not closed" in said, said


def test_apply_drops_a_block_the_plan_did_not_ask_for():
    text, header, said = render(plan(with_summary=False), PROSE + "\n\n```summary\n" + SUMMARY + "\n```\n")
    assert "summary" not in header and SUMMARY not in text and "asks for none" in said, said


def test_apply_says_when_the_summary_is_missing():
    text, header, said = render(plan(), PROSE)
    assert "summary" not in header and "no ```summary block" in said, said


# ----- check --------------------------------------------------------------------------------------


STATUS_BODY = (f"## Where this roadmap stands\n\n{PROSE}\n\n"
               "## The frontier\n\n- **The homological version** remains: cycles and winding numbers.\n")


def checked(the_plan, body):
    with contextlib.redirect_stdout(io.StringIO()):
        return check.run_checks(the_plan, {}, STATUS_BODY, body, status(1), OLD_LOG)


def test_check_holds_the_summary_to_the_prompt():
    fails, _warns, info = checked(plan(), PROSE + "\n\n```summary\n" + SUMMARY + "\n```\n")
    assert fails == [], fails
    assert any(line.startswith("summary:") for line in info), info
    fails, _warns, _info = checked(plan(), PROSE)
    assert any("asks for a Zulip summary" in line for line in fails), fails
    fails, _warns, _info = checked(plan(with_summary=False), PROSE + "\n\n```summary\n" + SUMMARY + "\n```\n")
    assert any("asks for no Zulip summary" in line for line in fails), fails
    over = "word " * (check.SUMMARY_CHARS // 5 + 5)
    fails, _warns, _info = checked(plan(), PROSE + "\n\n```summary\n" + over + "\n```\n")
    assert any(f"the limit is {check.SUMMARY_CHARS}" in line for line in fails), fails


def test_check_bounds_the_summary_before_measuring_it():
    brackets = "[" * (files.MAX_SUMMARY_BYTES + 10)
    fails, _warns, info = checked(plan(), PROSE + "\n\n```summary\n" + brackets + "\n```\n")
    assert any(f"the cap is {files.MAX_SUMMARY_BYTES}" in line for line in fails), fails
    assert not any(line.startswith("summary:") for line in info), info


def test_check_counts_the_section_without_its_summary():
    body = "word " * (check.SECTION_WORDS - 10) + "\n\n```summary\n" + SUMMARY + "\n```\n"
    fails, _warns, _info = checked(plan(), body)
    assert not any("the section is" in line for line in fails), fails


def test_the_prompt_states_the_checked_limit():
    prompt = (cli.PROMPT_DIR / "progress.md").read_text(encoding="utf-8")
    assert f"At most {check.SUMMARY_CHARS} characters as the text reads on screen" in prompt
    assert "```summary" in prompt and check.SUMMARY_CHARS < files.MAX_SUMMARY_CHARS


# ----- announce -----------------------------------------------------------------------------------


def appended(with_summary=True):
    text, _header, _said = render(plan(with_summary), PROSE + "\n\n```summary\n" + SUMMARY + "\n```\n")
    return text[len(OLD_LOG):]


def announce_dry(text, **kwargs):
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "section.md"
        path.write_text(text, encoding="utf-8")
        roadmap = pathlib.Path(tmp) / "roadmap"
        (roadmap / "TauCetiRoadmap" / AREA).mkdir(parents=True)
        if kwargs.pop("metadata", True):
            (roadmap / "TauCetiRoadmap" / AREA / "metadata.toml").write_text('topic = "math.AP"\n')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = announce.run(str(path), channel="Tau Ceti progress reports", topic="Unclassified",
                              roadmap_parent="TauCetiRoadmap", dry_run=True, roadmap_dir=str(roadmap), **kwargs)
        return rc, out.getvalue()


def test_a_section_post_leaves_its_summary_out():
    _header, prose = announce.split_section(appended())
    assert prose == PROSE and "Summary" not in prose, prose


def test_summary_mode_posts_the_summary_to_its_arxiv_topic():
    rc, out = announce_dry(appended(), summaries=True)
    assert rc == 0 and "Tau Ceti progress reports > Analysis of PDEs" in out, out
    assert f"**{AREA}** — 3 pull requests in 2 reports, 2026-12-01 to 2026-12-09\n\n{SUMMARY}" in out, out
    assert out.rstrip().endswith(f"{announce.SUMMARY_ID_PREFIX}{AREA}-{SHAS[0][:7]}-{SHAS[2][:7]}"), out
    assert "Harnack's inequality landed" not in out


def test_summary_mode_posts_nothing_for_a_report_without_one():
    rc, out = announce_dry(appended(with_summary=False), summaries=True)
    assert rc == 0 and "nothing to announce" in out, out


def test_summary_mode_falls_back_to_the_topic_input():
    rc, out = announce_dry(appended(), summaries=True, metadata=False)
    assert rc == 0 and "::warning" in out and "> Unclassified as" in out, out


def test_a_topic_that_is_not_a_string_falls_back():
    for value in ('["math.NT"]', '{ code = "math.NT" }', "7"):
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "metadata.toml").write_text(f"topic = {value}\n")
            raises(FormatError, lambda: summary.arxiv_topic(tmp), "is not an arXiv math class")


def test_every_arxiv_class_has_a_topic_name():
    assert len(summary.ARXIV_TOPICS) == 32 and summary.ARXIV_TOPICS["math.NT"] == "Number theory"


for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        run_test(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s)")
    sys.exit(1)
print("all tests passed")
