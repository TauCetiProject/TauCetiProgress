"""Layer extraction and the coverage block a status body ends with.

Run with `python tests/test_layers.py` from the repo root, or via `tests/run`.
"""

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from progress import files, layers  # noqa: E402
from progress.files import FormatError  # noqa: E402

A = "a" * 40
H = "0" * 64

README = """# Roadmap: widgets

## What Mathlib already has

## The build, in layers

### Layer 0: the widget (Bourbaki I.2)
text
### Layer 1: gadgets
### Layer 2.5: gizmos — and more
## Worked examples
"""

ENTRIES = [
    {"id": "Layer 0", "state": "partial", "remaining": "the fundamental identity and Weil reciprocity"},
    {"id": "Layer 1", "state": "done"},
    {"id": "Layer 2.5", "state": "unassessed"},
]
PROSE = "Some prose about the roadmap.\n\nMore prose.\n"
BLOCK = PROSE + "\n```coverage\n" + json.dumps(ENTRIES, indent=2) + "\n```\n"

failures = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failures.append(name)
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    else:
        print(f"ok   {name}")


def raises(fn, needle=None, label=""):
    try:
        fn()
    except FormatError as exc:
        if needle and needle not in str(exc):
            raise AssertionError(f"{label}: wrong FormatError: expected {needle!r} in {str(exc)!r}") from None
        return
    raise AssertionError(f"{label}: expected a FormatError, none raised")


# ----- headings ---------------------------------------------------------------------------------


def test_headings_keep_order_lines_and_ids_and_drop_parentheticals():
    got = layers.headings(README)
    assert got == [
        {"id": "Layer 0", "title": "Layer 0: the widget", "line": 7},
        {"id": "Layer 1", "title": "Layer 1: gadgets", "line": 9},
        {"id": "Layer 2.5", "title": "Layer 2.5: gizmos — and more", "line": 10},
    ], got


def test_ids_stop_at_the_first_separator():
    assert layers.layer_id("Layer A, line bundles and divisors") == "Layer A"
    assert layers.layer_id("Lane G: grid homology") == "Lane G"
    assert layers.layer_id("L0A — sheaves of modules") == "L0A"
    assert layers.layer_id("S1: the twenty-six sporadic presentations") == "S1"


def test_heading_families_have_a_precedence():
    # Worded headings hide short sub-labels beneath them; a short label needs a separator.
    text = "## Part A — Hermite\n### A1: orthogonality\n### A2: the basis\n## Part B — Chebyshev\n### B1: x\n"
    assert [h["id"] for h in layers.headings(text)] == ["Part A", "Part B"]
    assert [h["id"] for h in layers.headings("### K3 surfaces\n### L0: sheaves\n")] == ["L0"]
    # Bold bullets are the fallback; no recognisable headings means no layers.
    text = "## Layers\n\n- **L0 — the engine** (consumes X). Stuff.\n- **L1 — Montel.** More.\n"
    assert [(h["id"], h["line"]) for h in layers.headings(text)] == [("L0", 3), ("L1", 4)]
    assert layers.headings("# Roadmap\n\nprose only\n") == []


def test_a_repeated_id_is_a_later_mention_of_its_layer():
    text = "### Part A — Hermite\n### Part B — Chebyshev\n## Worked examples\n### Part A\n### Part B — Chebyshev\n"
    lay = layers.headings(text)
    assert [(h["id"], h["title"], h["line"]) for h in lay] == [
        ("Part A", "Part A — Hermite", 1), ("Part B", "Part B — Chebyshev", 2)], lay
    entries = [{"id": "Part A", "state": "done"}, {"id": "Part B", "state": "partial"}]
    assert layers.coverage("Widgets", A, H, lay, entries)["layers"] == entries


def test_readme_sha_is_the_text_hash():
    assert layers.readme_sha("x") == "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"


def tag(n):
    """A section tag's anchor: six characters, a digit first, a letter among the rest."""
    return f'<a id="{2 + n % 8}k2qx{"bcdfghjkm"[n % 9]}"></a>'


def tagged(readme):
    """`readme` with a section tag glued to the end of every heading and after every bold label."""
    out = []
    for n, line in enumerate(readme.split("\n")):
        if line.startswith("#"):
            line += tag(n)
        elif line.startswith("- **") and "**" in line[4:]:
            end = line.index("**", 4) + 2
            line = line[:end] + tag(n) + line[end:]
        out.append(line)
    return "\n".join(out)


