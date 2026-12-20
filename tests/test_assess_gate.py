"""Tests for the assessment gate and its collector.

As for the status gate, the default expectation is refusal: every rule has a negative test, and the
collector is run against canned API answers only.
"""

import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from progress import assess_gate, assessments  # noqa: E402
from progress.gate import Refused, git_blob_sha  # noqa: E402

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failures.append(name)
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


def refuses(fn, needle=None):
    try:
        fn()
    except Refused as exc:
        if needle and needle not in str(exc):
            raise AssertionError(f"refused for the wrong reason: {str(exc)!r}") from None
        return str(exc)
    raise AssertionError("expected a refusal, the gate ALLOWED this")


REPO = "ExampleOrg/ExampleRoadmaps"
AREA = "PowerSeries"
PATH = f"TauCetiRoadmap/{AREA}/ASSESSMENTS.md"
R = "a1b2c3d" + "0" * 33
OTHER_R = "d4e5f60" + "0" * 33
ROADMAP_COMMIT = "c0ffee0" + "0" * 33
MATHLIB = "5eed5ee" + "0" * 33
CREDIT = "cafe" * 10
HEAD = "f" * 40
MAIN = "9" * 40
AUDITOR = "audit-account"
WRITER = "writer-account"
BRANCH = f"assess/{R[:7]}/{AREA}"
REASON = ("The cited declarations state the restricted-series algebra and its completeness, but the "
          "section also asks for the universal property of evaluation, which none of them proves.")


def make_pr(**over):
    pr = {"state": "open", "draft": False, "user": {"login": AUDITOR},
          "base": {"ref": "main", "repo": {"full_name": REPO}},
          "head": {"ref": BRANCH, "sha": HEAD, "repo": {"full_name": REPO}}}
    pr.update(over)
    return pr


def entry(slug="PowerSeries.0.1", **over):
    fields = dict(focus=AREA, slug=slug, fp="ab12cd34ef56", fp_rule=1, roadmap_commit=ROADMAP_COMMIT,
                  revision=R, mathlib=MATHLIB, verdict="rejects", auditor=AUDITOR,
                  at="2026-12-06T10:00:00Z", reason=REASON,
                  evidence=[{"kind": "credit", "ref": CREDIT}],
                  declarations=[{"name": "PowerSeries.Restricted.algebra", "in": "TauCeti"}])
    fields.update(over)
    fields.setdefault("independent", True if fields["evidence"] else None)
    reason = fields.pop("reason")
    return assessments.make_record(reason=reason, **fields), reason


def credit_fact(slug="PowerSeries.0.1", author=WRITER, **over):
    fact = {"on_chain": True, "kind": "credit", "focus": AREA, "id": slug, "fp": "ab12cd34ef56",
            "fp_rule": 1, "author": author}
    fact.update(over)
    return fact


def target(slug="PowerSeries.0.1", focus=AREA, fp="ab12cd34ef56", fp_rule=1, partial=False):
    return {"focus": focus, "id": slug, "fp": fp, "fp_rule": fp_rule, "roadmap_sha": ROADMAP_COMMIT,
            "partial": partial}


def marker_fact(author=WRITER, markers=None):
    return {"author": author, "markers": [target()] if markers is None else markers}


OLD = assessments.render_file(AREA, [entry("PowerSeries.0.9")])


def call(new=None, old=OLD, pr=None, changed=None, tree=None, area_exists=True, old_path=PATH,
         revision=-1, roadmap_commits=-1, evidence=-1):
    if new is None:
        new = (old if old is not None else assessments.new_file(AREA)) + assessments.render_record(*entry())
    return assess_gate.decide(
        pr=pr or make_pr(),
        changed_files=changed if changed is not None else [{"filename": PATH, "status": "modified"}],
        tree_entries=tree if tree is not None else [{"path": PATH, "mode": "100644", "type": "blob"}],
        old_text=old,
        new_bytes=new.encode() if isinstance(new, str) else new,
        base_repo=REPO,
        main_sha=MAIN,
        area_exists=area_exists,
        old_path=old_path if old is not None else None,
        revision={"sha": R, "ref": "docgen", "reachable": True, "mathlib": MATHLIB} if revision == -1 else revision,
        roadmap_commits={ROADMAP_COMMIT: True} if roadmap_commits == -1 else roadmap_commits,
        evidence={f"credit:{CREDIT}": credit_fact()} if evidence == -1 else evidence,
    )


