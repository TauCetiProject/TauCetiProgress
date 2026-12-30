"""`ASSESSMENTS.md`: the append-only record of section assessments for one roadmap.

A section assessment is an auditor's verdict on one section of a roadmap, at one fingerprint of
its text, against the library at one revision R of the content repository (with R's Mathlib pin).
It says either that named evidence (a credit or a target marker) does or does not support the
section's completion, that the section itself is incomplete at R, or that it was not assessed,
and whether its auditor wrote none of the evidence it lists (`independent`). README.md, "Section
assessments", has the format; this module is its one definition.

The file is canonical: `parse` reads it and then requires that `render_file` of what it read
reproduces the input byte for byte, so there is exactly one spelling of any set of records and
anything else -- a stray line, an unknown key, a reordered field, a second preamble -- is refused.
Everything here is pure: text in, text out.
"""

import hashlib
import json
import re

from .files import FormatError, RESERVED_MARKER_RE, check_size

FILE_MARKER = "tauceti-assessments:v1"
RECORD_MARKER = "tauceti-assessment:v1"
FILENAME = "ASSESSMENTS.md"

VERDICTS = {
    "confirms": "evidence confirmed",
    "rejects": "evidence rejected",
    "incomplete": "section incomplete",
    "not-assessed": "not assessed",
}
# A verdict about evidence has to say which evidence; the other two are about the section.
NEEDS_EVIDENCE = ("confirms", "rejects")
EVIDENCE_KINDS = ("credit", "marker")
LIBRARIES = ("TauCeti", "Mathlib")

RECORD_KEYS = {
    "id", "section", "fp", "fp_rule", "roadmap_commit", "revision", "mathlib", "verdict",
    "evidence", "independent", "declarations", "auditor", "at",
}
# Only under a fingerprint rule that leaves out the text a section inherits.
RECORD_OPTIONAL = {"context"}
SECTION_KEYS = {"focus", "id"}
EVIDENCE_KEYS = {"kind", "ref"}
DECLARATION_KEYS = {"name", "in"}
DECLARATION_OPTIONAL = {"statement_sha256"}

MAX_REASON_CHARS = 1200
MAX_EVIDENCE = 20
MAX_DECLARATIONS = 200
MAX_FILE_BYTES = 4 * 1024 * 1024

_AREA_RE = re.compile(r"\A[A-Za-z0-9]+\Z")
# The worker's section slug (`credits.Pair`), which is also a git ref component.
_SLUG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,199}\Z")
_FP_RE = re.compile(r"\A[0-9a-f]{12,64}\Z")
_CONTEXT_RE = re.compile(r"\A[0-9a-f]{12}/[0-9a-f]{12}\Z")
_SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z")
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_CREDIT_REF_RE = re.compile(r"\A(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_PULL_REF_RE = re.compile(r"\A[1-9][0-9]{0,9}\Z")


def marker_pull(ref):
    """The pull request a marker evidence ref names: an int, a pull request of the GitHub content
    repository, for a bare number; otherwise the ref itself, which must be the canonical
    `provenance.PullSource.key` of a pull request with its repository's native ID
    (`forgejo:https://<origin>/<owner>/<repo>@<id>#<n>`, lower case), the form Progress's facts
    already give a pull request landed through another forge."""
    if isinstance(ref, str) and _PULL_REF_RE.fullmatch(ref):
        return int(ref)
    if type(ref) is int and 0 < ref < 10**10:
        return ref
    from .provenance import ProvenanceError, PullSource

    try:
        source = PullSource.parse(ref)
    except ProvenanceError:
        source = None
    # Forgejo only: the gate's collector reads another GitHub repository with no reader of its own.
    if source is None or source.native_id is None or source.key != ref or not ref.startswith("forgejo:"):
        _fail("marker evidence ref must be a pull request number, or a qualified pull request "
              f"`forgejo:https://<origin>/<owner>/<repo>@<id>#<n>` in canonical form, got {ref!r}")
    return ref
_ACCOUNT_RE = re.compile(r"\A[^\s<>`]{1,200}\Z")
_NAME_RE = re.compile(r"\A[^\s`<>]{1,300}\Z")
_AT_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
_CONTROL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f\ud800-\udfff]")

