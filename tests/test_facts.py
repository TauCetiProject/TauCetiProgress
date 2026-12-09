"""Tests for the factual spine.

Declaration names, kinds, links, docstrings and source positions come from doc-gen4; git blame
decides what belongs to the window. Neither requires understanding Lean, which is the point -- an
earlier version tried to derive names by tracking `namespace`/`section`/`end` in Python and got them
subtly wrong, which is the worst outcome for something whose output becomes a link.

The documentation is a real `Docs` reader over a facts bundle built here, served by a stub
transport, so the tests are hermetic.
"""

import gzip
import json
import os
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

os.environ["TAUCETI_FACTS_CACHE"] = tempfile.mkdtemp(prefix="tauceti-facts-test-")

from progress import cli, facts, window  # noqa: E402
from progress.docs import ArtifactError, Docs, ReplanRequired  # noqa: E402
from progress.facts import FactsError  # noqa: E402

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failures.append(name)
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@e",
    "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@e",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


def commit(tmp, subject, files):
    for rel, text in files.items():
        p = pathlib.Path(tmp) / rel
        if text is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
    subprocess.run(["git", "-C", tmp, "add", "-A"], check=True, capture_output=True, env=ENV)
    subprocess.run(["git", "-C", tmp, "commit", "-q", "-m", subject],
                   check=True, capture_output=True, env=ENV)
    return window.git(["rev-parse", "HEAD"], tmp).strip()


BASE = "https://docs.example/docs"
ALPHA_DOC = "**Alpha's theorem.** It states alpha. And more besides."
BETA_DOC = "**Beta's theorem.** It states beta."


def bundle_docs(source_commit, modules):
    """A real reader over a bundle documenting `modules`: `{path: {name: (kind, start, end, doc)}}`."""
    data = {"schema_version": 1, "source_commit": source_commit,
            "provenance": {"toolchain": "leanprover/lean4:v4.0.0", "doc_gen": "test"},
            "modules": {path: {name: {"kind": kind, "file": path, "start": start, "end": end, "doc": doc,
                                      "url": f"{BASE}/{path[:-5]}.html#{name}"}
                               for name, (kind, start, end, doc) in decls.items()}
                        for path, decls in modules.items()}}
    raw = gzip.compress(json.dumps(data).encode())
    return Docs(base=BASE, opener=lambda url: raw)


ALPHA = """namespace TauCeti
/-- **Alpha's theorem.** It states alpha. And more besides. -/
theorem alpha : True := trivial
end TauCeti
"""

ALPHA_AND_BETA = """namespace TauCeti
/-- **Alpha's theorem.** It states alpha. And more besides. -/
theorem alpha : True := trivial

/-- **Beta's theorem.** It states beta. -/
theorem beta : True := trivial
end TauCeti
"""


def repo_with_two_prs(tmp):
    """Root, then a PR adding `alpha`, then a PR adding `beta` to the same file."""
    subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
    root = commit(tmp, "init", {"README.md": "x"})
    first = commit(tmp, "feat: alpha (#101)", {"TauCeti/A.lean": ALPHA})
    second = commit(tmp, "feat: beta (#102)", {"TauCeti/A.lean": ALPHA_AND_BETA})
    return root, first, second


# `alpha` occupies lines 2-3 in both versions; `beta` occupies lines 5-6 of the second.
def docs_for(commit_sha, with_beta=True, extra=None):
    decls = {"TauCeti.alpha": ("theorem", 2, 3, ALPHA_DOC)}
    if with_beta:
        decls["TauCeti.beta"] = ("theorem", 5, 6, BETA_DOC)
    return bundle_docs(commit_sha, {"TauCeti/A.lean": decls, **(extra or {})})


def refused(error, fn, *needles):
    try:
        fn()
    except error as exc:
        for needle in needles:
            assert needle in str(exc), str(exc)
        return exc
    raise AssertionError(f"expected {error.__name__}, not a report")


def test_names_kinds_and_urls_come_from_the_documentation():
    """Nothing is derived from the source text: the qualified name, the kind and the link are all
    what doc-gen4 published."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        got = facts.collect(tmp, root, second, docs=docs_for(second))
        by = {d["name"]: d for d in got["declarations"]}
        assert set(by) == {"TauCeti.alpha", "TauCeti.beta"}, sorted(by)
        assert by["TauCeti.alpha"]["kind"] == "theorem"
        assert by["TauCeti.alpha"]["url"] == "https://docs.example/docs/TauCeti/A.html#TauCeti.alpha"


def test_blame_attributes_each_declaration_to_its_pull_request():
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        got = facts.collect(tmp, root, second, docs=docs_for(second))
        by = {d["name"]: d for d in got["declarations"]}
        assert by["TauCeti.alpha"]["pr"] == 101, by["TauCeti.alpha"]
        assert by["TauCeti.beta"]["pr"] == 102, by["TauCeti.beta"]


def test_declarations_predating_the_window_are_not_reported():
    """`alpha` was written before this window opens, so it is real but not news."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        got = facts.collect(tmp, first, second, docs=docs_for(second))
        names = {d["name"] for d in got["declarations"]}
        assert names == {"TauCeti.beta"}, sorted(names)


