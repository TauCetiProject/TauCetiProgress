"""Section audits: assemble what an auditor needs for one roadmap section, hold a model's answer to
the question it was asked, and write the answer as an assessment record (`progress.assessments`).

Five steps, each a function over files so that a caller can run them in sequence and keep every
intermediate artifact:

    plan    the section (from its `tauceti-section-material/v1` file), the evidence under review,
            and the documentation pin: R, its Mathlib commit, and the hashes of the facts and
            statements files describing R
    facts   each piece of evidence expanded to declarations, each with its statement at R
    prompt  the text a model is given
    check   the model's answer, validated against the plan and the facts
    apply   the record(s), appended to `<Area>/ASSESSMENTS.md` in a roadmap checkout

No step starts a model, and only `plan` reads the network, through the same readers the report
pipeline uses. Everything else reads local files and a content checkout.
"""

import datetime
import hashlib
import json
import pathlib
import re

from tauceti_tools import survey_facts

from . import assessments, audit_context, files, window
from . import docs as docs_mod
from . import facts as facts_mod
from . import statements as statements_mod
from .context import FENCE, FENCE_END

PLAN_SCHEMA = "tauceti-audit-plan/v1"
FACTS_SCHEMA = "tauceti-audit-facts/v1"
EVIDENCE_SCHEMA = "tauceti-audit-evidence/v1"
MATERIAL_SCHEMA = "tauceti-section-material/v1"
CREDIT_SCHEMA = "tauceti-credit/v1"

# One record's limit, so that every declaration in the facts can be named by the record.
MAX_DECLARATIONS = assessments.MAX_DECLARATIONS
MAX_STATEMENT_CHARS = 2000
MAX_BODY_CHARS = 4000
MAX_NOTE_CHARS = 4000
# Names of declarations left out for a cap, listed in the prompt without their statements.
MAX_CUT_NAMES = 200
# Context, shown beside the evidence: declarations, the pull requests they are read from (at most
# `MAX_MENTIONED_PULLS` of them only mentioned by a description), and the section's names looked up.
MAX_CONTEXT = 60
MAX_CONTEXT_PULLS = 20
MAX_MENTIONED_PULLS = 8
MAX_MENTIONS_READ = 40
MAX_CONTEXT_NAMES = 80

ANSWER_KEYS = {"verdict", "evidence", "declarations", "reason"}
JUDGMENT_KEYS = {"kind", "ref", "supports"}
TARGET_RE = re.compile(survey_facts.SPEC["target_pattern"])
_FENCE_LINE_RE = re.compile(r"^[ \t]*(```+|~~~+)(.*)$", re.M)


class AuditError(RuntimeError):
    """An audit step cannot proceed; the message says why and is meant to be shown."""


class AnswerRefused(AuditError):
    """The model's answer does not meet the format the prompt asked for."""


def _fail(message, error=AuditError):
    raise error(message)


def _sha(value, n):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{n}}}", value) is not None


