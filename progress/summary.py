"""Zulip summaries: when a report carries one, and how its block travels from the writer.

Reports land often, which suits the website and the coverage tracking, but one Zulip message per
report is more than people read. So Zulip receives a summary instead, written by the same model in
the same round as the report that brings a roadmap's unannounced work to at least `MIN_PRS` pull
requests, provided `MIN_DAYS` have passed since its previous summary. The summary covers every
section since that one, its own report's included, and lands at the end of that report's section of
`PROGRESS.md` (`files.render_summary`), where the announcer finds it. The log is therefore the record
of what Zulip has been sent, and the planner needs nothing from Zulip to decide what is due.
"""

import datetime
import pathlib
import re

from . import files

MIN_PRS = 20
MIN_DAYS = 7

# Sections whose window ended before this day were each posted to Zulip by the announcer that
# summaries replace. A roadmap's first summary covers only the sections after them.
FIRST_SUMMARY_SINCE = "2026-12-14"

# arXiv's names for its `math` classes, in sentence case. TauCetiRoadmap's
# `.github/scripts/check_roadmap_topics.py` holds every roadmap's `topic` to these keys.
ARXIV_TOPICS = {
    "math.AC": "Commutative algebra",
    "math.AG": "Algebraic geometry",
    "math.AP": "Analysis of PDEs",
    "math.AT": "Algebraic topology",
    "math.CA": "Classical analysis and ODEs",
    "math.CO": "Combinatorics",
    "math.CT": "Category theory",
    "math.CV": "Complex variables",
    "math.DG": "Differential geometry",
    "math.DS": "Dynamical systems",
    "math.FA": "Functional analysis",
    "math.GM": "General mathematics",
    "math.GN": "General topology",
    "math.GR": "Group theory",
    "math.GT": "Geometric topology",
    "math.HO": "History and overview",
    "math.IT": "Information theory",
    "math.KT": "K-theory and homology",
    "math.LO": "Logic",
    "math.MG": "Metric geometry",
    "math.MP": "Mathematical physics",
    "math.NA": "Numerical analysis",
    "math.NT": "Number theory",
    "math.OA": "Operator algebras",
    "math.OC": "Optimization and control",
    "math.PR": "Probability",
    "math.QA": "Quantum algebra",
    "math.RA": "Rings and algebras",
    "math.RT": "Representation theory",
    "math.SG": "Symplectic geometry",
    "math.SP": "Spectral theory",
    "math.ST": "Statistics theory",
}

BLOCK_OPEN_RE = re.compile(r"^```summary[ \t]*\n", re.M)
BLOCK_CLOSE_RE = re.compile(r"^```[ \t]*$", re.M)


def plan_summary(progress_text, from_sha, prs, from_date, to_date, today,
                 min_prs=MIN_PRS, min_days=MIN_DAYS, since=FIRST_SUMMARY_SINCE):
    """The plan's `summary` entry for a report on the window `from_sha` with `prs`, or None when
    the report carries no summary.

    `progress_text` is the roadmap's log before this report, `from_date` and `to_date` the window's,
    `today` the planner's date. The entry says where the summary starts, how many of the log's
    sections it covers besides this report's, and the day it is written.
    """
    text = progress_text or ""
    sections = files.parse_sections(text)
    dates = files.section_dates(text)
    try:
        previous = files.parse_summaries(text)
    except files.FormatError:
        return None  # the gate would refuse a summary continuing from this log
    if previous:
        last = previous[-1]
        if (today - datetime.date.fromisoformat(last["date"])).days < min_days:
            return None
        start = last["to_sha"]
        span = files.summary_span(sections, start)
        if span is None:
            return None
    else:
        def ended_before(s):
            found = dates.get((s["from_sha"][:7], s["to_sha"][:7]))
            return found is None or found[1] < since

        announced = 0
        for i, s in enumerate(sections):
            if ended_before(s):
                announced = i + 1
        start = (sections[announced - 1]["to_sha"] if announced
                 else sections[0]["from_sha"] if sections else from_sha)
        span = sections[announced:]
    count = files.span_prs([*span, {"prs": list(prs)}])
    if count < min_prs:
        return None
    first = dates.get((span[0]["from_sha"][:7], span[0]["to_sha"][:7])) if span else None
    return {
        "from_sha": start,
        "sections": len(span),
        "prs": count,
        "from_date": first[0] if first else (from_date or "")[:10],
        "to_date": (to_date or "")[:10],
        "date": today.isoformat(),
    }


def split_block(body):
    """`(prose, summary)`: the section body without its trailing ```` ```summary ```` block, and
    the block's text, or `(body, None)` when there is none.

    Like the status body's coverage block (`layers.split_block`), the block must be closed, the only
    one, and the last thing in the body. A block that breaks those rules is a `SummaryError`.
    """
    opens = list(BLOCK_OPEN_RE.finditer(body))
    if not opens:
        return body, None
    if len(opens) > 1:
        raise files.SummaryError("the section body has more than one ```summary block")
    start = opens[0]
    close = BLOCK_CLOSE_RE.search(body, start.end())
    if close is None:
        raise files.SummaryError("the ```summary block is not closed")
    if body[close.end():].strip():
        raise files.SummaryError("the ```summary block must be the last thing in the section body")
    return body[:start.start()].rstrip() + "\n", body[start.end():close.start()].strip() + "\n"


def render(plan, old_progress, summary_body):
    """The summary block for `plan`'s report, appended after its section, or a `SummaryError`.

    The counts come from the log the report is applied to, not the plan, so they are the ones the
    gate recomputes.
    """
    entry = plan.get("summary")
    if not entry:
        raise files.SummaryError("the plan has no summary for this report")
    sections = files.parse_sections(old_progress or "")
    span = files.summary_span(sections, entry["from_sha"])
    if span is None and not (entry["from_sha"] == plan["from_sha"] and not sections):
        raise files.SummaryError(f"the log has no report ending at {entry['from_sha'][:7]}")
    current = {"prs": list(plan["prs"])}
    span = [*(span or []), current]
    return files.render_summary(
        plan["roadmap"], entry["from_sha"], plan["to_sha"], entry["date"], files.span_prs(span),
        len(span), entry["from_date"], entry["to_date"], summary_body)


def arxiv_topic(area_dir):
    """The Zulip topic for a roadmap: the arXiv name of the class its `metadata.toml` files it under.

    Raises `files.FormatError` when the file is missing, unreadable, or names no arXiv math class.
    """
    path = pathlib.Path(area_dir) / "metadata.toml"
    try:
        import tomllib
    except ModuleNotFoundError as exc:
        raise files.FormatError("reading metadata.toml needs Python 3.11 or later") from exc
    try:
        code = tomllib.loads(path.read_text(encoding="utf-8")).get("topic")
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise files.FormatError(f"{path}: {exc}") from exc
    if code not in ARXIV_TOPICS:
        raise files.FormatError(f"{path}: topic {code!r} is not an arXiv math class")
    return ARXIV_TOPICS[code]
