"""The published declaration statements, `<docs base>/statements.json.gz` (`tauceti-statements/v1`).

TauCeti's docs build writes this file beside `facts.json.gz`, from the same doc-gen4 run: for every
declaration of the facts file, its module, kind, the binders before the colon, the text after it,
doc-gen4's `sorried` flag and `statement_sha256`, the hash of the normalised statement. An auditor
reads a declaration's statement from here rather than from the source, for the reasons `docs.py`
gives for names.

The site serves only the current file, so a plan pins it as it pins the facts file: by source
commit and the SHA-256 of the compressed bytes, with a hash-named copy beside the plan. A reader
restored from a pin accepts the live file only when its bytes are the pinned ones.

Copies are shared per host in the facts file's cache (`docs.cache_origin`), at
`<source commit>/<sha256>/statements.json.gz`. The site publishes no hash of the file, only the
documented commit in `<docs base>/SOURCE_SHA` (41 bytes), so `discover` reads that and looks the
build up by commit; a cached copy counts only when its bytes hash to its directory name and its own
`source_commit` is that commit.
"""

import gzip
import hashlib
import json
import pathlib
import re
import zlib

from . import docs as docs_mod
from .docs import (ArtifactError, ArtifactNotFound, ConfigurationError, FactsReplanRequired,
                   ReplanRequired, store)

SCHEMA = "tauceti-statements/v1"
FILENAME = "statements.json.gz"

_SHA40 = re.compile(r"\A[0-9a-f]{40}\Z")
_SHA64 = re.compile(r"\A[0-9a-f]{64}\Z")
_PIN_RE = re.compile(r"\A(\S+)@([0-9a-f]{40})\Z")
# The statements format's normalisation, verbatim: string and character literals and `«…»` are
# kept whole, any other line break with its indentation is one space.
_LAYOUT_RE = re.compile(
    r"""("(?:\\.|[^"\\])*"|(?<![\w'!?\u0391-\u03fb\u1d62-\u1d6a\u1f00-\u1ffe\u2080-\u209c\u2100-\u214f\u2c7c\U0001d49c-\U0001d59f])'(?:\\(?:[\\"'nrt]|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4})|[^\\'])'|«[^»]*»)|\r?\n[ \t]*""",
    re.S)


class StatementsChanged(docs_mod.DocsGenerationChanged):
    """The live file no longer holds a plan's pinned bytes, and no verified copy remains."""

    def __init__(self, pin, source, digest):
        super().__init__(pin["source_commit"], source, FILENAME)
        self.args = (f"{FILENAME} changed: expected source={pin['source_commit']} "
                     f"sha256={pin['statements_sha256']}, observed source={source} sha256={digest}; "
                     "saved copy unavailable; replan the audit",)


def statement_sha256(args, type_text, parents=()):
    """The export's `statement_sha256`, recomputed from `args`, `extends` and `type` as its format
    defines."""
    extends = ["extends", ", ".join(parents)] if parents else []
    text = " ".join([a["binder"] for a in args] + extends + [":", type_text])
    text = _LAYOUT_RE.sub(lambda m: m.group(1) or " ", text).strip(" ")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def mathlib_rev(pin):
    """The commit of a `<repository>@<rev>` pin, or None."""
    m = _PIN_RE.match(pin) if isinstance(pin, str) else None
    return m.group(2) if m else None


def _require(condition, message):
    if not condition:
        raise ArtifactError(message)


def _check_declaration(name, info):
    _require(isinstance(name, str) and name, "statements: empty declaration name")
    _require(isinstance(info, dict), f"statements: invalid declaration {name}")
    for key in ("module", "kind", "type"):
        _require(isinstance(info.get(key), str) and (key == "type" or info[key]),
                 f"statements: invalid {key} for {name}")
    args = info.get("args")
    _require(isinstance(args, list) and all(
        isinstance(a, dict) and isinstance(a.get("binder"), str) and type(a.get("implicit")) is bool
        for a in args), f"statements: invalid args for {name}")
    parents = info.get("extends")
    _require(isinstance(parents, list) and all(isinstance(p, str) and p for p in parents),
             f"statements: invalid extends for {name}")
    _require(type(info.get("sorried")) is bool, f"statements: invalid sorried flag for {name}")
    digest = info.get("statement_sha256")
    _require(isinstance(digest, str) and _SHA64.match(digest)
             and digest == statement_sha256(args, info["type"], parents),
             f"statements: statement_sha256 of {name} is not the hash of its statement")