def test_section_tags_change_neither_the_hash_nor_the_headings():
    bullets = "# R\n\n- **Layer 0: the widget.** text\n- **Layer 1** more\n"
    untitled = "# R\n\n## Layer 3\ntext\n### Layer 4: gadgets\n"
    for readme in (README, bullets, untitled):
        twin = tagged(readme)
        assert twin != readme and layers.strip_tags(twin) == readme, readme
        assert layers.readme_sha(twin) == layers.readme_sha(readme), readme
        assert layers.headings(twin) == layers.headings(readme), (layers.headings(twin), readme)
        assert twin.count("\n") == readme.count("\n")
    assert [h["id"] for h in layers.headings(tagged(untitled))] == ["Layer 3", "Layer 4"]
    # a README without tags is hashed as before, and returned as it is
    assert layers.strip_tags(README) is README or layers.strip_tags(README) == README


def test_only_the_tag_syntax_is_taken_out():
    # any other anchor, a number, an upper-case id, a five-character id and a tag with text inside the
    # anchor are part of the README: they stay, and they change the hash
    kept = ['<a id="old-heading-slug"></a>', '<a id="442288"></a>', '<a id="7K2QXM"></a>', '<a id="7k2qx"></a>',
            '<a id="7k2qxm">x</a>', '<a name="7k2qxm"></a>', "<a id='7k2qxm'></a>"]
    for anchor in kept:
        text = f"### Layer 1: gadgets{anchor}\n"
        assert layers.strip_tags(text) == text, anchor
        assert layers.readme_sha(text) != layers.readme_sha("### Layer 1: gadgets\n"), anchor
    assert layers.strip_tags('### Layer 1: gadgets<a id="7k2qxm"></a>\n') == "### Layer 1: gadgets\n"
    assert layers.strip_tags('a<a id="2bcdfg"></a>b<a id="99999z"></a>c') == "abc"


# ----- the block --------------------------------------------------------------------------------


def test_split_block_separates_prose_from_the_decoded_json():
    prose, entries = layers.split_block(BLOCK)
    assert prose == PROSE, repr(prose)
    assert entries == ENTRIES, entries
    assert layers.split_block("prose only\n") == ("prose only\n", None)


def test_split_block_refuses_a_block_it_cannot_take_whole():
    cases = [
        ("followed by prose", BLOCK + "\nmore prose after the block\n", "last thing"),
        ("two blocks", BLOCK + BLOCK, "more than one"),
        ("unclosed", PROSE + "\n```coverage\n[]\n", "not closed"),
        ("not JSON", PROSE + "\n```coverage\nLayer 0: done\n```\n", "not valid JSON"),
        ("null", PROSE + "\n```coverage\nnull\n```\n", "JSON null"),
    ]
    for label, body, needle in cases:
        raises(lambda: layers.split_block(body), needle, label)


def test_coverage_binds_every_listed_layer_once_and_nothing_else():
    lay = layers.headings(README)
    cov = layers.coverage("Widgets", A, H, lay, ENTRIES)
    assert cov == {"roadmap": "Widgets", "to_sha": A, "readme_sha": H, "layers": ENTRIES}, cov
    # README order, whatever order the model wrote.
    got = layers.coverage("Widgets", A, H, lay, list(reversed(ENTRIES)))
    assert [e["id"] for e in got["layers"]] == ["Layer 0", "Layer 1", "Layer 2.5"]
    cases = [
        ("a layer left out", ENTRIES[:2], "says nothing about"),
        ("a layer the README lacks", ENTRIES + [{"id": "Layer 9", "state": "done"}], "does not have"),
        ("a layer twice", ENTRIES + [ENTRIES[0]], "twice"),
        ("not an array", {"Layer 0": "done"}, "non-empty list"),
        ("an entry that is not an object", ["Layer 0: done"], "must be an object"),
        ("an unknown key", [dict(ENTRIES[0], note="x")] + ENTRIES[1:], "unknown field"),
        ("an illegal state", [dict(ENTRIES[1], state="soon"), ENTRIES[0], ENTRIES[2]], "expected one of"),
        ("a control character in a note", [dict(ENTRIES[0], remaining="x\ty")] + ENTRIES[1:], "control characters"),
        ("an empty note", [dict(ENTRIES[1], remaining="")] + [ENTRIES[0], ENTRIES[2]], "empty"),
    ]
    for label, entries, needle in cases:
        raises(lambda: layers.coverage("Widgets", A, H, lay, entries), needle, label)
    raises(lambda: layers.coverage("Widgets", "short", H, lay, ENTRIES), "40-character", "bad commit")
    raises(lambda: layers.coverage("Widgets", A, None, lay, ENTRIES), "readme_sha", "no README hash")