def repo_with_a_citation_only_pr(tmp):
    """Like `repo_with_two_prs`, but `alpha` lands with its PR named only by `Source-PR`."""
    subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
    root = commit(tmp, "init", {"README.md": "x"})
    first = commit(tmp, "feat: alpha\n\nSource-PR: TauCetiProject/TauCeti#101\n", {"TauCeti/A.lean": ALPHA})
    second = commit(tmp, "feat: beta (#102)", {"TauCeti/A.lean": ALPHA_AND_BETA})
    return root, first, second


def test_a_carried_pr_is_attributed_though_it_landed_before_the_window():
    """`alpha` landed at `first`, the window's start; the plan carries #101 by its commit."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_a_citation_only_pr(tmp)
        got = facts.collect(tmp, first, second, pr_numbers=[102, 101], carried={first: 101},
                            docs=docs_for(second))
        by = {d["name"]: d["pr"] for d in got["declarations"]}
        assert by == {"TauCeti.alpha": 101, "TauCeti.beta": 102}, by
        assert {p["number"]: p["carried"] for p in got["prs"]} == {101: True, 102: False}, got["prs"]
        assert facts.required_modules(tmp, first, second, [101], carried={first: 101}) == ["TauCeti/A.lean"]


def test_a_carried_pr_keeps_its_change_when_it_landed_again_empty():
    """The repeated landing from review: `alpha` by citation, then an empty replay of #101.

    The cursor is at the replay, or before it so that the replay is in the window.
    """
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        commit(tmp, "init", {"README.md": "x"})
        cited = "\n\nSource-PR: TauCetiProject/TauCeti#101\n"
        first = commit(tmp, "feat: alpha" + cited, {"TauCeti/A.lean": ALPHA})
        subprocess.run(["git", "-C", tmp, "commit", "-q", "--allow-empty", "-m", "feat: alpha again" + cited],
                       check=True, capture_output=True, env=ENV)
        replay = window.git(["rev-parse", "HEAD"], tmp).strip()
        second = commit(tmp, "feat: beta (#102)", {"TauCeti/A.lean": ALPHA_AND_BETA})
        from progress import plan
        for cursor, behind in ((replay, [replay, first]), (first, [first])):
            carried = plan.PassedCitations(tmp, second).behind(cursor, {101: None}, set())
            assert carried == {101: behind}, carried
            got = facts.collect(tmp, cursor, second, pr_numbers=[102, 101], docs=docs_for(second),
                                carried={sha: n for n, shas in carried.items() for sha in shas})
            by = {d["name"]: d["pr"] for d in got["declarations"]}
            assert by == {"TauCeti.alpha": 101, "TauCeti.beta": 102}, by


def test_a_carried_commit_must_cite_its_pr_behind_the_window():
    def refused(tmp, from_sha, to_sha, prs, carried):
        try:
            facts.collect(tmp, from_sha, to_sha, pr_numbers=prs, carried=carried, docs=docs_for(to_sha))
        except ReplanRequired as exc:
            assert "carried" in str(exc), exc
        else:
            raise AssertionError(f"accepted {carried}")

    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        got = facts.collect(tmp, first, second, pr_numbers=[102, 101], carried={first: 101}, docs=docs_for(second))
        assert got is not None  # a numbered subject is carried too: its label may have come late
        refused(tmp, first, second, [102, 101], {first: 102})  # the commit cites another PR
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_a_citation_only_pr(tmp)
        refused(tmp, first, second, [102, 101], {first: 102})  # the commit cites another PR
        refused(tmp, first, second, [102], {first: 101})  # not one of the plan's PRs
        refused(tmp, root, second, [102, 101], {first: 101})  # inside the window, not behind it
        refused(tmp, first, second, [102, 101], {second: 101})  # ahead of the cursor


def test_a_carry_batch_with_nothing_attributable_gives_way_to_one_that_has():
    from progress import plan

    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        commit(tmp, "init", {"README.md": "x"})
        gone = commit(tmp, "feat: gone (#100)", {"TauCeti/G.lean": ALPHA.replace("alpha", "gamma")})
        alpha = commit(tmp, "feat: alpha (#101)", {"TauCeti/A.lean": ALPHA})
        cursor = commit(tmp, "chore: drop (#102)", {"TauCeti/G.lean": None})
        tip = commit(tmp, "docs: readme (#103)", {"README.md": "y"})
        batches = [{100: [gone]}, {101: [alpha]}]
        base = int(tip[:12], 16)

        def best(first):
            return {"from_sha": cursor, "fresh": [], "carried": batches[first], "prs": list(batches[first]),
                    "carry_turns": 2, "carry": lambda turn: batches[(first + turn - base) % 2]}

        refused(facts.EmptyWindow, lambda: facts.collect(
            tmp, cursor, tip, pr_numbers=[100], carried={gone: 100}, docs=docs_for(tip, with_beta=False)))
        for first in (0, 1):
            chosen = best(first)
            assert plan._reportable_carry(chosen, tmp, tip, docs_for(tip, with_beta=False), None, None)
            assert (chosen["prs"], chosen["carried"]) == ([101], {101: [alpha]}), (first, chosen["prs"])
        # With nothing attributable anywhere the roadmap is passed over and its choice left as it was.
        batches[1] = {100: [gone]}
        chosen = best(0)
        assert not plan._reportable_carry(chosen, tmp, tip, docs_for(tip, with_beta=False), None, None)
        assert chosen["prs"] == [100], chosen["prs"]
        # A single batch is inspected too: carried work can make a roadmap the choice with nothing in it.
        single = {**best(0), "carry_turns": 1}
        assert not plan._reportable_carry(single, tmp, tip, docs_for(tip, with_beta=False), None, None)
        fine = {"from_sha": cursor, "fresh": [], "carried": {101: [alpha]}, "prs": [101], "carry_turns": 1,
                "carry": lambda turn: {101: [alpha]}}
        assert plan._reportable_carry(fine, tmp, tip, docs_for(tip, with_beta=False), None, None)
        nothing_carried = {"from_sha": cursor, "fresh": [103], "carried": {}, "prs": [103], "carry_turns": 1,
                           "carry": None}
        assert plan._reportable_carry(nothing_carried, tmp, tip, docs_for(tip, with_beta=False), None, None)


def test_the_pr_filter_is_honoured():
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        got = facts.collect(tmp, root, second, pr_numbers=[101], docs=docs_for(second))
        names = {d["name"] for d in got["declarations"]}
        assert names == {"TauCeti.alpha"}, sorted(names)


def test_docstrings_come_from_the_documentation():
    """The first sentence of doc-gen4's docstring, which is what a report wants to quote."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        got = facts.collect(tmp, root, second, docs=docs_for(second))
        by = {d["name"]: d for d in got["declarations"]}
        assert by["TauCeti.alpha"]["doc"] == "**Alpha's theorem.** It states alpha.", by
        assert by["TauCeti.beta"]["doc"] == "**Beta's theorem.** It states beta."


