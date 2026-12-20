"""The assessment gate: decide whether a pull request that appends section assessments may land.

It is the publication check for `<Area>/ASSESSMENTS.md` (`progress.assessments`), and it is
separate from the status gate (`progress.gate`) because the two files obey different rules. A
status update must advance its window and its snapshot; an assessment is a judgement about a
section at a revision, and a second judgement at the same revision -- of other evidence, or by
another auditor -- is as legitimate as the first. So none of the status gate's window, cursor,
prose or interval rules apply here.

What this gate proves: one file in one roadmap directory, a regular file, records only appended,
each record well formed, at most `MAX_RECORDS` of them, all judged against one revision R that is
reachable from the content repository's documentation branch and carries the Mathlib pin they name,
against a roadmap commit on the base branch, each naming evidence that exists and belongs to its
section (a credit of its section on one of that section's credit chains, a pull request carrying a
target marker for its section), and each stating truly whether its auditor wrote any of that evidence. The auditor is the
account that opened the pull request. An auditor may judge evidence it wrote, since some projects
publish work and audits from one account; the record says so and the gate checks that it does.
What the gate cannot prove is that a verdict is right.

As in `progress.gate`, everything is decided from data the caller fetched at pinned SHAs; nothing
here reads the network or executes pull-request content.
"""

import json
import os
import re

from . import assessments, files
from .gate import EX_REFUSED, Refused, check_modes, git_blob_sha

MAX_RECORDS = 20

BRANCH_RE = re.compile(r"\Aassess/([0-9a-f]{7})/([A-Za-z0-9]+)\Z")
PATH_RE = re.compile(
    r"\A("
    + "|".join(re.escape(x) for x in (
        os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap"),
        os.environ.get("TAUCETI_COMPLETED_DIR", "Completed"),
    ))
    + r")/([A-Za-z0-9]+)/" + re.escape(assessments.FILENAME) + r"\Z"
)


def _refuse(reason):
    raise Refused(reason)


same_account = assessments.same_account


def check_provenance(pr, base_repo, base_branch="main"):
    """An open, non-draft pull request into the base branch, from an `assess/<R7>/<Area>` branch,
    with an author: that account is the auditor of every record it adds."""
    if pr.get("state") != "open":
        _refuse(f"pull request is {pr.get('state')}, not open")
    if pr.get("draft"):
        _refuse("pull request is a draft")
    base = pr.get("base") or {}
    if (base.get("ref") or "") != base_branch:
        _refuse(f"base branch is {base.get('ref')!r}, expected {base_branch!r}")
    if ((base.get("repo") or {}).get("full_name") or "") != base_repo:
        _refuse(f"base repository is {(base.get('repo') or {}).get('full_name')!r}")
    head = pr.get("head") or {}
    m = BRANCH_RE.match(head.get("ref") or "")
    if not m:
        _refuse(f"head branch {head.get('ref')!r} is not an assessment branch (assess/<R7>/<Area>)")
    author = (pr.get("user") or {}).get("login") or ""
    if not author:
        _refuse("pull request has no author")
    return {"revision_prefix": m.group(1), "area": m.group(2), "head_sha": head.get("sha") or "",
            "author": author}


def check_files(changed_files, area):
    """Exactly one changed path: `<parent>/<area>/ASSESSMENTS.md`, added or modified, not renamed."""
    if len(changed_files) != 1:
        names = ", ".join(repr(f.get("filename")) for f in changed_files[:5])
        _refuse(f"an assessment update changes exactly one file, this changes {len(changed_files)}"
                + (f": {names}" if names else ""))
    f = changed_files[0]
    path = f.get("filename") or ""
    m = PATH_RE.match(path)
    if not m:
        _refuse(f"path {path!r} is not an assessments file")
    if m.group(2) != area:
        _refuse(f"path {path!r} is not in the {area} directory")
    if f.get("status") not in ("added", "modified"):
        _refuse(f"path {path!r} has status {f.get('status')!r}; only added or modified are allowed")
    if f.get("previous_filename"):
        _refuse(f"path {path!r} is a rename from {f['previous_filename']!r}")
    return path, m.group(1)


def check_records(added, *, area, prefix, auditor):
    """The added records as a batch: bounded, one revision matching the branch, one auditor."""
    if len(added) > MAX_RECORDS:
        _refuse(f"the update adds {len(added)} records; at most {MAX_RECORDS} land at once")
    revisions = {r["revision"] for r, _ in added}
    if len(revisions) != 1:
        _refuse(f"the added records name {len(revisions)} library revisions; one update judges one")
    revision = revisions.pop()
    if not revision.startswith(prefix):
        _refuse(f"branch names revision {prefix} but the records name {revision[:7]}")
    for record, _ in added:
        if not same_account(record["auditor"], auditor):
            _refuse(f"record {record['id'][:12]} names auditor {record['auditor']!r}, but the pull "
                    f"request was opened by {auditor!r}")
    return revision


