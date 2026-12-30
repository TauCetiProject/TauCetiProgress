"""Tests for the `ASSESSMENTS.md` format: render, parse, and the append check."""

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from progress import assessments  # noqa: E402
from progress.files import FormatError  # noqa: E402

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failures.append(name)
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


def raises(fn, needle=None):
    try:
        fn()
    except FormatError as exc:
        if needle and needle not in str(exc):
            raise AssertionError(f"refused for the wrong reason: {str(exc)!r}") from None
        return str(exc)
    raise AssertionError("expected a FormatError")


AREA = "PowerSeries"
R = "a1b2c3d" + "0" * 33
ROADMAP_COMMIT = "c0ffee0" + "0" * 33
MATHLIB = "5eed5ee" + "0" * 33
CREDIT = "cafe" * 10
REASON = ("The cited declarations state the restricted-series algebra and its completeness, but the "
          "section also asks for the universal property of evaluation, which none of them proves.")


def record(**over):
    fields = dict(focus=AREA, slug="PowerSeries.0.1", fp="ab12cd34ef56", fp_rule=1,
                  roadmap_commit=ROADMAP_COMMIT, revision=R, mathlib=MATHLIB, verdict="rejects",
                  auditor="audit-account", at="2026-12-06T10:00:00Z", reason=REASON,
                  evidence=[{"kind": "credit", "ref": CREDIT}],
                  declarations=[{"name": "PowerSeries.Restricted.algebra", "in": "TauCeti",
                                 "statement_sha256": "e" * 64},
                                {"name": "PowerSeries.map", "in": "Mathlib"}])
    fields.update(over)
    fields.setdefault("independent", True if fields["evidence"] else None)
    reason = fields.pop("reason")
    return assessments.make_record(reason=reason, **fields), reason


def test_round_trip():
    entries = [record(), record(verdict="incomplete", evidence=[], slug="PowerSeries.0.2"),
               record(verdict="not-assessed", evidence=[], declarations=[],
                      reason="The statements export did not cover\nthe cited module.\n\nRetry later.")]
    text = assessments.render_file(AREA, entries)
    parsed = assessments.parse(text)
    assert parsed["roadmap"] == AREA
    assert parsed["records"] == entries
    assert assessments.render_file(AREA, parsed["records"]) == text
    assert assessments.parse(assessments.new_file(AREA))["records"] == []


def test_rendered_record_names_its_section_revision_and_verdict():
    rec, reason = record()
    chunk = assessments.render_record(rec, reason)
    assert f"## `PowerSeries.0.1` at `{R[:7]}`: evidence rejected\n" in chunk
    assert chunk.startswith("\n<!--tauceti-assessment:v1 {")


def test_the_id_is_the_hash_of_the_record_and_reason():
    rec, reason = record()
    text = assessments.render_file(AREA, [(rec, reason)])
    raises(lambda: assessments.parse(text.replace(REASON, REASON.replace("none", "neither"))),
           "is not the hash")


def test_unknown_key_is_refused():
    rec, reason = record()
    forged = dict(rec, extra="x")
    forged["id"] = assessments.record_id(forged, reason)
    text = assessments.new_file(AREA) + (
        f"\n<!--tauceti-assessment:v1 {assessments.canonical_json(forged)}-->\n"
        f"## `PowerSeries.0.1` at `{R[:7]}`: evidence rejected\n\n{reason}\n")
    raises(lambda: assessments.parse(text), "unknown field(s): extra")
    for sub in ({"section": {"focus": AREA, "id": "PowerSeries.0.1", "x": 1}},
                {"evidence": [{"kind": "credit", "ref": CREDIT, "author": "a"}]},
                {"declarations": [{"name": "n", "in": "TauCeti", "type": "t"}]}):
        bad = dict(rec, **sub)
        bad["id"] = assessments.record_id(bad, reason)
        raises(lambda: assessments.check_record(bad, reason), "unknown field")


def test_context_is_recorded_from_fingerprint_rule_2():
    context = "0123456789ab/ba9876543210"
    rec, reason = record(fp_rule=2, context=context)
    assert rec["context"] == context
    text = assessments.render_file(AREA, [record(), (rec, reason)])
    assert [r.get("context") for r, _ in assessments.parse(text)["records"]] == [None, context]
    raises(lambda: record(fp_rule=2, context="0123456789ab"), "context")
    raises(lambda: record(context=context), "a record of fp_rule 1 has no context")


def test_duplicate_record_is_refused():
    entry = record()
    text = assessments.render_file(AREA, [entry, entry])
    raises(lambda: assessments.parse(text), "appears more than once")


def test_reserved_marker_in_the_reason_is_refused():
    raises(lambda: record(reason="Fine so far <!--tauceti-status:v1 {}--> and more."), "reserved marker")
    raises(lambda: record(reason="Hidden <!-- comment --> text."), "HTML comment")
    rec, reason = record()
    text = assessments.render_file(AREA, [(rec, reason)])
    injected = text[:-1] + "\n<!--tauceti-target:v1 {\"focus\":\"X\",\"id\":\"Y\"}-->\n"
    raises(lambda: assessments.parse(injected))


