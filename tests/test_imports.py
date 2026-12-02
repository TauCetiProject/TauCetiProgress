"""Tests for reading Lean import headers: what a module publicly re-exports."""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from progress.imports import module_components, module_path, parse_header, path_module  # noqa: E402

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failures.append(name)
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


def test_only_public_imports_re_export_in_a_module():
    text = "module\n\npublic import A.B\nimport C\npublic meta import all D\nmeta import E\n"
    assert parse_header(text) == (True, [("A.B", True), ("C", False), ("D", True), ("E", False)])


def test_every_import_re_exports_outside_the_module_system():
    assert parse_header("import A\nimport B\n") == (False, [("A", True), ("B", True)])


def test_comments_are_skipped_including_nested_ones():
    text = "/- a /- nested -/ comment\nimport X -/\nmodule -- trailing\n-- import Y\npublic import A\n"
    assert parse_header(text) == (True, [("A", True)])


def test_a_doc_comment_ends_the_header():
    text = "module\npublic import A\n/-! # Doc\npublic import B\n-/\n"
    assert parse_header(text) == (True, [("A", True)])
    assert parse_header("module\n/-- doc -/\npublic import A\n") == (True, [])


def test_the_first_command_ends_the_header():
    text = "module\npublic import A\n\nnamespace N\npublic import B\n"
    assert parse_header(text) == (True, [("A", True)])


def test_a_comment_attached_to_a_name_ends_it():
    text = "module\npublic import A-- note\npublic import B/- block -/\npublic import C.D-E\n"
    assert parse_header(text) == (True, [("A", True), ("B", True), ("C.D-E", True)])


def test_guillemets_are_part_of_the_name():
    assert parse_header("module\npublic import A.«B C».D\n") == (True, [("A.«B C».D", True)])


def test_a_quoted_component_maps_to_its_file_even_with_a_dot_inside():
    assert module_components("A.«B.C».D") == ["A", "B.C", "D"]
    assert module_path("TauCeti.«A b».C") == "TauCeti/A b/C.lean"
    assert module_path("A.«B.C».D") == "A/B.C/D.lean"
    assert path_module("TauCeti/A b/C.lean") == "TauCeti.«A b».C"
    assert path_module("TauCeti/Foo'/Bar.lean") == "TauCeti.Foo'.Bar"
    for bad in ("", "A..B", "A.", ".A", "A B", "A.«»", "A.«B"):
        try:
            module_components(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad!r}")


for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        check(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    sys.exit(1)
print("all tests passed")
