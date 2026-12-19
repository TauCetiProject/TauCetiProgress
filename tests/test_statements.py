"""Tests for the statements export reader: its format, its hash rule and its pin."""

import gzip
import hashlib
import json
import os
import pathlib
import re
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

os.environ["TAUCETI_FACTS_CACHE"] = tempfile.mkdtemp(prefix="tauceti-statements-test-")

from progress import statements  # noqa: E402
from progress.docs import DocsGenerationChanged, ReplanRequired  # noqa: E402

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failures.append(name)
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


BASE = "https://docs.example/docs"
MATHLIB = "5eed5ee" + "0" * 33


def statement(module, kind, args, type_text, sorried=False, parents=()):
    return {"module": module, "kind": kind, "args": args, "extends": list(parents), "type": type_text,
            "sorried": sorried, "statement_sha256": statements.statement_sha256(args, type_text, parents)}


def statements_bundle(source, mathlib=MATHLIB):
    decls = {
        "TauCeti.alpha": statement("TauCeti.A", "theorem", [{"binder": "{R : Type}", "implicit": True}],
                                   "Algebra R (RestrictedSeries R)"),
        "TauCeti.beta": statement("TauCeti.A", "theorem", [], "IsUniversal eval", sorried=True),
        "TauCeti.Gamma": statement("TauCeti.A", "structure", [{"binder": "(p : P)", "implicit": False}],
                                   "Prop", parents=["InnerFibration p"]),
    }
    data = {"schema": statements.SCHEMA, "source_commit": source, "toolchain": "leanprover/lean4:v4.0.0",
            "doc_gen": "https://example/doc-gen4@" + "d" * 40,
            "mathlib": "https://example/mathlib4@" + mathlib, "declarations": decls}
    return gzip.compress(json.dumps(data, sort_keys=True).encode())


def test_statements_hashes_are_recomputed():
    good = statements.Statements(base=BASE, opener=lambda url: statements_bundle("a" * 40))
    assert good.get("TauCeti.beta")["sorried"] is True and good.mathlib == MATHLIB
    data = json.loads(gzip.decompress(statements_bundle("a" * 40)))
    data["declarations"]["TauCeti.alpha"]["type"] = "False"
    raw = gzip.compress(json.dumps(data).encode())
    try:
        statements.Statements(base=BASE, opener=lambda url: raw)
    except Exception as exc:  # noqa: BLE001
        assert "statement_sha256" in str(exc), exc
    else:
        raise AssertionError("a statement whose hash does not match was accepted")


def test_statements_parents_are_part_of_the_hash():
    good = statements.Statements(base=BASE, opener=lambda url: statements_bundle("a" * 40))
    assert good.get("TauCeti.Gamma")["extends"] == ["InnerFibration p"]
    assert statements.statement_sha256([{"binder": "(p : P)", "implicit": False}], "Prop", ["A p", "B"]) == \
        hashlib.sha256(b"(p : P) extends A p, B : Prop").hexdigest()
    assert statements.statement_sha256([], "True", []) == hashlib.sha256(b": True").hexdigest()
    for mutate, message in [(lambda g: g.update(extends=["Other p"]), "statement_sha256"),
                            (lambda g: g.pop("extends"), "invalid extends"),
                            (lambda g: g.update(extends=[""]), "invalid extends")]:
        data = json.loads(gzip.decompress(statements_bundle("a" * 40)))
        mutate(data["declarations"]["TauCeti.Gamma"])
        raw = gzip.compress(json.dumps(data).encode())
        try:
            statements.Statements(base=BASE, opener=lambda url, raw=raw: raw)
        except Exception as exc:  # noqa: BLE001
            assert message in str(exc), exc
        else:
            raise AssertionError(f"accepted a statement with {message}")


def test_statements_hash_follows_the_export_rule():
    args = [{"binder": "(n : ℕ)", "implicit": False}, {"binder": "{x :\n    «a\n b»}", "implicit": True}]
    text = "(n : ℕ) {x : «a\n b»} : n =\r\n  n"
    assert statements.statement_sha256(args, "n =\r\n  n") == hashlib.sha256(
        text.replace("\r\n  ", " ").encode()).hexdigest()