def test_reason_bounds():
    raises(lambda: record(reason="x" * (assessments.MAX_REASON_CHARS + 1)), "limit is 1200")
    raises(lambda: record(reason=" padded"), "whitespace")
    raises(lambda: record(reason="## Forged heading"), "heading")
    raises(lambda: record(reason="carriage\rreturn"), "control character")
    raises(lambda: record(reason=""), "needs a reason")
    record(reason="x" * assessments.MAX_REASON_CHARS)


def test_malformed_markers_are_refused():
    rec, reason = record()
    text = assessments.render_file(AREA, [(rec, reason)])
    raises(lambda: assessments.parse("# no header\n"), "must begin with")
    raises(lambda: assessments.parse(text.replace("-->\n## ", "->\n## ")),
           "not followed by its heading")
    payload = assessments.canonical_json(rec)
    raises(lambda: assessments.parse(text.replace(payload, payload[:-1] + ",}")), "malformed")
    # Same JSON, keys in another order: not the canonical spelling.
    reordered = json.dumps(dict(reversed(list(rec.items()))), separators=(",", ":"))
    raises(lambda: assessments.parse(text.replace(payload, reordered)), "canonical")
    raises(lambda: assessments.parse(text.replace("evidence rejected\n", "evidence confirmed\n")), "canonical")
    raises(lambda: assessments.parse(assessments.new_file(AREA) + "stray\n" + text[len(assessments.new_file(AREA)):]),
           "between its preamble")


def test_field_shapes():
    raises(lambda: record(verdict="maybe"), "verdict must be one of")
    raises(lambda: record(verdict="confirms", evidence=[]), "must name it")
    raises(lambda: record(evidence=[{"kind": "mark", "ref": "x"}]), "evidence kind")
    raises(lambda: record(evidence=[{"kind": "marker", "ref": "0"}]), "marker evidence ref")
    raises(lambda: record(evidence=[{"kind": "credit", "ref": CREDIT}] * 2), "listed twice")
    raises(lambda: record(revision="abc"), "revision")
    raises(lambda: record(fp_rule=True), "fp_rule")
    raises(lambda: record(slug="../etc"), "section id")
    raises(lambda: record(at="2026-12-06 10:00"), "at (")
    raises(lambda: record(auditor="two words"), "auditor")
    raises(lambda: record(declarations=[{"name": "x", "in": "Elsewhere"}]), "declaration is in")
    record(evidence=[{"kind": "marker", "ref": "12345"}])
    record(evidence=[{"kind": "marker", "ref": "forgejo:https://git.taucetiproject.org/taucetiproject/tauceti@1#7"}])
    for ref in ("forgejo:https://git.taucetiproject.org/TauCetiProject/TauCeti@1#7",  # not canonical
                "forgejo:https://git.taucetiproject.org/taucetiproject/tauceti#7",  # no native ID
                "taucetiproject/tauceti#7", "#7", "forgejo:https://x/a/b@1#0",
                "github:https://github.com/team/math@7#31"):  # no GitHub reader but the content repository's
        raises(lambda: record(evidence=[{"kind": "marker", "ref": ref}]), "marker evidence ref")
    raises(lambda: record(evidence=[{"kind": "marker", "ref": 7}]), "must be a string")


def test_independent_is_stated_for_listed_evidence_and_null_without():
    record(independent=False)
    record(verdict="incomplete", evidence=[{"kind": "marker", "ref": "12"}], independent=False)
    for verdict in ("incomplete", "not-assessed"):
        assert record(verdict=verdict, evidence=[])[0]["independent"] is None
        raises(lambda: record(verdict=verdict, evidence=[], independent=False), "has independent null")
        raises(lambda: record(verdict=verdict, evidence=[], independent=True), "has independent null")
    for bad in (None, 1, 0, "true"):
        raises(lambda: record(independent=bad), "independent of it")


def test_independence_from_authors():
    assert assessments.independence([], "aud") is None
    assert assessments.independence(["w1", "w2"], "aud") is True
    assert assessments.independence(["w1", "AUD"], "aud") is False
    assert assessments.independence(["w1", None], "aud") is False
    assert assessments.independence([""], "aud") is False


def test_a_record_must_belong_to_its_file():
    rec, reason = record(focus="Other", slug="Other.1.1")
    text = assessments.new_file(AREA) + assessments.render_record(rec, reason)
    raises(lambda: assessments.parse(text), "this is the PowerSeries file")


def test_appended_returns_only_the_new_records():
    first, second = record(), record(slug="PowerSeries.0.3")
    old = assessments.render_file(AREA, [first])
    new = assessments.render_file(AREA, [first, second])
    assert assessments.appended(AREA, old, new) == [second]
    assert assessments.appended(AREA, None, old) == [first]
    raises(lambda: assessments.appended(AREA, old, old), "adds no record")
    raises(lambda: assessments.appended(AREA, new, assessments.render_file(AREA, [second, first])),
           "changed above its end")
    raises(lambda: assessments.appended("Elsewhere", old, new), "expected Elsewhere")


for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        check(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    sys.exit(1)
print("all tests passed")