_FILE_HEADER_RE = re.compile(r"\A<!--" + re.escape(FILE_MARKER) + r" (\{[^\n]*?\})-->\n")
_RECORD_HEADER_RE = re.compile(r"<!--" + re.escape(RECORD_MARKER) + r" (\{[^\n]*?\})-->\n")
_RECORD_START = "\n<!--" + RECORD_MARKER + " "


def canonical_json(obj):
    """Sorted, compact, and unable to close the HTML comment it is written into."""
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.replace("<", "\\u003c").replace(">", "\\u003e")


def record_id(record, reason):
    """The SHA-256 of a record's header without `id`, a newline, and its reason.

    Derived rather than chosen, so it can be checked, two identical records share one, and a later
    record can cite this one by it.
    """
    body = {k: v for k, v in record.items() if k != "id"}
    return hashlib.sha256((canonical_json(body) + "\n" + reason).encode("utf-8")).hexdigest()


def same_account(a, b):
    return isinstance(a, str) and isinstance(b, str) and a.casefold() == b.casefold()


def independence(authors, auditor):
    """The `independent` value for a record whose evidence has `authors`, one per item, each a
    login or None where it could not be read.

    None when there is no evidence: there is no author to coincide with, and neither true nor false
    would describe that. Otherwise true exactly when every author was read and none is the auditor.
    """
    authors = list(authors)
    if not authors:
        return None
    return all(isinstance(a, str) and a and not same_account(a, auditor) for a in authors)


def _fail(message):
    raise FormatError(message)


def _closed(obj, required, optional, what):
    if not isinstance(obj, dict):
        _fail(f"{what} must be a JSON object")
    extra = sorted(set(obj) - required - optional)
    if extra:
        _fail(f"{what} has unknown field(s): {', '.join(extra)}")
    missing = sorted(required - set(obj))
    if missing:
        _fail(f"{what} is missing field(s): {', '.join(missing)}")


def _text(value, pattern, what):
    if not isinstance(value, str) or not pattern.match(value):
        _fail(f"{what} is not valid: {value!r}")
    return value


def check_reason(reason):
    """A reason is one bounded paragraph or a few, of plain text a reader can see.

    It is the only free text in the file, and the record markers are found by scanning for them,
    so it may carry no HTML comment at all, and in particular no `tauceti-*:vN` marker.
    """
    if not isinstance(reason, str) or not reason.strip():
        _fail("a record needs a reason")
    m = RESERVED_MARKER_RE.search(reason)
    if m:
        _fail(f"the reason contains a reserved marker at offset {m.start()}: {m.group(0)!r}")
    if "<!--" in reason:
        _fail("the reason contains an HTML comment")
    if len(reason) > MAX_REASON_CHARS:
        _fail(f"the reason is {len(reason)} characters; the limit is {MAX_REASON_CHARS}")
    if reason != reason.strip():
        _fail("the reason has leading or trailing whitespace")
    m = _CONTROL_RE.search(reason)
    if m:
        _fail(f"the reason contains a control character at offset {m.start()}")
    for line in reason.split("\n"):
        if line.lstrip().startswith("#"):
            _fail("the reason contains a heading line")
    if "\n\n\n" in reason:
        _fail("the reason contains more than one blank line in a row")
    return reason


