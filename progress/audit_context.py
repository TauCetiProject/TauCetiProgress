"""Where an audit finds the declarations a section rests on beside the evidence under judgement.

A section is often finished over several pull requests, and the evidence names only some of them.
These readers find the rest: the names and source files the section's own text cites, the pull
requests whose landed commit carries a target marker for the section, and the pull requests an
evidence pull request's description mentions. What they return are names, paths and pull request
numbers to look up in the documented library; nothing else a text says is passed on, so a mistaken
or hostile text can only choose which true statements are shown, within `audit`'s caps.
"""

import functools
import re

from . import facts as facts_mod
from . import window

# Shorter names (`C`, `T`, `Ab`) are variables in roadmap text.
MIN_NAME_CHARS = 3
# A cited name that is the tail of more declarations than this chooses none of them.
MAX_MATCHES = 3

_NAME = r"[^\W\d][\w'!?]*(?:\.[^\W\d][\w'!?]*)*"
_NAME_RE = re.compile(rf"(?<![\w.]){_NAME}")
_WHOLE_NAME_RE = re.compile(_NAME)
_CODE_BLOCK_RE = re.compile(r"^[ \t]*(```+|~~~+).*?^[ \t]*\1[ \t]*$", re.M | re.S)
_SPAN_RE = re.compile(r"(?<!`)`([^`]{1,300})`(?!`)")
_FILE_RE = re.compile(re.escape(facts_mod.LEAN_PREFIX) + r"[\w/]+\.lean")
_PATH_RE = re.compile(r"[\w./-]*/[\w./-]*|[\w-]+\.(?:lean|md|toml)\b")
_MENTION_RE = re.compile(r"https?://[^\s()<>\[\]\"'`]+|(?<![&\w./-])([\w.-]+(?:/[\w.-]+)?)?#([1-9][0-9]{0,9})\b")
_PULL_URL_RE = re.compile(r"(https?://.+?)/pulls?/([1-9][0-9]{0,9})(?:[/?#].*)?[.,;:]?")


def text_files(text):
    """The library source files `text` cites by path, in order."""
    return list(dict.fromkeys(_FILE_RE.findall(text)))


def text_names(text):
    """The names `text` uses in code font, in order: a code span that is one name, either side of the
    colon in `name : type`, and any dotted or underscored name inside a longer span."""
    out = {}
    for span in _SPAN_RE.findall(_CODE_BLOCK_RE.sub("", text)):
        span = _PATH_RE.sub(" ", span)
        found = [part.strip() for part in span.split(":", 1)]
        found = [n for n in found if _WHOLE_NAME_RE.fullmatch(n)]
        found += [n for n in _NAME_RE.findall(span) if "." in n or "_" in n]
        out.update(dict.fromkeys(n for n in found if len(n) >= MIN_NAME_CHARS and not n.startswith("_")))
    return list(out)


def match_names(names, declarations, files=()):
    """`{name: [declarations]}`: the declaration of that full name, else every one it is a dotted tail
    of, those of the modules `files` first when some are there. `declarations` maps names to rows
    with a `module`."""
    wanted = {}
    for name in names:
        wanted.setdefault(name.rsplit(".", 1)[-1], []).append(name)
    found = {name: [] for name in names}
    for full in declarations:
        for name in wanted.get(full.rsplit(".", 1)[-1], ()):
            if full == name or full.endswith("." + name):
                found[name].append(full)
    modules = {f.removesuffix(".lean").replace("/", ".") for f in files}
    out = {}
    for name, matches in found.items():
        cited = [m for m in matches if declarations[m]["module"] in modules]
        out[name] = [name] if name in matches else sorted(cited or matches)
    return out


def _slug(name):
    return re.sub(r"[._]+", "-", name).casefold()


def marks_section(marker, area, key, names):
    """Whether a target marker is for section `key` of `area`: by the section's id, or by the slug of a
    target its text names, the id markers used before sections had one."""
    return marker["focus"] == area and (marker["id"] == key or marker["id"].casefold() in {_slug(n) for n in names})


def marker_commits(code_dir, revision, area):
    """`[(commit, message)]`, newest first: the first-parent commits up to `revision` whose message
    holds a target marker and names `area`. The merge queue writes a pull request's description into
    the commit that lands it."""
    out = window.git(["log", "-z", "--first-parent", "--fixed-strings", "--all-match",
                      "--grep=tauceti-target:v1", f"--grep={area}", "--format=%H%n%B", revision], code_dir)
    return [tuple(row.split("\n", 1)) for row in out.split("\0") if "\n" in row]


def content_pull(number, report=None):
    """Pull request `number` of the GitHub content repository, in the form to look up in a history whose
    report repository is `report` (by default the content repository): the number, or its qualified key
    when that is another repository, since the lookup takes a plain number for the report repository's."""
    from .gh import CODE_REPO
    from .provenance import PullSource

    pull = PullSource.parse(f"{CODE_REPO}#{number}")
    return pull.number if report is None or report.key == pull.repository.key else pull.key


def _sources(report):
    """`{web address or name: ref maker}` of the repositories whose pull requests can have landed, for a
    history whose report repository is `report`."""
    from .gh import CODE_REPO
    from .provenance import PullSource, commit_sources

    make = functools.partial(content_pull, report=report)
    address = PullSource.parse(f"{CODE_REPO}#1").repository.url
    out = {address: make, CODE_REPO: make, CODE_REPO.rsplit("/", 1)[-1]: make}
    for repository, native_id in commit_sources():
        prefix = f"{repository}@{native_id}"
        url = PullSource.parse(f"{prefix}#1").repository.url
        out[url] = lambda number, prefix=prefix: f"{prefix}#{number}"
    return {k.casefold(): v for k, v in out.items()}


def mentioned_pulls(text, own, repository=None):
    """The pull requests `text` mentions, in order, as a marker evidence item names them: a number of
    the content repository or a qualified key. A bare `#N` belongs to the repository of `own`, the
    pull request the text describes; a mention of any other repository is not read. `repository` is
    the report repository of the history they are looked up in, by default the content repository;
    under another one, a mention of the content repository by name or address is a qualified key too
    (`github:https://github.com/<owner>/<repo>#N`)."""
    sources = _sources(repository)
    out = {}
    for m in _MENTION_RE.finditer(text):
        if m.group(2) is None:
            url = _PULL_URL_RE.fullmatch(m.group(0))
            make, number = (sources.get(url.group(1).casefold()), url.group(2)) if url else (None, None)
        elif m.group(1) is None:
            number = m.group(2)
            make = int if isinstance(own, int) else (lambda n: f"{own.rpartition('#')[0]}#{n}")
        else:
            make, number = sources.get(m.group(1).casefold()), m.group(2)
        if make is not None:
            out[make(number)] = None
    out.pop(own, None)
    return list(out)