def test_a_declaration_with_no_docstring_reports_none():
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        root = commit(tmp, "init", {"README.md": "x"})
        head = commit(tmp, "feat: bare (#7)", {"TauCeti/A.lean": "theorem bare : True := trivial\n"})
        docs = bundle_docs(head, {"TauCeti/A.lean": {"bare": ("theorem", 1, 1, "")}})
        got = facts.collect(tmp, root, head, docs=docs)
        assert got["declarations"][0]["doc"] == ""


def test_a_removed_module_needs_no_documentation():
    """A file touched in the window but removed before the documented commit is not documented.
    The rest of the window is still reported."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        commit(tmp, "feat: add B (#103)", {"TauCeti/B.lean": "theorem later : True := trivial\n"})
        fourth = commit(tmp, "remove B (#104)", {"TauCeti/B.lean": None})
        got = facts.collect(tmp, root, fourth, docs=docs_for(fourth, with_beta=False))
        names = {d["name"] for d in got["declarations"]}
        assert names == {"TauCeti.alpha"}, sorted(names)
        assert got["counts"]["files"] == 2, got["counts"]


def test_an_undocumented_module_refuses_a_partial_report():
    """A module present at the documented commit but absent from the bundle is incomplete
    documentation. A nonempty partial report must not advance past that module."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        third = commit(tmp, "feat: B (#103)", {"TauCeti/B.lean": "theorem later : True := trivial\n"})
        refused(ArtifactError, lambda: facts.collect(tmp, root, third, docs=docs_for(third)),
                "missing required modules", "TauCeti/B.lean")


def test_a_genuinely_empty_module_does_not_block_another_declaration():
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        third = commit(tmp, "feat: imports (#103)", {"TauCeti/B.lean": "import TauCeti.A\n"})
        got = facts.collect(tmp, root, third, docs=docs_for(third, extra={"TauCeti/B.lean": {}}))
        assert [d["name"] for d in got["declarations"]] == ["TauCeti.alpha", "TauCeti.beta"]
        assert got["counts"]["files"] == 2


def test_a_window_with_no_attributable_declarations_is_refused():
    """The backstop: whatever loses them, a window whose pull requests yield no declarations at all
    must not reach a writing model, which would announce that nothing happened."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        try:
            facts.collect(tmp, root, second, docs=bundle_docs(second, {"TauCeti/A.lean": {}}))
        except FactsError as exc:
            assert "2 pull request(s)" in str(exc), str(exc)
            assert "0 removed by the documented commit" in str(exc), str(exc)
        else:
            raise AssertionError("expected a refusal, not an empty window")


HEADER = "/-\nCopyright (c) 2026 The Tau Ceti contributors.\n-/\nmodule\n\n"


def facade_repo(tmp, before, after, extra=None):
    """`A` defines `alpha` (#1) beside a facade `F` with header `before`; then #3247 sets F's header
    to `after` and touches nothing else. Returns (start of window, end of window)."""
    subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
    commit(tmp, "init", {"README.md": "x"})
    start = commit(tmp, "feat: alpha (#1)", {
        "TauCeti/A.lean": HEADER + ALPHA, "TauCeti/F.lean": HEADER + before + "\n/-! # The facade -/\n",
        **(extra or {})})
    end = commit(tmp, "feat: export the endpoint (#3247)",
                 {"TauCeti/F.lean": HEADER + after + "\n/-! # The facade -/\n"})
    return start, end


def facade_docs(sha, extra=None):
    return bundle_docs(sha, {"TauCeti/A.lean": {"TauCeti.alpha": ("theorem", 7, 8, ALPHA_DOC)},
                             "TauCeti/F.lean": {}, **(extra or {})})


def export_rows(got):
    return {e["module"]: ({g["module"]: [d["name"] for d in g["declarations"]] for g in e["gained"]},
                          {g["module"] for g in e["lost"]}, e["pr"]) for e in got["exports"]}


def test_an_import_only_facade_pr_is_reported_from_its_header():
    """TauCeti#3247: the diff adds `public import` to a facade and no declaration. The window is
    reported, and the export comes from the header, not from any description."""
    with tempfile.TemporaryDirectory() as tmp:
        start, end = facade_repo(tmp, "", "public import TauCeti.A")
        got = facts.collect(tmp, start, end, docs=facade_docs(end))
        assert got["declarations"] == [], got["declarations"]
        assert export_rows(got) == {"TauCeti.F": ({"TauCeti.A": ["TauCeti.alpha"]}, set(), 3247)}, got
        assert got["exports"][0]["gained"][0]["declarations"][0]["url"].endswith("A.html#TauCeti.alpha")
        assert got["counts"]["exports"] == 1


def test_a_plain_import_re_exports_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        start, end = facade_repo(tmp, "", "import TauCeti.A")
        refused(FactsError, lambda: facts.collect(tmp, start, end, docs=facade_docs(end)),
                "no declaration could be attributed")


def test_public_imports_re_export_transitively_and_plain_ones_stop_the_chain():
    g = HEADER + "public import TauCeti.A\nimport TauCeti.B\n"
    b = HEADER + BETA_ONLY
    with tempfile.TemporaryDirectory() as tmp:
        start, end = facade_repo(tmp, "", "public import TauCeti.G",
                                 extra={"TauCeti/G.lean": g, "TauCeti/B.lean": b})
        got = facts.collect(tmp, start, end, docs=facade_docs(end, {"TauCeti/G.lean": {}}))
        gained, lost, _ = export_rows(got)["TauCeti.F"]
        assert gained == {"TauCeti.A": ["TauCeti.alpha"], "TauCeti.G": []}, gained
        assert lost == set()


def test_a_demoted_public_import_is_reported_lost():
    with tempfile.TemporaryDirectory() as tmp:
        start, end = facade_repo(tmp, "public import TauCeti.A", "import TauCeti.A")
        got = facts.collect(tmp, start, end, docs=facade_docs(end))
        assert export_rows(got) == {"TauCeti.F": ({}, {"TauCeti.A"}, 3247)}, got


def test_a_removed_public_import_is_reported_lost():
    with tempfile.TemporaryDirectory() as tmp:
        start, end = facade_repo(tmp, "public import TauCeti.A", "")
        got = facts.collect(tmp, start, end, docs=facade_docs(end))
        assert export_rows(got) == {"TauCeti.F": ({}, {"TauCeti.A"}, 3247)}, got


def test_a_module_with_its_own_declarations_is_not_a_facade():
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        start = commit(tmp, "feat: alpha (#1)", {"TauCeti/A.lean": HEADER + ALPHA})
        end = commit(tmp, "feat: beta (#2)", {"TauCeti/B.lean": HEADER + "public import TauCeti.A\n" + BETA_ONLY})
        docs = bundle_docs(end, {"TauCeti/A.lean": {"TauCeti.alpha": ("theorem", 7, 8, ALPHA_DOC)},
                                 "TauCeti/B.lean": {"TauCeti.beta": ("theorem", 8, 9, BETA_DOC)}})
        got = facts.collect(tmp, start, end, docs=docs)
        assert [d["name"] for d in got["declarations"]] == ["TauCeti.beta"]
        assert got["exports"] == []


def test_an_attached_line_comment_changes_no_export():
    """`public import A-- note` still imports `A`; reading `A--` would fabricate a lost export."""
    with tempfile.TemporaryDirectory() as tmp:
        start, end = facade_repo(tmp, "public import TauCeti.A", "public import TauCeti.A-- note")
        refused(FactsError, lambda: facts.collect(tmp, start, end, docs=facade_docs(end)),
                "no declaration could be attributed")


def test_a_lost_module_carries_no_declaration_claim():
    """The documentation describes the window end, so a later PR's `beta` must not be listed as
    something the facade used to export."""
    with tempfile.TemporaryDirectory() as tmp:
        start, end = facade_repo(tmp, "public import TauCeti.A", "")
        later = commit(tmp, "feat: beta (#3)", {"TauCeti/A.lean": HEADER + ALPHA_AND_BETA})
        docs = facade_docs(later, {"TauCeti/A.lean": {"TauCeti.alpha": ("theorem", 7, 8, ALPHA_DOC),
                                                       "TauCeti.beta": ("theorem", 10, 11, BETA_DOC)}})
        got = facts.collect(tmp, start, later, pr_numbers=[3247], docs=docs)
        (entry,) = got["exports"]
        assert entry["lost"] == [{"module": "TauCeti.A", "file": "TauCeti/A.lean", "at_end": True}], entry


def test_a_carried_import_only_pr_is_reported():
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        commit(tmp, "init", {"README.md": "x"})
        commit(tmp, "feat: alpha (#1)", {"TauCeti/A.lean": HEADER + ALPHA, "TauCeti/F.lean": HEADER})
        cited = commit(tmp, "feat: export alpha\n\nSource-PR: TauCetiProject/TauCeti#101\n",
                       {"TauCeti/F.lean": HEADER + "public import TauCeti.A\n"})
        end = commit(tmp, "chore: unrelated (#102)", {"README.md": "y"})
        got = facts.collect(tmp, cited, end, pr_numbers=[101], carried={cited: 101}, docs=facade_docs(end))
        (entry,) = got["exports"]
        assert (entry["pr"], entry["carried"]) == (101, True), entry
        assert [g["module"] for g in entry["gained"]] == ["TauCeti.A"], entry


def test_a_comment_only_pr_is_not_credited_with_another_pr_s_export():
    """F already re-exports G; selected #2 only comments F; unselected #3 makes G re-export A."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        start = commit(tmp, "feat: alpha (#1)", {
            "TauCeti/A.lean": HEADER + ALPHA, "TauCeti/G.lean": HEADER,
            "TauCeti/F.lean": HEADER + "public import TauCeti.G\n"})
        commit(tmp, "docs: comment (#2)", {"TauCeti/F.lean": HEADER + "public import TauCeti.G\n-- note\n"})
        end = commit(tmp, "feat: G exports A (#3)", {"TauCeti/G.lean": HEADER + "public import TauCeti.A\n"})
        docs = facade_docs(end, {"TauCeti/G.lean": {}})
        refused(FactsError, lambda: facts.collect(tmp, start, end, pr_numbers=[2], docs=docs),
                "no declaration could be attributed")
        got = facts.collect(tmp, start, end, docs=docs)
        assert export_rows(got) == {"TauCeti.G": ({"TauCeti.A": ["TauCeti.alpha"]}, set(), 3)}, got


