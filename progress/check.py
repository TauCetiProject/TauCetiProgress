"""Check a report's two prose bodies before anything is committed: `tauceti-progress check`.

`apply` refuses a report whose files are malformed. This holds a well-formed one to what the writing
prompt asks and to the material the model was given:

* **The prompt's limits.** 750 and 300 words, three paragraphs, the two fixed `##` headings, and a
  summary of at most 2000 characters in three paragraphs when the plan asks for one. `files`
  enforces only the hard ceilings of 900 and 450 words and 2400 characters.
* **Links the model built.** Every documentation URL must be copied from the facts file, its tree
  index, or the roadmap's previous STATUS.md or PROGRESS.md.
* **Links that died.** A URL carried over from an old STATUS.md can name a declaration that has since
  been renamed or moved, so every link whose module path the facts know, on any host, is looked up
  in the plan's pinned documentation facts.
* **Assessments lost.** A layer the previous report judged `done`, `partial` or `untouched` must not
  become `unassessed` against the same README, and a report must assess at least one layer.

The writing model can run this itself and fix what it reports. Warnings do not fail the check.
"""

import json
import pathlib
import re
import urllib.parse

from . import apply as apply_mod
from . import files, layers as layers_mod, summary as summary_mod
from .docs import DOCS_BASE

# The limits `prompts/progress.md` states, stricter than the ceilings in `files`.
STATUS_WORDS = 750
SECTION_WORDS = 300
SECTION_PARAGRAPHS = 3
STATUS_HEADINGS = ["## Where this roadmap stands", "## The frontier"]
SUMMARY_CHARS = 2000
SUMMARY_PARAGRAPHS = 3

URL_RE = re.compile(r"https?://[^\s<>()\[\]\"`]*[^\s<>()\[\]\"`.,;:!?]")
# An explicit destination -- an autolink or `<...>`, an inline link's, or a reference definition's --
# ends at its delimiter, so a trailing `?` or `!` there is part of a declaration name.
LINK_RE = re.compile(
    r"<(https?://[^\s<>]+)>"
    r"|\]\((https?://[^\s()<>]+)(?=[\s)])"
    r"|^[ ]{0,3}\[[^\]\n]+\]:[ \t]*(https?://[^\s<>]+)",
    re.M,
)
ASSESSED = ("done", "partial", "untouched")


def _split_urls(text):
    """`(explicit, bare)` for Markdown `text`: the destinations as written, and the remaining
    `re.Match`es of URLs that Markdown links without their trailing punctuation."""
    explicit = set()

    def take(match):
        explicit.add(next(group for group in match.groups() if group))
        return " "

    rest = LINK_RE.sub(take, text)
    return explicit, list(URL_RE.finditer(rest))


def urls(text):
    """The URLs in Markdown `text`, each as the rendered link has it."""
    explicit, bare = _split_urls(text)
    return explicit | {match.group(0) for match in bare}


def suffix_dropped(text):
    """Each bare URL in `text` together with the `?` or `!` right after it, which Markdown leaves out
    of the link."""
    _explicit, bare = _split_urls(text)
    return {match.group(0) + match.string[match.end()] for match in bare
            if match.string[match.end():match.end() + 1] in ("?", "!")}


def supplied_urls(facts, old_status, old_progress):
    """The URLs the model was given: each string in the facts that is a URL, exactly, the URLs in the
    facts' docstrings, and those in the previous report."""
    found = set()

    def walk(value):
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, str):
            if re.fullmatch(r"https?://\S+", value):
                found.add(value)
            else:
                found.update(urls(value))

    walk(facts)
    return found | urls(old_status or "") | urls(old_progress or "")


def tree_urls(facts, facts_file):
    """The URLs in the tree index the facts file names, read from beside it; empty without one."""
    tree = facts.get("tree") if isinstance(facts, dict) else None
    name = tree.get("file") if isinstance(tree, dict) else None
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or name in (".", ".."):
        return set()
    path = pathlib.Path(facts_file).parent / name
    if not path.is_file():
        return set()
    found = set()
    with open(path, encoding="utf-8") as index:
        for line in index:
            fields = line.split("\t")
            if len(fields) >= 3 and not line.startswith("#"):
                found.add(fields[2])
    return found