def test_allows_an_appended_record():
    result = call()
    assert result["path"] == PATH and result["parent"] == "TauCetiRoadmap" and len(result["records"]) == 1
    new = OLD + assessments.render_record(*entry())
    assert result["blob"] == git_blob_sha(new.encode())


def test_allows_a_first_file():
    assert call(old=None, changed=[{"filename": PATH, "status": "added"}])["records"]


def test_allows_an_archived_roadmap():
    path = f"Completed/{AREA}/ASSESSMENTS.md"
    result = call(changed=[{"filename": path, "status": "modified"}],
                  tree=[{"path": path, "mode": "100644", "type": "blob"}], old_path=path)
    assert result["path"] == path and result["parent"] == "Completed" and result["records"]
    first = call(old=None, changed=[{"filename": path, "status": "added"}],
                 tree=[{"path": path, "mode": "100644", "type": "blob"}])
    assert first["parent"] == "Completed"


def test_allows_a_record_at_an_unchanged_revision():
    """Two records at the same R, landing one after the other: no new revision is needed, there is
    no interval, and no prose log has to advance."""
    first = assessments.render_file(AREA, [entry()])
    second = first + assessments.render_record(*entry(verdict="incomplete", evidence=[], at="2026-12-06T10:05:00Z"))
    assert call(old=first, new=second)["records"]


def test_refuses_the_wrong_path():
    for path in (f"TauCetiRoadmap/{AREA}/STATUS.md", f"TauCetiRoadmap/{AREA}/assessments.md",
                 f"TauCetiRoadmap/{AREA}/sub/ASSESSMENTS.md", "ASSESSMENTS.md"):
        refuses(lambda: call(changed=[{"filename": path, "status": "modified"}]), "not an assessments file")
    refuses(lambda: call(changed=[{"filename": f"TauCetiRoadmap/Other/ASSESSMENTS.md", "status": "modified"}]),
            "not in the PowerSeries directory")
    refuses(lambda: call(changed=[{"filename": PATH, "status": "modified"},
                                  {"filename": f"Completed/{AREA}/ASSESSMENTS.md", "status": "modified"}]),
            "exactly one file")
    refuses(lambda: call(changed=[]), "exactly one file")
    refuses(lambda: call(changed=[{"filename": PATH, "status": "renamed", "previous_filename": "x"}]), "status")
    refuses(lambda: call(changed=[{"filename": PATH, "status": "removed"}]), "status")


def test_refuses_a_rewrite_instead_of_an_append():
    rewritten = assessments.render_file(AREA, [entry("PowerSeries.0.8"), entry()])
    refuses(lambda: call(new=rewritten), "only ever appended")
    refuses(lambda: call(new=OLD), "adds no record")


def test_refuses_a_symlink_or_other_mode():
    for mode, kind in (("120000", "blob"), ("100755", "blob"), ("160000", "commit")):
        refuses(lambda: call(tree=[{"path": PATH, "mode": mode, "type": kind}]))
    refuses(lambda: call(tree=[]), "no tree entry")


def test_refuses_a_revision_not_reachable_from_docgen():
    refuses(lambda: call(revision={"sha": R, "ref": "docgen", "reachable": False, "mathlib": MATHLIB}),
            "not a commit reachable")
    refuses(lambda: call(revision={"sha": R, "ref": "docgen", "mathlib": MATHLIB}), "not a commit reachable")
    refuses(lambda: call(revision=None), "was not checked")
    refuses(lambda: call(revision={"sha": OTHER_R, "reachable": True, "mathlib": MATHLIB}), "was not checked")


def test_refuses_a_mathlib_pin_that_is_not_the_revisions():
    refuses(lambda: call(revision={"sha": R, "reachable": True, "mathlib": "1" * 40}), "pins 1111111")
    refuses(lambda: call(revision={"sha": R, "reachable": True, "mathlib": None}), "could not be read")


def test_refuses_records_at_another_revision_than_the_branch():
    refuses(lambda: call(new=OLD + assessments.render_record(*entry(revision=OTHER_R))),
            "branch names revision")
    two = OLD + assessments.render_record(*entry()) + assessments.render_record(*entry(revision=OTHER_R))
    refuses(lambda: call(new=two), "one update judges one")