def check_record(record, reason, area=None):
    """Hold one record to the schema. Returns the record. `area`, when given, is the roadmap whose
    file it sits in, which the section must belong to."""
    _closed(record, RECORD_KEYS, RECORD_OPTIONAL, f"{RECORD_MARKER} record")
    _closed(record["section"], SECTION_KEYS, set(), "the record's section")
    focus = _text(record["section"]["focus"], _AREA_RE, "section focus")
    slug = _text(record["section"]["id"], _SLUG_RE, "section id")
    if ".." in slug or slug.endswith((".", ".lock")):
        _fail(f"section id is not valid: {slug!r}")
    if area is not None and focus != area:
        _fail(f"the record is for a section of {focus}, but this is the {area} file")
    _text(record["fp"], _FP_RE, "fp")
    if type(record["fp_rule"]) is not int or record["fp_rule"] < 1:
        _fail(f"fp_rule must be a positive integer, got {record['fp_rule']!r}")
    if "context" in record:
        if record["fp_rule"] == 1:
            _fail("a record of fp_rule 1 has no context: its fp covers the text the section inherits")
        _text(record["context"], _CONTEXT_RE, "context")
    for key in ("roadmap_commit", "revision", "mathlib"):
        _text(record[key], _SHA_RE, key)
    verdict = record["verdict"]
    if verdict not in VERDICTS:
        _fail(f"verdict must be one of {', '.join(VERDICTS)}, got {verdict!r}")

    evidence = record["evidence"]
    if not isinstance(evidence, list) or len(evidence) > MAX_EVIDENCE:
        _fail(f"evidence must be a list of at most {MAX_EVIDENCE} items")
    seen = set()
    for item in evidence:
        _closed(item, EVIDENCE_KEYS, set(), "an evidence item")
        if item["kind"] not in EVIDENCE_KINDS:
            _fail(f"evidence kind must be one of {', '.join(EVIDENCE_KINDS)}, got {item['kind']!r}")
        if item["kind"] == "credit":
            _text(item["ref"], _CREDIT_REF_RE, "credit evidence ref")
        else:
            # Stored refs are strings, as section_state and the Worker read them.
            if not isinstance(item["ref"], str):
                _fail(f"marker evidence ref must be a string, got {item['ref']!r}")
            marker_pull(item["ref"])
        if (item["kind"], item["ref"]) in seen:
            _fail(f"evidence {item['kind']} {item['ref']} is listed twice")
        seen.add((item["kind"], item["ref"]))
    if verdict in NEEDS_EVIDENCE and not evidence:
        _fail(f"a record that {verdict} evidence must name it")
    independent = record["independent"]
    if evidence and type(independent) is not bool:
        _fail(f"a record that lists evidence says whether it is independent of it (true or false), "
              f"got {independent!r}")
    if not evidence and independent is not None:
        _fail(f"a record that lists no evidence has independent null, got {independent!r}")

    declarations = record["declarations"]
    if not isinstance(declarations, list) or len(declarations) > MAX_DECLARATIONS:
        _fail(f"declarations must be a list of at most {MAX_DECLARATIONS} items")
    names = set()
    for d in declarations:
        _closed(d, DECLARATION_KEYS, DECLARATION_OPTIONAL, "a declaration")
        _text(d["name"], _NAME_RE, "declaration name")
        if d["in"] not in LIBRARIES:
            _fail(f"a declaration is in one of {', '.join(LIBRARIES)}, got {d['in']!r}")
        if "statement_sha256" in d:
            _text(d["statement_sha256"], _HEX64_RE, "statement_sha256")
        if (d["in"], d["name"]) in names:
            _fail(f"declaration {d['name']} is listed twice")
        names.add((d["in"], d["name"]))

    _text(record["auditor"], _ACCOUNT_RE, "auditor")
    _text(record["at"], _AT_RE, "at (YYYY-MM-DDTHH:MM:SSZ)")
    check_reason(reason)
    if record["id"] != record_id(record, reason):
        _fail(f"record id {str(record['id'])[:12]} is not the hash of the record and its reason")
    return record


def make_record(*, focus, slug, fp, fp_rule, roadmap_commit, revision, mathlib, verdict, auditor,
                at, reason, evidence=(), independent=None, declarations=(), context=None):
    """A checked record with its id, ready for `render_record`. `independent` is required when
    `evidence` is not empty; `independence` computes it from the evidence's authors."""
    record = {
        "section": {"focus": focus, "id": slug}, "fp": fp, "fp_rule": fp_rule,
        "roadmap_commit": roadmap_commit, "revision": revision, "mathlib": mathlib,
        "verdict": verdict, "evidence": [dict(e) for e in evidence], "independent": independent,
        "declarations": [dict(d) for d in declarations], "auditor": auditor, "at": at,
    }
    if context is not None:
        record["context"] = context
    record["id"] = record_id(record, reason)
    return check_record(record, reason)


