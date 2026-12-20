#!/usr/bin/env python3
"""Fetch everything the assessment gate needs into one JSON bundle, using only read-only tokens.

The counterpart of `collect.py` for `progress.assess_gate`, with the same discipline: the head and
`main` are each read once, and every later request names one of those two SHAs, so the bytes judged
are the bytes that land. It reuses `collect.py`'s readers.

Beyond the diff it answers four questions about the records the pull request adds:

* is their revision R reachable from the content repository's `docgen` branch, and what Mathlib
  revision does R's `lake-manifest.json` pin?
* is each roadmap commit they name in the base branch's history?
* for each credit they cite: is it on a credit chain of the record's section (at any fingerprint) in
  the claims repository, and who wrote it?
* for each target marker they cite: who opened the pull request, and which target markers does its
  body carry? A marker is cited on the content repository's GitHub pull request, or on one in a
  repository that lands on the same mainline (`provenance.commit_sources`, the Forgejo queue),
  which is read anonymously from that forge; no other host is ever asked.

Run as: collect_assess.py --repo O/R --pr N --out bundle.json [--claims-repo O/R]
"""

import os

from tauceti_tools.project import bootstrap

bootstrap()

import argparse  # noqa: E402
import datetime  # noqa: E402
import json  # noqa: E402
import pathlib  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402

from tauceti_tools import survey_facts  # noqa: E402

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import collect  # noqa: E402
from collect import CODE_REF, CODE_REPO, CollectError  # noqa: E402
from progress import assess_gate, assessments, files  # noqa: E402

CLAIMS_REPO = os.environ.get("TAUCETI_CLAIMS_REPO", "TauCetiProject/tauceti-claims")
CREDIT_NS = "refs/tauceti-credits/v1"


def reachable(repo, sha, tip):
    """Whether `sha` is `tip` or an ancestor of it. A 404 (no such commit) is False."""
    return collect.compare_status(repo, sha, tip) in ("ahead", "identical")


def mathlib_pin(repo, sha):
    """The `rev` of the `mathlib` package in `lake-manifest.json` at `sha`, or None."""
    text = collect.file_at(repo, sha, "lake-manifest.json")
    try:
        manifest = json.loads(text or "")
    except json.JSONDecodeError:
        return None
    packages = manifest.get("packages") if isinstance(manifest, dict) else None
    for package in packages if isinstance(packages, list) else []:
        if isinstance(package, dict) and package.get("name") == "mathlib":
            rev = package.get("rev")
            return rev if isinstance(rev, str) else None
    return None


def resolve_revision(revision, repo=CODE_REPO, ref=CODE_REF):
    tip = collect.rev_parse(repo, ref)
    if tip is None:
        return {"sha": revision, "ref": ref, "ref_sha": None, "reachable": False, "mathlib": None}
    ok = reachable(repo, revision, tip)
    return {"sha": revision, "ref": ref, "ref_sha": tip, "reachable": ok,
            "mathlib": mathlib_pin(repo, revision) if ok else None}


def api_or_none(path):
    """`collect.gh_api`, with a 404 as None: an absent ref or pull request is a finding the gate
    refuses on, while any other failure must crash rather than read as one."""
    try:
        return collect.gh_api(path)
    except CollectError as exc:
        if "Not Found" in str(exc) or "404" in str(exc):
            return None
        raise


def section_chains(record, claims_repo=CLAIMS_REPO):
    """The tips of the credit chains of `record`'s section, one per `<fp_rule>/<fp>`, the record's
    own fingerprint first and the rest in ref order."""
    section = record["section"]
    prefix = f"{CREDIT_NS}/{section['focus']}/{section['id']}/"
    rows = collect.gh_api_paged(f"repos/{claims_repo}/git/matching-refs/{prefix.removeprefix('refs/')}")
    own = f"{prefix}{record['fp_rule']}/{record['fp']}"
    tips = {}
    for row in rows:
        ref = row.get("ref") if isinstance(row, dict) else None
        sha = ((row.get("object") or {}).get("sha") or "") if isinstance(row, dict) else ""
        if isinstance(ref, str) and ref.startswith(prefix) and ref.count("/") == prefix.count("/") + 1 and sha:
            tips[ref] = sha
    return [tips[ref] for ref in sorted(tips, key=lambda ref: (ref != own, ref))]


