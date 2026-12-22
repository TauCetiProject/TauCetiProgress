"""The `tauceti-progress` command line.

Subcommands, in the order a round uses them:

    due       is an update due at all? one API call, no clone. exit 75 when not.
    plan      pick the roadmap and the PR window. exit 75 when nothing qualifies.
    facts     what mathematics actually landed in the window (ground truth for the model)
    prompt    print a writing prompt for the worker to fill in and hand to a model
    check     hold the model's two bodies to the prompt and the facts. exit 1 on a finding.
    apply     write the files and open the PR (resumable)
    announce  post a new section, or the summary it ends with, to Zulip (idempotent)
    audit     assess one roadmap section: plan, facts, prompt, check, apply (README.md)

Exit codes follow the worker's convention: 0 did something, 75 (`EX_NOPROGRESS`) nothing to do,
76 documentation changed or a pinned bundle needs fresh source selection (retry plan/facts),
1 a real error,
77 an infrastructure wait, 78 retained state requiring recovery/replanning.
The distinction matters because a round must fall through to other work on 75 but
must not silently treat an error as "nothing to do" -- that would let a transient GitHub failure
advance a cursor past real work.
"""

import os

import argparse
import json
import pathlib
import sys

EX_NOPROGRESS = 75
EX_DOCS_GENERATION_CHANGED = 76


