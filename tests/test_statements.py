"""Tests for the statements export reader: its format, its hash rule and its pin."""

import gzip
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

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


def statement(module, kind, args, type_text, sorried=False):
    return {"module": module, "kind": kind, "args": args, "type": type_text, "sorried": sorried,
            "statement_sha256": statements.statement_sha256(args, type_text)}


def statements_bundle(source, mathlib=MATHLIB):
    decls = {
        "TauCeti.alpha": statement("TauCeti.A", "theorem", [{"binder": "{R : Type}", "implicit": True}],
                                   "Algebra R (RestrictedSeries R)"),
        "TauCeti.beta": statement("TauCeti.A", "theorem", [], "IsUniversal eval", sorried=True),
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


def test_statements_hash_follows_the_export_rule():
    args = [{"binder": "(n : ℕ)", "implicit": False}, {"binder": "{x :\n    «a\n b»}", "implicit": True}]
    text = "(n : ℕ) {x : «a\n b»} : n =\r\n  n"
    assert statements.statement_sha256(args, "n =\r\n  n") == hashlib.sha256(
        text.replace("\r\n  ", " ").encode()).hexdigest()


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