def test_statements_hash_reads_literals_and_escaped_identifiers_as_units():
    # The producer's docs-facts.md holds this text verbatim.
    assert statements._LAYOUT_RE.pattern == (
        r"""("(?:\\.|[^"\\])*"|(?<![\w'!?\u0391-\u03fb\u1d62-\u1d6a\u1f00-\u1ffe\u2080-\u209c\u2100-\u214f\u2c7c\U0001d49c-\U0001d59f])'(?:\\(?:[\\"'nrt]|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4})|[^\\'])'|«[^»]*»)|\r?\n[ \t]*""")
    assert statements._LAYOUT_RE.flags & re.S
    sha = statements.statement_sha256

    def normalised(type_text, expected):
        assert sha([], type_text) == hashlib.sha256((": " + expected).encode()).hexdigest(), type_text

    # a prime after one of Lean's letter-like symbols or subscripts ends the name
    for name in ["f℘'", "x₁'"]:
        literal = ' \'"\' "a\n  b"'
        normalised(name + literal + " ", name + literal)

    assert sha([], "'«' = '«' ∧ True ∧ '»' = '»'") == sha([], "'«' = '«' ∧\n  True ∧ '»' = '»'")
    assert sha([], "'«' = '«' ∧ True") != sha([], "'«' = '»' ∧ True")
    normalised('s = "«" ∧\n  t = "»"', 's = "«" ∧ t = "»"')
    normalised("«a\"b» =\n  «c\"d»", '«a"b» = «c"d»')
    normalised("«a'b» =\n  «c'd»", "«a'b» = «c'd»")
    for escape in ["\\'", "\\\\", '\\"', "\\n", "\\t", "\\x41", "\\u00AB", '"', "«"]:
        normalised(f"'{escape}' =\n  «x»", f"'{escape}' = «x»")
    normalised("f' a' b' =\n  g'' x!' y?'", "f' a' b' = g'' x!' y?'")
    normalised("f' «a' =\n  b»", "f' «a' =\n  b»")
    # Lean prints a line break in a string as `\n`; a raw one is content.
    normalised('s = "a\n  b"', 's = "a\n  b"')
    assert sha([], 's = "a\n  b"') != sha([], 's = "a b"')
    normalised('s = "a\\\n  b" ∧\n t', 's = "a\\\n  b" ∧ t')
    normalised('s = "\\"«" ∧\n t = "»"', 's = "\\"«" ∧ t = "»"')
    # an opener without a closer is ordinary text
    for odd in ['a " b =\n  c', "a « b =\n  c", "a ' b =\n  c", "'\\q' =\n  c"]:
        normalised(odd, odd.replace("\n  ", " "))


def test_a_pinned_statements_file_is_not_replaced_by_a_new_build():
    first = statements.Statements(base=BASE, opener=lambda url: statements_bundle("a" * 40))
    try:
        statements.Statements(pin=first.pin(), opener=lambda url: statements_bundle("b" * 40))
    except DocsGenerationChanged as exc:
        assert "statements.json.gz changed" in str(exc)
    else:
        raise AssertionError("a changed live statements file replaced the pin")


def test_a_saved_copy_is_read_before_the_live_file():
    first = statements.Statements(base=BASE, opener=lambda url: statements_bundle("a" * 40))
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "saved.json.gz"
        first.retain(path)
        def offline(url):
            raise AssertionError(f"fetched {url}")
        again = statements.Statements(pin=first.pin(), opener=offline, bundle_path=path)
        assert again.statements_hash == first.statements_hash and again.pin()["bundle_file"] == path.name


