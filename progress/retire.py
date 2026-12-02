"""Whether an open report has been spent: `main` already records a section starting where it starts.

Run by `merge.yml` after a landing, once per other open report for the landed area, with that
report's own directory already established from the files it changes.

The evidence is positive and in committed history. The report's starting SHA is read in full from
the last section of its own head's log, and it is spent only when `main`'s log for the same
directory has a section starting at exactly that SHA. A starting SHA `main` has never recorded is
not evidence of anything, so that report is kept, as is one whose log cannot be read.

    python -m progress.retire --main MAIN_LOG --head HEAD_LOG --from7 abc1234

Exit 0 prints the spent starting SHA; exit 1 prints why the report is kept.
"""

import argparse
import pathlib
import sys

from . import files


def spent_start(main_log, head_log, from7):
    """`(start, None)` when the report starting at `start` is spent on `main`, else `(None, reason)`.

    `main_log` is None when `main` has no log for the directory.
    """
    try:
        head = files.parse_sections(head_log or "")
        recorded = files.parse_sections(main_log or "")
    except files.FormatError as exc:
        return None, f"a log could not be read ({exc})"
    if not head:
        return None, "its log has no section"
    start = head[-1]["from_sha"]
    if start[:7] != from7:
        return None, f"its last section starts at {start[:7]}, not at its branch's {from7}"
    if recorded and recorded[-1]["to_sha"] == start:
        return None, f"it starts at the current cursor {start[:7]}"
    for section in recorded:
        if section["from_sha"] == start:
            return start, None
    return None, f"main records no section starting at {start[:7]}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--main", required=True, help="main's log, or a path that does not exist")
    ap.add_argument("--head", required=True,
                    help="the report head's log for the same directory, or a path that does not exist")
    ap.add_argument("--from7", required=True, help="the branch name's seven-character start")
    args = ap.parse_args(argv)
    main_path, head_path = pathlib.Path(args.main), pathlib.Path(args.head)
    start, reason = spent_start(
        main_path.read_text(encoding="utf-8") if main_path.exists() else None,
        head_path.read_text(encoding="utf-8") if head_path.exists() else None,
        args.from7,
    )
    if start is None:
        print(reason)
        return 1
    print(start)
    return 0


if __name__ == "__main__":
    sys.exit(main())
