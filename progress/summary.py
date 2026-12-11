"""Zulip summaries: when a report carries one, and how its block travels from the writer.

Reports land often, which suits the website and the coverage tracking, but one Zulip message per
report is more than people read. So Zulip receives a summary instead, written by the same model in
the same round as the report that brings a roadmap's unannounced work to at least `MIN_PRS` pull
requests, provided `MIN_DAYS` have passed since its previous summary. The summary covers every
section since that one, its own report's included, and lands at the end of that report's section of
`PROGRESS.md` (`files.render_summary`), where the announcer finds it. The log is therefore the record
of what Zulip has been sent, and the planner needs nothing from Zulip to decide what is due.

Before a roadmap repository's announcer switched to summaries, it posted each section as it landed.
A roadmap's first summary therefore starts after the sections its log held at that switch
(`announced_to`). The switch is read from the roadmap repository's history, so nothing is planned
until it has happened.
"""

import datetime
import os
import pathlib
import re
import sys

from . import files, window

MIN_PRS = 20
MIN_DAYS = 7

# The roadmap repository's caller of `announce.yml`, at the path the template in
# `roadmap-workflows/` is installed to.
ANNOUNCER = ".github/workflows/progress-announce.yml"
# The roadmap repository's two parents of roadmap directories, as `plan` names them.
AREAS_DIR = os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap")
COMPLETED_DIR = os.environ.get("TAUCETI_COMPLETED_DIR", "Completed")
SUMMARIES_ON_RE = re.compile(r"^[ \t]*summaries:[ \t]*true[ \t]*(?:#.*)?$", re.M)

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


def plan_summary(progress_text, from_sha, prs, from_date, to_date, today, announced=None,
                 min_prs=MIN_PRS, min_days=MIN_DAYS):
    """The plan's `summary` entry for a report on the window `from_sha` with `prs`, or None when
    the report carries no summary.

    `progress_text` is the roadmap's log before this report, `from_date` and `to_date` the window's,
    `today` the planner's date. `announced` is `announced_to`'s answer, which only a log without a
    summary needs, or a function returning it, called only then. The entry says where the summary starts, how many of the log's sections it covers
    besides this report's, and the day it is written.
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
    elif (announced := announced() if callable(announced) else announced) is None:
        return None
    elif announced:
        start = announced
        span = files.summary_span(sections, start)
        if span is None:
            return None
    else:
        start = sections[0]["from_sha"] if sections else from_sha
        span = sections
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


def cutover(roadmap_dir, ref=None):
    """The oldest commit on the first-parent history of `ref` (default HEAD) at which `ANNOUNCER`
    posts only summaries, or None while it still posts every section.

    A shallow history raises `window.GitError`: its boundary commit would appear to add the switch.
    """
    if window.git(["rev-parse", "--is-shallow-repository"], roadmap_dir).strip() != "false":
        raise window.GitError("a shallow roadmap history cannot show when summaries began")
    rev = window.git(["rev-parse", "--verify", "--end-of-options", (ref or "HEAD") + "^{commit}"],
                     roadmap_dir).strip()
    touched = window.git(["log", "--first-parent", "--reverse", "--format=%H", "-G", "summaries:",
                          rev, "--", f":(top){ANNOUNCER}"], roadmap_dir).split()
    for sha in touched:
        try:
            text = window.git(["show", f"{sha}:{ANNOUNCER}"], roadmap_dir)
        except window.GitError:
            continue  # the commit deleted the file
        if SUMMARIES_ON_RE.search(text):
            return sha
    return None


def former_paths(path):
    """Where the file at `path` stood before its roadmap was archived to `COMPLETED_DIR` or brought
    back from it: the same name under the other parent."""
    parent, _, rest = path.partition("/")
    if parent == COMPLETED_DIR:
        return [f"{AREAS_DIR}/{rest}", rest]
    if parent == AREAS_DIR:
        return [f"{COMPLETED_DIR}/{rest}"]
    return [f"{COMPLETED_DIR}/{path}"]


def announced_to(roadmap_dir, path, ref=None, current=None):
    """The cursor after which a roadmap's first summary starts: the `to_sha` of the last section
    its log, at `path` under `roadmap_dir`, held at the `cutover`; `""` when it held none; None
    before the cutover or when the history cannot say.

    A roadmap archived (or restored) since the cutover had its log at a `former_paths` location
    then. That log counts when it is a prefix of `current`, the log now; one that is not belongs to
    some other history, and nothing is planned.
    """
    try:
        sha = cutover(roadmap_dir, ref)
        if sha is None:
            return None
        for candidate in [path, *former_paths(path)]:
            if window.git(["ls-tree", "--name-only", sha, "--", candidate], roadmap_dir).strip():
                break
        else:
            return ""
        text = window.git(["show", f"{sha}:./{candidate}"], roadmap_dir)
        if candidate != path and not (current or "").startswith(text):
            print(f"no Zulip summary planned: {candidate} at the switch is not where {path} began",
                  file=sys.stderr)
            return None
        sections = files.parse_sections(text)
    except (window.GitError, files.FormatError) as exc:
        print(f"no Zulip summary planned: {exc}", file=sys.stderr)
        return None
    return sections[-1]["to_sha"] if sections else ""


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
    if not isinstance(code, str) or code not in ARXIV_TOPICS:
        raise files.FormatError(f"{path}: topic {code!r} is not an arXiv math class")
    return ARXIV_TOPICS[code]