def credit_fact(record, oid, claims_repo=CLAIMS_REPO):
    """What the claims repository says about credit `oid` cited by `record`."""
    # The commit API also serves objects that only a fork holds, so a chain is what vouches for it.
    if not any(reachable(claims_repo, oid, tip) for tip in section_chains(record, claims_repo)):
        return {"on_chain": False}
    commit = collect.gh_api(f"repos/{claims_repo}/git/commits/{oid}")
    try:
        data = json.loads(commit.get("message") or "")
    except json.JSONDecodeError:
        return {"on_chain": True}
    if not isinstance(data, dict):
        return {"on_chain": True}
    return {"on_chain": True, "kind": data.get("kind"), "focus": data.get("focus"),
            "id": data.get("id"), "fp": data.get("fp"), "fp_rule": data.get("fp_rule"),
            "author": data.get("author")}


def _reject_constant(constant):
    raise ValueError(f"invalid JSON constant {constant}")


def target_markers(body):
    """The well-formed target markers in a pull request body, in order, each as `{"focus", "id",
    "fp", "fp_rule", "roadmap_sha", "partial"}`.

    A marker needs a non-empty string `focus` and `id`, its section identity. Each field of the
    authoring basis (`fp`, `fp_rule`, `roadmap_sha`) is None where the marker lacks it or it has the
    wrong type, so a marker written before those fields existed is still read.
    """
    def text(value):
        return value if isinstance(value, str) and value else None

    found = []
    for match in re.finditer(survey_facts.SPEC["target_pattern"], body or ""):
        try:
            data = json.loads(match.group(1), parse_constant=_reject_constant)
        except ValueError:
            continue
        if not isinstance(data, dict) or not text(data.get("focus")) or not text(data.get("id")):
            continue
        rule = data.get("fp_rule")
        found.append({"focus": data["focus"], "id": data["id"], "fp": text(data.get("fp")),
                      "fp_rule": rule if isinstance(rule, int) and not isinstance(rule, bool) else None,
                      "roadmap_sha": text(data.get("roadmap_sha")), "partial": data.get("partial") is True})
    return found


def marker_fact(ref, repo=CODE_REPO):
    """Who opened the pull request `ref` names, and the target markers its body carries: a number of
    the content repository on GitHub, or a qualified pull request (`assessments.marker_pull`) of a
    commit source, read from its forge. A qualified ref outside the commit sources is never read."""
    pull_ref = assessments.marker_pull(ref)
    if isinstance(pull_ref, str):
        pull = forgejo_pull(pull_ref)
        if pull is None:
            return None
        # Its login is not a GitHub login (see assess_gate.check_evidence): the author is unknown.
        return {"author": None, "markers": target_markers(pull.get("body"))}
    pull = api_or_none(f"repos/{repo}/pulls/{pull_ref}")
    if pull is None:
        return None
    return {"author": (pull.get("user") or {}).get("login"), "markers": target_markers(pull.get("body"))}


def forgejo_pull(ref):
    """The pull request a qualified ref names, read without a token, or None when its repository is
    not a commit source, no longer has the native ID cited, or has no such pull request."""
    from tauceti_tools.forge import ForgeError, Forgejo

    from progress.provenance import PullSource, commit_sources

    source = PullSource.parse(ref)
    if (source.repository.key, source.native_id) not in commit_sources():
        return None
    client = Forgejo(source.repository.forge)
    try:
        if client.repository(source.repository).get("id") != source.native_id:
            return None
        return client.pull(source.repository, source.number)
    except ForgeError as exc:
        if exc.status == 404:
            return None
        raise CollectError(f"reading {ref} failed: {exc}") from None