class Site:
    """A docs site serving `SOURCE_SHA` and one statements file, counting what it serves."""

    def __init__(self, source):
        self.publish(source)
        self.calls = []

    def publish(self, source, raw=None):
        self.source, self.raw = source, raw or statements_bundle(source)

    def __call__(self, url):
        self.calls.append(url.rsplit("/", 1)[1])
        if url == BASE + "/SOURCE_SHA":
            return (self.source + "\n").encode()
        assert url == BASE + "/" + statements.FILENAME, url
        return self.raw

    def downloads(self):
        return self.calls.count(statements.FILENAME)


def test_a_second_discovery_of_one_build_reads_the_shared_copy():
    with tempfile.TemporaryDirectory() as cache:
        site = Site("a" * 40)
        first = statements.discover(BASE, opener=site, cache_dir=cache)
        assert site.downloads() == 1 and first.cache_path.is_file()
        assert first.cache_path.relative_to(cache).parts[1:] == (
            "pages", "a" * 40, first.statements_hash, statements.FILENAME)
        site.calls.clear()
        again = statements.discover(BASE, opener=site, cache_dir=cache)
        assert site.calls == ["SOURCE_SHA"], site.calls
        assert again.statements_hash == first.statements_hash and again.commit == "a" * 40


def test_a_corrupted_shared_copy_is_replaced():
    with tempfile.TemporaryDirectory() as cache:
        site = Site("a" * 40)
        first = statements.discover(BASE, opener=site, cache_dir=cache)
        first.cache_path.write_bytes(first.cache_path.read_bytes()[:-8])
        again = statements.discover(BASE, opener=site, cache_dir=cache)
        assert site.downloads() == 2
        assert hashlib.sha256(first.cache_path.read_bytes()).hexdigest() == again.statements_hash


def test_a_copy_recording_another_commit_is_not_used():
    with tempfile.TemporaryDirectory() as cache:
        site = Site("a" * 40)
        statements.discover(BASE, opener=site, cache_dir=cache)
        stray = statements_bundle("c" * 40)
        path = (statements.docs_mod.cache_origin(BASE, cache) / ("a" * 40)
                / hashlib.sha256(stray).hexdigest() / statements.FILENAME)
        path.parent.mkdir(parents=True)
        path.write_bytes(stray)
        again = statements.discover(BASE, opener=site, cache_dir=cache)
        assert site.downloads() == 1 and again.commit == "a" * 40


def test_a_new_build_is_downloaded():
    with tempfile.TemporaryDirectory() as cache:
        site = Site("a" * 40)
        statements.discover(BASE, opener=site, cache_dir=cache)
        site.publish("b" * 40)
        second = statements.discover(BASE, opener=site, cache_dir=cache)
        assert site.downloads() == 2 and second.commit == "b" * 40 and second.cache_path.is_file()


def test_a_file_from_another_build_than_source_sha_is_a_redeploy():
    with tempfile.TemporaryDirectory() as cache:
        site = Site("a" * 40)
        site.raw = statements_bundle("b" * 40)
        try:
            statements.discover(BASE, opener=site, cache_dir=cache)
        except DocsGenerationChanged as exc:
            assert exc.expected == "a" * 40 and exc.observed == "b" * 40
        else:
            raise AssertionError("a statements file of another build was accepted")
        assert not any(pathlib.Path(cache).rglob(statements.FILENAME))


def test_a_pin_is_restored_from_the_shared_copy():
    with tempfile.TemporaryDirectory() as cache:
        first = statements.discover(BASE, opener=Site("a" * 40), cache_dir=cache)
        def offline(url):
            raise AssertionError(f"fetched {url}")
        again = statements.Statements(pin=first.pin(), opener=offline, cache_dir=cache)
        assert again.statements_hash == first.statements_hash


def test_an_invalid_pin_requires_a_new_plan():
    try:
        statements.Statements(pin={"schema": statements.SCHEMA, "source_commit": "x"})
    except ReplanRequired:
        return
    raise AssertionError("an invalid pin was accepted")


for name, fn in list(globals().items()):
    if name.startswith("test_") and callable(fn):
        check(name, fn)

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nall statements tests passed")
