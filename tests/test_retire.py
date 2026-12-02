"""`progress.retire`: a report is spent only when `main` records a section from its exact start."""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from progress import files, retire  # noqa: E402

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failures.append(name)
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


A, B, C, D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
# Shares A's seven-character prefix and nothing else.
A_TWIN = "a" * 7 + "f" * 33


def log(*windows):
    text = files.new_progress_file("Alpha")
    for n, (start, end) in enumerate(windows, 1):
        text += files.render_section("Alpha", start, end, [n], "a window", "Prose.")
    return text


MAIN = log((A, B), (B, C))


def test_a_report_from_a_recorded_start_is_spent():
    assert retire.spent_start(MAIN, log((A, B), (B, D)), B[:7]) == (B, None)
    assert retire.spent_start(MAIN, log((A, D)), A[:7]) == (A, None)


def test_a_report_at_the_cursor_is_kept():
    start, why = retire.spent_start(MAIN, log((A, B), (B, C), (C, D)), C[:7])
    assert start is None and "current cursor" in why, why


def test_a_start_main_never_recorded_is_kept():
    start, why = retire.spent_start(MAIN, log((D, C)), D[:7])
    assert start is None and "no section starting" in why, why


def test_a_prefix_match_is_not_a_full_match():
    start, why = retire.spent_start(MAIN, log((A_TWIN, D)), A[:7])
    assert start is None and "no section starting" in why, why


def test_a_branch_that_disagrees_with_its_own_log_is_kept():
    start, why = retire.spent_start(MAIN, log((A, B), (B, D)), A[:7])
    assert start is None and "not at its branch's" in why, why


def test_no_log_on_main_keeps_every_report():
    # A first report for a directory, such as `Completed/X` while `TauCetiRoadmap/X` has a log.
    assert retire.spent_start(None, log((A, B)), A[:7])[0] is None


def test_an_empty_or_unreadable_head_log_is_kept():
    for head in (None, files.new_progress_file("Alpha"), "<!--tauceti-progress:v1 {not json}-->\n"):
        assert retire.spent_start(MAIN, head, A[:7])[0] is None, head


def test_the_command_prints_the_start_and_exits_by_verdict():
    import contextlib
    import io
    import tempfile
    tmp = pathlib.Path(tempfile.mkdtemp())
    (tmp / "main.md").write_text(MAIN)
    (tmp / "head.md").write_text(log((A, D)))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = retire.main(["--main", str(tmp / "main.md"), "--head", str(tmp / "head.md"), "--from7", A[:7]])
    assert rc == 0 and out.getvalue().strip() == A, out.getvalue()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = retire.main(["--main", str(tmp / "absent.md"), "--head", str(tmp / "head.md"), "--from7", A[:7]])
    assert rc == 1 and "no section starting" in out.getvalue(), out.getvalue()


for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        check(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    sys.exit(1)
print("all tests passed")