def test_the_rendered_status_round_trips_the_coverage():
    lay = layers.headings(README)
    prose, entries = layers.split_block(BLOCK)
    cov = layers.coverage("Widgets", A, H, lay, entries)
    text = files.render_status("Widgets", A, "2026-09-01T00:00:00Z", prose, cov)
    assert files.parse_status(text)["coverage"] == cov
    assert "```coverage" not in text
    lines = text.splitlines()  # the header is the second line, part of the canonical prefix
    assert lines[0].startswith("<!--tauceti-status:v1 ") and lines[1].startswith("<!--tauceti-coverage:v1 "), lines[:2]
    assert lines[2] == "# Status: Widgets"



# ----- an umbrella area: one assessment per sub-roadmap -----------------------------------------

H2 = "1" * 64
SUBS = [
    {"roadmap": "Rep/Spin", "readme": "TauCetiRoadmap/Rep/Spin/README.md", "readme_sha": H2,
     "layers": [{"id": "Layer 0", "title": "Layer 0: a", "line": 3}, {"id": "Layer 1", "title": "Layer 1: b", "line": 4}]},
    {"roadmap": "Rep/Roots", "readme": "TauCetiRoadmap/Rep/Roots/README.md", "readme_sha": H,
     "layers": [{"id": "Lane A", "title": "Lane A: c", "line": 3}]},
]
SPIN = [{"id": "Layer 1", "state": "untouched"}, {"id": "Layer 0", "state": "done"}]
ROOTS = [{"id": "Lane A", "state": "partial", "remaining": "the Weyl group"}]


def test_coverage_block_binds_each_sub_roadmap_to_its_own_readme():
    own, subs = layers.coverage_block("Rep", A, H, [], SUBS, {"Rep/Spin": SPIN, "Rep/Roots": ROOTS})
    assert own is None
    # Ascending order of name, each in its README's order and under its own README hash.
    assert subs == [
        {"roadmap": "Rep/Roots", "to_sha": A, "readme_sha": H, "layers": ROOTS},
        {"roadmap": "Rep/Spin", "to_sha": A, "readme_sha": H2, "layers": list(reversed(SPIN))},
    ], subs
    # An umbrella with layers of its own answers for them under its own id as well.
    lay = layers.headings(README)
    own, subs = layers.coverage_block("Rep", A, H, lay, SUBS, {"Rep": ENTRIES, "Rep/Spin": SPIN, "Rep/Roots": ROOTS})
    assert own == {"roadmap": "Rep", "to_sha": A, "readme_sha": H, "layers": ENTRIES} and len(subs) == 2
    # Without sub-roadmaps the block is the plain array, as before.
    assert layers.coverage_block("Widgets", A, H, lay, [], ENTRIES) == (layers.coverage("Widgets", A, H, lay, ENTRIES), [])


def test_coverage_block_refuses_a_block_that_does_not_fit_the_umbrella():
    lay = layers.headings(README)
    both = {"Rep/Spin": SPIN, "Rep/Roots": ROOTS}
    cases = [
        ("an array for an umbrella", ([], SUBS, SPIN), "keyed by roadmap id"),
        ("an object for a plain area", (lay, [], {"Rep": ENTRIES}), "must be a JSON array"),
        ("a sub-roadmap left out", ([], SUBS, {"Rep/Spin": SPIN}), "says nothing about roadmap(s) ['Rep/Roots']"),
        ("an unlisted roadmap", ([], SUBS, dict(both, **{"Rep/Other": ROOTS})), "does not list: ['Rep/Other']"),
        ("the area's own layers left out", (lay, SUBS, both), "says nothing about roadmap(s) ['Rep']"),
        ("own layers the area lacks", ([], SUBS, dict(both, Rep=ENTRIES)), "does not list: ['Rep']"),
        ("a child's layer left out", ([], SUBS, dict(both, **{"Rep/Spin": SPIN[:1]})), "Rep/Spin: the coverage block says nothing"),
        ("another child's layer", ([], SUBS, dict(both, **{"Rep/Roots": SPIN})), "Rep/Roots: the coverage block names"),
        ("a child's malformed entry", ([], SUBS, dict(both, **{"Rep/Roots": [{"id": "Lane A"}]})), "expected one of"),
    ]
    for label, (own, subs, block), needle in cases:
        raises(lambda: layers.coverage_block("Rep", A, H, own, subs, block), needle, label)

for _name, _fn in sorted(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        check(_name, _fn)

print()
if failures:
    print(f"{len(failures)} failure(s): {', '.join(failures)}")
    sys.exit(1)
print("all tests passed")