def test_facades_touched_from_both_forges_sort_without_comparing_kinds():
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        commit(tmp, "feat: alpha (#1)", {"TauCeti/A.lean": HEADER + ALPHA, "TauCeti/B.lean": HEADER,
                                         "TauCeti/F.lean": HEADER})
        one = commit(tmp, "x", {"TauCeti/F.lean": HEADER + "public import TauCeti.A\n"})
        two = commit(tmp, "y", {"TauCeti/F.lean": HEADER + "public import TauCeti.A\npublic import TauCeti.B\n"})
        forgejo = "forgejo:https://forge.example/team/Math@7#31"
        rows, _, _, _ = facts.facade_exports(
            tmp, two, ["TauCeti/F.lean"], {one: forgejo, two: 5},
            {one: ["TauCeti/F.lean"], two: ["TauCeti/F.lean"]}, facade_docs(two, {"TauCeti/B.lean": {}}))
        assert [r["pr"] for r in rows] == [5, forgejo], rows


def test_the_export_budget_spans_the_window_and_names_a_module_once():
    many = [{"module": f"M{i}", "file": f"M{i}.lean", "at_end": True, "more_declarations": 0,
             "declarations": [{"name": f"M{i}.d{j}", "url": None} for j in range(20)]} for i in range(1000)]
    rows = [{"gained": many, "lost": []},
            {"gained": [dict(many[0], declarations=list(many[0]["declarations"]))], "lost": []}]
    rows, dropped_entries, dropped_modules, dropped_names = facts._within_budget(rows)
    kept = sum(len(r["gained"]) for r in rows)
    named = sum(len(m["declarations"]) for r in rows for m in r["gained"])
    assert len(rows) == 1 and dropped_entries == 1, (len(rows), dropped_entries)
    assert kept == facts.MAX_EXPORT_MODULES and dropped_modules == 1001 - kept, (kept, dropped_modules)
    assert named == facts.MAX_EXPORT_DECLS, named
    assert dropped_names == 20 * facts.MAX_EXPORT_MODULES - named, dropped_names