def new_file(area):
    """The preamble an `ASSESSMENTS.md` starts with, before its first record."""
    _text(area, _AREA_RE, "roadmap")
    return (
        f"<!--{FILE_MARKER} {canonical_json({'roadmap': area})}-->\n"
        f"# Section assessments: {area}\n\n"
        f"An append-only record of assessments of the {area} roadmap's sections, oldest first. Each\n"
        f"names the section and fingerprint it judged, the library revision it judged them against,\n"
        f"the evidence it reviewed, its auditor and its verdict. Generated; the reasons are not\n"
        f"security-validated.\n"
    )


def render_record(record, reason):
    check_record(record, reason)
    return (
        f"{_RECORD_START}{canonical_json(record)}-->\n"
        f"## `{record['section']['id']}` at `{record['revision'][:7]}`: {VERDICTS[record['verdict']]}\n\n"
        f"{reason}\n"
    )


def render_file(area, entries):
    """The whole file for `entries`, a list of `(record, reason)`."""
    return new_file(area) + "".join(render_record(r, reason) for r, reason in entries)


def parse(text):
    """`{"roadmap", "records": [(record, reason), ...]}` from a whole file, or `FormatError`."""
    if not isinstance(text, str):
        _fail(f"{FILENAME} must be text")
    check_size(FILENAME, text, MAX_FILE_BYTES)
    m = _FILE_HEADER_RE.match(text)
    if not m:
        _fail(f"{FILENAME} must begin with its {FILE_MARKER} header")
    try:
        head = json.loads(m.group(1))
    except json.JSONDecodeError as exc:
        _fail(f"malformed {FILE_MARKER} header JSON: {exc}")
    _closed(head, {"roadmap"}, set(), f"{FILE_MARKER} header")
    area = _text(head["roadmap"], _AREA_RE, "roadmap")

    preamble = new_file(area)
    if not text.startswith(preamble):
        _fail(f"{FILENAME} does not begin with the canonical preamble for {area}")
    rest = text[len(preamble):]
    entries = []
    # A reason can hold no `<!--`, so every record marker found here starts a record.
    chunks = rest.split(_RECORD_START)
    if chunks[0]:
        _fail(f"{FILENAME} has text between its preamble and its first record")
    for chunk in chunks[1:]:
        hm = re.match(r"(\{[^\n]*?\})-->\n## [^\n]*\n\n", chunk)
        if not hm:
            _fail(f"a {RECORD_MARKER} record is not followed by its heading")
        try:
            record = json.loads(hm.group(1))
        except json.JSONDecodeError as exc:
            _fail(f"malformed {RECORD_MARKER} header JSON: {exc}")
        body = chunk[hm.end():]
        if not body.endswith("\n"):
            _fail("a record's reason must end with a newline")
        reason = body[:-1]
        check_record(record, reason, area)
        entries.append((record, reason))

    ids = [r["id"] for r, _ in entries]
    dup = next((i for n, i in enumerate(ids) if i in ids[:n]), None)
    if dup:
        _fail(f"record {dup[:12]} appears more than once")
    if render_file(area, entries) != text:
        _fail(f"{FILENAME} is not in canonical form (a header, heading or spacing differs)")
    return {"roadmap": area, "records": entries}


def appended(area, old_text, new_text):
    """The records `new_text` adds to `old_text`, which it must extend byte for byte.

    `old_text` None means the file is new, and `new_text` then starts from the preamble.
    """
    new = parse(new_text)
    if new["roadmap"] != area:
        _fail(f"{FILENAME} is for {new['roadmap']}, expected {area}")
    if old_text is None:
        old_records = []
    else:
        if not new_text.startswith(old_text):
            _fail(f"{FILENAME} was changed above its end; records are only ever appended")
        old_records = parse(old_text)["records"]
    added = new["records"][len(old_records):]
    if not added:
        _fail(f"{FILENAME} adds no record")
    return added