def link_problem(url, docs):
    """Why a declaration link is dead in the pinned facts, or None.

    The module is found by the URL's path suffix, so a link on a host the documentation used to be
    served from is checked like any other. A link to some other site matches no module and passes.
    """
    parsed = urllib.parse.urlsplit(url)
    if not parsed.fragment:
        return None
    parts = urllib.parse.unquote(parsed.path).split("/")
    modules = set(docs.modules)
    for start in range(1, len(parts)):
        page = "/".join(parts[start:])
        if page.endswith(".html") and page[:-len(".html")] + ".lean" in modules:
            names = docs.declarations(page)
            if parsed.fragment in names or urllib.parse.unquote(parsed.fragment) in names:
                return None
            return "no such declaration in its module"
    if url.startswith(docs.base + "/") and parsed.path.endswith(".html"):
        return "no such module in the documented build"
    return None


def coverage_states(status_text):
    """`{roadmap: (readme_sha, {layer_id: state})}` from a STATUS.md's coverage headers."""
    return {
        header.get("roadmap"): (header.get("readme_sha"),
                                {entry.get("id"): entry.get("state") for entry in header.get("layers") or []})
        for header in files.parse_headers(status_text or "", files.COVERAGE_MARKER)
    }


def coverage_problems(old_status, new_status):
    """`(failures, warnings)` comparing the new coverage headers with the previous report's."""
    failures, warnings = [], []
    new = coverage_states(new_status)
    try:
        old = coverage_states(old_status)
    except files.FormatError:
        old = {}
    states = [state for _sha, entries in new.values() for state in entries.values()]
    if states and all(state == "unassessed" for state in states):
        failures.append(
            f"every one of the {len(states)} layers is `unassessed`; judge each layer from the facts, "
            f"the previous reports, the tree index and the README (`untouched` when nothing for it has landed)")
    for roadmap, (sha, entries) in sorted(new.items()):
        before = old.get(roadmap)
        if before is None or before[0] != sha:
            continue  # a changed README may have changed its layers; nothing carries forward
        for layer, state in entries.items():
            previous = before[1].get(layer)
            if previous in ASSESSED and state == "unassessed":
                failures.append(
                    f"{roadmap} {layer} was `{previous}` in the previous report and is now `unassessed`; "
                    f"carry the earlier verdict forward unless this window or the tree index gives a reason to change it")
            elif previous == "done" and state in ("partial", "untouched"):
                warnings.append(f"{roadmap} {layer} moves from `done` to `{state}`; make sure the prose says why")
    return failures, warnings