def test_refuses_an_unknown_key():
    rec, reason = entry()
    forged = dict(rec, weight=1)
    forged["id"] = assessments.record_id(forged, reason)
    chunk = (f"\n<!--tauceti-assessment:v1 {assessments.canonical_json(forged)}-->\n"
             f"## `PowerSeries.0.1` at `{R[:7]}`: evidence rejected\n\n{reason}\n")
    refuses(lambda: call(new=OLD + chunk), "unknown field(s): weight")


def test_refuses_a_duplicate_record():
    refuses(lambda: call(new=OLD + assessments.render_record(*entry("PowerSeries.0.9"))), "more than once")


def test_refuses_too_many_records():
    many = "".join(assessments.render_record(*entry(f"PowerSeries.1.{n}"))
                   for n in range(assess_gate.MAX_RECORDS + 1))
    refuses(lambda: call(new=OLD + many), "at most 20")
    exactly = "".join(assessments.render_record(*entry(f"PowerSeries.1.{n}", verdict="incomplete", evidence=[]))
                      for n in range(assess_gate.MAX_RECORDS))
    assert len(call(new=OLD + exactly, evidence={})["records"]) == assess_gate.MAX_RECORDS


def test_allows_every_verdict():
    """All four verdicts land with no further condition; the last two with or without evidence."""
    marker = [{"kind": "marker", "ref": "4242"}]
    facts = {"marker:4242": marker_fact()}
    for verdict in assessments.VERDICTS:
        assert call(new=OLD + assessments.render_record(*entry(verdict=verdict, evidence=marker)),
                    evidence=facts)["records"], verdict
        if verdict not in assessments.NEEDS_EVIDENCE:
            assert call(new=OLD + assessments.render_record(*entry(verdict=verdict, evidence=[])),
                        evidence={})["records"], verdict


FORGEJO_PR = "forgejo:https://git.taucetiproject.org/taucetiproject/tauceti@1#7"


def test_a_marker_on_a_forgejo_queue_pull_request_is_evidence():
    """A pull request the Forgejo queue landed is cited by its qualified key; its author is compared
    with the auditor like a GitHub one (case-insensitively), since Forgejo accounts sign in with GitHub."""
    evidence = [{"kind": "marker", "ref": FORGEJO_PR}]
    new = OLD + assessments.render_record(*entry(verdict="confirms", evidence=evidence))
    result = call(new=new, evidence={f"marker:{FORGEJO_PR}": marker_fact()})
    assert [m["ref"] for m in result["markers"]] == [FORGEJO_PR]
    refuses(lambda: call(new=new, evidence={f"marker:{FORGEJO_PR}": marker_fact(markers=[])}),
            "https://git.taucetiproject.org/taucetiproject/tauceti/pulls/7 carries no target marker")
    for own in (AUDITOR, AUDITOR.upper()):
        refuses(lambda: call(new=new, evidence={f"marker:{FORGEJO_PR}": marker_fact(author=own)}),
                f"wrote evidence marker:{FORGEJO_PR}")
    refuses(lambda: call(new=new, evidence={f"marker:{FORGEJO_PR}": marker_fact(author=None)}),
            f"the author of evidence marker:{FORGEJO_PR} could not be read")
    not_independent = OLD + assessments.render_record(*entry(verdict="confirms", evidence=evidence,
                                                             independent=False))
    for author in (AUDITOR.upper(), None):
        assert call(new=not_independent, evidence={f"marker:{FORGEJO_PR}": marker_fact(author=author)})["records"]
    refuses(lambda: call(new=not_independent, evidence={f"marker:{FORGEJO_PR}": marker_fact()}),
            "says independent: false")


def test_a_marker_outside_the_commit_sources_is_refused():
    """Only the content repository and the repositories that land on its mainline can be cited."""
    for ref in ("forgejo:https://git.taucetiproject.org/taucetiproject/tauceti@2#7",
                "forgejo:https://elsewhere.example/taucetiproject/tauceti@1#7"):
        new = OLD + assessments.render_record(*entry(evidence=[{"kind": "marker", "ref": ref}]))
        refuses(lambda: call(new=new, evidence={f"marker:{ref}": marker_fact()}),
                "outside the content repository")


