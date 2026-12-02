"""Which modules a module publicly re-exports, read from Lean import headers.

The declaration list says where each declaration is defined. It cannot say whether a facade module
exposes it: a pull request that only adds `public import A` to a facade changes what the facade
exports without adding a declaration (TauCeti#3247). This module answers that from the headers.

Under Lean's module system a `module` file re-exports exactly what it imports with `public`; a plain
`import` stays private to the file. A file without the `module` keyword re-exports every import.
Re-export is transitive through public edges only. Only modules present in the repository are
followed, so Mathlib and other dependencies never appear.
"""

import re
import subprocess

from . import git_history, window

# An unquoted name ends where a comment starts: `public import A-- note` imports `A`.
_TOKEN_RE = re.compile(r"(?:«[^»]*»|[^\s«/-]|/(?!-)|-(?!-))+|\S")


def _skip_block_comment(text, i):
    """Index just past the nested `/- ... -/` comment opening at `i`."""
    depth, i = 1, i + 2
    while depth and i < len(text):
        if text.startswith("/-", i):
            depth, i = depth + 1, i + 2
        elif text.startswith("-/", i):
            depth, i = depth - 1, i + 2
        else:
            i += 1
    return i


def _header_tokens(text):
    """Tokens up to the end of the header. A doc comment (`/--`, `/-!`) is a command, so it ends
    the header; plain comments are skipped."""
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
        elif text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
        elif text.startswith("/-", i):
            if text.startswith(("/--", "/-!"), i):
                return
            i = _skip_block_comment(text, i)
        else:
            m = _TOKEN_RE.match(text, i)
            yield m.group(0)
            i = m.end()


def parse_header(text):
    """`(is_module, [(imported_module, public)])` for a Lean source file."""
    tokens = list(_header_tokens(text))
    pos = 0
    is_module = bool(tokens) and tokens[0] == "module"
    pos += is_module
    if pos < len(tokens) and tokens[pos] == "prelude":
        pos += 1
    imports = []
    while pos < len(tokens):
        public = tokens[pos] == "public"
        pos += public
        if pos < len(tokens) and tokens[pos] == "meta":
            pos += 1
        if pos >= len(tokens) or tokens[pos] != "import":
            break
        pos += 1
        if pos < len(tokens) and tokens[pos] == "all":
            pos += 1
        if pos >= len(tokens):
            break
        imports.append((tokens[pos], public or not is_module))
        pos += 1
    return is_module, imports


_COMPONENT_RE = re.compile(r"«([^»]+)»|([^.«»\s]+)")
_PLAIN_RE = re.compile(r"[^\W\d][\w'!?]*")


def module_components(module):
    """The name components of a Lean module name such as `A.«B.C».D` (`["A", "B.C", "D"]`).
    Raises ValueError for anything that is not one."""
    parts, pos = [], 0
    while True:
        m = _COMPONENT_RE.match(module, pos)
        if not m:
            raise ValueError(f"not a module name: {module!r}")
        parts.append(m.group(1) if m.group(1) is not None else m.group(2))
        pos = m.end()
        if pos == len(module):
            return parts
        if module[pos] != ".":
            raise ValueError(f"not a module name: {module!r}")
        pos += 1


def module_path(module, lean_suffix=".lean"):
    return "/".join(module_components(module)) + lean_suffix


def path_module(path, lean_suffix=".lean"):
    """The module name of a repository path, quoting a component only where Lean must."""
    return ".".join(c if _PLAIN_RE.fullmatch(c) else f"«{c}»"
                    for c in path[: -len(lean_suffix)].split("/"))


def _path_or_none(module):
    try:
        return module_path(module)
    except ValueError:  # not a name this reader follows; the header ends there for Lean too
        return None


class Headers:
    """Public import edges at one commit, read on demand through one `git cat-file --batch` per
    breadth-first level, so only the modules reachable from the asked-about ones are read."""

    def __init__(self, repo_dir, sha):
        self.repo_dir, self.sha = repo_dir, sha
        self._edges = {}

    def _load(self, paths):
        wanted = [p for p in dict.fromkeys(paths) if p not in self._edges]
        if not wanted:
            return
        proc = subprocess.run(
            ["git", "-C", str(self.repo_dir), "cat-file", "--batch"],
            input="".join(f"{self.sha}:{p}\n" for p in wanted).encode(),
            capture_output=True, env=git_history.environment())
        if proc.returncode != 0:
            raise window.GitError(f"git cat-file --batch failed: {proc.stderr.decode().strip()}")
        data = proc.stdout
        pos = 0
        for path in wanted:
            end = data.index(b"\n", pos)
            header = data[pos:end].split()
            pos = end + 1
            if len(header) != 3 or header[1] != b"blob":
                self._edges[path] = None  # `missing`: a dependency's module, or one not yet written
                continue
            size = int(header[2])
            text = data[pos:pos + size].decode("utf-8", "replace")
            pos += size + 1
            _, imports = parse_header(text)
            self._edges[path] = [_path_or_none(m) for m, public in imports if public]
            self._edges[path] = [q for q in self._edges[path] if q]

    def exists(self, path):
        self._load([path])
        return self._edges[path] is not None

    def closure(self, path):
        """Repository modules (as paths) publicly reachable from `path`, excluding itself."""
        seen, frontier = set(), [path]
        while frontier:
            self._load(frontier)
            frontier = [q for p in frontier for q in self._edges[p] or () if q not in seen and q != path]
            seen.update(frontier)
            self._load(frontier)
            frontier = [q for q in dict.fromkeys(frontier) if self._edges[q] is not None]
        return {p for p in seen if self._edges[p] is not None}