def test_an_undone_gain_does_not_hide_another_facade_s_declarations():
    """F1 gains A then loses it; F2 then gains A. F1's undone gain names nothing, so F2 must."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        start = commit(tmp, "feat: alpha (#1)", {"TauCeti/A.lean": HEADER + ALPHA,
                                                 "TauCeti/F1.lean": HEADER, "TauCeti/F2.lean": HEADER})
        commit(tmp, "feat: F1 exports A (#2)", {"TauCeti/F1.lean": HEADER + "public import TauCeti.A\n"})
        commit(tmp, "fix: F1 stops (#3)", {"TauCeti/F1.lean": HEADER})
        end = commit(tmp, "feat: F2 exports A (#4)", {"TauCeti/F2.lean": HEADER + "public import TauCeti.A\n"})
        got = facts.collect(tmp, start, end, docs=facade_docs(end, {"TauCeti/F1.lean": {}, "TauCeti/F2.lean": {}}))
        f2 = [e for e in got["exports"] if e["module"] == "TauCeti.F2"]
        assert [d["name"] for d in f2[0]["gained"][0]["declarations"]] == ["TauCeti.alpha"], got["exports"]
        assert not f2[0]["gained"][0].get("listed_above")


BETA_ONLY = """namespace TauCeti
/-- **Beta's theorem.** It states beta. -/
theorem beta : True := trivial
end TauCeti
"""


def test_revised_declarations_are_marked_not_new():
    """A declaration whose lines are only partly from this window existed before and was revised."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        root = commit(tmp, "init", {"README.md": "x"})
        before = "/-- Doc. -/\ntheorem t : True := by\n  trivial\n"
        first = commit(tmp, "feat: add (#1)", {"TauCeti/A.lean": before})
        after = "/-- Doc. -/\ntheorem t : True := by\n  exact trivial\n"
        second = commit(tmp, "refactor: tweak (#2)", {"TauCeti/A.lean": after})
        docs = bundle_docs(second, {"TauCeti/A.lean": {"t": ("theorem", 2, 3, "Doc.")}})
        got = facts.collect(tmp, root, second, docs=docs)
        assert got["declarations"][0]["new"] is True, "written entirely within the window"
        got2 = facts.collect(tmp, first, second, docs=docs)
        assert got2["declarations"][0]["new"] is False, "only the body line is from this window"