def test_records_whether_the_auditor_wrote_the_evidence():
    """An auditor may judge its own evidence; `independent` says so, and is checked, not trusted."""
    own = {f"credit:{CREDIT}": credit_fact(author=AUDITOR.upper())}
    unread = {f"credit:{CREDIT}": credit_fact(author=None)}
    assert call(new=OLD + assessments.render_record(*entry(independent=False)), evidence=own)["records"]
    assert call(new=OLD + assessments.render_record(*entry(independent=False)), evidence=unread)["records"]
    refuses(lambda: call(evidence=own), "says independent: true, but audit-account wrote evidence credit:")
    refuses(lambda: call(evidence=unread), "says independent: true, but the author of evidence")
    refuses(lambda: call(new=OLD + assessments.render_record(*entry(independent=False))),
            "says independent: false")

    both = [{"kind": "credit", "ref": CREDIT}, {"kind": "marker", "ref": "4242"}]
    facts = {f"credit:{CREDIT}": credit_fact(), "marker:4242": marker_fact(author=AUDITOR)}
    refuses(lambda: call(new=OLD + assessments.render_record(*entry(evidence=both)), evidence=facts),
            "wrote evidence marker:4242")
    assert call(new=OLD + assessments.render_record(*entry(evidence=both, independent=False)),
                evidence=facts)["records"]
    facts["marker:4242"] = marker_fact()
    assert call(new=OLD + assessments.render_record(*entry(evidence=both)), evidence=facts)["records"]


def test_refuses_an_auditor_who_did_not_open_the_pull_request():
    refuses(lambda: call(pr=make_pr(user={"login": WRITER})), "was opened by")
    refuses(lambda: call(pr=make_pr(user={})), "no author")


def test_refuses_evidence_it_cannot_check():
    refuses(lambda: call(evidence={}), "was not found")
    refuses(lambda: call(evidence={f"credit:{CREDIT}": credit_fact(on_chain=False)}),
            "not on any credit chain of PowerSeries/PowerSeries.0.1")
    refuses(lambda: call(evidence={f"credit:{CREDIT}": credit_fact(on_chain=False, fp="0" * 12)}),
            "not on any credit chain")
    refuses(lambda: call(evidence={f"credit:{CREDIT}": credit_fact(kind="confirmation")}), "not a credit")
    marker = OLD + assessments.render_record(*entry(evidence=[{"kind": "marker", "ref": "4242"}]))
    refuses(lambda: call(new=marker, evidence={"marker:4242": None}), "was not found")


def test_credit_evidence_matches_on_section_identity():
    """A credit recorded at an earlier text of the section backs a record about its current text; a
    credit of another section does not, even at the record's fingerprint."""
    for fact in (credit_fact(fp="0123456789ab"), credit_fact(fp="0123456789ab", fp_rule=2),
                 credit_fact(fp=None, fp_rule=None)):
        assert call(evidence={f"credit:{CREDIT}": fact})["records"], fact
    for fact in (credit_fact("PowerSeries.0.2"), credit_fact(focus="Functors"),
                 credit_fact("PowerSeries.0.2", fp="0123456789ab"), credit_fact(focus=None, id=None)):
        refuses(lambda: call(evidence={f"credit:{CREDIT}": fact}),
                "is not a credit of the section the record judges")


def test_marker_evidence_must_mark_the_records_section():
    """The cited pull request must carry a target marker naming the record's section; neither a PR
    with no marker nor one marking another section is evidence about it."""
    new = OLD + assessments.render_record(*entry(verdict="confirms", evidence=[{"kind": "marker", "ref": "7"}]))
    for markers in ([], [target("Functors.F1.1", focus="Functors")], [target("PowerSeries.0.2")],
                    [target(focus="Functors")]):
        refuses(lambda: call(new=new, evidence={"marker:7": marker_fact(markers=markers)}),
                "#7 carries no target marker for PowerSeries/PowerSeries.0.1")
    refuses(lambda: call(new=new, evidence={"marker:7": {"author": WRITER}}), "carries no target marker")
    refuses(lambda: call(new=new, evidence={"marker:7": {"author": WRITER, "markers": "x"}}),
            "carries no target marker")


