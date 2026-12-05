"""Tests for the generated file formats and the validators the merge gate runs.

Run with `python tests/test_files.py` from the repo root, or via `tests/run`.
"""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from progress import files  # noqa: E402
from progress.files import FormatError  # noqa: E402

A = "a" * 40
B = "b" * 40
C = "c" * 40

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - a test harness reports rather than propagates
        failures.append(f"{name}: {type(exc).__name__}: {exc}")
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


def raises(fn, needle=None):
    try:
        fn()
    except FormatError as exc:
        if needle and needle not in str(exc):
            raise AssertionError(f"wrong FormatError: expected {needle!r} in {str(exc)!r}") from None
        return
    raise AssertionError("expected a FormatError, none raised")


# ----- round trips -----------------------------------------------------------------------------


def test_status_round_trip():
    text = files.render_status("ContourIntegration", A, "2026-07-30T11:34:41Z", "Some prose.")
    h = files.parse_status(text)
    assert h == {"roadmap": "ContourIntegration", "to_sha": A, "ts": "2026-07-30T11:34:41Z",
                 "coverage": None, "sub_coverage": []}, h
    # The standing "may be out of date" note is load-bearing: a reader must not take a snapshot
    # as authoritative about the current tip.
    assert "subsequent updates" in text
    assert "not security-validated" in text


def test_section_round_trip():
    s = files.render_section("PDE", A, B, [3, 1, 2, 2], "window", "Prose.")
    got = files.parse_sections(s)
    assert len(got) == 1, got
    assert got[0]["prs"] == [1, 2, 3], got  # deduped and sorted
    assert got[0]["from_sha"] == A and got[0]["to_sha"] == B


def test_cursor_and_reported_prs():
    log = files.new_progress_file("PDE")
    assert files.cursor(log) is None
    assert files.reported_prs(log) == set()
    log += files.render_section("PDE", A, B, [1, 2], "w1", "x")
    assert files.cursor(log) == B
    log += files.render_section("PDE", B, C, [3], "w2", "y")
    assert files.cursor(log) == C
    assert files.reported_prs(log) == {1, 2, 3}


H = "0" * 64
COV = {"roadmap": "PDE", "to_sha": B, "readme_sha": H,
       "layers": [{"id": "Lane A", "state": "partial", "remaining": "the trace theorem"},
                  {"id": "Lane B", "state": "unassessed"}]}


def _pair(area="PDE", coverage=None, status_prose=None):
    """A first update for `area`: (new_status, new_progress) that validate_update accepts."""
    prose = status_prose or ("Prose about where the roadmap stands, long enough to clear the floor. " * 6)
    status = files.render_status(area, B, "t", prose, coverage)
    progress = files.new_progress_file(area) + files.render_section(area, A, B, [1], "w", prose)
    return status, progress


def test_coverage_header_round_trips_and_passes_the_gate():
    status, progress = _pair(coverage=COV)
    assert files.parse_status(status)["coverage"] == COV
    files.validate_update("PDE", None, status, None, progress, expect_from_sha=A)
    # Without a coverage header the file is exactly what it was before the header existed.
    plain, progress2 = _pair()
    assert files.parse_status(plain)["coverage"] is None
    files.validate_update("PDE", None, plain, None, progress2, expect_from_sha=A)


def test_angle_brackets_in_a_note_are_escaped_in_the_header():
    note = "norming for 1 < p < ∞, then x --> y"
    cov = dict(COV, layers=[dict(COV["layers"][0], remaining=note)] + COV["layers"][1:])
    status, progress = _pair(coverage=cov)
    line = next(ln for ln in status.splitlines() if files.COVERAGE_MARKER in ln)
    assert line.startswith("<!--") and line.endswith("-->") and "<" not in line[4:] and ">" not in line[:-3]
    assert "1 \\u003c p" in line and files.parse_status(status)["coverage"] == cov
    files.validate_update("PDE", None, status, None, progress, expect_from_sha=A)
    # The escaped spelling is the canonical one: the same note written raw is another file.
    raw = status.replace("\\u003c", "<").replace("\\u003e", ">")
    try:
        files.validate_update("PDE", None, raw, None, progress, expect_from_sha=A)
    except FormatError:
        pass
    else:
        raise AssertionError("a raw angle bracket in the header passed the gate")


