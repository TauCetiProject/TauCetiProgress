"""A roadmap's layers, and the coverage block a status body ends with.

A roadmap README names the units of its plan as headings (`### Layer 3: ...`, `## Lane G: ...`,
`### Part A — ...`, `### Stage 2: ...`, or short labels such as `### L0A — ...`). A status report
assesses each of them, and `apply` turns that assessment into the `tauceti-coverage:v1` header so a
script can aggregate it across roadmaps. The extraction rule is the consumer's
(`scripts/roadmap_progress.py` in the TauCeti repository); the schema is `files.require_coverage`.

Pure: text in, values out.
"""

import os

import hashlib
import json
import re

from . import files

# Worded headings win outright: a roadmap with `## Part A` tends to have `### A1` sub-headings that
# are milestones, not layers. Short labels count only where the README names layers that way
# throughout; bold bullets only when there are no layer headings at all.
_WORD_LEAD = r"(?:Layer|Lane|Part|Stage|Milestone)\b"
_SHORT_LEAD = r"[A-Z]\d+[A-Za-z]?(?=\s*[:—–,])"
_LAYER_LEAD = rf"(?:{_WORD_LEAD}|{_SHORT_LEAD})"
_WORD_HEADING_RE = re.compile(rf"^#{{2,4}}\s+({_WORD_LEAD}.*?)\s*$", re.M)
_SHORT_HEADING_RE = re.compile(rf"^#{{2,4}}\s+({_SHORT_LEAD}.*?)\s*$", re.M)
_BULLET_RE = re.compile(rf"^- \*\*({_LAYER_LEAD}[^*]*?)\*\*", re.M)
_ID_RE = re.compile(rf"^({_LAYER_LEAD}[^:—–,(]*?)\s*(?:[:—–,(]|$)")

# The block the model appends to its status prose: a named fence, so plain code in the prose is
# never mistaken for it, holding a JSON array of `{"id", "state", "remaining"?}` objects -- or, for
# an umbrella area, an object mapping each assessed roadmap's id to such an array.
BLOCK_OPEN_RE = re.compile(r"^```coverage[ \t]*$", re.M)
BLOCK_CLOSE_RE = re.compile(r"^```[ \t]*$", re.M)


# A roadmap README may carry section tags: a permanent name for a section or a layer, written as an
# anchor `<a id="TAG"></a>` glued to the end of its heading, or right after a bold label. A tag is six
# characters: a digit from 2 to 9, then five of `23456789bcdfghjkmnpqrstvwxz`, at least one of them a
# letter, so that no number is a tag. The roadmap repository assigns and checks them, and its rule
# for every other reader is this module's too: a README is hashed and its headings are read with
# the tags taken out. The consumer strips them the same way.
_SECTION_TAG_RE = re.compile(
    r'<a id="[2-9](?=[2-9]{0,4}[bcdfghjkmnpqrstvwxz])[2-9bcdfghjkmnpqrstvwxz]{5}"></a>')


def strip_tags(text):
    """The README without its section tags: the anchors of the tag syntax and nothing else. No line
    is added or removed, and a README that carries none is returned as it is."""
    return _SECTION_TAG_RE.sub("", text)


def readme_sha(text):
    """SHA-256 of the README's text, its section tags taken out (`strip_tags`): the identity of
    the specification an assessment was made against. Layer ids alone are not one; requirements
    change under unchanged headings. A section tag is no requirement: giving a README its tags, or
    moving a tag with its section, leaves the hash as it was."""
    return hashlib.sha256(strip_tags(text).encode("utf-8")).hexdigest()


def layer_id(title):
    """`Layer 3` from `Layer 3: the widget`; the label before the first separator."""
    m = _ID_RE.match(title)
    return (m.group(1) if m else title).strip()


def headings(readme):
    """`[{id, title, line}]` for a README's layer headings, in order, 1-based lines, trailing
    parentheticals dropped. Empty when the README names its milestones some other way. A heading
    whose id has already appeared, such as a bare `### Part A` under the worked examples, is a later
    mention of that layer, not another one. Section tags are taken out first (`strip_tags`), so a
    tagged heading gives the id and the title of the heading without its tag, on the same line."""
    readme = strip_tags(readme)

    def scan(rx):
        return [(m.group(1), readme.count("\n", 0, m.start()) + 1) for m in rx.finditer(readme)]

    found = scan(_WORD_HEADING_RE) or scan(_SHORT_HEADING_RE) or scan(_BULLET_RE)
    out, seen = [], set()
    for title, line in found:
        title = re.sub(r"\s*\([^()]*\)\s*$", "", title).strip().rstrip(".")
        if not title or layer_id(title) in seen:
            continue
        seen.add(layer_id(title))
        out.append({"id": layer_id(title), "title": title, "line": line})
    return out