class Statements:
    """One hash-verified `statements.json.gz`, discovered live or restored from a plan's pin."""

    def __init__(self, base=None, pin=None, opener=None, bundle_path=None, cache_dir=None, raw=None):
        if pin is not None:
            if not (isinstance(pin, dict) and pin.get("schema") == SCHEMA
                    and isinstance(pin.get("source_commit"), str) and _SHA40.match(pin["source_commit"])
                    and isinstance(pin.get("statements_sha256"), str)
                    and _SHA64.match(pin["statements_sha256"])):
                raise ReplanRequired("invalid saved statements pin")
            base = pin.get("docs_base")
        self.base = _checked_base(base, ReplanRequired if pin is not None else ConfigurationError)
        self._bundle_file = pin.get("bundle_file") if pin else None
        self._origin = docs_mod.cache_origin(self.base, cache_dir)
        if pin is not None:
            shared = self._origin / pin["source_commit"] / pin["statements_sha256"] / FILENAME
            for path in (bundle_path, shared):
                if path is not None:
                    raw = docs_mod.Docs._verified_copy(pathlib.Path(path), pin["statements_sha256"])
                    if raw is not None:
                        break
        if raw is None:
            try:
                raw = (opener or docs_mod.Docs._fetch)(self.base + "/" + FILENAME)
            except ArtifactNotFound as exc:
                if pin is not None:
                    raise FactsReplanRequired(
                        f"pinned statements unavailable: source={pin['source_commit']} "
                        f"sha256={pin['statements_sha256']}; live file returned 404") from exc
                raise
        _require(isinstance(raw, bytes), f"{FILENAME}: expected binary response")
        digest = hashlib.sha256(raw).hexdigest()
        try:
            data = json.loads(gzip.decompress(raw))
        except (OSError, EOFError, zlib.error, ValueError) as exc:
            raise ArtifactError(f"{FILENAME}: truncated or invalid: {exc}") from exc
        _require(isinstance(data, dict), f"{FILENAME}: expected an object")
        if pin is not None and digest != pin["statements_sha256"]:
            source = data.get("source_commit")
            if isinstance(source, str) and _SHA40.match(source):
                raise StatementsChanged(pin, source, digest)
            raise FactsReplanRequired(f"pinned statements unavailable; live sha256={digest}")
        try:
            _require(data.get("schema") == SCHEMA, f"{FILENAME}: unsupported schema {data.get('schema')!r}")
            self.commit = data.get("source_commit")
            _require(isinstance(self.commit, str) and _SHA40.match(self.commit),
                     f"{FILENAME}: invalid source_commit")
            for key in ("toolchain", "doc_gen", "mathlib"):
                _require(isinstance(data.get(key), str) and data[key], f"{FILENAME}: missing {key}")
            self.mathlib = mathlib_rev(data["mathlib"])
            _require(self.mathlib is not None, f"{FILENAME}: mathlib is not <repository>@<commit>")
            declarations = data.get("declarations")
            _require(isinstance(declarations, dict), f"{FILENAME}: invalid declarations")
            for name, info in declarations.items():
                _check_declaration(name, info)
        except ArtifactError as exc:
            if pin is not None:
                raise ReplanRequired(f"invalid hash-verified saved statements: {exc}") from exc
            raise
        self.toolchain, self.doc_gen, self.mathlib_pin = data["toolchain"], data["doc_gen"], data["mathlib"]
        self.declarations = declarations
        self.statements_hash = digest
        self._raw = raw
        self.cache_path = self._origin / self.commit / digest / FILENAME

    def get(self, name):
        return self.declarations.get(name)

    def share(self):
        """Put the bytes in the shared cache unless a verified copy is there; True when one is."""
        if docs_mod.Docs._verified_copy(self.cache_path, self.statements_hash) is None:
            store(self.cache_path, self._raw)
        return docs_mod.Docs._verified_copy(self.cache_path, self.statements_hash) is not None

    def retain(self, path):
        """Write the exact bytes beside a plan, and verify them."""
        path = pathlib.Path(path)
        if not store(path, self._raw) or hashlib.sha256(path.read_bytes()).hexdigest() != self.statements_hash:
            raise ArtifactError(f"cannot retain pinned statements at {path}")
        self._bundle_file = path.name

    def pin(self):
        return {"schema": SCHEMA, "docs_base": self.base, "source_commit": self.commit,
                "statements_sha256": self.statements_hash, "toolchain": self.toolchain,
                "doc_gen": self.doc_gen, "mathlib": self.mathlib_pin,
                **({"bundle_file": self._bundle_file} if self._bundle_file else {})}


def _checked_base(base, error):
    if not isinstance(base, str) or not re.match(r"\Ahttps?://[^/?#\s]+[^?#\s]*\Z", base):
        raise error("invalid docs_base for the statements file")
    return base.rstrip("/")


def live_commit(base, opener=None):
    """The commit `<base>/SOURCE_SHA` names, or None when it cannot be read as one."""
    try:
        raw = (opener or docs_mod.Docs._fetch)(base + "/SOURCE_SHA")
    except ArtifactError:
        return None
    text = raw.decode("ascii", "replace").strip() if isinstance(raw, bytes) else ""
    return text if _SHA40.match(text) else None


def _cached(base, commit, cache_dir):
    found = []
    for path in sorted((docs_mod.cache_origin(base, cache_dir) / commit).glob(f"*/{FILENAME}")):
        raw = docs_mod.Docs._verified_copy(path, path.parent.name)
        if raw is None:
            continue
        try:
            reader = Statements(base=base, cache_dir=cache_dir, raw=raw)
        except ArtifactError:
            continue
        if reader.commit == commit:
            found.append(reader)
    # Two exports of one commit (a rebuild with another doc-gen) cannot be told apart by commit.
    return found[0] if len(found) == 1 else None


def discover(base=None, opener=None, cache_dir=None):
    """The current build's file: the shared copy when `SOURCE_SHA` names a cached build, otherwise
    downloaded and added to the cache. Raises `DocsGenerationChanged` when the downloaded file
    describes another commit than `SOURCE_SHA` (the site is mid-deploy)."""
    base = _checked_base(base or docs_mod.DOCS_BASE, ConfigurationError)
    commit = live_commit(base, opener)
    reader = _cached(base, commit, cache_dir) if commit else None
    if reader is None:
        reader = Statements(base=base, opener=opener, cache_dir=cache_dir)
        if commit and reader.commit != commit:
            raise docs_mod.DocsGenerationChanged(commit, reader.commit, FILENAME)
        reader.share()
    return reader