def test_coverage_header_must_fit_the_status_header_and_the_schema():
    lane = {"id": "Lane A", "state": "done"}
    cases = [
        ("another roadmap", dict(COV, roadmap="ODE"), "is for 'ODE'"),
        ("a sub-roadmap id for the area", dict(COV, roadmap="PDE/Heat"), "expected PDE"),
        ("another commit", dict(COV, to_sha=A), "describes"),
        ("a short README hash", dict(COV, readme_sha="abc"), "readme_sha"),
        ("an unknown field", dict(COV, extra=1), "unknown field"),
        ("a missing field", {k: v for k, v in COV.items() if k != "readme_sha"}, "missing field"),
        ("no layers", dict(COV, layers=[]), "non-empty"),
        ("an illegal state", dict(COV, layers=[dict(lane, state="soon")]), "expected one of"),
        ("a layer twice", dict(COV, layers=[lane, lane]), "twice"),
        ("an unknown layer field", dict(COV, layers=[dict(lane, note="x")]), "unknown field"),
        ("an unsafe id", dict(COV, layers=[dict(lane, id="<b>")]), "short label"),
        ("an overlong note", dict(COV, layers=[dict(lane, remaining="x" * 201)]), "200"),
        ("a lone surrogate in a note", dict(COV, layers=[dict(lane, remaining="a \ud800 b")]), "lone surrogates"),
        ("too many layers", dict(COV, layers=[{"id": f"L{i}", "state": "done"} for i in range(65)]), "cap"),
    ]
    for label, payload, needle in cases:
        try:
            files.require_coverage(payload, "PDE", B)
        except FormatError as exc:
            assert needle in str(exc), f"{label}: {exc}"
        else:
            raise AssertionError(f"{label}: accepted")


def test_a_coverage_header_anywhere_but_the_prefix_is_refused():
    status, progress = _pair()
    header = f"<!--{files.COVERAGE_MARKER} {files.coverage_header(files.require_coverage(COV, 'PDE', B))}-->"
    # Appended to the prose rather than sitting in the prefix: the shape check sees a prefix built
    # WITH the parsed coverage and the file does not start with it.
    raises(lambda: files.validate_update("PDE", None, status.rstrip("\n") + "\n" + header + "\n", None, progress, expect_from_sha=A),
           "does not begin with the canonical header")
    # Two of them: refused before shape is even considered.
    doubled = status.replace("# Status: PDE", header + "\n" + header + "\n# Status: PDE", 1)
    raises(lambda: files.validate_update("PDE", None, doubled, None, progress, expect_from_sha=A), "more than one")
    # A coverage header for another commit beside a status header: refused whole.
    wrong = files.render_status("PDE", B, "t", "x" * 300).replace(
        "# Status: PDE", f"<!--{files.COVERAGE_MARKER} {files.coverage_header(dict(COV, to_sha=A))}-->\n# Status: PDE", 1)
    raises(lambda: files.parse_status(wrong), "describes")


# ----- an umbrella area: one coverage header per sub-roadmap -------------------------------------

def _sub(child, state="done"):
    return {"roadmap": f"PDE/{child}", "to_sha": B, "readme_sha": H,
            "layers": [{"id": "Layer 0", "state": state}]}


def _umbrella(subs, coverage=None):
    prose = "Prose about where the roadmap stands, long enough to clear the floor. " * 6
    status = files.render_status("PDE", B, "t", prose, coverage, subs)
    return status, files.new_progress_file("PDE") + files.render_section("PDE", A, B, [1], "w", prose)


def test_sub_roadmap_headers_round_trip_and_pass_the_gate():
    subs = [_sub("Heat"), _sub("Wave", "partial")]
    for coverage in (None, COV):
        status, progress = _umbrella(subs, coverage)
        lines = status.splitlines()
        # Status header, the area's own coverage when there is one, then the children in order.
        own = 1 if coverage else 0
        assert lines[1 + own].startswith(f"<!--{files.COVERAGE_MARKER} ") and '"PDE/Heat"' in lines[1 + own]
        assert '"PDE/Wave"' in lines[2 + own] and lines[3 + own] == "# Status: PDE"
        parsed = files.parse_status(status)
        assert parsed["coverage"] == coverage and parsed["sub_coverage"] == subs, parsed
        files.validate_update("PDE", None, status, None, progress, expect_from_sha=A)