def split_block(body):
    """`(prose, entries)`: the status body without its trailing ```` ```coverage ```` block, and the
    block's decoded JSON, or `(body, None)` when there is no block.

    The block must be closed, the only one, and the last thing in the body, so an assessment can
    never sit where a reader takes it for prose. A block that is present but not JSON is an error,
    never "no coverage"; what the JSON must contain is `files.require_coverage`'s business.
    """
    opens = list(BLOCK_OPEN_RE.finditer(body))
    if not opens:
        return body, None
    if len(opens) > 1:
        raise files.FormatError("the status body has more than one ```coverage block")
    start = opens[0]
    close = BLOCK_CLOSE_RE.search(body, start.end())
    if close is None:
        raise files.FormatError("the ```coverage block is not closed")
    if body[close.end():].strip():
        raise files.FormatError("the ```coverage block must be the last thing in the status body")
    try:
        entries = json.loads(body[start.end():close.start()])
    except json.JSONDecodeError as exc:
        raise files.FormatError(f"the ```coverage block is not valid JSON: {exc}") from exc
    # `None` is how this function says "no block", so a block holding JSON `null` must not decode
    # to it: the caller would take a present, malformed block for an absent one and drop it.
    if entries is None:
        raise files.FormatError("the ```coverage block holds JSON null, not an assessment")
    return body[:start.start()].rstrip() + "\n", entries


def coverage(area, to_sha, readme_hash, layers, entries, child=None):
    """The validated `tauceti-coverage:v1` payload for a report, or raise.

    The model supplied only `entries`; the roadmap, commit and README hash come from the plan, and
    `files.require_coverage` (the gate's validator) decides the shape. What the gate cannot check,
    because it has no README, is checked here: every layer the plan lists appears exactly once and
    nothing else does. Entries are returned in the README's order, whatever order the model wrote.
    """
    roadmap = area if child is None else files.sub_roadmap_id(area, child)
    validated = files.require_coverage(
        {"roadmap": roadmap, "to_sha": to_sha, "readme_sha": readme_hash, "layers": entries},
        area, to_sha, child,
    )
    where = "" if child is None else f"{roadmap}: "
    ids = [layer["id"] for layer in layers]
    by_id = {entry["id"]: entry for entry in validated["layers"]}  # ids are unique: validated above
    unknown = [i for i in by_id if i not in ids]
    missing = [i for i in ids if i not in by_id]
    if unknown:
        raise files.FormatError(
            f"{where}the coverage block names layer(s) the README does not have: {unknown}; "
            f"the README's layer ids are {ids}"
        )
    if missing:
        raise files.FormatError(f"{where}the coverage block says nothing about layer(s) {missing}")
    validated["layers"] = [by_id[i] for i in ids]
    return validated


def coverage_block(area, to_sha, readme_hash, layers, sub_roadmaps, block):
    """`(coverage, sub_coverage)` for a report: the area's own validated payload (or None when its
    README has no layers) and one per sub-roadmap, in ascending order of name. Raises unless the
    block assesses exactly what the plan lists.

    An area without sub-roadmaps answers with an array, one entry per layer. An umbrella area
    answers with an object keyed by roadmap id (`Area` for its own layers, if it has any, and
    `Area/Child` for each sub-roadmap), each value such an array; every listed roadmap must appear
    and nothing else may.
    """
    if not sub_roadmaps:
        if not isinstance(block, list):
            raise files.FormatError(
                f"the ```coverage block must be a JSON array of layers; {area} has no sub-roadmaps"
            )
        return coverage(area, to_sha, readme_hash, layers, block), []
    expected = ([area] if layers else []) + [sub["roadmap"] for sub in sub_roadmaps]
    if not isinstance(block, dict):
        raise files.FormatError(
            f"{area} has sub-roadmaps, so the ```coverage block must be a JSON object keyed by "
            f"roadmap id: {expected}"
        )
    unknown = [key for key in block if key not in expected]
    missing = [key for key in expected if key not in block]
    if unknown:
        raise files.FormatError(f"the coverage block names roadmap(s) the plan does not list: {unknown}")
    if missing:
        raise files.FormatError(f"the coverage block says nothing about roadmap(s) {missing}")
    own = coverage(area, to_sha, readme_hash, layers, block[area]) if layers else None
    subs = []
    for sub in sorted(sub_roadmaps, key=lambda sub: sub["roadmap"]):
        child = files.coverage_roadmap(sub["roadmap"], area)
        subs.append(coverage(area, to_sha, sub["readme_sha"], sub["layers"], block[sub["roadmap"]], child))
    return own, subs