def test_documentation_behind_the_planned_window_refuses_to_advance():
    """A different docs build between plan and facts must not advance the planned cursor past
    pull requests whose declarations the extractor did not inspect."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        third = commit(tmp, "feat: later (#103)", {"TauCeti/B.lean": "theorem later : True := trivial\n"})
        refused(ReplanRequired, lambda: facts.collect(tmp, root, third, docs=docs_for(second)),
                second, third, "replan")


def test_documentation_from_a_foreign_history_is_refused():
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        refused(ReplanRequired, lambda: facts.collect(tmp, root, second, docs=docs_for("0" * 40)), "0000000")


def test_module_page_for_file():
    assert facts.module_page_for_file("TauCeti/Analysis/Fredholm/Basic.lean") == \
        "TauCeti/Analysis/Fredholm/Basic.html"
    assert facts.module_page_for_file("scripts/x.py") is None
    assert facts.module_page_for_file("TauCeti/A.txt") is None


def cli_facts(tmp, from_sha, to_sha, prs, docs, **extra):
    """`facts` on a plan pinning `docs`, as `plan --out` writes it. Returns (exit code, output path)."""
    plan_file = pathlib.Path(tmp) / "plan.json"
    out_file = pathlib.Path(tmp) / "facts.json"
    plan_file.write_text(json.dumps({"roadmap": "Algebra", "from_sha": from_sha, "to_sha": to_sha,
                                     "prs": prs, "documentation": docs.pin(), **extra}))
    rc = cli.main(["facts", "--plan", str(plan_file), "--code-dir", tmp, "--out", str(out_file)])
    return rc, out_file


def test_cli_facts_passes_the_plan_filter():
    """Regression: the CLI once dropped the filter, so a one-roadmap report was grounded in every
    roadmap's work in the range. The failure is silent -- the output merely gets bigger."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        rc, out_file = cli_facts(tmp, root, second, [101], docs_for(second))
        assert rc == 0, rc
        got = json.loads(out_file.read_text())
        names = {d["name"] for d in got["declarations"]}
        assert names == {"TauCeti.alpha"}, f"filter dropped: got {sorted(names)}"


def test_cli_facts_passes_the_plan_s_carried_commits():
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_a_citation_only_pr(tmp)
        carried = [{"number": 101, "sha": first, "landed": "2026-11-05T13:35:35+00:00"}]
        rc, out_file = cli_facts(tmp, first, second, [102, 101], docs_for(second), carried=carried)
        assert rc == 0, rc
        names = {d["name"] for d in json.loads(out_file.read_text())["declarations"]}
        assert names == {"TauCeti.alpha", "TauCeti.beta"}, sorted(names)


def declared_repo(tmp):
    """#101 adds `alpha` in A, a facade F publicly importing A and a module G importing it plainly;
    #102 adds `beta` to A. Returns (root, end)."""
    subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
    root = commit(tmp, "init", {"README.md": "x"})
    commit(tmp, "feat: alpha (#101)", {
        "TauCeti/A.lean": ALPHA, "TauCeti/F.lean": HEADER + "public import TauCeti.A\n",
        "TauCeti/G.lean": HEADER + "import TauCeti.A\n"})
    end = commit(tmp, "feat: beta (#102)", {"TauCeti/A.lean": ALPHA_AND_BETA})
    return root, end