def test_marker_evidence_matches_on_section_identity_alone():
    """An older fingerprint, an unknown authoring basis and a partial marker all back a verdict, and
    the gate reports what it matched."""
    new = OLD + assessments.render_record(*entry(verdict="confirms", evidence=[{"kind": "marker", "ref": "7"}]))
    old_fp = target(fp="0123456789ab", partial=True)
    unknown = dict(target(), fp=None, fp_rule=None, roadmap_sha=None)
    for markers in ([old_fp], [unknown], [target("Functors.F1.1", focus="Functors"), old_fp, target()]):
        result = call(new=new, evidence={"marker:7": marker_fact(markers=markers)})
        [m] = result["markers"]
        assert m["ref"] == "7" and m["record_fp"] == "ab12cd34ef56", m
        assert m["markers"] == [{k: x[k] for k in ("fp", "fp_rule", "partial")} for x in markers
                                if x["id"] == "PowerSeries.0.1"], m
    assert call()["markers"] == []


def test_refuses_a_reserved_marker_in_the_reason():
    rec, reason = entry()
    bad_reason = reason + " <!--tauceti-progress:v1 {}-->"
    body = {k: v for k, v in rec.items() if k != "id"}
    forged = dict(body, id=assessments.record_id(body, bad_reason))
    chunk = (f"\n<!--tauceti-assessment:v1 {assessments.canonical_json(forged)}-->\n"
             f"## `PowerSeries.0.1` at `{R[:7]}`: evidence rejected\n\n{bad_reason}\n")
    refuses(lambda: call(new=OLD + chunk), "reserved marker")


def test_refuses_on_provenance_and_area():
    refuses(lambda: call(pr=make_pr(state="closed")), "not open")
    refuses(lambda: call(pr=make_pr(draft=True)), "draft")
    refuses(lambda: call(pr=make_pr(base={"ref": "dev", "repo": {"full_name": REPO}})), "base branch")
    refuses(lambda: call(pr=make_pr(head={"ref": f"progress/{R[:7]}-{R[:7]}/{AREA}", "sha": HEAD})),
            "not an assessment branch")
    refuses(lambda: call(area_exists=False), "not a roadmap")
    refuses(lambda: call(old_path=f"Completed/{AREA}/ASSESSMENTS.md"), "was read from")
    refuses(lambda: call(roadmap_commits={ROADMAP_COMMIT: False}), "base branch's history")
    refuses(lambda: call(new=b"\xff\xfe"), "UTF-8")


def test_main_reads_a_bundle_and_reports():
    new = OLD + assessments.render_record(*entry())
    bundle = {"pr": make_pr(), "changed_files": [{"filename": PATH, "status": "modified"}],
              "tree_entries": [{"path": PATH, "mode": "100644", "type": "blob"}],
              "old_text": OLD, "old_path": PATH, "new_text": new, "base_repo": REPO, "main_sha": MAIN,
              "area_exists": True, "revision": {"sha": R, "reachable": True, "mathlib": MATHLIB},
              "roadmap_commits": {ROADMAP_COMMIT: True}, "evidence": {f"credit:{CREDIT}": credit_fact()}}
    for over, rc, prefix in (({}, 0, "ALLOWED: "), ({"evidence": {}}, assess_gate.EX_REFUSED, "REFUSED: ")):
        with tempfile.TemporaryDirectory() as tmp:
            bundle_path, result_path = pathlib.Path(tmp, "bundle.json"), pathlib.Path(tmp, "result.json")
            bundle_path.write_text(json.dumps(dict(bundle, **over)))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                got = assess_gate.main(["--bundle", str(bundle_path), "--result", str(result_path)])
            assert got == rc and out.getvalue().startswith(prefix), (got, out.getvalue())
            if rc == 0:
                result = json.loads(result_path.read_text())
                assert result == {"area": AREA, "parent": "TauCetiRoadmap", "path": PATH, "head_sha": HEAD,
                                  "main_sha": MAIN, "blob": git_blob_sha(new.encode())}
            else:
                assert not result_path.exists()
    # Each marker matched is reported with its fingerprint, which may be older than the record's.
    rec = entry(verdict="confirms", evidence=[{"kind": "marker", "ref": "7"}])
    marked = dict(bundle, new_text=OLD + assessments.render_record(*rec),
                  evidence={"marker:7": marker_fact(markers=[target(fp="0123456789ab", partial=True),
                                                             dict(target(), fp=None)])})
    with tempfile.TemporaryDirectory() as tmp:
        bundle_path = pathlib.Path(tmp, "bundle.json")
        bundle_path.write_text(json.dumps(marked))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert assess_gate.main(["--bundle", str(bundle_path)]) == 0
    assert out.getvalue().split("\n")[1] == (f"  record {rec[0]['id'][:12]} at fp ab12cd34ef56: #7 marks the "
                                             "section at fp 0123456789ab (partial), fp unknown"), out.getvalue()