def test_sub_roadmap_headers_are_refused_out_of_place():
    heat, wave = _sub("Heat"), _sub("Wave")
    cases = [
        ("out of order", [wave, heat], "ascending order"),
        ("a child twice", [heat, heat], "ascending order"),
        ("another area's child", [dict(heat, roadmap="ODE/Heat")], "expected PDE or PDE/<sub-roadmap>"),
        ("a grandchild", [dict(heat, roadmap="PDE/Heat/Deep")], "alphanumeric"),
        ("a path escape", [dict(heat, roadmap="PDE/..")], "alphanumeric"),
        ("the area itself", [dict(heat, roadmap="PDE")], "must name PDE/<sub-roadmap>"),
        ("another commit", [dict(heat, to_sha=A)], "describes"),
        ("too many", [_sub(f"C{i:02d}") for i in range(files.MAX_SUB_ROADMAPS + 1)], "cap"),
    ]
    for label, subs, needle in cases:
        raises(lambda: files.render_status("PDE", B, "t", "x", None, subs), needle)
    # Written by hand in the wrong order, the file parses but is not the canonical prefix.
    status, progress = _umbrella([heat, wave])
    h = lambda c: f"<!--{files.COVERAGE_MARKER} {files.coverage_header(c)}-->"
    swapped = status.replace(h(heat) + "\n" + h(wave), h(wave) + "\n" + h(heat), 1)
    assert swapped != status
    raises(lambda: files.validate_update("PDE", None, swapped, None, progress, expect_from_sha=A), "ascending order")
    # Below the heading rather than in the prefix.
    moved = status.replace(h(wave) + "\n", "", 1).rstrip("\n") + "\n" + h(wave) + "\n"
    raises(lambda: files.validate_update("PDE", None, moved, None, progress, expect_from_sha=A),
           "does not begin with the canonical header")


def test_rejects_bad_shas_and_areas():
    raises(lambda: files.render_status("PDE", "abc", "t", "x"), "40-character")
    raises(lambda: files.render_status("PDE/../etc", A, "t", "x"), "alphanumeric")
    raises(lambda: files.render_section("PDE", A, B, [], "w", "x"), "at least one PR")


def test_parse_rejects_malformed_json_and_duplicates():
    raises(lambda: files.parse_headers("<!--tauceti-status:v1 {nope}-->", files.STATUS_MARKER),
           "malformed")
    two = files.render_status("PDE", A, "t", "x") + files.render_status("PDE", B, "t", "y")
    raises(lambda: files.parse_status(two), "exactly one")


# ----- the append-only guard -------------------------------------------------------------------


def test_append_only_accepts_trailing_add():
    old = "abc"
    added = files.check_append_only(old, "abcdef")
    assert added == "def", added


def test_append_only_rejects_edit_above():
    raises(lambda: files.check_append_only("abc", "Xbcdef"), "above the end")
    # A change in the middle is equally refused, even though the file still grows.
    raises(lambda: files.check_append_only("abc\ndef\n", "abc\nCHANGED\ndef\nnew\n"), "above the end")


def test_append_only_rejects_no_change_and_truncation():
    raises(lambda: files.check_append_only("abc", "abc"), "unchanged")
    raises(lambda: files.check_append_only("abcdef", "abc"), "above the end")


# ----- reserved markers ------------------------------------------------------------------------


def test_reserved_markers_rejected_in_prose():
    raises(lambda: files.check_no_reserved_markers("text <!--tauceti-scoreboard:v1 {}--> more"),
           "reserved marker")
    # A forged *target* marker matters too: housekeeping dedups PRs on it.
    raises(lambda: files.check_no_reserved_markers('<!--tauceti-target:v1 {"focus":"x"}-->'),
           "reserved marker")
    # The one canonical header is removed by the caller before scanning; what remains is clean.
    section = files.render_section("PDE", A, B, [1], "w", "clean")
    files.check_no_reserved_markers(files.strip_one_header(section, files.PROGRESS_MARKER))


def test_strip_one_header_is_exact():
    """The old exemption allowed anything sharing an allowed marker's PREFIX, so prose carrying
    `<!--tauceti-progress:v1 junk-->` -- which is not the parsed header -- passed untouched."""
    section = files.render_section("PDE", A, B, [1], "w", "clean")
    stripped = files.strip_one_header(section, files.PROGRESS_MARKER)
    assert "tauceti-progress:v1" not in stripped, stripped
    # A second, malformed marker in the prose survives stripping and is then caught.
    evil = files.render_section("PDE", A, B, [1], "w", "text <!--tauceti-progress:v1 junk -->")
    raises(lambda: files.check_no_reserved_markers(
        files.strip_one_header(evil, files.PROGRESS_MARKER)), "reserved marker")