def run_checks(plan, facts, status_body, section_body, old_status, old_progress, docs=None, indexed=()):
    """`(failures, warnings, info)`, each a list of lines. `docs` is the plan's pinned `Docs`; without
    it links are checked for provenance only. `indexed` is the URLs of the tree index beside the
    facts file, which the model was given as well."""
    failures, warnings, info = [], [], []
    try:
        status_text, _progress_text, header = apply_mod.render_update(
            plan, status_body, section_body, old_status, old_progress)
    except files.FormatError as exc:
        return [f"the report does not render: {exc}"], warnings, info

    prose, _block = layers_mod.split_block(status_body)
    try:
        section_prose, summary = summary_mod.split_block(section_body)
    except files.SummaryError as exc:
        return [f"the summary does not render: {exc}"], warnings, info
    status_words, section_words = len(prose.split()), len(section_prose.split())
    paragraphs = len([p for p in re.split(r"\n\s*\n", section_prose.strip()) if p.strip()])
    info.append(f"status prose: {status_words} words (at most {STATUS_WORDS})")
    info.append(f"section: {section_words} words in {paragraphs} paragraph(s) "
                f"(at most {SECTION_WORDS} in {SECTION_PARAGRAPHS})")
    if status_words > STATUS_WORDS:
        failures.append(f"the status prose is {status_words} words; the limit is {STATUS_WORDS}")
    if section_words > SECTION_WORDS:
        failures.append(f"the section is {section_words} words; the limit is {SECTION_WORDS}")
    if paragraphs > SECTION_PARAGRAPHS:
        failures.append(f"the section has {paragraphs} paragraphs; the limit is {SECTION_PARAGRAPHS}")
    if plan.get("summary") and summary is None:
        failures.append("the plan asks for a Zulip summary; end the section body with a ```summary block")
    elif summary is not None and not plan.get("summary"):
        failures.append("the plan asks for no Zulip summary; remove the ```summary block")
    elif summary is not None and len(summary.encode("utf-8")) > files.MAX_SUMMARY_BYTES:
        # Before `visible_length`, which is slow on long runs of unmatched brackets.
        failures.append(f"the summary is {len(summary.encode('utf-8'))} bytes; "
                        f"the cap is {files.MAX_SUMMARY_BYTES}")
    elif summary is not None:
        shown = files.visible_length(summary)
        summary_paragraphs = len([p for p in re.split(r"\n\s*\n", summary.strip()) if p.strip()])
        info.append(f"summary: {shown} characters on screen in {summary_paragraphs} paragraph(s) "
                    f"(at most {SUMMARY_CHARS} in {SUMMARY_PARAGRAPHS})")
        if shown > SUMMARY_CHARS:
            failures.append(f"the summary reads as {shown} characters; the limit is {SUMMARY_CHARS}")
        if summary_paragraphs > SUMMARY_PARAGRAPHS:
            failures.append(f"the summary has {summary_paragraphs} paragraphs; the limit is {SUMMARY_PARAGRAPHS}")
        if "summary" not in header:
            failures.append("the summary fails the merge gate's checks and would be left out; "
                            "the line saying why is above")
    headings = [h.strip() for h in re.findall(r"^## .*$", prose, re.M)]
    if headings != STATUS_HEADINGS:
        failures.append(f"the status prose's `##` headings are {headings}; they must be exactly {STATUS_HEADINGS}")
    if re.search(r"^# ", status_body + "\n" + section_body, re.M):
        failures.append("a body has a top-level `# ` heading; the scripts add those")

    base = ((plan.get("documentation") or {}).get("docs_base") or DOCS_BASE).rstrip("/") + "/"
    supplied = supplied_urls(facts, old_status, old_progress) | set(indexed)
    for url in sorted(suffix_dropped(status_body + "\n" + section_body) & supplied):
        failures.append(f"a bare URL loses its final `{url[-1]}` when rendered; write it as <{url}>")
    for url in sorted(urls(status_body + "\n" + section_body)):
        if url not in supplied and url.startswith(base):
            failures.append(f"documentation URL not copied from the facts, the tree index or the previous report: {url}")
        elif docs is not None and (why := link_problem(url, docs)):
            failures.append(f"dead documentation link ({why}): {url}")

    coverage_failures, coverage_warnings = coverage_problems(old_status, status_text)
    return failures + coverage_failures, warnings + coverage_warnings, info


def run(plan, facts_file, status_body_file, section_body_file, roadmap_dir, docs=None):
    """Print every finding and return the exit code: 0 when the report passes, 1 otherwise."""
    def read(path):
        path = pathlib.Path(path)
        return path.read_text(encoding="utf-8") if path.is_file() else None

    facts = json.loads(pathlib.Path(facts_file).read_text(encoding="utf-8"))
    status_body, section_body = read(status_body_file), read(section_body_file)
    missing = [str(path) for path, text in ((status_body_file, status_body), (section_body_file, section_body))
               if not (text or "").strip()]
    if missing:
        failures, warnings, info = [f"missing or empty: {', '.join(missing)}"], [], []
    else:
        roadmap = pathlib.Path(roadmap_dir)
        failures, warnings, info = run_checks(
            plan, facts, status_body, section_body, read(roadmap / plan["status_path"]),
            read(roadmap / plan["progress_path"]), docs=docs, indexed=tree_urls(facts, facts_file))
    for line in info:
        print(line)
    for line in warnings:
        print(f"WARN: {line}")
    for line in failures:
        print(f"FAIL: {line}")
    print("NOT OK" if failures else "OK")
    return 1 if failures else 0