# ----- the collector, against canned API answers ------------------------------------------------

_spec = importlib.util.spec_from_file_location("collect_assess", ROOT / ".github" / "scripts" / "collect_assess.py")
collect_assess = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(collect_assess)
collect = collect_assess.collect


@contextlib.contextmanager
def fake_api(responses, statuses, files_at=None):
    """`gh_api` from `responses` (a missing path is a 404), `compare_status` from `statuses`."""
    saved = (collect.gh_api, collect.gh_api_paged, collect.compare_status, collect.file_at, collect.rev_parse)

    def gh_api(path):
        if path not in responses:
            raise collect.CollectError(f"gh api {path} failed: HTTP 404: Not Found")
        if isinstance(responses[path], BaseException):
            raise responses[path]
        return responses[path]

    def gh_api_paged(path):
        if "/git/matching-refs/" in path and path not in responses:
            return []
        return gh_api(path)

    collect.gh_api = gh_api
    collect.gh_api_paged = gh_api_paged
    collect.compare_status = lambda repo, base, head: statuses.get((repo, base, head))
    collect.file_at = lambda repo, ref, path: (files_at or {}).get((repo, ref, path))
    collect.rev_parse = lambda repo, ref: "7" * 40
    try:
        yield
    finally:
        (collect.gh_api, collect.gh_api_paged, collect.compare_status, collect.file_at,
         collect.rev_parse) = saved


CLAIMS = "ExampleOrg/claims"
CODE = "ExampleOrg/Library"
CHAINS = f"repos/{CLAIMS}/git/matching-refs/tauceti-credits/v1/{AREA}/PowerSeries.0.1/"
TIP = "8" * 40
OLD_TIP = "6" * 40


def chain(fp="ab12cd34ef56", tip=TIP, slug="PowerSeries.0.1", rule=1):
    return {"ref": f"refs/tauceti-credits/v1/{AREA}/{slug}/{rule}/{fp}", "object": {"sha": tip}}


def test_collector_reads_credit_authors_only_from_the_credit_chain():
    message = json.dumps({"kind": "credit", "focus": AREA, "id": "PowerSeries.0.1", "fp": "ab12cd34ef56",
                          "fp_rule": 1, "author": WRITER})
    responses = {CHAINS: [chain()], f"repos/{CLAIMS}/git/commits/{CREDIT}": {"message": message}}
    rec = entry()[0]
    with fake_api(responses, {(CLAIMS, CREDIT, TIP): "ahead"}):
        assert collect_assess.credit_fact(rec, CREDIT, CLAIMS) == credit_fact()
    with fake_api(responses, {(CLAIMS, CREDIT, TIP): "diverged"}):
        assert collect_assess.credit_fact(rec, CREDIT, CLAIMS) == {"on_chain": False}
    with fake_api({}, {}):
        assert collect_assess.credit_fact(rec, CREDIT, CLAIMS) == {"on_chain": False}
    with fake_api({CHAINS: collect.CollectError("gh api failed: HTTP 502")}, {}):
        try:
            collect_assess.credit_fact(rec, CREDIT, CLAIMS)
        except collect.CollectError:
            pass
        else:
            raise AssertionError("a failed read must crash, not read as an absent credit")