def test_size_and_utf8_caps():
    raises(lambda: files.check_size("x", "y" * 10, 5), "over the")
    assert files.check_utf8("x", "héllo".encode("utf-8")) == "héllo"
    raises(lambda: files.check_utf8("x", b"\xff\xfe bad"), "not valid UTF-8")


# ----- the full update gate --------------------------------------------------------------------


PROSE = "Harnack's inequality landed for a nonnegative harmonic function on a planar disc, in both the two-sided comparison with the centre value and the pairwise form on a closed subdisc with the sharp constant. The supporting mean-value machinery was extracted along the way, and the remaining Layer 2 targets are untouched."


def good_update(area="PDE", from_sha=A, to_sha=B, prs=(7,)):
    status = files.render_status(area, to_sha, "2026-07-30T00:00:00Z", PROSE)
    log = files.new_progress_file(area)
    new_log = log + files.render_section(area, from_sha, to_sha, list(prs), "window", PROSE)
    return status, log, new_log


def test_validate_accepts_a_good_first_update():
    status, log, new_log = good_update()
    section = files.validate_update("PDE", None, status, log, new_log)
    assert section["prs"] == [7], section
    assert section["to_sha"] == B


def test_validate_requires_status_and_section_to_agree():
    status = files.render_status("PDE", C, "t", "x")  # snapshot at C
    log = files.new_progress_file("PDE")
    new_log = log + files.render_section("PDE", A, B, [1], "w", "y")  # window ends at B
    raises(lambda: files.validate_update("PDE", None, status, log, new_log), "must describe")


def test_validate_rejects_wrong_area():
    status, log, new_log = good_update(area="PDE")
    raises(lambda: files.validate_update("ContourIntegration", None, status, log, new_log),
           "expected ContourIntegration")


def test_validate_requires_windows_to_tile():
    area = "PDE"
    log = files.new_progress_file(area) + files.render_section(area, A, B, [1], "w1", "x")
    # A second window that starts at C rather than continuing from B leaves an unreportable gap.
    status = files.render_status(area, C, "t", "s")
    new_log = log + files.render_section(area, C, C, [2], "w2", "y")
    raises(lambda: files.validate_update(area, None, status, log, new_log), "tile with no gap")


def test_validate_rejects_empty_window():
    status = files.render_status("PDE", B, "t", "s")
    log = files.new_progress_file("PDE")
    new_log = log + files.render_section("PDE", B, B, [1], "w", "y")
    raises(lambda: files.validate_update("PDE", None, status, log, new_log), "non-empty")


def test_validate_rejects_two_new_sections():
    area = "PDE"
    log = files.new_progress_file(area)
    status = files.render_status(area, C, "t", "s")
    new_log = (log
               + files.render_section(area, A, B, [1], "w1", "x")
               + files.render_section(area, B, C, [2], "w2", "y"))
    raises(lambda: files.validate_update(area, None, status, log, new_log), "exactly one new section")


def test_validate_rejects_status_only_advance():
    # The scenario that motivates requiring both files: a STATUS-only update would move the
    # snapshot while the window's prose was never written, and no later plan could reconstruct it.
    area = "PDE"
    log = files.new_progress_file(area) + files.render_section(area, A, B, [1], "w1", "x")
    status = files.render_status(area, C, "t", "s")
    raises(lambda: files.validate_update(area, None, status, log, log), "unchanged")


def test_validate_rejects_unadvanced_status():
    area = "PDE"
    old_status = files.render_status(area, B, "t", PROSE)
    status = files.render_status(area, B, "t", PROSE + " Updated.")
    log = files.new_progress_file(area)
    new_log = log + files.render_section(area, A, B, [1], "w", PROSE)
    raises(lambda: files.validate_update(area, old_status, status, log, new_log), "nothing advanced")


def _legacy_status(to_sha=A):
    # RepresentationTheory's published snapshot had a 201-character remaining note.
    coverage = dict(COV, to_sha=to_sha,
                    layers=[{"id": "Subroadmaps", "state": "partial", "remaining": "x" * 200}])
    return files.render_status("PDE", to_sha, "t", PROSE, coverage).replace("x" * 200, "x" * 201, 1)


