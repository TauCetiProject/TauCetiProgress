# TauCetiProgress

Progress reporting for [Tau Ceti](https://github.com/TauCetiProject/TauCeti): what has actually
been achieved on each roadmap, written for a human to read in a minute.

Each roadmap directory in
[TauCetiRoadmap](https://github.com/TauCetiProject/TauCetiRoadmap) carries two generated files:

- **`STATUS.md`** — a snapshot, rewritten whole on each update. It says which parts of the roadmap
  are done and sketches the frontier, headed by the commit it describes.
- **`PROGRESS.md`** — an append-only log. Each section covers one window of merged PRs as a few
  holistic paragraphs, emphasising named theorems rather than listing every PR.

Zulip hears about a roadmap at most once a week. When its unannounced sections come to 20 merged
pull requests and seven days have passed, the next section ends with a short summary of all of them,
and that is what is posted ([Zulip summaries](#zulip-summaries)).

## Why this repo exists

The rubrics-and-machinery split of
[TauCetiReview](https://github.com/TauCetiProject/TauCetiReview), applied to reporting: the
prompts and the tooling live here, the output lands in TauCetiRoadmap, and
[TauCetiWorker](https://github.com/TauCetiProject/TauCetiWorker) drives it.

The design rule is that **a model only ever writes prose**. Every decision — whether an update is
due, which roadmap it covers, which PRs are in the window, and what mathematics actually landed —
is made by tested Python before any model starts, and the git and pull-request work afterwards is
done by tested Python too.

## The commands

```
tauceti-progress due                      is an update due? (one API call, no clone)
tauceti-progress plan   --roadmap-dir DIR pick the roadmap and the PR window
tauceti-progress facts  --plan FILE       what declarations actually landed in the window
tauceti-progress check  --plan FILE ...   hold the model's two bodies to the prompt and the facts
tauceti-progress apply  --plan FILE ...   write the files, open the PR (resumable)
tauceti-progress announce --section FILE  post a new section, or its summary, to Zulip (idempotent)
tauceti-progress audit plan|facts|prompt|check|apply   assess one roadmap section (below)
```

`due` is the only one that runs often; it exits 75 ("no progress") when nothing is due, matching
the worker's convention. `plan` runs at most once a day.

### Choosing the roadmap

`plan` uses the `busiest` strategy by default: it waits until no report has landed anywhere for 8
hours, then takes the roadmap with the most PRs in its window, if it has at least 10.

`plan --strategy threshold` decides per roadmap and has no project-wide cadence, for a caller that
polls for work. With N the PRs in a roadmap's window and T the days since its last report landed
(since its README was added, if it has never been reported), a roadmap qualifies when N > 0 and one
of these holds: N + T > 10 (`--threshold`); it is archived under `Completed/`; or it is not yet
assessed, meaning it has no report, or its report carries no coverage header bound to the README as
it now stands, for it and each sub-roadmap. The merge gate's six-hour interval per roadmap is
applied as well. Among the roadmaps that qualify the unassessed go first, then the largest N + T.
An open report holds its area for 72 hours whoever opened it, as long as its head repository still
exists. T is read from the roadmap checkout's history at `--roadmap-ref` (default `HEAD`), which
must be complete.

`--table FILE` (threshold only) writes every roadmap's standing as JSON, whether or not one
qualifies: `chosen`, `next_qualifies_at`, `to_sha`, and one row per roadmap with `area`, `prs`,
`days`, `score`, `assessed`, `complete`, `qualifies`, `qualifies_from` and `note`. When `plan` exits
75, `next_qualifies_at` is the earliest time a roadmap qualifies with the PRs it has now or an open
report stops holding its roadmap (a held row's `qualifies_from` is when its report goes stale), or
null when only new PRs, or a report closing, can make one qualify.

`--skip-area AREA` (repeatable, either strategy) keeps a roadmap from being chosen.
`--label-cache FILE` (either strategy) keeps each area's labelled PRs between runs: a later run makes
one search for what closed since the previous one, and the full labelled histories are read again
once a day. The search misses a label added to a PR that had already closed, so the chosen roadmap's
history is read in full before its plan is written: one more GraphQL query per plan, a page per 100
labelled PRs.

`build_plan` also plans from a bound `NativeSource`, whose content and roadmap repositories are both
on Forgejo; the command line binds none. Both strategies, the table, `--skip-area` and the label
cache work with one. Forgejo cannot search by close or update time, and lists by creation time,
which an import can set out of number order, so there each run reads the complete labelled listing,
as an uncached plan does. The cache file names its forge and repository, so a file written for one
is never read for another. Two things
are not supported: content on Forgejo with the roadmap on GitHub, and `apply` of a plan made from a
bound source, which it refuses.

### Checking the prose

`check --plan FILE --facts FILE --status-body FILE --section-body FILE --roadmap-dir DIR` renders
the report as `apply` would, without committing anything, and then holds it to what the prompt asks:
750 and 300 words, three paragraphs, the two status headings, and, when the plan asks for one, a
summary of at most 2000 characters on screen in three paragraphs. It refuses a documentation link that
was not copied from the facts or the previous report, one whose declaration is not in the plan's
pinned documentation facts, a layer the previous report assessed that is now `unassessed` against
the same README, a report that assesses no layer, and a bare URL whose final `?` or `!` the
rendered link would drop. Findings are printed as `FAIL:` lines and the
exit code is 1; the writing model can run it and repair what it reports. `--no-links` skips the
lookup in the pinned facts.

### The tree index

`STATUS.md` describes the whole roadmap, while the facts describe one window, and only the modules
within the blame budget (`MAX_MODULES`) of a busy one; the modules left out are named in
`uninspected_files`. A snapshot that judged gaps from window facts alone, and carried the previous
snapshot's gaps forward, would keep calling a result missing for as long as the window that landed
it was truncated. So `facts --out FILE` also writes `FILE.tree.tsv`, named under `tree` in the facts:
every documented declaration of the pinned build, one tab-separated line each with its kind,
canonical URL and the first sentence of its docstring. It is the whole tree at the window end
(about 200 MB at the project's current size), and the prompt has the writer search it
before it calls anything missing, open or not begun, including gaps carried over from the previous
report. `check` reads it from beside the facts file and accepts its URLs as supplied.

## The window cursor is a SHA, on the docs-tracking branch

A window is the half-open commit range `(from_sha, to_sha]` on TauCeti's **`docgen`** branch, where
`from_sha` is the `to_sha` of the previous `PROGRESS.md` section.

`docgen` nominates the most recent commit on `main` whose API documentation has been published, and
the window ends at **the commit the published documentation actually reports** — read from the site
itself, since the deploy is independent and the branch can sit ahead of it. Ending at the branch tip
instead would record a cursor covering work the report never described, and because the next window
starts after that cursor, the work in between would never be reported at all.

The cost is latency: a report describes the project as of the last published docs build rather than
the tip. That is the right trade for a document whose whole purpose is to be read, and the header
records the exact commit, so nothing is misdated.

Links are not computed by this project at all, and neither are declaration names. Both are read from
compiler-derived documentation facts, which carry the exact name, kind, canonical link, docstring,
source file and line range. `git blame` over those line ranges is what decides whether a declaration
belongs to the window.

There is deliberately no Lean parser here. Qualifying a name correctly means resolving `namespace`
against `section`, `end`, `open ... in` and `_root_`, and many real declarations (projections,
constructors, `deriving` output) are never written in the source at all. An approximation gets most
names right, which is the worst outcome available: the wrong ones are indistinguishable from the
right ones, and a link built from a wrong name is a plausible dead link.

The one thing read from Lean source is the import header, which is a fixed prefix of module names
and needs no name resolution. It answers what the documentation facts cannot: whether a facade
re-exports a declaration. For each module a reported commit touched that defines no declaration of
its own, the facts compare the repository modules it reaches through `public import` chains just
before and just after that commit, so a change is credited to the pull request that made it, carried
ones included. A plain `import` inside a `module` file re-exports nothing; outside the module system
every import does. An import-only pull request therefore reaches a report through its header change
rather than being refused as a window with no declarations. A facade that changed only through a
module it imports is not inspected, and the context says so rather than claiming it did not change.

A roadmap can also name its facades, the modules a reader imports to get its results, in its
`metadata.toml`:

```toml
topic = "math.PR"
facades = ["TauCeti.Probability.DeFinetti"]
```

For each one the facts record, at the window end, whether it exists and which repository modules it
reaches through `public import` chains, and the context says which of the window's declarations it
exports and which no facade exports. That is a statement about the roadmap as it stands, not only
about what the window changed. A roadmap that names no facades gets no such section, and the writer
is told to make no claim about export.

PR numbers come from the squash-merge commit
subjects in that range and are attributed by their `roadmap/<Area>` label. Label queries include all
closed PRs: bors squash merges close PRs without setting GitHub's merged flag, while native merges
also appear in the closed query. Only PR numbers found on the first-parent history enter a report,
so closing a PR without landing it does not count as progress.

A PR that merged with no `roadmap/` label at all (the labeller was not running while it was open) is
attributed by its merged commit instead: the labeller's own `classify` reads the commit message and
paths, and the forge is asked to confirm that the PR carries no roadmap label. Any roadmap label,
`roadmap/none` and `roadmap/Unknown` included, is kept as the answer. This applies inside a window;
a roadmap's first window is still placed by its labelled work.

One kind of PR enters a report from outside its window: one a report moved its cursor past without
seeing. Its label came after the window closed (a relabel, or a labeller outage), or its commit named
it only in a `Source-PR` citation that earlier readers did not look at. A PR labelled for the roadmap,
landed at or behind the cursor, and listed in no section is carried into the next section's `prs`;
the plan names it under `carried`, one row per commit citing it with its landing date, and `facts`
attributes its declarations. Beyond the PRs its window already holds, a section carries at most 20.
The backlog is ordered, PRs with a changed Lean file still in the documented commit first and then by
earliest landing, and cut into batches of 20 (a short last batch is filled from the front); the
documented commit picks the batch, and when `facts` can attribute nothing to it the planner moves to
the next that it can; a roadmap with nothing attributable in any batch is passed over for that
documented commit. The rest ride later sections. The merge gate refuses a section that carries
more than 20. The merge gate holds a section's `prs` to the same two sources: each must be cited on
the first-parent chain of its window, or meet this carry rule. A PR that one roadmap reported and a
relabel then moved to another is carried there too, and so appears in both.

Wall-clock time is used only for display. A cursor made of timestamps would be wrong: a worker
clock running fast advances it past PRs whose merge times then fall *before* the stored cursor, and
those PRs are never reported at all.

## Documentation generation retries

`plan` and `facts` exit **76** (`EX_DOCS_GENERATION_CHANGED`) when the documentation positively
changed under a plan: the live bundle no longer holds the exact bytes a plan pinned and no verified
local copy remains. Python callers receive `progress.docs.DocsGenerationChanged` with full
`expected` and `observed` commit IDs. The stderr diagnostic starts with
`<stage>: documentation-generation-changed:` (or `facts-replan-required:` when the pinned copy is
gone and the live bundle cannot replace it) and includes both commits when known. Neither command
writes its output artifact on this result. Existing artifacts are preserved; consumers must check
the exit code before using them.

Consumers should retry **plan and facts together**, at most twice after the initial attempt. Start
no writing model until both succeed. Persistent churn is an infrastructure wait for the same
unadvanced report obligation, without spending a repair attempt or report cadence window. Never
retry paid prose because facts changed. Keep prepared publication artifacts and the published cursor
intact.

Other failures are not this retry signal: unavailable documentation (including a site serving no
bundle) is an infrastructure wait (77), and an invalid factual window is an error (1). Missing
deleted modules remain allowed. The exact planned commit, history, declaration and publication
guards still apply.

## Documentation facts bundles

Each plan fetches `<docs base>/facts.json.gz` once. The base is `TAUCETI_DOCS_URL` (default
`https://taucetiproject.github.io/TauCeti/docs`, the Pages site TauCeti deploys). The
[TauCeti producer](https://github.com/TauCetiProject/TauCeti/pull/19012) deploys that single gzip
file beside `SOURCE_SHA` and the HTML it describes, and
[documents the format](https://github.com/TauCetiProject/TauCeti/blob/0424be258106fab1fc976fe35588a95d74a3e563/scripts/docs-facts.md).
The bundle is the only source of documentation facts. A site without one (HTTP 404), a bundle with
an unsupported schema, a fetch error, corrupt gzip/JSON, invalid provenance, or incomplete required
coverage stops the run as an infrastructure wait (77); none ever becomes empty facts.

A plan's `documentation` object saves the documentation origin, documented
source commit, compressed-byte SHA-256, generation identity, and module coverage. Gzip integrity,
schema, compiler-derived names/kinds/ranges, provenance, source/window history and required module
coverage are validated. Canonical URLs and docstrings come from the bundle; attribution still
uses Git blame at its exact source commit. Current HTML may have advanced.

The site serves only the current bundle. Before emitting a selected plan, Progress retains its
exact compressed bytes, keyed by documentation origin, source and hash. `plan --out FILE` also
writes a hash-named sibling bundle and records its relative `bundle_file` name in the pin, then
atomically writes the JSON plan. Both writes flush the file and parent directory. Keep that
bundle with the plan when moving or retaining report artifacts. Facts verifies the sibling first,
then the shared cache, without reading the live site when a valid copy is available.

The shared cache uses `TAUCETI_FACTS_CACHE` when set; otherwise it uses
`$XDG_STATE_HOME/tauceti-progress/facts` or `~/.local/state/tauceti-progress/facts`. Preserve this
state across mechanical attempts. Discovery fetches anew, and plans that end not due do not retain bundles. Shared entries can be
reclaimed after confirming that every retained plan referring to them has its own verified sibling;
keep each report's plan and bundle together for its lifetime. No automatic cleanup deletes pins.

If both local copies are missing or corrupt, facts may fetch the same URL again, accepting it only
when its hash and source still match. A complete changed bundle, unsupported live schema or HTTP
404 requests exit 76: the #25 bounded mechanical retry makes a fresh plan for the same unadvanced
obligation before any writer starts. Old/new source and hash diagnostics are included
when available. Transport errors, truncated/corrupt transfers, new-generation coverage errors or
retention failures exit 77 for an infrastructure wait. Invalid saved pin/history, contradictory
coverage, impossible pinned ranges, or a plan with no documentation pin exit 78 for safe recovery;
configuration mistakes exit 1. No failure changes a report cursor or deletes its artifacts.

Prepared reports publish against their original source/window identity without consulting live
facts. The [producer fixture](tests/fixtures/pages-facts/README.md) is the producer's real output.

Production use requires the deployed site to serve the bundle, and a Worker Progress pin with
bounded exit-76 mechanical retries (including `facts-replan-required`), exit-77/78 recovery
handling, and retention of `bundle_file` siblings with plans. A nonempty
[history migration policy](docs/source-provenance.md) additionally needs retention of
`history_migration_file` siblings and policy-aware saved-work identity. Empty-policy
plans need no additional file. Until the bundle is served, plans wait
(77). Use an existing naturally due report to verify prepare/publish through the normal Worker path.
Do not create a synthetic paid round, reset a cursor, or delete retained facts for acceptance.

## The coverage header

A status snapshot may carry a second machine header beside `tauceti-status:v1`:

```text
<!--tauceti-status:v1 {"roadmap":"EllipticCurves","to_sha":"…","ts":"…"}-->
<!--tauceti-coverage:v1 {"layers":[{"id":"Layer 0","remaining":"Weil reciprocity","state":"partial"},{"id":"Layer 1","state":"done"},…],"readme_sha":"…","roadmap":"EllipticCurves","to_sha":"…"}-->
# Status: EllipticCurves
```

It is the report's verdict on each layer of the roadmap, in a form a script can read; the prose
says the same things, but nothing can aggregate prose across forty roadmaps. The consumer is the
TauCeti site's Progress page (`scripts/roadmap_progress.py` in the TauCeti repository).

**Wire schema.** `roadmap` is the status header's area, or `Area/Child` for a sub-roadmap (below);
`to_sha` equals the status header's; `readme_sha` is the SHA-256 of the README the layers were read
from; `layers` is a non-empty list (at most 64) of `{"id", "state", "remaining"?}` with `id` a short
label (`Layer 3`, `Lane G`, `L0A`), `state` one of `done`, `partial`, `untouched`, `unassessed` (the
material said nothing), and `remaining` an optional one-line note of at most 200 characters. No other
keys anywhere. Keys are sorted and the JSON is compact, with `<` and `>` in a note written as
`\u003c` and `\u003e` so that no note can close the comment;
`files.require_coverage` is the one definition, and both the worker and the gate run it.

**Trust boundary.** The model supplies only the assessments, as JSON inside a fenced
```` ```coverage ```` block at the end of its status prose. Code supplies everything else: `plan`
records the README's layer headings (`Layer` / `Lane` / `Part` / `Stage`, or `L0A`-style labels)
and `readme_sha` in the plan; `apply` removes the block, validates the payload against the schema,
checks it names every listed layer exactly once and nothing else, and writes the header; the gate
treats the headers as part of the canonical prefix (the lines after the status header, nowhere else)
and re-validates them. The gate proves the header's shape, never its truth, and cannot check
`readme_sha` (it never checks out the roadmap repository): the header is a claim, not a certificate.

**Missing block.** A README with no layer headings gives a plan with no layers and a report with no
header. When the plan lists layers, the worker refuses a body with no block, just as it refuses a
block that is malformed, not JSON, or does not fit the plan: a new report changes the report hash,
which retires the site's hand transcription of the old report, so publishing it headerless would
turn assessed layers into unassessed ones. The model always has `unassessed` for a layer it cannot
judge. The gate is deliberately more lenient and still accepts a status file without the header,
which is what every report written before the header existed looks like.

**README hash.** `readme_sha` binds an assessment to the specification it was made against: layer
ids alone do not, since a layer's requirements can change under an unchanged heading. The consumer
refuses a header whose hash does not match the README it reads and shows those layers as
unassessed with that reason. The hash is of the README with its section tags taken out
(`layers.strip_tags`): a tag is a permanent name that the roadmap repository gives a section or a
layer, an anchor `<a id="7k2qxm"></a>` glued to its heading, and it is no requirement, so tagging
a README, or moving a tag with its section, leaves every assessment bound to it. The layer
headings are read from the same text, and the consumer strips the tags the same way.

**Umbrella areas.** An area whose directories include sub-roadmaps (RepresentationTheory's twelve)
is one labelled area with one report, so that report is the only account of its children. A
sub-roadmap is a directory directly below the area with a `README.md` and a `Suggested.lean`, the
consumer's rule. `plan` lists each one with layer headings under `sub_roadmaps`, with its
`Area/Child` id, its README path and its own `readme_sha`; the model reads those READMEs and answers
with a JSON object keyed by roadmap id instead of an array; and `apply` writes one coverage header
per sub-roadmap, each bound to its own README, after the area's own header (if its README has
layers) and in ascending order of name. The gate holds each to the same schema, requires
`Area/Child` with an alphanumeric child directly below the status file's own area, caps them at 32,
and treats all of them as part of the canonical prefix. A consumer that does not know sub-roadmap
headers ignores them: their `roadmap` never equals a row's own name.

**Rollout.** Merge here, then bump the two pins in TauCetiRoadmap's `progress-*.yml` workflows and
the worker's `PROGRESS_REF` to the same SHA, together: the generator and the gate must run one
version. Reports written before the bump simply have no header.

**Leaving the hand transcriptions.** Today the site reads layer states from a hand-transcribed
file in the TauCeti repository (`scripts/roadmap_coverage.json`), each entry bound to the exact
report it was read from. Nothing is backfilled: an area's transcription stays valid until its next
report, which after the bump carries the headers (the worker refuses one without them when there
are layers), and the site then reads those instead and the transcription is retired. That holds
for the RepresentationTheory children too, all at once, at the umbrella's next report, provided
the site reads sub-roadmap headers by then. Each entry can be deleted from the transcription file
once its roadmap's report carries a header.

## Zulip summaries

Reports land several times a week, which the website and the coverage tracking want, but one Zulip
message per report is more than people read. So Zulip gets summaries. `plan` asks for one, as the
plan's `summary` entry, when the roadmap's sections since its previous summary, this report's
included, cover at least 20 pull requests (`summary.MIN_PRS`) and at least seven days
(`summary.MIN_DAYS`) have passed since that summary's date. A roadmap that has never had one counts
from the sections that landed after the cutover: the first commit on the roadmap repository's `main`
at which its `progress-announce.yml` sets `summaries: true`. The announcer posted the sections before
it one by one. A roadmap moved to or from `Completed/` since then keeps the cursor its log had at the
old path, provided that log is a prefix of the current one. Until that commit exists, or when the
roadmap checkout is shallow, `plan` asks for no summary. A summary rides on a report, so a roadmap that has gathered the pull requests posts nothing
until its next report lands.

The writing model ends the section body with a ```` ```summary ```` block, at most 2000 characters as
it reads on screen, covering the whole span. `apply` turns it into a block after the section:

```
<!--tauceti-summary:v1 {"date":"2026-12-21","from_sha":"…","roadmap":"PDE","to_sha":"…"}-->
### Summary: 34 pull requests in 5 reports, 2026-12-14 to 2026-12-21

The summary.
```

`from_sha` is where the previous summary ended, or for a roadmap's first a section boundary;
`to_sha` is where its section ends; `date` is the day it was written, from which the next is
counted. The header is on one line exactly as `apply` writes it, and the heading follows at once;
the whole block is capped at 6500 bytes before anything else reads it, and its prose at 6000. The
gate and `announce` read it with one parser (`files.parse_summary_block`). The gate checks that the
block continues the previous summary and ends with its section, that the heading's counts are those of the sections it spans, that the date is not in the future,
and that the prose stays under a 2400-character ceiling and obeys the section's prose rules. It
does not check that a summary was due: a report carries one at most, so the per-report rate limit
bounds summaries as it bounds sections. A report whose summary fails these checks, or that lacks
the block the plan asked for, is published without one, and the next report is due one instead.

The log is therefore the record of what Zulip has been sent, and the planner needs nothing from
Zulip. `announce --summaries` posts the summary of each newly landed section, to the topic named by
the arXiv class in the roadmap's `metadata.toml` (`math.NT` gives **Number theory**), with the
heading's counts and dates as its lead and the id line `progress-summary-id:<Area>-<from7>-<to7>`.
Without `--summaries` it posts every section, as before, leaving any summary out.

## Section assessments

A roadmap directory may also carry **`ASSESSMENTS.md`**, an append-only file of section
assessments. Each record is an auditor's verdict on one section, at one fingerprint of its text,
against the content repository at one revision R. `progress/assessments.py` parses, validates and
renders it; `progress/assess_gate.py` is its publication check; `tauceti-progress audit` (below)
writes records into it.

```text
<!--tauceti-assessments:v1 {"roadmap":"PowerSeries"}-->
# Section assessments: PowerSeries

An append-only record of assessments of the PowerSeries roadmap's sections, oldest first. …

<!--tauceti-assessment:v1 {"at":"2026-12-06T10:00:00Z","auditor":"…","declarations":[…],"evidence":[{"kind":"credit","ref":"…"}],"fp":"ab12cd34ef56","fp_rule":1,"id":"…","independent":true,"mathlib":"…","revision":"…","roadmap_commit":"…","section":{"focus":"PowerSeries","id":"PowerSeries.0.1"},"verdict":"rejects"}-->
## `PowerSeries.0.1` at `a1b2c3d`: evidence rejected

The reason, at most 1,200 characters of plain text.
```

**Record keys**, all required except `context`, and no others:

| Key | Value |
| --- | --- |
| `section` | `{"focus", "id"}`, the section's key as target markers and credits name it; `focus` is this file's roadmap |
| `fp`, `fp_rule` | the section's fingerprint (12 to 64 hex digits) and the number of the rule that computed it |
| `context` | from `fp_rule` 2, whose `fp` leaves it out: the digest of the text the section inherits, `<12 hex digits>/<12 hex digits>` for its roadmap's opening and its layer's text. A reader compares it with the section's present one to see that shared text was edited since; it decides nothing about the evidence |
| `roadmap_commit` | the roadmap repository commit whose section text was judged |
| `revision` | R, the content repository commit judged against |
| `mathlib` | the Mathlib commit R pins in its `lake-manifest.json` |
| `verdict` | `confirms` or `rejects` (the evidence listed), `incomplete` (the section is incomplete at R), `not-assessed` |
| `evidence` | what was judged: `{"kind": "credit", "ref": <credit record id>}` or `{"kind": "marker", "ref": "<pull request>"}`, where a pull request is a number of the content repository on GitHub or the qualified key of one landed through another forge (below); at least one for `confirms` and `rejects` |
| `independent` | `true` when the author of every piece of evidence listed was read and none is the auditor (compared case-insensitively), `false` when any is the auditor or could not be read, `null` when `evidence` is empty |
| `declarations` | the declarations reviewed, `{"name", "in": "TauCeti" or "Mathlib", "statement_sha256"?}` |
| `auditor` | the account that made the assessment |
| `at` | when, as `YYYY-MM-DDTHH:MM:SSZ` |
| `id` | the SHA-256 of the record without `id`, a newline, and the reason |

The header JSON is compact with sorted keys, and `<` and `>` are written as `<` and
`>`. The reason is plain text: no HTML comment, no heading line, no control character other
than a newline, no leading or trailing space. The file has one spelling: `parse` re-renders what
it read and refuses the file unless that reproduces it exactly, so an unknown key, a reordered
field, a second record with the same id, or a stray line is an error rather than something a reader
might interpret.

`independent` is `null`, not `false`, for a record that lists no evidence (an `incomplete` or
`not-assessed` verdict with nothing reviewed): there is no author for the auditor to coincide with,
and `false` would count it with records whose auditor did judge its own work. The key is present in
every record all the same, so the key set stays fixed. A reader that wants independent assessments
selects `true`.

**The gate.** An update is a pull request from a branch `assess/<first 7 of R>/<Area>`, changing
exactly `TauCetiRoadmap/<Area>/ASSESSMENTS.md` (or the same under `Completed/`) as a regular file,
for a roadmap whose `README.md` is on the base branch. The file on the head must be the file on the
base branch plus one to twenty records, and the whole file must parse. Every added record:

- names the R the branch names, which is reachable from the content repository's `docgen` branch,
  and the Mathlib commit R pins;
- names a roadmap commit in the base branch's history;
- names as auditor the account that opened the pull request;
- names evidence that exists and belongs to its section: a credit must be on a credit chain of the
  record's section (`refs/tauceti-credits/v1/<focus>/<id>/<fp_rule>/<fp>`, any `<fp_rule>/<fp>`)
  and be a credit of that section by `focus` and `id`; a marker's pull request must exist in the
  content repository or in a repository that lands on its mainline (below), and its body must
  carry a `tauceti-target:v1` marker whose `focus` and `id` are the record's `section`;
- states `independent` truly. A credit's author is the `author` of its record, read from the
  claims repository at that commit on the credit chain; a marker's author is the author of the
  pull request, on either forge. The gate computes the value from those authors and refuses
  a record that states anything else, in either direction.

An auditor may judge evidence it wrote, and an evidence author that cannot be read is not a
refusal: projects whose workers and auditors publish from one account would otherwise have every
assessment refused. Such a record lands with `independent: false`, which readers can weigh.

A credit and a marker are matched on section identity alone. A credit's `fp` and `fp_rule`, and a
marker's `fp`, `fp_rule` and `roadmap_sha`, may differ from the record's or (for a marker) be
missing: judging work done against an older text of the section, such as a credit queued for
review when the section's text was strengthened, or a marker written before those fields existed,
is an intended use, and the record's own `fp` says which text the verdict is about. The collector
lists the section's credit chains (one paginated `git/matching-refs` read) and asks whether the
credit is reachable from each, the record's own fingerprint first, until one answers. A `partial` marker counts as evidence, `confirms` included, since
several partial pull requests may together complete a section; the verdict says whether the
evidence listed does. The gate prints, for each marker cited, the fingerprints and `partial` flags
of the markers that matched, so a reader of the run can see what the verdict was set against.

All four verdicts land on these conditions alone: `confirms`, `rejects`, `incomplete` and
`not-assessed` are published automatically, and none waits for a further review. Nothing else is
required. An assessment at a revision that earlier records already name is as
valid as the first, so there is no interval between updates, no cursor or window, and no snapshot
that has to advance. What lands is the validated blob written into current `main` by
compare-and-swap, as for reports.

The pull request's head can still move after the last check before the swap, so what landed is
the head that was validated, and the commit says so (`Validated head H of #N against main M`, with
no closing keyword). After the swap the pull request is re-read: it is closed only while its head is
H, and re-read after closing, since a close cannot name the head it expects. A head that moved
before the close leaves the pull request open with a comment saying which head landed; one that
moved while it was being closed is reopened, and a refused reopen fails the run. Either way the
newer head goes through the gate on its own run (its push or the reopen offers it; a run that
judged it before the swap finds `main` changed and leaves it open to be offered again). A push that
arrives after the close took effect does not move a closed pull request's head.

An update waits behind a busy merge queue, as reports do. With `hold_while_queue_busy`,
`assess-merge.yml` reads the queue on `main` directly before every swap, through `merge.yml`'s own
reader (`.github/scripts/merge_queue.sh`). While the queue holds an entry enqueued less than
`queue_stale_seconds` ago (two hours by default), nothing lands and the pull request stays open to
be offered again; an unreadable queue fails the run without landing. The caller template holds on
every run but a dispatch by hand.

`.github/scripts/collect_assess.py` gathers the facts at two pinned SHAs and
`.github/workflows/assess-merge.yml` runs the gate and lands the file; the caller template is
`roadmap-workflows/assess-merge.yml`, pinned like `progress-merge.yml`. The gate's decision is a
function of collected facts and does not depend on the forge; the collector and the workflows read
GitHub's API, like the report gate's.

### Auditing a section

`tauceti-progress audit` assesses one section chosen by hand. It is five steps, each reading and
writing files, so a caller can run them in order and keep every artifact. No step starts a model:
the caller gives the prompt to one and hands its reply to `check` and `apply`.

```
audit plan   --section KEY --material FILE [--evidence KIND:REF ...] [--evidence-file FILE]
             --code-dir DIR [--ref REF] [--source FILE] --out PLAN
audit plan   --queue FILE [--entry N | --key KEY] --material FILE [--evidence-file FILE]
             --code-dir DIR [--ref REF] [--source FILE] --out PLAN
audit facts  --plan PLAN --code-dir DIR --out FACTS
audit prompt --plan PLAN --facts FACTS                   (prints the prompt)
audit check  --plan PLAN --facts FACTS --answer FILE     (exit 1 and a FAIL: line on a finding)
audit apply  --plan PLAN --facts FACTS --answer FILE --roadmap-dir DIR --auditor LOGIN [--at TIME]
audit statements [--out PATH]                            (the current statements file, see below)
```

**`plan`** reads the section's `tauceti-section-material/v1` file (the roadmap repository's
`gen_goals.py --material KEY` prints it: the section's text, the text it inherits, its `needs`, the
`Suggested.lean` signatures it names, `fp`, `fp_shown`, `fp_rule`, `context_shown`, `parts` and `roadmap_commit`) and
checks it before using it: `fp` must be the SHA-256 of the pieces the roadmap repository's
`goals/README.md` lists (rule, text, each signature; under rule 1 also opening and layer, before
the text), recomputed from the file itself; `fp_shown` its first 12 digits; `context_shown`, which
only rule 2 needs, the digest of opening and layer; each `parts` entry the hash of its piece; and
`roadmap_commit` a commit, not null. `section.focus` is the roadmap's area, `Completed/<Area>` for
an archived one, and must agree with `roadmap.archived`; `roadmap.path` is the roadmap's own
directory, `TauCetiRoadmap/<Area>` (or `Completed/<Area>`) or one nested under it, as
`TauCetiRoadmap/OperatorTheory/OperatorIdeals` is under `OperatorTheory`. It then reads the
evidence under review and fetches `facts.json.gz` from the docs base, as `plan` does for reports,
and takes `statements.json.gz` from the shared cache described below, downloading it only for a
build not yet cached. Both must describe one commit, R; when they do not, the site is redeploying
and `plan` exits 76. R must be in the content checkout and reachable from `--ref` (default `origin/docgen`), and its
`lake-manifest.json` must pin the Mathlib commit the statements file names. The plan
(`tauceti-audit-plan/v1`) holds the material, the area and the roadmap's directory, both forms of
the fingerprint, the evidence, R, its Mathlib commit and both pins,
and each pinned file is kept beside it under a hash-named sibling, as with `plan --out`; keep them
together.

**The statements cache.** The statements file is tens of megabytes, so one copy per documentation
build is kept on each host, in the facts cache (`TAUCETI_FACTS_CACHE`, or the default above), at
`<sha256 of the docs base>/pages/<source commit>/<sha256 of the file>/statements.json.gz`. The site
publishes no hash of the file, so discovery first reads `<docs base>/SOURCE_SHA` (41 bytes) and
looks for a copy under that commit: one is used when its bytes hash to its directory name and its
own `source_commit` is that commit. Otherwise the file is downloaded, written atomically into the
cache (a corrupt copy at that name is replaced), and refused with exit 76 when it describes another
commit than `SOURCE_SHA`. A cached build costs one 41-byte request; a new one adds the download. If
`SOURCE_SHA` cannot be read the file is downloaded as before. Restoring a plan's pin reads the
hash-named sibling, then the cache, then the live file.

**`statements`** gives a caller the current export without planning an audit. It makes sure the
current build's file is cached and prints

```
source_commit: <commit>
statements_sha256: <sha256 of the compressed file>
path: <the cached file, or PATH with --out>
```

With `--out PATH` the file is hard-linked (or copied) to PATH. It exits 0; 76 with the line
`audit statements: documentation-generation-changed: ...` that `plan` prints when the site is
mid-deploy; and 1 with one `audit statements: ...` line on any other failure.

Evidence is `credit:<record id>` or `marker:<pull request>` on the command line, or entries
of a `tauceti-audit-evidence/v1` file:

```json
{"schema": "tauceti-audit-evidence/v1", "evidence": [
  {"kind": "credit", "ref": "<credit record commit>", "record": <the tauceti-credit/v1 record>},
  {"kind": "marker", "ref": "102", "author": "<login>", "title": "...", "body": "<pull request body>"}
]}
```

The file may also hold `"context": [{"kind": "marker", "ref": "98"}, ...]`: landed pull requests with a
target marker for the section, partial ones included, that are not under review. `facts` shows their
declarations as context (below). It finds such pull requests by itself when the commit that landed
them carries the marker, so the list matters for those whose commit does not. The plan keeps it as
`context`; `facts` leaves out a pull request that is also evidence, which it knows by the commit that
landed it and not by its number.

A credit needs its record, the JSON of its commit on a credit chain of the section, and must be a
credit of the section audited, at any fingerprint, which is what the gate accepts. A credit recorded
at another fingerprint than the material's `fp_shown` (an earlier text of the section, such as a
credit queued because the text was strengthened) is planned with that fingerprint as
`recorded_fp`, `{"fp_rule", "fp"}`, and the prompt says beside it, in one line, that it was
recorded against an earlier text, or under another fingerprint rule, and is to be judged against the
text given; `check` and `apply` do
not read it, and the record's `fp` is the material's. A marker's `body`, when given, must
carry a `tauceti-target:v1` marker for the section; its `fp`, if any, says whether it was written
against the text audited, which the prompt reports and nothing requires. When that `fp` is of another
rule than the material's, or the material is of rule 2 and the marker has no `fp_rule`, the prompt says that
the text it was written against is not known.

A credit given as `credit:<record id>` alone is refused: `plan` reads the network only for the
documentation, so a credit's record comes from the evidence file. A marker given alone is planned
without an author or body, so its marker is not checked and its record is not independent.

**From an audit queue.** `--queue FILE` takes one entry of a `tauceti-audit-queue/v1` file, as
the worker writes it (`{"key", "fp", "fp_rule", "reason", "evidence": [{"kind", "ref"}],
"last_assessed"?}`): the entry at position `--entry N` (from 0), the one for `--key KEY`, or the
first. Every entry's shape is checked, and a key listed twice is refused. The chosen entry then
stands for `--section` with one `--evidence` per piece it lists, and `plan` refuses it when it lists
more than 20 pieces (one record's limit) or when its `fp` and `fp_rule` are not the material's
`fp_shown` and `fp_rule`: the queue was made for another text of the section and should be
rebuilt. `--evidence` cannot be added to an entry's evidence. Since credits need their records,
`--queue` takes `--evidence-file` as well, which must then list exactly the entry's evidence, no
piece missing and none added. The entry's `reason` is kept in the plan as `queue_reason` and shown
in the prompt as one line saying why the section was queued and what the reason means; `check` and
`apply` do not read it.
An entry may name a credit recorded at an earlier fingerprint of the section (a `spec-changed` or
`conflicting-assessments` entry, say); it is planned as above, with its `recorded_fp`.

The fingerprint has two forms. Lists, credits (their `fp` and the `<fp>` of their ref) and target
markers carry `fp_shown`, the first 12 digits, and so does the assessment record's `fp`. The full
`fp` is kept in the plan, and a marker of the same rule matches when the full one starts with its `fp`. Records,
credits and markers name the area without `Completed/`. `author` is the pull request's author and
a credit's is its record's `author`; an author that is not given is not read, and a record listing
that evidence has `independent: false`.

**`facts`** expands the evidence to declarations, from the plan's pinned copies and the content
checkout; it reads no network. A pull request, whether a marker or one a credit names, is located on
R's first-parent history and expanded by the report facts' attribution (`facts.collect` over the
range from its merge commit's parent to R): the declarations that exist at R and whose source lines
it wrote, wholly (added) or in part (revised), at most 40 per pull request: those whose docstring
opens with a bold title first, then the other documented ones, then the rest, instances last in
each. The names of the ones left out are kept as `cut_declarations`, and the prompt lists up to 200
such names. A pull request not on that history is listed as not landed; one to which no declaration
is attributed is listed as such.
A landed pull request also gets `absent_at_revision`, `{"names": [...], "truncated": N}`, when its
merge commit added declaration headers whose names match no declaration at R: the names as written
on those lines (private declarations skipped, `_root_.` dropped), at most 40, with the rest
counted. R's documentation cannot describe an earlier commit, so these come from the diff's text;
a written name counts as present when it is any dot-separated tail of a name in the statements
file, which can leave a removed name out but never lists one that R has. The field is omitted when
there are none.
A credit's named declarations are taken as named. Each TauCeti declaration gets its statement at R
from the statements file (module, kind, binders, type, `sorried`, `statement_sha256`) and is
`present`, or `missing` when the file does not have it; missing declarations are listed, never
dropped. Mathlib declarations are `unchecked`: the statements file covers TauCeti only. The facts
(`tauceti-audit-facts/v1`) keep at most 200 declarations, those a credit names first, and statements
of at most 2,000 characters of binders and type together, and count what was cut; they name the plan
by its SHA-256, and the later steps refuse facts made from another plan. Over the budget, whole
binders are kept from the front within all but the last quarter of it (less when the type is
shorter), the first that does not fit is cut at an ellipsis and the rest are omitted and counted,
and the type gets the remainder, cut at an ellipsis if it is longer. `statement_cut` is the number of
characters omitted, the prompt flags each cut declaration in its heading, and `statement_sha256`
stays that of the whole statement. The cost is one first-parent walk of R, and one
`facts.collect` and one `git diff` per pull request.

**Context.** The evidence is often the last of several pull requests, so `facts` also collects, under
`context`, the declarations the section rests on beside the evidence's own:

- the names the section's own text uses in code font, looked up in the statements file by full name
  or as a dotted tail (`names`; one that is the tail of more than 3 names chooses none, unless some of
  them are in a source file the text cites);
- the declarations of the other landed pull requests of the section (`pulls`): those whose landing
  commit carries a target marker for it, full or partial, or one whose id is the slug of a target the
  text names (`qcoh-fpqc-descent` for `qcoh_fpqc_descent`, the form older markers use); those the plan
  lists as `context`; and up to 8 that an evidence pull request's description mentions, by `#N` or
  address in the content repository or a commit source;
- the declarations of the source files the text cites (`files`).

A description is untrusted, and only the numbers of the pull requests it mentions are read from it:
one counts when it landed on R's history, and what is shown is what the documentation attributes to
it. A mention of the GitHub content repository, by name or address, keeps its repository when `--source`
binds a Forgejo one, and so does a plain number in the plan's `context` list: it is looked up through
the migration map, never as the bound repository's own `#N`.
At most 60 context declarations are shown, in that order, the pull requests taking turns so that
each shows its main results, from at most 20 pull requests; with the evidence's they stay within the
200 one record can name, evidence giving way before context does but never a declaration a credit
names. What was cut is kept by name in `context.cut` and `context.cut_pulls`. A context declaration
has an empty `evidence` list; an answer may name it, and the record then holds it with its
`statement_sha256` like any other, so that a later change to it makes the section due again. A
declaration of the evidence that a cap left out, when it is found this way, takes one of the 60 places
but is not context: it is listed after the evidence's other declarations, with the `evidence` it came
from. Each context pull request costs a few seconds of history reading.

**`prompt`** prints the section's text and inherited context, the evidence, the declarations
with their statements, and the context declarations under a heading that says they are not evidence,
and asks, for each piece of evidence, whether it supports completion of the
whole section, and whether the section is complete at R. A piece supports completion when its own
declarations establish something the section requires and, with the other evidence's and the
context's, everything it requires. A requirement no declaration states is met when it follows by a
short composition of the declarations shown, which the auditor writes out in `reason`; a result the
section asks to be proved, defined or named in its own right is not. The roadmap text, pull request
descriptions, credit notes and statements are fenced and declared data, with fence lines and
reserved markers inside them defused, as in the report context. Each pull request's
`absent_at_revision` names are fenced as `REMOVED OR RENAMED SINCE`: context on what the evidence
once held, which the auditor is told it cannot rely on.

**`check`** holds the answer to its format: exactly one fenced `json` block holding `verdict`
(`confirms`, `rejects`, `incomplete` or `not-assessed`), `evidence` (each piece under review judged
exactly once, as `{"kind", "ref", "supports"}` with `supports` true, false or null), `declarations`
(names the facts list, as evidence or context, do not mark missing and do not list under
`absent_at_revision`) and `reason`
(the record's rules: at most 1,200 characters, no heading or HTML comment). `confirms` needs one
piece of evidence that supports completion, names at least one declaration, none that is `sorried`,
and at least one of a piece judged `true` that is `present`, a TauCeti declaration whose statement the
prompt showed; an answer resting on declarations of pieces judged `false`, context or `unchecked`
Mathlib declarations alone is refused. When Mathlib alone appears to establish the section, the prompt
asks for
`not-assessed` with a reason saying the mathematics appears to be in Mathlib: unchecked statements
establish no missing requirement, which `incomplete` is reserved for.
`rejects` and `incomplete` give every piece `false`; `not-assessed` gives every piece `null`.
The verdicts part on what the auditor was shown: `incomplete` is for a section what was shown
establishes to be incomplete, `rejects` for evidence what was shown is enough to judge insufficient
whatever the rest of the library states, and `not-assessed` for a judgment that turns on a statement
that was cut or not shown. `check` cannot tell these apart; the prompt states the rule.

**`apply`** checks the answer again, appends the record to `ASSESSMENTS.md` in the area's
directory (`TauCetiRoadmap/<Area>`, or `Completed/<Area>` for an archived roadmap, also for a
roadmap nested under it) in the roadmap
checkout (which must hold `roadmap_commit` at `HEAD`) through `progress/assessments.py`, and prints
the branch `assess/<R7>/<Area>` and the one path changed. Creating the branch, pushing and opening
the pull request are the caller's. A `confirms` answer that judged some evidence insufficient also
gets a `rejects` record for that evidence, so both decisions land in one update. `independent` is
computed from `--auditor` and the evidence authors in the plan, as the gate computes it; it is
recorded and never required. A declaration in TauCeti is recorded with its `statement_sha256`.

**Forgejo.** Evidence enters as files, so marker authors, pull request bodies and credit records
can come from either forge. Pull requests are attributed from the content checkout's history, the
same way as for reports: `--source` takes a `tauceti-progress.source/v1` binding, which makes the
attribution read a Forgejo content repository's citations, as a plan made from a bound
`NativeSource` does.

A marker on a pull request landed through the Forgejo queue is cited by its canonical qualified key,
the form the report facts already give such a pull request:
`forgejo:https://git.taucetiproject.org/taucetiproject/tauceti@1#7` (lower case, with the
repository's native ID). Only repositories in `TAUCETI_PROGRESS_COMMIT_SOURCES` (by default that
Forgejo repository) can be cited; the gate refuses any other, and its collector reads such a pull
request anonymously from that forge, after checking that the repository still has the native ID
cited, and asks no other host. Forgejo accounts are activated only by signing in with GitHub, so a
Forgejo author is compared with the auditor like a GitHub one (case-insensitively). That rests on
the Forgejo login being the GitHub login: a Forgejo account renamed, or a login reused by another
account, is not detected. With `--source` bound to that same repository, or a history migration map
that renumbers the pull request into the report repository, the audit finds it by the number the
history read gives it. A pull request the map renumbers has landed only where a commit cites it
itself: another commit of that number landed a different pull request, the report repository's own.

## Trust boundary

`STATUS.md` and `PROGRESS.md` are **machine-owned, and their prose is not security-validated**.

The merge gate proves the *shape* of a generated update — its paths, its cursor, that it is a
byte-exact append, and that what lands is exactly the validated bytes of those two files, written
into current `main`. It cannot prove
that the prose is true. Anyone may open a Tau Ceti PR whose description contains prompt-injection
text; once that PR merges legitimately, its description reaches the writing model.

The mitigations reduce the risk and are not claimed to remove it: the model is grounded in
mechanically-extracted declaration names rather than author prose, PR bodies are delimited and
size-capped, reserved `tauceti-*:v1` markers are rejected in model output, and Zulip mentions are
defused. Read these two files as a machine's summary, not as reviewed roadmap content.

**The blast radius is two markdown files AND a Zulip message.** The summary a merged section ends
with is posted to Zulip automatically (every merged section, for a caller without `summaries`), so
accepted prose reaches an audience outside the repository. The post is treated as data -- mentions and bare `#123` linkifiers are defused, the
message is size-capped, it links both the appended log and the current roadmap status, and it is
idempotent on a stable per-window id -- but it is a second sink and the threat model has to say so.

## Licence

Apache-2.0.

Project bindings are shared with [TauCetiTools](https://github.com/TauCetiProject/TauCetiTools).
Pass `--conf PATH_OR_HTTPS_URL` to select the content/roadmap repositories, source root,
publication destinations, review policy and optional archive. For example:

```sh
tauceti-progress due --conf ./tauceti.toml
```

The [manual setup](https://github.com/TauCetiProject/TauCetiTools/blob/main/docs/project-setup.md)
documents credentials and generated workflow callers. An absent optional destination in a configured
project stays disabled. Invocations without configuration retain the Tau Ceti defaults.

The `gh` transport retries only recognized reads. API flags are consumed with
their values before classifying a request: fields switch REST requests to POST,
and a GraphQL document starting with `query` may also contain a selected mutation.
Retryable GraphQL uses the literal `graphql` endpoint and one raw query field,
with no mutation/subscription text, file-based query or extensions. Typed query
fields (including file and repository-placeholder expansion) are not classified
as retryable reads. This is a conservative retry guard, not a GraphQL parser. Unknown
forms retain the existing publication journal and reconciliation path. Commands
and payloads passed to native gh remain unchanged.