def test_collector_finds_a_credit_on_an_earlier_chain_of_the_section():
    """Every chain of the section is a candidate, the record's own first; a ref of another section
    or of a deeper path under the prefix is not one."""
    message = json.dumps({"kind": "credit", "focus": AREA, "id": "PowerSeries.0.1", "fp": "0123456789ab",
                          "fp_rule": 1, "author": WRITER})
    rows = [chain("0123456789ab", OLD_TIP), chain(), chain("ab12cd34ef56", "5" * 40, "PowerSeries.0.10"),
            dict(chain(tip="4" * 40), ref=chain()["ref"] + "/x")]
    rec = entry()[0]
    with fake_api({CHAINS: rows}, {}):
        assert collect_assess.section_chains(rec, CLAIMS) == [TIP, OLD_TIP]
    responses = {CHAINS: rows, f"repos/{CLAIMS}/git/commits/{CREDIT}": {"message": message}}
    with fake_api(responses, {(CLAIMS, CREDIT, OLD_TIP): "ahead"}):
        assert collect_assess.credit_fact(rec, CREDIT, CLAIMS) == credit_fact(fp="0123456789ab")
    # On no chain of the section: the chains of PowerSeries.0.10 and the deeper ref are not asked.
    with fake_api(responses, {(CLAIMS, CREDIT, "5" * 40): "ahead", (CLAIMS, CREDIT, "4" * 40): "ahead"}):
        assert collect_assess.credit_fact(rec, CREDIT, CLAIMS) == {"on_chain": False}


def test_collector_resolves_revision_pin_and_markers():
    manifest = json.dumps({"packages": [{"name": "batteries", "rev": "1" * 40},
                                        {"name": "mathlib", "rev": MATHLIB}]})
    marker = entry(evidence=[{"kind": "marker", "ref": "4242"}])
    added = [entry(), marker]
    responses = {CHAINS: [chain()],
                 f"repos/{CLAIMS}/git/commits/{CREDIT}": {"message": json.dumps({"kind": "credit", "author": WRITER})},
                 f"repos/{CODE}/pulls/4242": {"user": {"login": WRITER}, "body": "Fix a CI typo"}}
    statuses = {(CODE, R, "7" * 40): "ahead", (REPO, ROADMAP_COMMIT, MAIN): "identical",
                (CLAIMS, CREDIT, TIP): "identical"}
    with fake_api(responses, statuses, {(CODE, R, "lake-manifest.json"): manifest}):
        revision, commits, evidence = collect_assess.facts_for(added, REPO, MAIN, CLAIMS, CODE)
    assert revision == {"sha": R, "ref": "docgen", "ref_sha": "7" * 40, "reachable": True, "mathlib": MATHLIB}
    assert commits == {ROADMAP_COMMIT: True}
    assert evidence["marker:4242"] == {"author": WRITER, "markers": []}
    assert evidence[f"credit:{CREDIT}"]["author"] == WRITER
    with fake_api({}, {}, {}):
        revision, commits, evidence = collect_assess.facts_for(added, REPO, MAIN, CLAIMS, CODE)
    assert revision["reachable"] is False and revision["mathlib"] is None
    assert commits == {ROADMAP_COMMIT: False} and evidence["marker:4242"] is None


def test_collector_reads_the_target_markers_of_a_cited_pull_request():
    full = ('<!--tauceti-target:v1 {"focus":"PowerSeries","id":"PowerSeries.0.1","fp":"ab12cd34ef56",'
            f'"fp_rule":1,"roadmap_sha":"{ROADMAP_COMMIT}"}}-->')
    body = "\n".join([
        "Closes the section.", full,
        '<!--tauceti-target:v1 {"focus":"PowerSeries","id":"PowerSeries.0.2","partial":true}-->',
        '<!--tauceti-target:v1 {"focus":"PowerSeries","id":"PowerSeries.0.3","fp":7,"fp_rule":true}-->',
        '<!--tauceti-target:v1 {"focus":"PowerSeries"}-->',
        '<!--tauceti-target:v1 {"focus":"PowerSeries","id":""}-->',
        '<!--tauceti-target:v1 {"focus":"PowerSeries","id":"x","fp_rule":NaN}-->',
        '<!--tauceti-target:v1 {not json}-->',
    ])
    with fake_api({f"repos/{CODE}/pulls/7": {"user": {"login": WRITER}, "body": body}}, {}):
        fact = collect_assess.marker_fact(7, CODE)
    assert fact == {"author": WRITER, "markers": [
        target(),
        {"focus": AREA, "id": "PowerSeries.0.2", "fp": None, "fp_rule": None, "roadmap_sha": None, "partial": True},
        {"focus": AREA, "id": "PowerSeries.0.3", "fp": None, "fp_rule": None, "roadmap_sha": None, "partial": False},
    ]}, fact
    with fake_api({f"repos/{CODE}/pulls/7": {"user": {"login": WRITER}, "body": None}}, {}):
        assert collect_assess.marker_fact(7, CODE) == {"author": WRITER, "markers": []}
    with fake_api({}, {}):
        assert collect_assess.marker_fact(7, CODE) is None