def declared_docs(sha):
    return docs_for(sha, extra={"TauCeti/F.lean": {}, "TauCeti/G.lean": {}})


def test_declared_facades_report_what_they_reach_at_the_window_end():
    with tempfile.TemporaryDirectory() as tmp:
        root, end = declared_repo(tmp)
        got = facts.collect(tmp, root, end, docs=declared_docs(end),
                            facades=["TauCeti.F", "TauCeti.G", "TauCeti.Missing"])
        by = {row["module"]: row for row in got["facades"]}
        assert by["TauCeti.F"]["exists"] and by["TauCeti.F"]["modules"] == ["TauCeti.A"], by
        assert by["TauCeti.F"]["exposes"] == ["TauCeti.alpha", "TauCeti.beta"], by["TauCeti.F"]
        assert by["TauCeti.G"]["modules"] == [] and by["TauCeti.G"]["exposes"] == [], by["TauCeti.G"]
        assert by["TauCeti.Missing"] == {"module": "TauCeti.Missing", "file": "TauCeti/Missing.lean",
                                         "exists": False, "modules": [], "more_modules": 0, "exposes": []}
        assert [row["module"] for row in got["facades"]] == ["TauCeti.F", "TauCeti.G", "TauCeti.Missing"]


def test_a_facade_exposes_its_own_declarations_and_caps_its_module_list():
    with tempfile.TemporaryDirectory() as tmp:
        root, end = declared_repo(tmp)
        saved = facts.MAX_FACADE_MODULES
        facts.MAX_FACADE_MODULES = 0
        try:
            got = facts.collect(tmp, root, end, docs=declared_docs(end), facades=["TauCeti.A", "TauCeti.F"])
        finally:
            facts.MAX_FACADE_MODULES = saved
        own, through = got["facades"]
        assert own["exposes"] == ["TauCeti.alpha", "TauCeti.beta"] and own["modules"] == [], own
        assert through["modules"] == [] and through["more_modules"] == 1, through


def test_a_facade_lists_its_own_submodules_before_shared_ones():
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        root = commit(tmp, "init", {"README.md": "x"})
        end = commit(tmp, "feat: alpha (#101)", {
            "TauCeti/A.lean": ALPHA, "TauCeti/Z/Sub.lean": HEADER,
            "TauCeti/Z.lean": HEADER + "public import TauCeti.A\npublic import TauCeti.Z.Sub\n"})
        docs = docs_for(end, with_beta=False, extra={"TauCeti/Z.lean": {}, "TauCeti/Z/Sub.lean": {}})
        row, = facts.collect(tmp, root, end, docs=docs, facades=["TauCeti.Z"])["facades"]
        assert row["modules"] == ["TauCeti.Z.Sub", "TauCeti.A"], row


def test_a_quoted_facade_name_from_metadata_finds_its_file():
    """`TauCeti.«A b».C` lives at `TauCeti/A b/C.lean`; read from metadata, it is found, it exports
    the window's declaration, and it reaches a quoted module it imports by that spelling."""
    from progress import plan as plan_mod
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as roadmap:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        root = commit(tmp, "init", {"README.md": "x"})
        end = commit(tmp, "feat: alpha (#101)", {
            "TauCeti/A.lean": ALPHA, "TauCeti/A b/C.lean": HEADER + "public import TauCeti.«D.E»\n",
            "TauCeti/D.E.lean": HEADER + "public import TauCeti.A\n"})
        (pathlib.Path(roadmap) / "Area").mkdir()
        (pathlib.Path(roadmap) / "Area" / "metadata.toml").write_text(
            'facades = ["TauCeti.«A b».C"]\n', encoding="utf-8")
        declared = plan_mod.read_area_facades(roadmap, "Area")
        docs = docs_for(end, with_beta=False,
                        extra={"TauCeti/A b/C.lean": {}, "TauCeti/D.E.lean": {}})
        row, = facts.collect(tmp, root, end, docs=docs, facades=declared)["facades"]
        assert row["exists"] and row["file"] == "TauCeti/A b/C.lean", row
        assert row["modules"] == ["TauCeti.A", "TauCeti.«D.E»"], row
        assert row["exposes"] == ["TauCeti.alpha"], row


def test_a_plan_without_facades_records_none_and_a_bad_list_is_refused():
    with tempfile.TemporaryDirectory() as tmp:
        root, end = declared_repo(tmp)
        assert "facades" not in facts.collect(tmp, root, end, docs=declared_docs(end))
        assert facts.collect(tmp, root, end, docs=declared_docs(end), facades=[])["facades"] == []
        for bad in ("TauCeti.F", ["TauCeti..F"], [3]):
            refused(ReplanRequired, lambda: facts.collect(tmp, root, end, docs=declared_docs(end),
                                                          facades=bad), "roadmap facades")