def facts_for(added, base_repo, main_sha, claims_repo=CLAIMS_REPO, code_repo=CODE_REPO):
    """The revision, roadmap-commit and evidence facts for the records an update adds."""
    revisions = {r["revision"] for r, _ in added}
    revision = resolve_revision(revisions.pop(), repo=code_repo) if len(revisions) == 1 else None
    roadmap_commits = {sha: reachable(base_repo, sha, main_sha)
                       for sha in sorted({r["roadmap_commit"] for r, _ in added})}
    evidence = {}
    for record, _ in added:
        for item in record["evidence"]:
            key = assess_gate.evidence_key(item)
            if key in evidence:
                continue
            if item["kind"] == "credit":
                evidence[key] = credit_fact(record, item["ref"], claims_repo)
            else:
                evidence[key] = marker_fact(item["ref"], code_repo)
    return revision, roadmap_commits, evidence


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--base-branch", default="main")
    ap.add_argument("--claims-repo", default=CLAIMS_REPO)
    ap.add_argument("--out", required=True)
    ap.add_argument("--head-out")
    args = ap.parse_args(argv)

    pr = collect.gh_api(f"repos/{args.repo}/pulls/{args.pr}")
    head_sha = ((pr.get("head") or {}).get("sha")) or ""
    if not head_sha:
        raise CollectError("pull request has no head sha")
    if args.head_out:
        pathlib.Path(args.head_out).write_text(head_sha + "\n", encoding="utf-8")
    main_sha = collect.gh_api(f"repos/{args.repo}/commits/{args.base_branch}").get("sha") or ""
    if not main_sha:
        raise CollectError(f"could not resolve {args.base_branch}")
    m = assess_gate.BRANCH_RE.match((pr.get("head") or {}).get("ref") or "")
    area = m.group(2) if m else ""

    cmp_data = collect.gh_api(
        f"repos/{args.repo}/compare/{main_sha}...{head_sha}?per_page={collect.MAX_COMPARE_FILES}")
    changed = cmp_data.get("files") or []
    if len(changed) >= collect.MAX_COMPARE_FILES:
        raise CollectError(f"{len(changed)} files changed; the comparison may be truncated")
    tree = collect.gh_api(f"repos/{args.repo}/git/trees/{head_sha}?recursive=1")
    if tree.get("truncated"):
        raise CollectError("the head tree was truncated; modes cannot be confirmed")
    paths = [f.get("filename") or "" for f in changed if assess_gate.PATH_RE.match(f.get("filename") or "")]
    tree_entries = [
        {"path": e.get("path"), "mode": e.get("mode"), "type": e.get("type"), "sha": e.get("sha")}
        for e in tree.get("tree") or [] if e.get("path") in paths
    ]

    new_text = old_text = old_path = None
    area_exists = False
    revision = None
    roadmap_commits, evidence = {}, {}
    if area and len(paths) == 1 and len(changed) == 1:
        path = paths[0]
        parent = assess_gate.PATH_RE.match(path).group(1)
        new_text = collect.blob_text(args.repo, changed[0].get("sha"))
        old_path = path
        old_text = collect.file_at(args.repo, main_sha, path)
        area_exists = collect.file_at(args.repo, main_sha, f"{parent}/{area}/README.md") is not None
        try:
            added = assessments.appended(area, old_text, new_text)
        except files.FormatError:
            added = []  # The gate says why; there is nothing to look up for a file it refuses.
        if added and len(added) <= assess_gate.MAX_RECORDS:
            revision, roadmap_commits, evidence = facts_for(added, args.repo, main_sha, args.claims_repo)

    bundle = {
        "base_repo": args.repo,
        "pr": pr,
        "area": area,
        "head_sha": head_sha,
        "main_sha": main_sha,
        "changed_files": changed,
        "tree_entries": tree_entries,
        "old_text": old_text,
        "old_path": old_path,
        "new_text": new_text or "",
        "area_exists": area_exists,
        "revision": revision,
        "roadmap_commits": roadmap_commits,
        "evidence": evidence,
        "collected_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    pathlib.Path(args.out).write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    print(f"collected: area={area or '(none)'} head={head_sha[:7]} main={main_sha[:7]} files={len(changed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