def check_revision(revision_facts, revision, mathlib_pins):
    """R is a commit reachable from the documentation branch, and its Mathlib pin is the one named.

    `is not True`, never `is False`: a missing field from an older collector must refuse.
    """
    if not revision_facts or revision_facts.get("sha") != revision:
        _refuse(f"revision {revision[:7]} was not checked against the content repository's history")
    if revision_facts.get("reachable") is not True:
        _refuse(f"revision {revision[:7]} is not a commit reachable from "
                f"{revision_facts.get('ref') or 'docgen'}, so it names no published library")
    pin = revision_facts.get("mathlib")
    if not isinstance(pin, str) or not pin:
        _refuse(f"the Mathlib pin at {revision[:7]} could not be read")
    for named in sorted(mathlib_pins):
        if named != pin:
            _refuse(f"a record names Mathlib {named[:7]}, but {revision[:7]} pins {pin[:7]}")


def check_roadmap_commits(added, roadmap_commits):
    """Each record's `roadmap_commit` is a commit of the base branch's history."""
    for record, _ in added:
        sha = record["roadmap_commit"]
        if (roadmap_commits or {}).get(sha) is not True:
            _refuse(f"roadmap commit {sha[:7]} is not in the base branch's history")


def marker_source_allowed(ref):
    """A bare number is the content repository's; a qualified pull request must be in a repository
    whose merges land on the same mainline (`provenance.commit_sources`)."""
    pull = assessments.marker_pull(ref)
    if isinstance(pull, int):
        return True
    from .provenance import PullSource, commit_sources

    source = PullSource.parse(pull)
    return (source.repository.key, source.native_id) in commit_sources()


def pull_label(ref):
    """`#N` for the content repository's pull request N, else the qualified pull request's page."""
    return files.pr_reference(assessments.marker_pull(ref), "")


def evidence_key(item):
    return f"{item['kind']}:{item['ref']}"


def section_markers(fact, section):
    """The target markers of a marker fact that name `section` by focus and id."""
    markers = fact.get("markers")
    return [m for m in markers if isinstance(m, dict) and m.get("focus") == section["focus"]
            and m.get("id") == section["id"]] if isinstance(markers, list) else []


def check_evidence(added, evidence_facts, auditor):
    """Each piece of evidence is known and belongs to its record's section, and each record's
    `independent` is what its evidence's authors make it. Returns, per marker cited, the markers
    that matched, with their fingerprints and `partial` flags.

    A credit must be on a credit chain of the record's section, at any fingerprint, and be a credit
    of that section by focus and id. A marker must be carried by the pull request cited and name the
    record's section by focus and id. Either may carry a fingerprint other than the record's, since
    an assessment may judge work done against an older text of the section; a partial marker counts,
    since several may together complete one.

    A credit's author is the `author` of its record, read from the claims repository at a commit on
    a credit chain of the record's section. A marker's author is the author of the pull request
    that carries it on GitHub; one on Forgejo is unknown, since a Forgejo login can be renamed and
    reused and its GitHub account is readable only by a site administrator. An author that could not be read makes
    a record not independent; it is not a refusal by itself.
    """
    matched = []
    for record, _ in added:
        authors = []
        for item in record["evidence"]:
            key = evidence_key(item)
            fact = (evidence_facts or {}).get(key)
            if item["kind"] == "marker" and not marker_source_allowed(item["ref"]):
                _refuse(f"evidence {key} names a pull request outside the content repository and the "
                        "repositories that land on its mainline")
            if not fact:
                _refuse(f"evidence {key} was not found")
            if item["kind"] == "marker":
                section = record["section"]
                found = section_markers(fact, section)
                if not found:
                    _refuse(f"pull request {pull_label(item['ref'])} carries no target marker for "
                            f"{section['focus']}/{section['id']}")
                matched.append({"record": record["id"], "ref": item["ref"], "record_fp": record["fp"],
                                "markers": [{k: m.get(k) for k in ("fp", "fp_rule", "partial")}
                                            for m in found]})
            if item["kind"] == "credit":
                section = record["section"]
                if fact.get("on_chain") is not True:
                    _refuse(f"credit {item['ref'][:12]} is not on any credit chain of "
                            f"{section['focus']}/{section['id']}")
                if fact.get("kind") != "credit" or (fact.get("focus"), fact.get("id")) != (
                        section["focus"], section["id"]):
                    _refuse(f"credit {item['ref'][:12]} is not a credit of the section the record judges")
            # A Forgejo login is no GitHub login: it can be renamed and reused, and the link to a
            # GitHub account is readable only by a site administrator. Such an author is unknown.
            unread = item["kind"] == "marker" and isinstance(assessments.marker_pull(item["ref"]), str)
            authors.append((key, None if unread else fact.get("author")))
        stated = record["independent"]
        if stated == assessments.independence((a for _, a in authors), auditor):
            continue
        rid = record["id"][:12]
        if stated is False:
            _refuse(f"record {rid} says independent: false, but {auditor} wrote none of its "
                    f"evidence and every author was read")
        key, author = next((k, a) for k, a in authors
                           if not isinstance(a, str) or not a or same_account(a, auditor))
        if same_account(author, auditor):
            _refuse(f"record {rid} says independent: true, but {auditor} wrote evidence {key}")
        _refuse(f"record {rid} says independent: true, but the author of evidence {key} could not "
                f"be read")
    return matched