def test_cli_facts_reports_a_refusal_as_an_error():
    """A refusal has to stop the round before a model is started: exit 1 with the reason, and no
    facts file left for anything to read."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        rc, out_file = cli_facts(tmp, root, second, [101, 102], bundle_docs(second, {"TauCeti/A.lean": {}}))
        assert rc == 1, rc
        assert not out_file.exists(), "a refused window must leave no facts file behind"


def test_modules_beyond_the_blame_budget_are_named_not_only_counted():
    """PDE's STATUS kept reporting the pure Neumann problem as open after it landed: the window that
    landed it touched 537 modules, only the alphabetically first 200 were inspected, and the writer
    saw a bare count. The modules left out are named, so their declarations can be looked up."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True, capture_output=True)
        root = commit(tmp, "init", {"README.md": "x"})
        end = commit(tmp, "feat: alpha and beta (#101)", {"TauCeti/A.lean": ALPHA,
                                                          "TauCeti/B.lean": BETA_ONLY})
        docs = bundle_docs(end, {"TauCeti/A.lean": {"TauCeti.alpha": ("theorem", 2, 3, ALPHA_DOC)},
                                 "TauCeti/B.lean": {"TauCeti.beta": ("theorem", 2, 3, BETA_DOC)}})
        original, facts.MAX_MODULES = facts.MAX_MODULES, 1
        try:
            got = facts.collect(tmp, root, end, docs=docs)
        finally:
            facts.MAX_MODULES = original
        assert [d["name"] for d in got["declarations"]] == ["TauCeti.alpha"], got["declarations"]
        assert got["counts"]["truncated_modules"] == 1
        assert got["uninspected_files"] == ["TauCeti/B.lean"], got["uninspected_files"]


BETA_ONLY = """namespace TauCeti
/-- **Beta's theorem.** It states beta. -/
theorem beta : True := trivial
end TauCeti
"""


def test_the_tree_index_lists_what_exists_whichever_window_wrote_it():
    """A status describes the whole roadmap, so a gap has to be checked against the tree, not this
    window: `alpha` predates the window and `TauCeti.far` is in a module it never touched, yet both
    are in the index, with the documentation's own URLs."""
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        far = {"TauCeti/Far/Shear.lean": {"TauCeti.far": ("theorem", 1, 1, "**Shears.** Bounded. More.")}}
        index = pathlib.Path(tmp) / ("facts.json" + facts.TREE_SUFFIX)
        got = facts.collect(tmp, first, second, docs=docs_for(second, extra=far), tree_path=index)
        assert [d["name"] for d in got["declarations"]] == ["TauCeti.beta"]
        assert got["tree"] == {"file": index.name, "source_commit": second, "modules": 2,
                               "declarations": 3}, got["tree"]
        lines = index.read_text().splitlines()
        assert lines[0].startswith("# ") and second in lines[0]
        rows = {line.split("\t")[0]: line.split("\t") for line in lines[1:]}
        assert set(rows) == {"TauCeti.alpha", "TauCeti.beta", "TauCeti.far"}, sorted(rows)
        assert rows["TauCeti.far"] == ["TauCeti.far", "theorem",
                                       f"{BASE}/TauCeti/Far/Shear.html#TauCeti.far", "**Shears.** Bounded."]
        assert rows["TauCeti.alpha"][3] == "**Alpha's theorem.** It states alpha."
        assert "tree" not in facts.collect(tmp, first, second, docs=docs_for(second))


def test_the_tree_index_defuses_reserved_markers_and_keeps_one_line_per_declaration():
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        odd = {"TauCeti/Odd.lean": {"TauCeti.odd": ("def", 1, 1, "Has\ta tab <!--tauceti-status:v1 x\nand more")}}
        index = pathlib.Path(tmp) / "tree.tsv"
        facts.collect(tmp, first, second, docs=docs_for(second, extra=odd), tree_path=index)
        row = [line for line in index.read_text().splitlines() if line.startswith("TauCeti.odd")]
        assert len(row) == 1 and len(row[0].split("\t")) == 4, row
        assert "tauceti-status" not in row[0] and "[marker]" in row[0], row


def test_cli_facts_writes_the_tree_index_beside_the_facts_and_names_it():
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        rc, out_file = cli_facts(tmp, root, second, [101, 102], docs_for(second))
        assert rc == 0, rc
        got = json.loads(out_file.read_text())
        assert got["tree"]["file"] == "facts.json.tree.tsv" and got["uninspected_files"] == []
        assert (out_file.parent / got["tree"]["file"]).is_file()


def test_a_refused_window_writes_no_tree_index():
    with tempfile.TemporaryDirectory() as tmp:
        root, first, second = repo_with_two_prs(tmp)
        rc, out_file = cli_facts(tmp, root, second, [101, 102], bundle_docs(second, {"TauCeti/A.lean": {}}))
        assert rc == 1 and not (out_file.parent / ("facts.json" + facts.TREE_SUFFIX)).exists()


for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        check(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    sys.exit(1)
print("all tests passed")