def test_validate_can_replace_legacy_coverage():
    old_status = _legacy_status()
    raises(lambda: files.parse_status(old_status), "200")
    status, log, new_log = good_update()
    section = files.validate_update("PDE", old_status, status, log, new_log, expect_from_sha=A)
    assert section["to_sha"] == B


def test_validate_still_requires_legacy_status_to_advance():
    status, log, new_log = good_update()
    raises(lambda: files.validate_update("PDE", _legacy_status(B), status, log, new_log),
           "nothing advanced")


def test_validate_still_refuses_overlong_coverage_in_new_status():
    _, log, new_log = good_update()
    raises(lambda: files.validate_update("PDE", _legacy_status(), _legacy_status(B), log, new_log),
           "200")


def test_validate_still_requires_a_valid_old_status_header():
    old_status = files.render_status("PDE", A, "t", PROSE)
    status, log, new_log = good_update()
    cases = [
        ("", "exactly one"),
        (old_status + old_status, "exactly one"),
        (old_status.replace('"roadmap":"PDE",', '', 1), "missing field"),
        (old_status.replace(A, "short", 1), "40-character"),
        (old_status.replace('"ts":"t"', '"ts":0', 1), "ts"),
        (old_status.replace('"ts":"t"', '"ts":"t","extra":true', 1), "unknown field"),
    ]
    for baseline, needle in cases:
        raises(lambda: files.validate_update("PDE", baseline, status, log, new_log), needle)


def test_validate_rejects_injected_marker_in_prose():
    area = "PDE"
    log = files.new_progress_file(area)
    evil = PROSE + ' <!--tauceti-target:v1 {"focus":"PDE","id":"x"}-->'
    new_log = log + files.render_section(area, A, B, [1], "w", evil)
    status = files.render_status(area, B, "t", "s")
    raises(lambda: files.validate_update(area, None, status, log, new_log), "reserved marker")


def test_validate_honours_expected_from_sha():
    status, log, new_log = good_update(from_sha=A, to_sha=B)
    raises(lambda: files.validate_update("PDE", None, status, log, new_log, expect_from_sha=C),
           "expected")
    files.validate_update("PDE", None, status, log, new_log, expect_from_sha=A)


def test_three_windows_tile_with_no_gap_or_overlap():
    area = "PDE"
    shas = [A, B, C, "d" * 40]
    log = files.new_progress_file(area)
    for i in range(3):
        log += files.render_section(area, shas[i], shas[i + 1], [i + 1], f"w{i}", "x")
    sections = files.parse_sections(log)
    assert [s["from_sha"] for s in sections] == shas[:3]
    assert [s["to_sha"] for s in sections] == shas[1:]
    for earlier, later in zip(sections, sections[1:]):
        assert earlier["to_sha"] == later["from_sha"], "windows must tile exactly"
    assert files.cursor(log) == shas[-1]



def test_a_catalogue_length_report_is_refused():
    """The first published report ran to 932 words and its reader said it should have been three
    times shorter. A request in a prompt drifts; a check does not."""
    try:
        files.check_word_count("the new section", "word " * 500)
    except files.FormatError as exc:
        assert "932" not in str(exc) and "500 words" in str(exc)
        assert "catalogues" in str(exc)
    else:
        raise AssertionError("an over-long report should be refused")


def test_a_report_of_the_intended_length_passes():
    assert files.check_word_count("the new section", "word " * 300) == 300
    assert files.check_word_count("the new section", "word " * files.MAX_SECTION_WORDS)


def test_the_word_cap_leaves_headroom_over_the_target():
    """The prompt asks for about 300; the cap is a backstop, not the target."""
    assert files.MAX_SECTION_WORDS > 300


def test_an_inventory_length_status_is_refused_by_the_full_gate():
    status, log, new_log = good_update()
    status = files.render_status("PDE", B, "t", "word " * (files.MAX_STATUS_WORDS + 1))
    raises(lambda: files.validate_update("PDE", None, status, log, new_log), "STATUS.md is")


def test_the_status_cap_leaves_headroom_over_the_prompt_target():
    assert files.check_word_count("STATUS.md", "word " * 750, files.MAX_STATUS_WORDS) == 750
    assert files.MAX_STATUS_WORDS > 750

for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        check(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s)")
    sys.exit(1)
print("all tests passed")