def file_sha256(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def load_json(path, what):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _fail(f"cannot read the {what} {path}: {exc}")


# --- plan -------------------------------------------------------------------------------------

FP_SHOWN = 12
FP_SEP = "\n\x1e\n"
FP_RULES = (1, 2)


def context_pieces(material):
    """`[(label, piece)]`, the text the section inherits from its roadmap and its layer."""
    c = material["context"]
    layer = c["layer_introduction"] + ("\n\n" + c["dependencies"] if c["dependencies"] else "")
    return [("opening", c["opening"]), ("layer", layer)]


def material_pieces(material):
    """`[(label, piece)]`, the strings the section fingerprint hashes in order, as the roadmap
    repository's `goals/README.md` defines them; only rule 1 hashes the text a section inherits."""
    rule = material["fp_rule"]
    return ([("rule", str(rule)), *(context_pieces(material) if rule == 1 else ()), ("text", material["text"])]
            + [(f"lean {x['name']}", x["signature"]) for x in material["lean"]])


def material_context(material):
    """The context digest that goes beside a rule 2 fingerprint: the first `FP_SHOWN` digits of the
    SHA-256 of each inherited piece, joined by `/`."""
    return "/".join(hashlib.sha256(piece.encode("utf-8")).hexdigest()[:FP_SHOWN]
                    for _, piece in context_pieces(material))


def material_fingerprint(material):
    return hashlib.sha256(FP_SEP.join(p for _, p in material_pieces(material)).encode("utf-8")).hexdigest()


def roadmap_of(material):
    """`(area, archived, area_path)`: the area's directory name, whether the roadmap is archived, and
    the area's directory in the roadmap repository, which holds the area's `ASSESSMENTS.md`.
    `section.focus` is the area, `Completed/<Area>` for an archived roadmap; `roadmap.path` is the
    roadmap's own directory, the area's or one nested under it."""
    from .plan import AREAS_DIR, COMPLETED_DIR

    focus, roadmap = material["section"]["focus"], material["roadmap"]
    archived = focus.startswith(COMPLETED_DIR + "/")
    area = focus[len(COMPLETED_DIR) + 1:] if archived else focus
    area_path = f"{COMPLETED_DIR if archived else AREAS_DIR}/{area}"
    if not re.fullmatch(r"[A-Za-z0-9]+", area):
        _fail(f"the material's section focus {focus!r} names no roadmap directory")
    path = roadmap.get("path")
    inside = isinstance(path, str) and (path == area_path or (
        path.startswith(area_path + "/") and all(p not in ("", ".", "..") for p in path.split("/"))))
    if roadmap.get("archived") is not archived or not inside:
        _fail(f"the material's roadmap {roadmap!r} disagrees with its section focus {focus!r}")
    return area, archived, area_path


def read_material(data, key):
    """The material file for section `key`, with its fingerprint recomputed from its own text."""
    if not isinstance(data, dict) or data.get("schema") != MATERIAL_SCHEMA:
        _fail(f"the material file is not {MATERIAL_SCHEMA}")
    if data.get("key") != key:
        _fail(f"the material file is for {data.get('key')!r}, not {key!r}")
    section = data.get("section")
    if not isinstance(section, dict) or set(section) != {"focus", "id"} or section["id"] != key \
            or not isinstance(section["focus"], str):
        _fail("the material's section must be {focus, id} with id the section key")
    if not isinstance(data.get("roadmap"), dict):
        _fail("the material has no roadmap")
    roadmap_of(data)
    if data.get("roadmap_commit") is None:
        _fail("the material names no roadmap commit (it was read outside a git repository); "
              "make it from a checkout, or with --at")
    if not _sha(data.get("roadmap_commit"), 40):
        _fail("the material's roadmap_commit is not a full commit id")
    if not _sha(data.get("fp"), 64):
        _fail("the material's fp is not a full fingerprint (64 hex digits)")
    if type(data.get("fp_rule")) is not int or data["fp_rule"] not in FP_RULES:
        _fail(f"the material's fp_rule is {data.get('fp_rule')!r}; this audit reads rules "
              f"{' and '.join(map(str, FP_RULES))}")
    for field in ("title", "text"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            _fail(f"the material has no {field}")
    context = data.get("context")
    if not isinstance(context, dict) or not all(
            isinstance(context.get(k), str) for k in ("opening", "layer_introduction", "dependencies")):
        _fail("the material's context must be opening, layer_introduction and dependencies as text")
    needs = data.get("needs")
    if not isinstance(needs, list) or not all(isinstance(n, str) for n in needs):
        _fail("the material's needs must be a list of section keys")
    lean = data.get("lean")
    if not isinstance(lean, list) or not all(
            isinstance(x, dict) and isinstance(x.get("name"), str) and isinstance(x.get("signature"), str)
            for x in lean):
        _fail("the material's lean must be a list of {name, signature}")
    if type(data.get("pins_exhaustive")) is not bool:
        _fail("the material's pins_exhaustive must be true or false")
    fp = material_fingerprint(data)
    if fp != data["fp"]:
        _fail(f"the material's fp {data['fp'][:12]} is not the fingerprint of its own text ({fp[:12]})")
    if data.get("fp_shown") != fp[:FP_SHOWN]:
        _fail(f"the material's fp_shown {data.get('fp_shown')!r} is not the first {FP_SHOWN} digits of its fp")
    want = [{"label": label, "sha256": hashlib.sha256(piece.encode("utf-8")).hexdigest()}
            for label, piece in material_pieces(data)]
    if data.get("parts") != want:
        bad = next((w["label"] for i, w in enumerate(want)
                    if not isinstance(data.get("parts"), list) or i >= len(data["parts"])
                    or data["parts"][i] != w), "count")
        _fail(f"the material's parts disagree with its text (first at {bad!r})")
    if data["fp_rule"] != 1 and data.get("context_shown") != material_context(data):
        _fail(f"the material's context_shown {data.get('context_shown')!r} is not the digest of its context "
              f"({material_context(data)})")
    return data


def _marker_ref(ref):
    """A marker ref as records keep it: a GitHub content-repository number (`#` allowed), or the
    qualified key of a pull request in a repository that lands on the same mainline
    (`provenance.commit_sources`, the Forgejo queue by default)."""
    text = str(ref).strip()
    if re.fullmatch(r"#?[1-9][0-9]{0,9}", text):
        return text.removeprefix("#")
    from .provenance import ProvenanceError, PullSource, commit_sources

    try:
        assessments.marker_pull(text)
        source = PullSource.parse(text)
        allowed = (source.repository.key, source.native_id) in commit_sources()
    except (assessments.FormatError, ProvenanceError):
        allowed = False
    if not allowed:
        _fail(f"marker evidence names a pull request number, or a qualified pull request of a repository "
              f"that lands on the content repository's mainline, got {ref!r}")
    return text


def pull_label(pull):
    """How a pull request is named in messages and the prompt: `#N`, else its web page."""
    return files.pr_reference(pull, "")


def _credit_ref(ref):
    text = str(ref).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", text):
        _fail(f"credit evidence names the credit record's commit id, got {ref!r}")
    return text


def parse_evidence_arg(text):
    """`credit:<record id>` or `marker:<pull request>`, from the command line."""
    kind, sep, ref = str(text).partition(":")
    if not sep or kind not in assessments.EVIDENCE_KINDS:
        _fail(f"evidence is credit:<record id> or marker:<number or qualified pull request>, got {text!r}")
    return {"kind": kind, "ref": _credit_ref(ref) if kind == "credit" else _marker_ref(ref)}


def target_markers(body):
    """The `tauceti-target:v1` markers in a pull request body that name a section, as dicts."""
    found = []
    for m in TARGET_RE.finditer(body or ""):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("focus"), str) and isinstance(data.get("id"), str):
            found.append({"focus": data["focus"], "id": data["id"], "fp": data.get("fp"),
                          "fp_rule": data.get("fp_rule"), "partial": data.get("partial") is True})
    return found


def _pull_number(value):
    if isinstance(value, dict):
        value = value.get("number")
    if isinstance(value, str):
        value = value.strip().removeprefix("#")
        value = int(value) if value.isdigit() else value
    if type(value) is not int or value < 1:
        _fail(f"a credit names a pull request that is not a number: {value!r}")
    return value


def _credit_item(ref, record, material):
    if not isinstance(record, dict) or record.get("schema") != CREDIT_SCHEMA or record.get("kind") != "credit":
        _fail(f"credit {ref[:12]}: its record is not a {CREDIT_SCHEMA} credit")
    pair = (record.get("focus"), record.get("id"))
    want = (roadmap_of(material)[0], material["key"])
    if pair != want:
        _fail(f"evidence credit:{ref} is a credit for {pair[0]}/{pair[1]}, not the section audited "
              f"({want[0]}/{want[1]}); an assessment can cite only a credit of its own section")
    evidence = record.get("evidence")
    if not isinstance(evidence, dict):
        _fail(f"credit {ref[:12]} has no evidence")
    declarations = []
    for d in evidence.get("declarations") or []:
        if not isinstance(d, dict) or not isinstance(d.get("name"), str) or d.get("in") not in assessments.LIBRARIES:
            _fail(f"credit {ref[:12]} names a declaration that is not {{name, in}}: {d!r}")
        declarations.append({"name": d["name"], "in": d["in"]})
    author = record.get("author")
    item = {"kind": "credit", "ref": ref,
            "author": author if isinstance(author, str) and author else None,
            "pulls": sorted({_pull_number(p) for p in evidence.get("pulls") or []}),
            "declarations": declarations,
            "mathlib": evidence.get("mathlib") if isinstance(evidence.get("mathlib"), str) else None,
            "coverage": evidence.get("coverage") if isinstance(evidence.get("coverage"), str) else None,
            "content_revision": (record.get("content") or {}).get("revision")
            if isinstance(record.get("content"), dict) else None}
    rule, fp = record.get("fp_rule"), record.get("fp")
    readable = isinstance(fp, str) and re.fullmatch(r"[0-9a-f]{12,64}", fp) is not None
    if not (type(rule) is int and rule == material["fp_rule"] and readable and material["fp"].startswith(fp)):
        # The credit's text, for the prompt; the record keeps the audited text's fingerprint.
        item["recorded_fp"] = {"fp_rule": rule if type(rule) is int else None, "fp": fp if readable else None}
    return item


def _marker_item(ref, detail, material):
    body = detail.get("body")
    if body is not None and not isinstance(body, str):
        _fail(f"marker {pull_label(assessments.marker_pull(ref))}: body must be text")
    markers = None
    area = roadmap_of(material)[0]
    if body is not None:
        # Matched on section identity, as the gate does; the fingerprint only says which text.
        markers = [m for m in target_markers(body) if m["focus"] == area and m["id"] == material["key"]]
        if not markers:
            _fail(f"pull request {pull_label(assessments.marker_pull(ref))} carries no target marker for "
                  f"{area}/{material['key']}; an "
                  "assessment can cite only a pull request marked for its section")
        for m in markers:
            fp = m["fp"]
            # Fingerprints of two rules never compare, whichever text each was taken from. A marker that
            # names no rule is taken to be of rule 1, so under rule 2 its text is not known.
            rule = 1 if m["fp_rule"] is None else m["fp_rule"]
            m["same_text"] = (None if not isinstance(fp, str) or len(fp) < FP_SHOWN
                              or rule != material["fp_rule"]
                              else material["fp"].startswith(fp))
    author = detail.get("author")
    title = detail.get("title")
    return {"kind": "marker", "ref": ref,
            "author": author if isinstance(author, str) and author else None,
            "pulls": [assessments.marker_pull(ref)], "declarations": [],
            "title": title if isinstance(title, str) else None,
            "body": body, "markers": markers}


def _ref_order(item):
    """Credits by id; markers by number, qualified pull requests after them by key."""
    if item["kind"] == "credit":
        return (0, 0, item["ref"])
    pull = assessments.marker_pull(item["ref"])
    return (0, pull, "") if isinstance(pull, int) else (1, 0, pull)


def read_evidence(cli_refs, evidence_file, material, exactly=None):
    """The evidence under review: refs from the command line and entries from a
    `tauceti-audit-evidence/v1` file, merged by kind and ref. A credit needs its record. With
    `exactly` (a set of `(kind, ref)`), the file must list those pieces and no others."""
    entries = {}
    if evidence_file is not None:
        data = load_json(evidence_file, "evidence file")
        if not isinstance(data, dict) or data.get("schema") != EVIDENCE_SCHEMA \
                or not isinstance(data.get("evidence"), list):
            _fail(f"the evidence file is not {EVIDENCE_SCHEMA} with an evidence list")
        for item in data["evidence"]:
            if not isinstance(item, dict):
                _fail("an evidence entry must be an object")
            ref = parse_evidence_arg(f"{item.get('kind')}:{item.get('ref')}")
            key = (ref["kind"], ref["ref"])
            if key in entries:
                _fail(f"evidence {ref['kind']}:{ref['ref']} is listed twice")
            entries[key] = item
        if exactly is not None and set(entries) != set(exactly):
            missing = ", ".join(f"{k}:{r}" for k, r in sorted(set(exactly) - set(entries)))
            extra = ", ".join(f"{k}:{r}" for k, r in sorted(set(entries) - set(exactly)))
            _fail("the evidence file must cover exactly the queue entry's evidence"
                  + (f"; it lacks {missing}" if missing else "") + (f"; it adds {extra}" if extra else ""))
    for text in cli_refs or ():
        ref = parse_evidence_arg(text)
        entries.setdefault((ref["kind"], ref["ref"]), {})
    if len(entries) > assessments.MAX_EVIDENCE:
        _fail(f"{len(entries)} pieces of evidence; one assessment lists at most {assessments.MAX_EVIDENCE}")
    out = []
    for (kind, ref), detail in entries.items():
        if kind == "credit":
            if "record" not in detail:
                _fail(f"credit {ref[:12]} needs its record in the evidence file")
            out.append(_credit_item(ref, detail["record"], material))
        else:
            out.append(_marker_item(ref, detail, material))
    out.sort(key=lambda e: (e["kind"], _ref_order(e)))
    return out


def read_context_refs(evidence_file):
    """The optional `context` list of a `tauceti-audit-evidence/v1` file: refs of landed pull requests
    with a target marker for the section that are not under review."""
    data = load_json(evidence_file, "evidence file") if evidence_file is not None else {}
    listed = data.get("context", []) if isinstance(data, dict) else []
    if not isinstance(listed, list) or not all(
            isinstance(e, dict) and set(e) == {"kind", "ref"} and e["kind"] == "marker" for e in listed):
        _fail("the evidence file's context must be a list of {kind, ref} with kind marker")
    return list(dict.fromkeys(_marker_ref(e["ref"]) for e in listed))


QUEUE_SCHEMA = "tauceti-audit-queue/v1"
# What each of `tauceti_tools.section_state.REASONS` means to an auditor; another reason is shown bare.
QUEUE_REASONS = {
    "malformed-chain": "a credit record of the section cannot be read, so its other evidence is judged",
    "conflicting-assessments": "earlier assessments of the same evidence disagree",
    "unconfirmed-credit": "a credit says the section is covered, and nobody has checked it",
    "expired-credit": "a credit says the section is covered, and it lapsed before anybody checked it",
    "unreviewed-marker": ("a pull request written for the section landed, and no reviewer is recorded as having "
                          "compared it with the whole section"),
    "unknown-basis-marker": ("a pull request written for the section landed, and its marker does not record which "
                             "text of the section it was written against"),
    "unconverted-record": ("the evidence was recorded under another fingerprint rule, and nothing says whether the "
                           "text it was recorded against is the present one"),
    "new-material": "the evidence includes material that landed after an assessment found the section incomplete",
    "spec-changed": "the evidence was judged against an earlier text of the section",
    "declaration-changed": "a declaration an earlier assessment relied on was changed or removed",
    "confirmed-credit": "a reviewer confirmed a credit, and no assessment has checked it yet",
    "context-changed": ("the section's own text is as it was when the evidence was judged, and the text it inherits, "
                        "its roadmap's opening or its layer's introduction, was edited since"),
}
_QUEUE_KEYS = {"key", "fp", "fp_rule", "reason", "evidence"}
_REASON_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")


def _queue_entry_shape(i, entry):
    where = f"queue entry {i}"
    if not isinstance(entry, dict) or not _QUEUE_KEYS <= set(entry) <= _QUEUE_KEYS | {"last_assessed"}:
        _fail(f"{where} must be {{key, fp, fp_rule, reason, evidence}} and optionally last_assessed")
    if not isinstance(entry["key"], str) or not entry["key"]:
        _fail(f"{where}: key must be a section key")
    if not _sha(entry["fp"], FP_SHOWN):
        _fail(f"{where} ({entry['key']}): fp must be the shown fingerprint, {FP_SHOWN} hex digits")
    if type(entry["fp_rule"]) is not int:
        _fail(f"{where} ({entry['key']}): fp_rule must be an integer")
    if not isinstance(entry["reason"], str) or not _REASON_RE.fullmatch(entry["reason"]):
        _fail(f"{where} ({entry['key']}): reason must be a lower-case hyphenated word, got {entry['reason']!r}")
    if not isinstance(entry["evidence"], list) or not all(
            isinstance(e, dict) and set(e) == {"kind", "ref"} and isinstance(e["ref"], str)
            for e in entry["evidence"]):
        _fail(f"{where} ({entry['key']}): evidence must be a list of {{kind, ref}} with ref as text")
    last = entry.get("last_assessed")
    if "last_assessed" in entry and not (isinstance(last, dict) and set(last) == {"revision", "id"}
                                         and _sha(last["revision"], 40) and _sha(last["id"], 64)):
        _fail(f"{where} ({entry['key']}): last_assessed must be {{revision, id}}, a commit and a record id")


def read_queue_entry(data, index=None, key=None):
    """One entry of a `tauceti-audit-queue/v1` file, by position (from 0) or by section key; the
    first when neither is given. Every entry's shape is checked."""
    if not isinstance(data, dict) or data.get("schema") != QUEUE_SCHEMA or not isinstance(data.get("entries"), list):
        _fail(f"the queue file is not {QUEUE_SCHEMA} with an entries list")
    entries = data["entries"]
    seen = set()
    for i, entry in enumerate(entries):
        _queue_entry_shape(i, entry)
        if entry["key"] in seen:
            _fail(f"the queue lists {entry['key']} twice")
        seen.add(entry["key"])
    if key is not None:
        entry = next((e for e in entries if e["key"] == key), None)
        if entry is None:
            _fail(f"the queue has no entry for {key}")
    else:
        index = 0 if index is None else index
        if not 0 <= index < len(entries):
            _fail(f"the queue has {len(entries)} entries; there is no entry {index}")
        entry = entries[index]
    if len(entry["evidence"]) > assessments.MAX_EVIDENCE:
        _fail(f"the queue entry for {entry['key']} lists {len(entry['evidence'])} pieces of evidence; one "
              f"assessment lists at most {assessments.MAX_EVIDENCE}")
    refs = [parse_evidence_arg(f"{e['kind']}:{e['ref']}") for e in entry["evidence"]]
    pairs = [(r["kind"], r["ref"]) for r in refs]
    if len(set(pairs)) != len(pairs):
        _fail(f"the queue entry for {entry['key']} lists a piece of evidence twice")
    return {**entry, "refs": pairs}


def check_queue_entry(entry, material):
    """Refuses an entry made for another text of the section than the material's."""
    if (entry["fp_rule"], entry["fp"]) != (material["fp_rule"], material["fp_shown"]):
        _fail(f"the queue entry for {entry['key']} is at fp {entry['fp_rule']}:{entry['fp']}, but the "
              f"material is at fp {material['fp_rule']}:{material['fp_shown']}; the queue is stale for "
              "this section, rebuild it")


def mathlib_at(code_dir, revision):
    """The Mathlib commit `lake-manifest.json` pins at `revision`, or None."""
    try:
        manifest = json.loads(window.git(["show", f"{revision}:lake-manifest.json"], code_dir))
    except (window.GitError, ValueError):
        return None
    packages = manifest.get("packages") if isinstance(manifest, dict) else None
    for package in packages if isinstance(packages, list) else []:
        if isinstance(package, dict) and package.get("name") == "mathlib":
            return package.get("rev") if _sha(package.get("rev"), 40) else None
    return None


def build_plan(*, key, material, evidence, code_dir, ref=window.CODE_REF, docs=None, statements=None,
               source=None, material_sha256=None, queue_reason=None, context=()):
    """The audit plan for `key`. `docs` and `statements` are the live readers (discovered when not
    given); R is the commit both describe, which must be in `code_dir` and reachable from `ref`.
    `queue_reason` is the reason an audit queue entry gave for the section, kept for the prompt;
    `context` the marker refs of `read_context_refs`."""
    material = read_material(material, key)
    docs = docs if docs is not None else docs_mod.discover()
    statements = statements if statements is not None else statements_mod.discover()
    revision = docs.source_commit()
    if statements.commit != revision:
        raise docs_mod.DocsGenerationChanged(revision, statements.commit, statements_mod.FILENAME)
    if not window.has_commit(code_dir, revision):
        _fail(f"the content checkout does not hold {revision[:7]}, the documented revision; fetch it")
    if not window.is_ancestor(code_dir, revision, ref):
        _fail(f"{revision[:7]} is not reachable from {ref}, so it names no published library")
    pinned = mathlib_at(code_dir, revision)
    if pinned is None:
        _fail(f"the Mathlib pin of {revision[:7]} cannot be read from its lake-manifest.json")
    if pinned != statements.mathlib:
        _fail(f"{revision[:7]} pins Mathlib {pinned[:7]}, but the statements file was built "
              f"against {statements.mathlib[:7]}")
    if source is not None:
        from .native_source import history_options_from_record
        try:
            history_options_from_record(source)
        except (ValueError, TypeError) as exc:
            _fail(f"invalid source binding: {exc}")
    area, archived, area_path = roadmap_of(material)
    plan = {
        "schema": PLAN_SCHEMA,
        "key": key,
        "section": dict(material["section"]),
        "area": area,
        "archived": archived,
        "area_path": area_path,
        "roadmap_path": material["roadmap"]["path"],
        "fp": material["fp"],
        "fp_shown": material["fp_shown"],
        "fp_rule": material["fp_rule"],
        "roadmap_commit": material["roadmap_commit"],
        "material_sha256": material_sha256,
        "material": material,
        "evidence": evidence,
        "revision": revision,
        "mathlib": pinned,
        "code_ref": ref,
        "documentation": docs.pin(),
        "statements": statements.pin(),
    }
    if source is not None:
        plan["source"] = source
    if queue_reason is not None:
        plan["queue_reason"] = queue_reason
    if context:
        # One that is evidence too is dropped by its landing commit (`_context_pulls`), not here by its
        # ref: under a Forgejo binding the same number is GitHub's in this list and Forgejo's as evidence.
        plan["context"] = list(context)
    return plan


def read_plan(data):
    if not isinstance(data, dict) or data.get("schema") != PLAN_SCHEMA:
        _fail(f"the plan is not {PLAN_SCHEMA}")
    for k in ("key", "section", "area", "archived", "area_path", "roadmap_path", "fp", "fp_shown", "fp_rule", "roadmap_commit", "material", "evidence", "revision",
              "mathlib", "documentation", "statements"):
        if k not in data:
            _fail(f"the plan has no {k}; make it again")
    return data


# --- facts ------------------------------------------------------------------------------------

def evidence_key(item):
    return f"{item['kind']}:{item['ref']}"


_CUT_MARK = " …"


def _statement_view(info):
    """A declaration's statement for the facts, its binders and type together within
    `MAX_STATEMENT_CHARS`, ellipses included. Over the budget, whole binders are kept from the front
    within all of it but the last quarter (less if the type is shorter), the first binder that does
    not fit is cut with an ellipsis and the rest are omitted and counted; the type gets what is left.
    `statement_cut` counts the characters omitted; `statement_sha256` stays that of the whole statement."""
    args = [dict(a) for a in info["args"]]
    type_text = info["type"]
    size = sum(len(a["binder"]) for a in args) + len(type_text)
    view = {"module": info["module"], "kind": info["kind"], "args": args,
            "extends": list(info["extends"]), "type": type_text,
            "sorried": info["sorried"], "statement_sha256": info["statement_sha256"], "statement_cut": 0}
    if size <= MAX_STATEMENT_CHARS:
        return view
    binder_room = MAX_STATEMENT_CHARS - min(len(type_text), MAX_STATEMENT_CHARS // 4)
    shown, used, kept = [], 0, 0
    for a in args:
        binder = a["binder"]
        if used + len(binder) <= binder_room:
            shown.append(a)
            used += len(binder)
            kept += len(binder)
            continue
        room = binder_room - used - len(_CUT_MARK)
        if room > 0:
            shown.append({**a, "binder": binder[:room] + _CUT_MARK})
            used += room + len(_CUT_MARK)
            kept += room
        view["binders_omitted"] = len(args) - len(shown)
        break
    type_room = MAX_STATEMENT_CHARS - used
    if len(type_text) > type_room:
        room = max(0, type_room - len(_CUT_MARK))
        type_text = type_text[:room] + _CUT_MARK
        kept += room
    else:
        kept += len(type_text)
    view.update(args=shown, type=type_text, statement_cut=size - kept)
    return view


_HEADER_RE = re.compile(
    r"^\+[ \t]*(?:@\[[^\]\n]*\][ \t]*)*((?:(?:private|protected|noncomputable|partial|unsafe|nonrec)[ \t]+)*)"
    r"(?:theorem|lemma|def|abbrev|instance|structure|class(?:[ \t]+inductive)?|inductive|opaque|axiom)"
    r"[ \t]+([^\s:({\[⦃`]+)", re.M)


def name_suffixes(names):
    """Every dot-separated tail of every name, for `_absent_at_revision`'s lookup."""
    out = set()
    for name in names:
        parts = name.split(".")
        out.update(".".join(parts[i:]) for i in range(len(parts)))
    return out


def _absent_at_revision(code_dir, merge, present):
    """Names on declaration header lines the merge commit added, as written there, that match no
    declaration at R. `present` holds every tail of every name in the statements export."""
    # Text, not doc-gen output: R's documentation cannot say what an earlier commit declared. A
    # written name counts as present when it is a tail of any name at R, so the scan errs toward
    # leaving a removed name out rather than listing one that exists.
    diff = window.git(["diff", "-U0", "--no-color", f"{merge}^", merge, "--", facts_mod.LEAN_PREFIX], code_dir)
    names = set()
    for m in _HEADER_RE.finditer(diff):
        if "private" in m.group(1).split():
            continue
        name = m.group(2).removeprefix("_root_.").rstrip(".")
        if name and name not in present:
            names.add(name)
    names = sorted(names)
    return names[:facts_mod.MAX_DECLS_PER_PR], max(0, len(names) - facts_mod.MAX_DECLS_PER_PR)


def prominence(declaration):
    """Sort key putting the results a pull request is about before its supporting lemmas, read from
    what the documentation gives: a docstring opening with a bold title, then any docstring, then none
    (`simp` and projection lemmas, mostly), and within each the instances last."""
    doc = declaration["doc"]
    return (0 if doc.startswith("**") else 1 if doc else 2, declaration["kind"] == "instance", declaration["name"])


def _pull_declarations(code_dir, number, revision, docs, history, source, present, cited, cap, wanted=()):
    """`(row, declarations)` for one pull request: where it landed on R's first-parent chain, the
    declarations it added or revised that still exist at R, by `facts.collect`'s attribution, and
    the names it declared that R no longer has. `cited`, for a qualified pull request, is its
    citation, which the landing commit must carry (`window.find_merge_commit`). `present` None skips
    the names R no longer has. The row lists at most `cap` declarations, those in `wanted` first; the
    declarations returned are all of them, in the same order."""
    merge = window.find_merge_commit(code_dir, number, ref=revision, citation=cited, **history)
    if merge is None:
        return {"number": number, "status": "not-landed", "merge_commit": None, "declarations": [],
                "truncated_declarations": 0}, []
    absent, more = _absent_at_revision(code_dir, merge, present) if present is not None else ([], 0)
    gone = {"absent_at_revision": {"names": absent, "truncated": more}} if absent else {}
    parent = window.first_parent_before(code_dir, merge)
    kwargs = {"source_record": source} if source is not None else {}
    try:
        got = facts_mod.collect(code_dir, parent, revision, pr_numbers=[number], docs=docs, **kwargs)
    except facts_mod.FactsError:
        return {"number": number, "status": "no-declarations", "merge_commit": merge, "declarations": [],
                "truncated_declarations": 0, **gone}, []
    # `collect` lists every declaration it attributes; only its per-pull rows are capped, by name.
    decls = sorted(got["declarations"], key=lambda d: (d["name"] not in wanted, *prominence(d)))
    shown = decls[:cap]
    cut = decls[len(shown):]
    return {"number": number, "status": "expanded", "merge_commit": merge,
            "declarations": [d["name"] for d in shown], "truncated_declarations": len(cut),
            **({"cut_declarations": [d["name"] for d in cut]} if cut else {}), **gone}, decls


def _history_number(pull, history):
    """`(number, citation)`: how the history read names `pull` (`window.citation_number`, as
    `first_parent_prs` does), and the citation of a qualified pull request, else None. A qualified
    pull request is a number of the report repository when it is that repository's or the migration
    map sends it there, and otherwise stays its key."""
    if not isinstance(pull, str):
        return pull, None
    from .provenance import PullSource

    cited = PullSource.parse(pull)
    try:
        return window.citation_number(cited, **history), cited
    except window.GitError:
        return pull, cited


def absent_names(facts):
    """`{name: [pull request numbers]}` for every name the facts list as absent at R."""
    out = {}
    for row in facts["evidence"]:
        for pull in row["pulls"]:
            for name in (pull.get("absent_at_revision") or {}).get("names", []):
                if pull["number"] not in out.setdefault(name, []):
                    out[name].append(pull["number"])
    return out


def _text_references(plan, docs, statements):
    """The names and source files the section's own text cites, looked up at R."""
    text = plan["material"]["text"]
    names, cited = audit_context.text_names(text), audit_context.text_files(text)
    # A dotted name can be a module's.
    modules = {n: n.replace(".", "/") + ".lean" for n in names}
    cited = list(dict.fromkeys(cited + [f for f in modules.values() if f in docs.modules]))
    names = [n for n in names if modules[n] not in docs.modules]
    files_there = [f for f in cited if f in docs.modules]
    matches = audit_context.match_names(names[:MAX_CONTEXT_NAMES], statements.declarations, files_there)
    return {"names": [{"name": n, "count": len(m), "matches": m if len(m) <= audit_context.MAX_MATCHES else []}
                      for n, m in matches.items()],
            "more_names": max(0, len(names) - MAX_CONTEXT_NAMES),
            "files": files_there, "files_absent": [f for f in cited if f not in docs.modules]}


def _context_pulls(plan, code_dir, history, names, expanded):
    """The landed pull requests to read context from, as `(pull, why)`: those the plan lists and those
    whose landing commit carries a target marker for the section (`marker`), then those an evidence
    pull request's description mentions (`mentioned`). `expanded` holds the landing commits read for
    the evidence, whose pull requests are left out. Returns `(kept, cut, not_landed)`: the caps' cut, and
    mentions that landed nowhere on R's history, which may not be pull requests at all."""
    revision, area = plan["revision"], plan["area"]
    numbers = dict(window.first_parent_prs(code_dir, revision, **history))
    marked = [numbers[sha] for sha, message in audit_context.marker_commits(code_dir, revision, area)
              if numbers.get(sha) is not None
              and any(audit_context.marks_section(m, area, plan["key"], names) for m in target_markers(message))]
    # A listed number is the GitHub content repository's; those above are already the history's own.
    listed = [assessments.marker_pull(ref) for ref in plan.get("context") or ()]
    marked += [audit_context.content_pull(p, history.get("repository")) if isinstance(p, int) else p for p in listed]
    mentioned = [pull for item in plan["evidence"] if item["kind"] == "marker" and item.get("body")
                 for pull in audit_context.mentioned_pulls(item["body"], assessments.marker_pull(item["ref"]),
                                                           history.get("repository"))]
    seen, found, not_landed = set(expanded), {"marker": [], "mentioned": []}, []
    for why, pulls in (("marker", marked), ("mentioned", mentioned[:MAX_MENTIONS_READ])):
        for pull in dict.fromkeys(pulls):
            lookup, cited = _history_number(pull, history)
            merge = window.find_merge_commit(code_dir, lookup, ref=revision, citation=cited, **history)
            if merge is None:
                not_landed += [pull] if why == "mentioned" else []
            elif merge not in seen:
                seen.add(merge)
                found[why].append((pull, why))
    mentions = found["mentioned"][:MAX_MENTIONED_PULLS]
    kept = found["marker"][:MAX_CONTEXT_PULLS - len(mentions)] + mentions
    return kept, [p for p in found["marker"] + found["mentioned"] if p not in kept], not_landed


def _context_candidates(plan, code_dir, docs, history, source, refs, expanded):
    """The declarations that may be shown as context, best first and each once, as facts rows without
    their statements, and the pull requests read. First those the section's text names; then those of
    the context pull requests, one from each in turn so that every one shows its main results; then
    those of the source files the text cites, likewise."""
    ranked = [((0, 0, n), full, "section text")
              for n, row in enumerate(refs["names"]) for full in row["matches"]]
    kept, cut, not_landed = _context_pulls(plan, code_dir, history, [r["name"] for r in refs["names"]], expanded)
    rows = []
    for n, (pull, why) in enumerate(kept):
        lookup, cited = _history_number(pull, history)
        row, decls = _pull_declarations(code_dir, lookup, plan["revision"], docs, history, source, None, cited, None)
        rows.append({"number": pull, "why": why, "status": row["status"], "count": len(decls)})
        ranked += [((1, i, n), d["name"], f"pr:{pull}") for i, d in enumerate(decls)]
    for n, path in enumerate(refs["files"]):
        documented = docs.declarations(facts_mod.module_page_for_file(path))
        decls = sorted(({**d, "name": name} for name, d in documented.items()), key=prominence)
        ranked += [((2, i, n), d["name"], f"file:{path}") for i, d in enumerate(decls)]
    out = {}
    for _, name, via in sorted(ranked):
        row = out.setdefault(name, {"name": name, "in": "TauCeti", "evidence": [], "via": []})
        if via not in row["via"]:
            row["via"].append(via)
    return list(out.values()), {"pulls": rows, "cut_pulls": [p for p, _ in cut], "not_landed": not_landed}


def _documented(row, info, docs):
    """`row` with its statement at R and the first sentence of its docstring."""
    row.update(_statement_view(info), status="present")
    path = info["module"].replace(".", "/") + ".lean"
    known = docs.declarations(facts_mod.module_page_for_file(path)).get(row["name"]) if path in docs.modules else None
    if known:
        row["doc"] = facts_mod.first_sentence(known["doc"])
    return row


@window.history_round
def collect(plan, code_dir, *, docs, statements, plan_sha256):
    """Each piece of evidence expanded to declarations, each with its statement at R."""
    plan = read_plan(plan)
    revision = plan["revision"]
    if docs.source_commit() != revision or statements.commit != revision:
        raise docs_mod.ReplanRequired("the pinned documentation does not describe the plan's revision")
    source = plan.get("source")
    history = {}
    if source is not None:
        from .native_source import history_options_from_record
        try:
            history = history_options_from_record(source)
        except (ValueError, TypeError):
            raise docs_mod.ReplanRequired("invalid saved source repository binding; replan") from None

    # Every declaration of the evidence, and in `order` those its pull requests' caps leave in.
    table = {}
    order = {}

    def note(name, where, key, via, extra=None, within=True):
        k = (where, name)
        row = table.setdefault(k, {"name": name, "in": where, "evidence": [], "via": []})
        if within:
            order.setdefault(k)
        if key not in row["evidence"]:
            row["evidence"].append(key)
        if via not in row["via"]:
            row["via"].append(via)
        for field, value in (extra or {}).items():
            row.setdefault(field, value)

    refs = _text_references(plan, docs, statements)
    wanted = {full for row in refs["names"] for full in row["matches"]}
    rows = []
    pulls_seen = {}
    for item in plan["evidence"]:
        for d in item.get("declarations") or []:
            note(d["name"], d["in"], evidence_key(item), "named")
    pr_rows = []
    present = None
    for item in plan["evidence"]:
        key = evidence_key(item)
        pulls = []
        for number in item.get("pulls") or []:
            if number not in pulls_seen:
                if present is None:
                    present = name_suffixes(statements.declarations)
                lookup, cited = _history_number(number, history)
                row, decls = _pull_declarations(code_dir, lookup, revision, docs, history, source, present,
                                                cited, facts_mod.MAX_DECLS_PER_PR, wanted)
                pulls_seen[number] = ({**row, "number": number}, decls)
            row, decls = pulls_seen[number]
            pulls.append(row)
            for i, d in enumerate(decls):
                pr_rows.append((d, key, number, i < len(row["declarations"])))
        rows.append({"kind": item["kind"], "ref": item["ref"], "pulls": pulls,
                     "named": [dict(d) for d in item.get("declarations") or []]})
    for d, key, number, within in pr_rows:
        note(d["name"], "TauCeti", key, f"pr:{number}",
             {"url": d["url"], "doc": d["doc"], "file": d["file"], "new": d["new"]}, within)

    declarations = []
    for k in order:
        row = table[k]
        if row["in"] == "Mathlib":
            row["status"] = "unchecked"
        else:
            info = statements.get(row["name"])
            if info is None:
                row["status"] = "missing"
            else:
                row["status"] = "present"
                row.update(_statement_view(info))
        declarations.append(row)
    expanded = {r["merge_commit"] for r, _ in pulls_seen.values() if r["merge_commit"]}
    candidates, pulls_read = _context_candidates(plan, code_dir, docs, history, source, refs, expanded)
    # Evidence and context share one record's limit. Context gets up to MAX_CONTEXT of it, but never
    # the place of a declaration a credit names; those come first among the evidence's.
    listed = {name for _, name in list(order)[:MAX_DECLARATIONS]}
    reserve = min(MAX_CONTEXT, MAX_DECLARATIONS // 2, sum(1 for c in candidates if c["name"] not in listed))
    named = sum(1 for d in declarations if "named" in d["via"])
    room = min(MAX_DECLARATIONS, max(MAX_DECLARATIONS - reserve, named))
    cut, declarations = declarations[room:], declarations[:room]
    listed = {d["name"] for d in declarations}
    places = min(MAX_CONTEXT, MAX_DECLARATIONS - len(declarations))
    context, context_cut, restored = [], [], {}
    for row in candidates:
        name = row["name"]
        if name in listed:
            continue
        info = statements.get(name)
        if info is None or len(context) + len(restored) >= places:
            context_cut.append(name)
        elif own := table.get(("TauCeti", name)):
            # A cap left this one out, and the section asks for it: it is still the evidence's.
            own.update(_statement_view(info), status="present")
            restored[name] = own
        else:
            context.append(_documented(row, info, docs))
    declarations += restored.values()
    listed.update(restored)
    cut = [d for d in cut if d["name"] not in restored]
    counts = {
        "evidence": len(rows),
        "pulls": len(pulls_seen),
        "pulls_not_landed": sum(1 for r, _ in pulls_seen.values() if r["status"] == "not-landed"),
        "pulls_without_declarations": sum(1 for r, _ in pulls_seen.values() if r["status"] == "no-declarations"),
        "declarations": len(declarations),
        "present": sum(1 for d in declarations if d["status"] == "present"),
        "missing": sum(1 for d in declarations if d["status"] == "missing"),
        "unchecked": sum(1 for d in declarations if d["status"] == "unchecked"),
        "sorried": sum(1 for d in declarations if d.get("sorried")),
        "cut_declarations": len(cut),
        "context": len(context),
        "cut_context": len(context_cut),
        "truncated_pull_declarations": sum(name not in listed for r, _ in pulls_seen.values()
                                           for name in r.get("cut_declarations") or ()),
        "cut_statements": sum(1 for d in declarations + context if d.get("statement_cut")),
    }
    return {"schema": FACTS_SCHEMA, "plan_sha256": plan_sha256, "key": plan["key"],
            "revision": revision, "evidence": rows, "declarations": declarations,
            "cut": [{"name": d["name"], "in": d["in"]} for d in cut],
            "context": {**refs, **pulls_read, "declarations": context, "cut": context_cut}, "counts": counts}


def read_facts(data, plan_sha256):
    if not isinstance(data, dict) or data.get("schema") != FACTS_SCHEMA:
        _fail(f"the facts file is not {FACTS_SCHEMA}")
    if data.get("plan_sha256") != plan_sha256:
        _fail("the facts file was made from another plan; run audit facts again")
    if "context" not in data:
        _fail("the facts file has no context (an earlier version made it); run audit facts again")
    return data


# --- prompt -----------------------------------------------------------------------------------

_FENCES = ("ROADMAP TEXT", "UNVERIFIED PR DESCRIPTION", "UNVERIFIED CREDIT NOTE", "DECLARATION STATEMENTS",
           "REMOVED OR RENAMED SINCE", "NAMES OF DECLARATIONS NOT SHOWN",
           "NAMES IN THE SECTION TEXT")


def _fence_strings():
    out = [FENCE, FENCE_END]
    for label in _FENCES:
        out += [f"-----BEGIN {label}-----", f"-----END {label}-----"]
    return out


def sanitize(text):
    """Text that cannot close its own fence or carry a reserved marker for the model to copy."""
    out = str(text)
    for fence in _fence_strings():
        out = out.replace(fence, "[fence]")
    out = re.sub(r"-{5}(BEGIN|END) [A-Z ]+-{5}", "[fence]", out)
    out = files.RESERVED_MARKER_RE.sub("[marker]", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def fenced(label, text, cap=None):
    body = sanitize(text)
    more = ""
    if cap is not None and len(body) > cap:
        more = f"\n[… {len(body) - cap} more characters cut]"
        body = body[:cap]
    return f"-----BEGIN {label}-----\n{body}{more}\n-----END {label}-----"


def _context_text(value):
    if value is None or value == "" or value == []:
        return "(none)"
    if isinstance(value, str):
        return value
    return "\n".join(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)
                     for v in value)


def _statement_text(d):
    more = [f"… and {d['binders_omitted']} more binders"] if d.get("binders_omitted") else []
    parents = ["extends", ", ".join(d["extends"])] if d.get("extends") else []
    head = " ".join([d["name"]] + [a["binder"] for a in d.get("args") or []] + more + parents)
    return f"{head} : {d['type']}"


def _declaration_lines(declarations):
    lines = []
    for d in declarations:
        flags = [d["status"]]
        if d.get("sorried"):
            flags.append("sorried")
        if d.get("statement_cut"):
            flags.append(f"statement cut: {d['statement_cut']} characters omitted"
                         + (f", {d['binders_omitted']} whole binders among them" if d.get("binders_omitted") else ""))
        origin = ", ".join(d["via"])
        source = f"from {', '.join(d['evidence'])} via" if d["evidence"] else "context, not evidence; from"
        lines.append(f"### {d['name']} ({d['in']}; {'; '.join(flags)}; {source} {origin})")
        if d["status"] == "present":
            lines.append(f"{d['kind']} in {d['module']}")
            lines.append(_statement_text(d))
            if d.get("doc"):
                lines.append(f"Docstring: {d['doc']}")
        elif d["status"] == "missing":
            lines.append("Not in the library at this revision.")
        else:
            lines.append("A Mathlib declaration; its statement is not in the export.")
        lines.append("")
    return "\n".join(lines).strip()


def _evidence_section(plan, facts):
    by_key = {f"{r['kind']}:{r['ref']}": r for r in facts["evidence"]}
    parts = []
    for item in plan["evidence"]:
        key = evidence_key(item)
        row = by_key.get(key, {"pulls": [], "named": []})
        if item["kind"] == "credit":
            parts.append(f"### Credit `{item['ref']}` (kind `credit`, ref `{item['ref']}`)")
            parts.append(f"Recorded by: {item['author'] or 'unknown'}.")
            earlier = item.get("recorded_fp")
            if earlier:
                shown = (f"fp {earlier['fp_rule']}:{earlier['fp']}" if earlier["fp_rule"] is not None
                         and earlier["fp"] else "a fingerprint not recorded in a readable form")
                other = earlier["fp_rule"] is not None and earlier["fp_rule"] != plan["fp_rule"]
                parts.append(("This credit was recorded under another fingerprint rule, which does not say whether "
                              "the text was this one" if other else
                              "This credit was recorded against an earlier text of this section")
                             + f" ({shown}); judge it against the text given here.")
        else:
            label = pull_label(assessments.marker_pull(item["ref"]))
            parts.append(f"### Pull request {label} (kind `marker`, ref `{item['ref']}`)")
            parts.append(f"Opened by: {item['author'] or 'unknown'}.")
            if item.get("markers"):
                basis = {True: "written against this text", False: "written against another text",
                         None: "which text it was written against is not known"}
                flags = "; ".join(f"fp {m.get('fp') or 'not recorded'}, {basis[m.get('same_text')]}"
                                  + (", partial" if m["partial"] else "") for m in item["markers"])
                parts.append(f"Its target marker for this section: {flags}.")
                if any(m.get("same_text") is None for m in item["markers"]):
                    parts.append("A marker's fp is the fingerprint of the section text its author worked from, and "
                                 "older markers have none or one of another rule; judge the pull request against the text given here.")
        for pull in row["pulls"]:
            if pull["status"] == "not-landed":
                parts.append(f"- Pull request {pull_label(pull['number'])}: not landed on this revision's history.")
            elif pull["status"] == "no-declarations":
                parts.append(f"- Pull request {pull_label(pull['number'])}: landed, but no declaration that exists at "
                             "this revision is attributed to it.")
            else:
                more = (f" ({pull['truncated_declarations']} more not listed)"
                        if pull["truncated_declarations"] else "")
                parts.append(f"- Pull request {pull_label(pull['number'])} added or revised: "
                             f"{', '.join(pull['declarations']) or 'nothing listed'}{more}.")
            gone = pull.get("absent_at_revision")
            if gone and gone["names"]:
                more = f"\n({gone['truncated']} more not listed)" if gone["truncated"] else ""
                parts.append(f"- Pull request {pull_label(pull['number'])} declared these names, as written in its diff, "
                             "which match no declaration at this revision: removed or renamed since. They "
                             "are context only and cannot be relied on:")
                parts.append(fenced("REMOVED OR RENAMED SINCE", "\n".join(gone["names"]) + more))
        if row["named"]:
            parts.append("- Declarations the credit names: "
                         + ", ".join(f"{d['name']} ({d['in']})" for d in row["named"]) + ".")
        if item["kind"] == "credit":
            if item.get("mathlib"):
                parts.append("The credit's note on Mathlib material:")
                parts.append(fenced("UNVERIFIED CREDIT NOTE", item["mathlib"], MAX_NOTE_CHARS))
            if item.get("coverage"):
                parts.append("The credit's account of how the evidence covers the section:")
                parts.append(fenced("UNVERIFIED CREDIT NOTE", item["coverage"], MAX_NOTE_CHARS))
        else:
            if item.get("title"):
                parts.append(f"Title, as its author wrote it: {sanitize(item['title'])[:200]}")
            if item.get("body"):
                parts.append("Its description, as its author wrote it:")
                parts.append(fenced("UNVERIFIED PR DESCRIPTION", item["body"], MAX_BODY_CHARS))
        parts.append("")
    return "\n".join(parts).strip() or "No evidence is under review: judge the section alone."


def _pull_labels(pulls, cap=20):
    more = f" and {len(pulls) - cap} more" if len(pulls) > cap else ""
    return ", ".join(pull_label(p) for p in pulls[:cap]) + more


def _name_lines(context, shown):
    lines = []
    for row in context["names"]:
        if row["matches"]:
            found = "; ".join(f"{m} ({'shown' if m in shown else 'present, its statement not shown'})"
                              for m in row["matches"])
        elif row["count"]:
            found = f"the last part of {row['count']} declarations' names, so none is chosen"
        else:
            found = "no TauCeti declaration of this name"
        lines.append(f"{row['name']}: {found}")
    if context["more_names"]:
        lines.append(f"… and {context['more_names']} more names not looked up")
    return "\n".join(lines)


def _context_section(facts):
    context = facts["context"]
    parts = []
    if context["names"]:
        shown = {d["name"] for d in facts["declarations"] + context["declarations"]}
        parts += ["The names the section's own text uses in code font, looked up among the library's declarations at "
                  "this revision. A name matches a declaration of that full name, or one it is the last part of, "
                  "which can be a different declaration. A name with no match may be Mathlib's, one the roadmap "
                  "only proposes, or one renamed since: that the name is absent does not say the mathematics is.",
                  fenced("NAMES IN THE SECTION TEXT", _name_lines(context, shown))]
    why = {"marker": "it carries a target marker for this section, or for a target its text names",
           "mentioned": "mentioned by number in a description above; only the number was used"}
    lines = []
    for pull in context["pulls"]:
        held = (f"{pull['count']} declaration(s) at this revision" if pull["count"]
                else "no declaration at this revision is attributed to it")
        lines.append(f"- Pull request {pull_label(pull['number'])} ({why[pull['why']]}): {held}.")
    if context["cut_pulls"]:
        lines.append(f"- Landed as well, but not read: {_pull_labels(context['cut_pulls'])}.")
    if context["not_landed"]:
        lines.append("- Mentioned in a description above, but no pull request of that number landed: "
                     f"{_pull_labels(context['not_landed'])}.")
    lines += [f"- Source file `{path}`, cited by the section's text." for path in context["files"]]
    lines += [f"- Source file `{path}`, cited by the section's text: no such file at this revision."
              for path in context["files_absent"]]
    if lines:
        parts.append("Also read, beside those names:\n\n" + "\n".join(lines))
    if context["declarations"]:
        parts.append(fenced("DECLARATION STATEMENTS", _declaration_lines(context["declarations"])))
    return "\n\n".join(parts) or "No other declaration was found that the section rests on."


def _cut_names(facts):
    """The names of the declarations the caps left out, in the order they were cut, each once."""
    names = dict.fromkeys(d["name"] for d in facts["cut"])
    for row in facts["evidence"]:
        for pull in row["pulls"]:
            names.update(dict.fromkeys(pull.get("cut_declarations") or ()))
    names.update(dict.fromkeys(facts["context"]["cut"]))
    shown = {d["name"] for d in facts["declarations"] + facts["context"]["declarations"]}
    return [n for n in names if n not in shown]


def _cuts(facts):
    counts = facts["counts"]
    lines = []
    if counts["cut_declarations"]:
        lines.append(f"- {counts['cut_declarations']} declaration(s) beyond the first "
                     f"{len(facts['declarations'])} are not listed.")
    if counts["truncated_pull_declarations"]:
        lines.append(f"- {counts['truncated_pull_declarations']} declaration(s) attributed to pull requests "
                     f"beyond {facts_mod.MAX_DECLS_PER_PR} per pull request are not listed.")
    absent_cut = sum({p["number"]: (p.get("absent_at_revision") or {}).get("truncated", 0)
                      for r in facts["evidence"] for p in r["pulls"]}.values())
    if absent_cut:
        lines.append(f"- {absent_cut} name(s) removed or renamed since, beyond {facts_mod.MAX_DECLS_PER_PR} "
                     "per pull request, are not listed.")
    if counts["cut_context"]:
        lines.append(f"- {counts['cut_context']} context declaration(s) beyond the first "
                     f"{len(facts['context']['declarations'])} are not listed.")
    if counts["cut_statements"]:
        lines.append(f"- {counts['cut_statements']} declaration(s) have their statement cut to "
                     f"{MAX_STATEMENT_CHARS} characters of binders and type: binders past the budget are "
                     "cut or omitted, the type may be cut at an ellipsis, and each such declaration says "
                     "\"statement cut\" in its heading.")
    if not lines:
        return ""
    return ("## What was cut\n\nThe material below is incomplete:\n\n" + "\n".join(lines) + "\n"
            + ("\nThe declarations not listed are named after the context.\n" if _cut_names(facts) else ""))


def _cut_names_section(facts):
    names = _cut_names(facts)
    if not names:
        return ""
    more = f"\n… and {len(names) - MAX_CUT_NAMES} more" if len(names) > MAX_CUT_NAMES else ""
    return ("\n## Declarations not shown, by name\n\nThe caps left these out. Their statements are not given, "
            "and an answer cannot name them:\n\n"
            + fenced("NAMES OF DECLARATIONS NOT SHOWN", "\n".join(names[:MAX_CUT_NAMES]) + more) + "\n")


def render_prompt(plan, facts, template):
    material = plan["material"]
    context = material["context"]
    inherited = "\n\n".join(
        f"{label}:\n\n" + fenced("ROADMAP TEXT", _context_text(context.get(part)))
        for part, label in (("opening", "The roadmap's opening"),
                            ("layer_introduction", "The introduction of its layer"),
                            ("dependencies", "What it says about dependencies")))
    needs = ""
    if material.get("needs"):
        needs = ("It depends on these sections, which are assessed on their own: "
                 + ", ".join(f"`{n}`" for n in material["needs"]) + ".\n")
    pins = ""
    if material.get("lean"):
        sigs = "\n\n".join(f"{x['name']}:\n{x['signature']}" for x in material["lean"])
        scope = ("The roadmap says these pinned statements are the section's whole obligation."
                 if material.get("pins_exhaustive") else
                 "These pinned statements are part of the section's obligation, not all of it.")
        pins = ("\nThe statements the section pins in `Suggested.lean`:\n\n"
                + fenced("ROADMAP TEXT", sigs) + f"\n\n{scope}\n")
    pieces = "\n".join(f"  - kind `{e['kind']}`, ref `{e['ref']}`" for e in plan["evidence"])
    queued = plan.get("queue_reason")
    values = {
        "__QUEUED__": (f"The section was queued for audit with the reason `{sanitize(queued)}`"
                       + (f": {QUEUE_REASONS[queued]}" if queued in QUEUE_REASONS else "")
                       + ". The reason says why someone should look, and nothing about the answer.\n\n"
                       if queued else ""),
        "__AREA__": plan["section"]["focus"],
        "__KEY__": plan["key"],
        "__FP__": plan["fp_shown"],
        "__FP_RULE__": str(plan["fp_rule"]),
        "__REVISION__": plan["revision"],
        "__REVISION_SHORT__": plan["revision"][:7],
        "__MATHLIB__": plan["mathlib"],
        "__CUTS__": _cuts(facts),
        "__TITLE__": sanitize(material["title"]),
        "__SECTION_TEXT__": fenced("ROADMAP TEXT", material["text"]),
        "__CONTEXT__": inherited,
        "__NEEDS__": needs,
        "__PINS__": pins,
        "__EVIDENCE__": _evidence_section(plan, facts),
        "__DECLARATIONS__": (fenced("DECLARATION STATEMENTS", _declaration_lines(facts["declarations"]))
                             if facts["declarations"] else "No declaration was found for the evidence."),
        "__SECTION_CONTEXT__": _context_section(facts),
        "__CUT_NAMES__": _cut_names_section(facts),
        "__EVIDENCE_LIST__": pieces or "  - none is under review, so `evidence` is an empty list",
    }
    pattern = re.compile("|".join(re.escape(k) for k in sorted(values, key=len, reverse=True)))
    return pattern.sub(lambda m: values[m.group(0)], template)


# --- check ------------------------------------------------------------------------------------

def _refuse(message):
    raise AnswerRefused(message)


def answer_block(text):
    """The one fenced block of an answer, which must be `json`."""
    lines = list(_FENCE_LINE_RE.finditer(text))
    if not lines:
        _refuse("the answer has no fenced block; give one ```json block")
    if len(lines) != 2:
        _refuse(f"the answer must hold exactly one fenced block; it has {len(lines)} fence lines")
    opening, closing = lines
    if opening.group(1)[0] != "`" or opening.group(1) != closing.group(1) or closing.group(2).strip():
        _refuse("the answer's block must be opened with ```json and closed with ```")
    if opening.group(2).strip() != "json":
        _refuse(f"the answer's block must be a json block, not {opening.group(2).strip() or 'unlabelled'}")
    return text[opening.end():closing.start()]


def _unique(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            _refuse(f"the answer repeats the key {k!r}")
        out[k] = v
    return out


def check_answer(plan, facts, text):
    """The answer, validated; refuses with `AnswerRefused` naming the first problem."""
    raw = answer_block(text)
    try:
        answer = json.loads(raw, object_pairs_hook=_unique)
    except ValueError as exc:
        _refuse(f"the answer's block is not valid JSON: {exc}")
    if not isinstance(answer, dict):
        _refuse("the answer's block must hold one JSON object")
    extra, missing = sorted(set(answer) - ANSWER_KEYS), sorted(ANSWER_KEYS - set(answer))
    if extra:
        _refuse(f"the answer has unknown key(s): {', '.join(extra)}")
    if missing:
        _refuse(f"the answer is missing key(s): {', '.join(missing)}")
    verdict = answer["verdict"]
    if not isinstance(verdict, str) or verdict not in assessments.VERDICTS:
        _refuse(f"verdict must be one of {', '.join(assessments.VERDICTS)}, got {verdict!r}")

    planned = {evidence_key(e): e for e in plan["evidence"]}
    judgments = answer["evidence"]
    if not isinstance(judgments, list):
        _refuse("evidence must be a list of judgments")
    seen = {}
    for j in judgments:
        if not isinstance(j, dict) or set(j) != JUDGMENT_KEYS:
            _refuse("each evidence judgment is an object with exactly kind, ref and supports")
        if not (isinstance(j["kind"], str) and isinstance(j["ref"], str)):
            _refuse("each evidence judgment gives kind and ref as strings")
        key = f"{j['kind']}:{j['ref']}"
        if key not in planned:
            _refuse(f"the answer judges evidence {key}, which is not under review")
        if key in seen:
            _refuse(f"the answer judges evidence {key} twice")
        # `records_for` tests `is True` / `is False`; JSON's 0 and 1 compare equal to them.
        if not (j["supports"] is None or type(j["supports"]) is bool):
            _refuse(f"supports for {key} must be true, false or null")
        seen[key] = j["supports"]
    unjudged = sorted(set(planned) - set(seen))
    if unjudged:
        _refuse(f"the answer does not judge evidence {', '.join(unjudged)}")
    values = set(seen.values())
    if verdict == "confirms":
        if True not in values:
            _refuse("a confirms verdict needs at least one piece of evidence with supports true")
        if None in values:
            _refuse("a confirms verdict judges every piece of evidence true or false, not null; answer "
                    "not-assessed when a piece cannot be judged")
    elif verdict in ("rejects", "incomplete"):
        if verdict == "rejects" and not seen:
            _refuse("a rejects verdict needs evidence to reject, and none is under review")
        if values - {False}:
            _refuse(f"a {verdict} verdict gives every piece of evidence supports false; answer not-assessed "
                    "when a piece cannot be judged")
    elif values - {None}:
        _refuse("a not-assessed verdict gives every piece of evidence supports null")

    names = answer["declarations"]
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        _refuse("declarations must be a list of declaration names")
    if len(set(names)) != len(names):
        _refuse("the answer names a declaration twice")
    if len(names) > MAX_DECLARATIONS:
        _refuse(f"the answer names {len(names)} declarations; at most {MAX_DECLARATIONS}")
    by_name = {}
    for d in facts["declarations"] + facts["context"]["declarations"]:
        by_name.setdefault(d["name"], []).append(d)
    absent = absent_names(facts)
    relied = []
    for name in names:
        if name in absent:
            _refuse(f"the answer relies on {name}, which pull request "
                    f"{', '.join(pull_label(n) for n in absent[name])} declared but which is absent at this "
                    "revision; it is context, not a declaration to rely on")
        found = by_name.get(name)
        if not found:
            _refuse(f"the answer relies on {name}, which is not among the declarations given")
        if len(found) > 1:
            _refuse(f"{name} is listed in both libraries; the answer cannot say which it relies on")
        d = found[0]
        if d["status"] == "missing":
            _refuse(f"the answer relies on {name}, which is missing at this revision")
        relied.append(d)
    if verdict == "confirms":
        if not relied:
            _refuse("a confirms verdict names at least one declaration it relied on")
        sorried = [d["name"] for d in relied if d.get("sorried")]
        if sorried:
            _refuse(f"a confirms verdict relies on sorried declaration(s): {', '.join(sorried)}")
        # `records_for` moves the evidence judged false to a rejects record, so its declarations alone
        # would leave the confirms record resting on nothing of its own.
        if not any(d["status"] == "present" and any(seen.get(k) is True for k in d["evidence"]) for d in relied):
            _refuse("a confirms verdict relies on at least one TauCeti declaration of the evidence it judges true, "
                    "its statement given; declarations of evidence judged false, context and Mathlib declarations "
                    "alone cannot confirm (answer not-assessed)")
    try:
        assessments.check_reason(answer["reason"])
    except files.FormatError as exc:
        _refuse(f"reason: {exc}")
    return {"verdict": verdict, "judgments": seen, "declarations": relied, "reason": answer["reason"]}


# --- apply ------------------------------------------------------------------------------------

def _record_declarations(relied):
    out = []
    for d in relied:
        entry = {"name": d["name"], "in": d["in"]}
        if d["in"] == "TauCeti" and d.get("statement_sha256"):
            entry["statement_sha256"] = d["statement_sha256"]
        out.append(entry)
    return out


def records_for(plan, checked, auditor, at):
    """`[(record, reason)]` for a checked answer. A confirms answer that also found some evidence
    insufficient gives a second record, rejecting that evidence."""
    authors = {evidence_key(e): e.get("author") for e in plan["evidence"]}
    judged = [e for e in plan["evidence"] if evidence_key(e) in checked["judgments"]]
    verdict = checked["verdict"]
    if verdict == "confirms":
        groups = [("confirms", [e for e in judged if checked["judgments"][evidence_key(e)] is True]),
                  ("rejects", [e for e in judged if checked["judgments"][evidence_key(e)] is False])]
    else:
        groups = [(verdict, judged)]
    declarations = _record_declarations(checked["declarations"])
    out = []
    for v, items in groups:
        if v == "rejects" and verdict == "confirms" and not items:
            continue
        evidence = [{"kind": e["kind"], "ref": e["ref"]} for e in items]
        independent = assessments.independence((authors[evidence_key(e)] for e in items), auditor)
        record = assessments.make_record(
            focus=plan["area"], slug=plan["section"]["id"], fp=plan["fp_shown"],
            fp_rule=plan["fp_rule"], roadmap_commit=plan["roadmap_commit"], revision=plan["revision"],
            mathlib=plan["mathlib"], verdict=v, auditor=auditor, at=at, reason=checked["reason"],
            evidence=evidence, independent=independent, declarations=declarations,
            context=plan["material"].get("context_shown") if plan["fp_rule"] != 1 else None)
        out.append((record, checked["reason"]))
    return out


def branch_name(plan):
    return f"assess/{plan['revision'][:7]}/{plan['area']}"


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_records(plan, entries, roadmap_dir):
    """Append `entries` to the area's `ASSESSMENTS.md` in `roadmap_dir`. Returns the path written,
    relative to `roadmap_dir`."""
    area, rel = plan["area"], plan["area_path"]
    for d in (rel, plan["roadmap_path"]):
        if not (pathlib.Path(roadmap_dir) / d / "README.md").is_file():
            _fail(f"{d} is not a roadmap in {roadmap_dir} (no README.md)")
    if not window.has_commit(roadmap_dir, plan["roadmap_commit"]) \
            or not window.is_ancestor(roadmap_dir, plan["roadmap_commit"], "HEAD"):
        _fail(f"roadmap commit {plan['roadmap_commit'][:7]} is not in the checkout's history at HEAD")
    path = pathlib.Path(roadmap_dir) / rel / assessments.FILENAME
    old = path.read_text(encoding="utf-8") if path.exists() else None
    new = (old if old is not None else assessments.new_file(area)) + "".join(
        assessments.render_record(r, reason) for r, reason in entries)
    try:
        assessments.appended(area, old, new)
    except files.FormatError as exc:
        _fail(f"{rel}/{assessments.FILENAME}: {exc}")
    path.write_text(new, encoding="utf-8")
    return f"{rel}/{assessments.FILENAME}"