def decide(pr, changed_files, tree_entries, old_text, new_bytes, base_repo, *, main_sha="",
           area_exists=None, old_path=None, revision=None, roadmap_commits=None, evidence=None):
    """Run the whole gate. Returns `{"area", "parent", "path", "head_sha", "main_sha", "records",
    "blob", "markers"}` or raises `Refused`; `markers` is what `check_evidence` matched.

    `old_text` is the file at freshly read `main_sha` (None when absent there) and `old_path` the
    path it was read from. `revision` is `{"sha", "ref", "reachable", "mathlib"}` for the records'
    R; `roadmap_commits` maps each named roadmap commit to whether the base branch contains it;
    `evidence` maps `kind:ref` to what the collector read about that evidence.
    """
    prov = check_provenance(pr, base_repo)
    if not prov["head_sha"]:
        _refuse("pull request has no head sha")
    area = prov["area"]
    path, parent = check_files(changed_files, area)
    if not area_exists:
        _refuse(f"{parent}/{area} is not a roadmap on the base branch (no README.md there)")
    if old_text is not None and old_path != path:
        _refuse(f"the existing file was read from {old_path!r}, expected {path!r}")
    check_modes(tree_entries, [path])

    try:
        new_text = files.check_utf8(assessments.FILENAME, new_bytes)
        added = assessments.appended(area, old_text, new_text)
    except files.FormatError as exc:
        _refuse(str(exc))
    r = check_records(added, area=area, prefix=prov["revision_prefix"], auditor=prov["author"])
    check_revision(revision, r, {rec["mathlib"] for rec, _ in added})
    check_roadmap_commits(added, roadmap_commits)
    markers = check_evidence(added, evidence, prov["author"])
    return {"area": area, "parent": parent, "path": path, "head_sha": prov["head_sha"],
            "main_sha": main_sha, "records": [rec["id"] for rec, _ in added],
            "blob": git_blob_sha(new_bytes), "markers": markers}


def main(argv=None):
    """CLI for the reusable workflow: a JSON bundle in, `ALLOWED:` and exit 0 or `REFUSED:` and
    `EX_REFUSED` out."""
    import argparse
    import pathlib

    ap = argparse.ArgumentParser(description="Decide whether an assessment PR may land.")
    ap.add_argument("--bundle", required=True)
    ap.add_argument("--result")
    args = ap.parse_args(argv)

    data = json.loads(pathlib.Path(args.bundle).read_text(encoding="utf-8"))
    try:
        result = decide(
            pr=data["pr"],
            changed_files=data["changed_files"],
            tree_entries=data.get("tree_entries") or [],
            old_text=data.get("old_text"),
            new_bytes=(data.get("new_text") or "").encode("utf-8", "surrogateescape"),
            base_repo=data["base_repo"],
            main_sha=data.get("main_sha") or "",
            area_exists=data.get("area_exists"),
            old_path=data.get("old_path"),
            revision=data.get("revision"),
            roadmap_commits=data.get("roadmap_commits"),
            evidence=data.get("evidence"),
        )
    except Refused as exc:
        print(f"REFUSED: {exc}")
        return EX_REFUSED
    if args.result:
        pathlib.Path(args.result).write_text(json.dumps(
            {k: result[k] for k in ("area", "parent", "path", "head_sha", "main_sha", "blob")},
            indent=2), encoding="utf-8")
    print(f"ALLOWED: {result['path']}: {len(result['records'])} record(s), head {result['head_sha'][:7]}")
    for m in result["markers"]:
        seen = ", ".join(f"fp {x['fp'] or 'unknown'}" + (" (partial)" if x["partial"] else "")
                         for x in m["markers"])
        print(f"  record {m['record'][:12]} at fp {m['record_fp']}: {pull_label(m['ref'])} marks the section at {seen}")
    return 0