def _load_plan(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


PROMPT_DIR = pathlib.Path(__file__).resolve().parent / "prompts"


def cmd_prompt(args):
    """Print a writing prompt.

    The prompts live here rather than in the worker so that the words a model is given and the checks
    its output must pass are one versioned thing, pinned by the same SHA. They were duplicated once,
    the two copies drifted, and a fix was very nearly made to the dead one.

    Bind the project's roadmap directory and PR citation name here. The worker fills the
    remaining `__PLACEHOLDERS__` after fetching.
    """
    path = PROMPT_DIR / f"{args.name}.md"
    if not path.is_file():
        print(f"no such prompt: {args.name}", file=sys.stderr)
        return 1
    text = path.read_text(encoding="utf-8")
    text = text.replace("TauCetiRoadmap", os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap"))
    text = text.replace("TauCeti#", os.environ.get("TAUCETI_CONTENT_NAME", "TauCeti") + "#")
    text = text.replace("Tau Ceti", os.environ.get("TAUCETI_CONTENT_NAME", "Tau Ceti"))
    sys.stdout.write(text)
    return 0


def cmd_due(args):
    from . import gh, plan

    commits = gh.recent_roadmap_commits(limit=args.limit)
    try:
        reason = plan.check_cadence(commits, idle_hours=args.idle_hours)
    except plan.NotDue as exc:
        print(f"not due: {exc}")
        return EX_NOPROGRESS
    print(f"due: {reason}")
    return 0


def cmd_plan(args):
    from . import plan, window
    from .docs import DocsGenerationChanged
    from .provenance import ProvenanceError, retain_migration

    migration = window.current_migration()
    if not args.out and not migration.empty:
        raise ProvenanceError("a nonempty history migration requires plan --out to retain its snapshot")
    try:
        with window.using_migration(migration):
            result = plan.build_plan(
                roadmap_dir=args.roadmap_dir,
                roadmap_ref=args.roadmap_ref,
                code_dir=args.code_dir,
                ref=args.ref,
                idle_hours=args.idle_hours,
                min_prs=args.min_prs,
                only_area=args.area,
                strategy=args.strategy,
                threshold=args.threshold,
                table_path=args.table,
                label_cache=args.label_cache,
                skip_areas=frozenset(args.skip_area),
            )
    except DocsGenerationChanged as exc:
        return _generation_changed("plan", exc)
    except plan.NotDue as exc:
        print(f"not due: {exc}", file=sys.stderr)
        return EX_NOPROGRESS
    if args.out:
        from .docs import ArtifactError, Docs, store

        target = pathlib.Path(args.out)
        pin = result["documentation"]
        # A content-named sibling prevents concurrent plan writers from replacing the bundle
        # belonging to another complete plan. Keep these files with retained report artifacts.
        sibling = target.with_name(target.name + ".facts-" + pin["facts_sha256"] + ".json.gz")
        Docs(pin=pin).retain(sibling)
        result["documentation"] = {**pin, "bundle_file": sibling.name}
        if not migration.empty:
            result["history_migration_file"] = retain_migration(migration, target)
        out = plan.plan_json(result)
        if not store(target, (out + "\n").encode("utf-8")):
            raise ArtifactError(f"could not atomically retain plan at {target}")
        print(f"wrote {args.out}: {result['roadmap']}, {len(result['prs'])} PR(s)")
    else:
        print(plan.plan_json(result))
    return 0


def cmd_facts(args):
    from . import facts
    from . import window
    from .provenance import saved_migration
    from .docs import DocsGenerationChanged, ReplanRequired

    p = _load_plan(args.plan)
    if "source" in p and p["source"] is None:
        raise ReplanRequired("invalid saved source repository binding; replan")
    pin, bundle_path = _saved_bundle(p, args.plan)
    # The plan's PR list is the area filter. Without it `collect` would walk every merged PR in the
    # commit range, so a report on one roadmap would be grounded in every roadmap's work.
    try:
        carried = {row["sha"]: row["number"] for row in p.get("carried") or []}
    except (TypeError, KeyError):
        raise ReplanRequired("invalid saved carried pull requests; replan") from None
    try:
        migration = saved_migration(p, args.plan)
        with window.using_migration(migration):
            result = facts.collect(args.code_dir, p["from_sha"], p["to_sha"], pr_numbers=p["prs"],
                                   documentation=pin, bundle_path=bundle_path, carried=carried,
                                   facades=p.get("facades"),
                                   # The tree index sits beside the facts file, which names it.
                                   tree_path=(args.out + facts.TREE_SUFFIX) if args.out else None,
                                   **({"source_record": p["source"]} if "source" in p else {}))
    except DocsGenerationChanged as exc:
        return _generation_changed("facts", exc)
    except facts.FactsError as exc:
        # A real error, never "nothing to do": no writing model may be started without the facts.
        print(f"facts: {exc}", file=sys.stderr)
        return 1
    out = json.dumps(result, indent=2, sort_keys=True)
    if args.out:
        pathlib.Path(args.out).write_text(out + "\n", encoding="utf-8")
        print(f"wrote {args.out}: {len(result['declarations'])} declaration(s) "
              f"in {len(result['files'])} file(s)")
    else:
        print(out)
    return 0


def _saved_bundle(p, plan_path):
    """`(pin, bundle_path)`: a saved plan's documentation pin and the bundle retained beside it."""
    from .docs import ReplanRequired

    pin = p.get("documentation")
    if pin is None:
        raise ReplanRequired("the plan pins no documentation facts; replan the window")
    bundle_path = None
    if isinstance(pin, dict) and "bundle_file" in pin:
        name = pin["bundle_file"]
        if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\\" in name:
            raise ReplanRequired("invalid saved bundle filename")
        bundle_path = pathlib.Path(plan_path).parent / name
    return pin, bundle_path


def cmd_check(args):
    from . import check
    from .docs import Docs, DocsGenerationChanged

    p = _load_plan(args.plan)
    docs = None
    if not args.no_links:
        pin, bundle_path = _saved_bundle(p, args.plan)
        try:
            docs = Docs(pin=pin, bundle_path=bundle_path)
        except DocsGenerationChanged as exc:
            return _generation_changed("check", exc)
    return check.run(p, args.facts, args.status_body, args.section_body, args.roadmap_dir, docs=docs)


def _generation_changed(stage, exc):
    print(f"{stage}: documentation-generation-changed: {exc}", file=sys.stderr)
    return EX_DOCS_GENERATION_CHANGED


def cmd_apply(args):
    from . import apply as apply_mod
    from .docs import FactsReplanRequired, ReplanRequired
    from .provenance import saved_migration

    p = _load_plan(args.plan)
    from . import gh, window

    try:
        try:
            migration = saved_migration(p, args.plan)
        except FactsReplanRequired as exc:
            raise ReplanRequired(str(exc)) from None
        with window.using_migration(migration):
            return apply_mod.run(
                plan=p,
                status_body_file=args.status_body,
                section_body_file=args.section_body,
                roadmap_dir=args.roadmap_dir,
                dry_run=args.dry_run,
                version=args.version,
            )
    except gh.PublicationRejected as exc:
        print(f"publication needs recovery: {exc}", file=sys.stderr)
        return 78
    except (gh.GhError, apply_mod.RemoteUnavailable) as exc:
        print(f"publication temporarily unavailable: {exc}", file=sys.stderr)
        return 77
    except (apply_mod.ApplyError, OSError) as exc:
        print(f"local publication state needs recovery: {exc}", file=sys.stderr)
        return 78



def cmd_announce(args):
    from . import announce as announce_mod

    return announce_mod.run(
        section_file=args.section,
        topic=args.topic,
        channel=args.channel,
        roadmap_parent=args.roadmap_parent,
        dry_run=args.dry_run,
        summaries=args.summaries,
        roadmap_dir=args.roadmap_dir,
    )


def _write_json(path, data):
    from .docs import ArtifactError, store

    if not store(pathlib.Path(path), (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False)
                                      + "\n").encode("utf-8")):
        raise ArtifactError(f"could not atomically write {path}")


def _audit_inputs(args):
    """`(plan, plan_sha256, facts)` for the steps that read both; facts is None without `--facts`."""
    from . import audit

    plan = audit.read_plan(audit.load_json(args.plan, "plan"))
    plan_sha = audit.file_sha256(args.plan)
    facts = None
    if getattr(args, "facts", None):
        facts = audit.read_facts(audit.load_json(args.facts, "facts file"), plan_sha)
    return plan, plan_sha, facts


def cmd_audit_plan(args):
    from . import audit
    from .docs import DocsGenerationChanged

    from . import docs as docs_mod, statements as statements_mod

    material = audit.load_json(args.material, "material file")
    source = audit.load_json(args.source, "source binding") if args.source else None
    key, queue_reason = args.section, None
    if args.queue is None:
        if args.entry is not None or args.key is not None:
            raise audit.AuditError("--entry and --key choose an entry of --queue")
        evidence = audit.read_evidence(args.evidence, args.evidence_file, audit.read_material(material, key))
    else:
        if args.evidence:
            raise audit.AuditError("--queue takes the evidence from its entry; --evidence cannot be added")
        if args.entry is not None and args.key is not None:
            raise audit.AuditError("--entry and --key are alternatives")
        entry = audit.read_queue_entry(audit.load_json(args.queue, "queue file"), args.entry, args.key)
        key, queue_reason = entry["key"], entry["reason"]
        checked = audit.read_material(material, key)
        audit.check_queue_entry(entry, checked)
        evidence = audit.read_evidence([f"{k}:{r}" for k, r in entry["refs"]], args.evidence_file, checked,
                                       exactly=entry["refs"] if args.evidence_file is not None else None)
    try:
        docs = docs_mod.discover()
        statements = statements_mod.discover()
        result = audit.build_plan(key=key, material=material, evidence=evidence,
                                  code_dir=args.code_dir, ref=args.ref, source=source, docs=docs,
                                  statements=statements, material_sha256=audit.file_sha256(args.material),
                                  queue_reason=queue_reason,
                                  context=audit.read_context_refs(args.evidence_file))
    except DocsGenerationChanged as exc:
        return _generation_changed("audit plan", exc)
    # Hash-named siblings, as `plan --out` keeps: the files the plan pins outlive the live site.
    target = pathlib.Path(args.out)
    facts_file = target.with_name(f"{target.name}.facts-{docs.facts_hash}.json.gz")
    docs.retain(facts_file)
    result["documentation"] = {**result["documentation"], "bundle_file": facts_file.name}
    stmt_file = target.with_name(f"{target.name}.statements-{statements.statements_hash}.json.gz")
    statements.retain(stmt_file)
    result["statements"] = statements.pin()
    _write_json(target, result)
    print(f"wrote {args.out}: {result['key']} at {result['revision'][:7]}, "
          f"{len(result['evidence'])} piece(s) of evidence")
    return 0


def cmd_audit_statements(args):
    from . import statements as statements_mod
    from .docs import ConfigurationError, DocsError, DocsGenerationChanged, store

    try:
        reader = statements_mod.discover()
        if not reader.share():
            raise DocsError(f"cannot keep {statements_mod.FILENAME} at {reader.cache_path}")
        path = reader.cache_path
        if args.out:
            path = pathlib.Path(args.out)
            tmp = path.with_name(f".tmp-{path.name}")
            tmp.unlink(missing_ok=True)
            try:
                os.link(reader.cache_path, tmp)
                os.replace(tmp, path)
            except OSError:
                tmp.unlink(missing_ok=True)
                if not store(path, reader.cache_path.read_bytes()):
                    raise DocsError(f"cannot write {path}") from None
    except DocsGenerationChanged as exc:
        return _generation_changed("audit statements", exc)
    except (DocsError, ConfigurationError, OSError) as exc:
        print(f"audit statements: {' '.join(str(exc).split())}", file=sys.stderr)
        return 1
    print(f"source_commit: {reader.commit}")
    print(f"statements_sha256: {reader.statements_hash}")
    print(f"path: {path}")
    return 0


def _saved_statements(plan, plan_path):
    from .docs import ReplanRequired
    from .statements import Statements

    pin = plan.get("statements")
    name = pin.get("bundle_file") if isinstance(pin, dict) else None
    if name is not None and (not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\\" in name):
        raise ReplanRequired("invalid saved statements filename")
    return Statements(pin=pin, bundle_path=pathlib.Path(plan_path).parent / name if name else None)


def cmd_audit_facts(args):
    from . import audit
    from .docs import Docs, DocsGenerationChanged

    plan, plan_sha, _ = _audit_inputs(args)
    try:
        pin, bundle_path = _saved_bundle(plan, args.plan)
        docs = Docs(pin=pin, bundle_path=bundle_path)
        statements = _saved_statements(plan, args.plan)
        result = audit.collect(plan, args.code_dir, docs=docs, statements=statements, plan_sha256=plan_sha)
    except DocsGenerationChanged as exc:
        return _generation_changed("audit facts", exc)
    _write_json(args.out, result)
    counts = result["counts"]
    print(f"wrote {args.out}: {counts['declarations']} declaration(s), {counts['missing']} missing, "
          f"{counts['sorried']} sorried, {counts['cut_declarations']} cut")
    return 0


def cmd_audit_prompt(args):
    from . import audit

    plan, _, facts = _audit_inputs(args)
    template = (PROMPT_DIR / "audit.md").read_text(encoding="utf-8")
    template = template.replace("Tau Ceti", os.environ.get("TAUCETI_CONTENT_NAME", "Tau Ceti"))
    sys.stdout.write(audit.render_prompt(plan, facts, template))
    return 0


def cmd_audit_check(args):
    from . import audit

    plan, _, facts = _audit_inputs(args)
    try:
        checked = audit.check_answer(plan, facts, pathlib.Path(args.answer).read_text(encoding="utf-8"))
    except audit.AnswerRefused as exc:
        print(f"FAIL: {exc}")
        return 1
    print(f"ok: {checked['verdict']}, {len(checked['judgments'])} judgment(s), "
          f"{len(checked['declarations'])} declaration(s) relied on")
    return 0


def cmd_audit_apply(args):
    from . import audit

    plan, _, facts = _audit_inputs(args)
    try:
        checked = audit.check_answer(plan, facts, pathlib.Path(args.answer).read_text(encoding="utf-8"))
    except audit.AnswerRefused as exc:
        print(f"FAIL: {exc}")
        return 1
    entries = audit.records_for(plan, checked, args.auditor, args.at or audit.now())
    path = audit.write_records(plan, entries, args.roadmap_dir)
    for record, _ in entries:
        print(f"record {record['id'][:12]}: {record['verdict']}, independent {json.dumps(record['independent'])}")
    print(f"branch: {audit.branch_name(plan)}")
    print(f"path: {path}")
    return 0


def cmd_audit(args):
    from . import audit

    try:
        return args.audit_fn(args)
    except audit.AuditError as exc:
        print(f"audit {args.audit_cmd}: {exc}", file=sys.stderr)
        return 1


def _audit_parser(sub):
    au = sub.add_parser("audit", help="assess one roadmap section against the library")
    steps = au.add_subparsers(dest="audit_cmd", required=True)
    au.set_defaults(fn=cmd_audit)

    p = steps.add_parser("plan", help="the section, the evidence and the documentation pin")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--section", help="the section key, as in Area.1.1")
    which.add_argument("--queue", help="a tauceti-audit-queue/v1 file: plan one of its entries")
    p.add_argument("--entry", type=int, default=None, metavar="N",
                   help="with --queue, the entry at position N, counting from 0 (default 0)")
    p.add_argument("--key", default=None, help="with --queue, the entry for this section key")
    p.add_argument("--material", required=True, help="the section's tauceti-section-material/v1 file")
    p.add_argument("--evidence", action="append", default=[], metavar="KIND:REF",
                   help="credit:<record id> or marker:<pull request number> (repeatable)")
    p.add_argument("--evidence-file", default=None,
                   help="a tauceti-audit-evidence/v1 file: credit records, marker authors and bodies")
    p.add_argument("--code-dir", required=True, help="a content checkout holding the documented revision")
    p.add_argument("--ref", default=None, help="the branch R must be reachable from (default origin/docgen)")
    p.add_argument("--source", default=None, help="a tauceti-progress.source/v1 binding (Forgejo content)")
    p.add_argument("--out", required=True)
    p.set_defaults(audit_fn=cmd_audit_plan)

    s = steps.add_parser("statements", help="the current build's statements file, from the shared cache")
    s.add_argument("--out", default=None, help="also place the file here (a hard link or a copy)")
    s.set_defaults(audit_fn=cmd_audit_statements)

    f = steps.add_parser("facts", help="the evidence expanded to declarations with statements")
    f.add_argument("--plan", required=True)
    f.add_argument("--code-dir", required=True)
    f.add_argument("--out", required=True)
    f.set_defaults(audit_fn=cmd_audit_facts)

    r = steps.add_parser("prompt", help="print the auditor's prompt")
    r.add_argument("--plan", required=True)
    r.add_argument("--facts", required=True)
    r.set_defaults(audit_fn=cmd_audit_prompt)

    c = steps.add_parser("check", help="validate the model's answer. exit 1 on a finding")
    c.add_argument("--plan", required=True)
    c.add_argument("--facts", required=True)
    c.add_argument("--answer", required=True)
    c.set_defaults(audit_fn=cmd_audit_check)

    a = steps.add_parser("apply", help="append the record(s) to <Area>/ASSESSMENTS.md")
    a.add_argument("--plan", required=True)
    a.add_argument("--facts", required=True)
    a.add_argument("--answer", required=True)
    a.add_argument("--roadmap-dir", required=True, help="a roadmap checkout at or after the roadmap commit")
    a.add_argument("--auditor", required=True, help="the account that will open the pull request")
    a.add_argument("--at", default=None, help="the record time, YYYY-MM-DDTHH:MM:SSZ (default now)")
    a.set_defaults(audit_fn=cmd_audit_apply)


def build_parser():
    ap = argparse.ArgumentParser(prog="tauceti-progress", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("due", help="is an update due? (one API call, no clone)")
    d.add_argument("--idle-hours", type=float, default=None,
                   help="hours of quiet required (default 8)")
    d.add_argument("--limit", type=int, default=30,
                   help="how many roadmap commits to inspect (default 30)")
    d.set_defaults(fn=cmd_due)

    p = sub.add_parser("plan", help="pick the roadmap and the PR window")
    p.add_argument("--roadmap-dir", required=True, help="a TauCetiRoadmap checkout")
    p.add_argument("--roadmap-ref", default=None,
                   help="freshly fetched full-history Roadmap ref for cadence (otherwise use GitHub)")
    p.add_argument("--code-dir", required=True, help="a full-history TauCeti checkout")
    p.add_argument("--ref", default=None,
                   help="the code ref to read (default: the docs-tracking branch, origin/docgen)")
    p.add_argument("--idle-hours", type=float, default=None)
    p.add_argument("--min-prs", type=int, default=None)
    p.add_argument("--area", default=None, help="force a single area (testing)")
    p.add_argument("--skip-area", action="append", default=[], metavar="AREA",
                   help="never choose this roadmap (repeatable)")
    p.add_argument("--strategy", choices=("busiest", "threshold"), default="busiest",
                   help="busiest (default): the area with the most PRs, subject to --idle-hours and "
                        "--min-prs. threshold: any roadmap whose PRs plus days since its last "
                        "report exceed --threshold; see plan.py")
    p.add_argument("--threshold", type=float, default=None,
                   help="threshold only: the N + T a roadmap must exceed (default 10)")
    p.add_argument("--table", default=None,
                   help="threshold only: write every roadmap's standing under the rule to this "
                        "JSON file, whether or not one qualifies")
    p.add_argument("--label-cache", default=None,
                   help="a JSON file that keeps each area's closed PRs between runs, so a later run "
                        "asks GitHub only for what closed since")
    p.add_argument("--out", default=None, help="write the plan JSON here instead of stdout")
    p.set_defaults(fn=cmd_plan)

    f = sub.add_parser("facts", help="what declarations landed in the window")
    f.add_argument("--plan", required=True)
    f.add_argument("--code-dir", required=True)
    f.add_argument("--out", default=None)
    f.set_defaults(fn=cmd_facts)

    c = sub.add_parser("check", help="hold the model's two bodies to the prompt and the facts")
    c.add_argument("--plan", required=True)
    c.add_argument("--facts", required=True, help="the facts file the model was given")
    c.add_argument("--status-body", required=True)
    c.add_argument("--section-body", required=True)
    c.add_argument("--roadmap-dir", required=True, help="the TauCetiRoadmap checkout the plan was made from")
    c.add_argument("--no-links", action="store_true",
                   help="do not look links up in the plan's pinned documentation facts")
    c.set_defaults(fn=cmd_check)

    a = sub.add_parser("apply", help="write the files and open the PR")
    a.add_argument("--plan", required=True)
    a.add_argument("--status-body", required=True, help="file holding the model's STATUS prose")
    a.add_argument("--section-body", required=True, help="file holding the model's section prose")
    a.add_argument("--roadmap-dir", required=True, help="a writable TauCetiRoadmap clone")
    a.add_argument("--version", default=None, help="the TauCetiProgress SHA to record in the PR")
    a.add_argument("--dry-run", action="store_true", help="produce the commit, push nothing")
    a.set_defaults(fn=cmd_apply)

    pr = sub.add_parser("prompt", help="print a writing prompt, for the worker to fill in")
    # A plain string, not `choices=`: that would enumerate the directory at import time, so a build
    # that shipped no prompts would fail while merely parsing `--help`. `cmd_prompt` reports a
    # missing prompt properly.
    pr.add_argument("name", help="which prompt: progress (the worker's two-file prompt, with the "
                    "per-layer coverage block) or status (a standalone prose-only STATUS body, "
                    "which yields a report with no coverage header)")
    pr.set_defaults(fn=cmd_prompt)

    n = sub.add_parser("announce", help="post a section to Zulip")
    n.add_argument("--section", required=True, help="file holding the rendered section")
    n.add_argument("--channel", default=None)
    n.add_argument("--topic", default=None,
                   help="the topic; with --summaries, the one for a roadmap whose arXiv class cannot be read")
    n.add_argument("--summaries", action="store_true",
                   help="post only the summary the section ends with, to its roadmap's arXiv topic")
    n.add_argument("--roadmap-dir", default=None,
                   help="with --summaries, the roadmap checkout holding each roadmap's metadata.toml")
    n.add_argument(
        "--roadmap-parent",
        choices=(os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap"), os.environ.get("TAUCETI_COMPLETED_DIR", "Completed")),
        default=os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap"),
        help="parent directory containing the roadmap in TauCetiRoadmap",
    )
    n.add_argument("--dry-run", action="store_true")
    n.set_defaults(fn=cmd_announce)
    _audit_parser(sub)
    return ap


def main(argv=None):
    from tauceti_tools.project import conf_argument

    args = build_parser().parse_args(conf_argument(list(sys.argv[1:] if argv is None else argv))[1])
    # Defaults live in plan.py so there is one source of truth for the thresholds.
    from . import plan as plan_mod

    if getattr(args, "idle_hours", None) is None:
        args.idle_hours = plan_mod.IDLE_HOURS
    if getattr(args, "min_prs", None) is None:
        args.min_prs = plan_mod.MIN_PRS
    if getattr(args, "threshold", None) is None:
        args.threshold = plan_mod.THRESHOLD
    if getattr(args, "ref", None) is None:
        args.ref = plan_mod.CODE_REF
    from .docs import ArtifactError, ConfigurationError, FactsReplanRequired, ReplanRequired
    from .provenance import ProvenanceError

    try:
        return args.fn(args)
    except FactsReplanRequired as exc:
        print(f"{args.cmd}: facts-replan-required: {exc}", file=sys.stderr)
        return EX_DOCS_GENERATION_CHANGED
    except ReplanRequired as exc:
        print(f"{args.cmd}: saved plan requires recovery: {exc}", file=sys.stderr)
        return 78
    except ConfigurationError as exc:
        print(f"{args.cmd}: {exc}", file=sys.stderr)
        return 1
    except ProvenanceError as exc:
        print(f"{args.cmd}: invalid history configuration: {exc}", file=sys.stderr)
        return 1
    except ArtifactError as exc:
        print(f"{args.cmd}: facts preparation unavailable: {exc}", file=sys.stderr)
        return 77  # retriable infrastructure wait; never EX_NOPROGRESS
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