@contextlib.contextmanager
def fake_forgejo(repos, pulls):
    """`tauceti_tools.forge.Forgejo` answering from `repos` (name -> id) and `pulls` ((name, n) -> row);
    anything else is a 404. Records the origins it was built for."""
    from tauceti_tools import forge

    built = []

    class Fake:
        def __init__(self, origin, **kwargs):
            built.append(origin.url)

        def repository(self, ref):
            if ref.name.lower() not in repos:
                raise forge.ForgeError("Forgejo GET returned HTTP 404", status=404)
            return {"id": repos[ref.name.lower()], "full_name": ref.name}

        def pull(self, ref, number):
            row = pulls.get((ref.name.lower(), number))
            if row is None:
                raise forge.ForgeError("Forgejo GET returned HTTP 404", status=404)
            if isinstance(row, BaseException):
                raise row
            return row

    saved, forge.Forgejo = forge.Forgejo, Fake
    try:
        yield built
    finally:
        forge.Forgejo = saved


def test_collector_reads_a_forgejo_marker_from_its_commit_source_only():
    body = '<!--tauceti-target:v1 {"focus":"PowerSeries","id":"PowerSeries.0.1"}-->'
    row = {"number": 7, "user": {"login": WRITER}, "body": body}
    pulls = {("taucetiproject/tauceti", 7): row}
    with fake_api({}, {}), fake_forgejo({"taucetiproject/tauceti": 1}, pulls) as built:
        fact = collect_assess.marker_fact(FORGEJO_PR, CODE)
        assert fact["author"] == WRITER and [m["id"] for m in fact["markers"]] == ["PowerSeries.0.1"]
        assert built == ["https://git.taucetiproject.org"]
        assert collect_assess.marker_fact(FORGEJO_PR.replace("#7", "#8"), CODE) is None
        # Another host, or the same name under another native ID, is never read.
        assert collect_assess.marker_fact(FORGEJO_PR.replace("@1", "@2"), CODE) is None
        assert collect_assess.marker_fact(
            "forgejo:https://elsewhere.example/taucetiproject/tauceti@1#7", CODE) is None
        assert built == ["https://git.taucetiproject.org"] * 2
    with fake_api({}, {}), fake_forgejo({"taucetiproject/tauceti": 9}, pulls):
        assert collect_assess.marker_fact(FORGEJO_PR, CODE) is None
    from tauceti_tools.forge import ForgeError
    broken = {("taucetiproject/tauceti", 7): ForgeError("Forgejo GET returned HTTP 502", status=502)}
    with fake_api({}, {}), fake_forgejo({"taucetiproject/tauceti": 1}, broken):
        try:
            collect_assess.marker_fact(FORGEJO_PR, CODE)
        except collect_assess.CollectError as exc:
            assert "HTTP 502" in str(exc)
        else:
            raise AssertionError("a failed read must not read as an absent pull request")


# ----- the workflows ----------------------------------------------------------------------------


def test_workflows_are_pinned_and_their_scripts_parse():
    import re
    import subprocess

    for path in (ROOT / ".github/workflows/assess-merge.yml", ROOT / "roadmap-workflows/assess-merge.yml"):
        lines = path.read_text(encoding="utf-8").split("\n")
        for line in lines:
            m = re.search(r"uses: (\S+)", line)
            if m and "@" in m.group(1):
                ref = m.group(1).rsplit("@", 1)[1]
                assert re.fullmatch(r"[0-9a-f]{40}|REPLACE_WITH_FULL_SHA", ref), line
        for i, line in enumerate(lines):
            if line.strip() != "run: |":
                continue
            indent = len(line) - len(line.lstrip()) + 2
            body = []
            for nxt in lines[i + 1:]:
                if nxt.strip() and len(nxt) - len(nxt.lstrip()) < indent:
                    break
                body.append(nxt[indent:])
            script = re.sub(r"\$\{\{[^}]*\}\}", "X", "\n".join(body))
            proc = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
            assert proc.returncode == 0, f"{path.name}:{i + 1}: {proc.stderr}"


for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        check(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    sys.exit(1)
print("all tests passed")
