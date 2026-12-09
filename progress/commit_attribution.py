"""Roadmap attribution for pull requests that merge without a roadmap label.

A pull request landed from a commit-attributed source (`provenance.commit_sources`) carries no
`roadmap/<Area>` label: the forge that merged it keeps none, and its queue closes rather than merges
it. Its mainline commit holds the description the labeller reads, and that commit's first-parent
diff is the pull request's diff, so the labeller's own `classify` runs on them here. The result is the
label the pull request would have received, read from Git alone.

The report repository's own pull requests are attributed by their labels. One that was merged with
no roadmap label at all (the labeller was not running while it was open) is classified the same way,
by `Attribution.unlabelled`, once the forge confirms that it carries none.
"""

import functools
import os
import re
import subprocess

from . import git_history, window
from .provenance import ProvenanceError, PullSource, commit_source, commit_sources

LABEL_PREFIX = "roadmap/"
CHUNK = 500
MAX_CACHED = 100_000
# Longest run of consecutive commits one queued pull request is read across at a range boundary.
MAX_SPLIT = 32
_cache = {}


@functools.lru_cache(maxsize=1)
def _labeller():
    from tauceti_tools.templates import import_shared

    return import_shared("roadmap_label.py", "progress_roadmap_label")


def read_commits(repo_dir, shas):
    """`{sha: (subject, body, files)}` with each commit's first-parent changed paths.

    Rename detection stays off: it is not needed for a path list, and in a partial clone it fetches
    file contents one by one, which is forty times slower.
    """
    root = os.path.realpath(repo_dir)
    wanted = list(dict.fromkeys(shas))
    found = {sha: _cache[(root, sha)] for sha in wanted if (root, sha) in _cache}
    missing = [sha for sha in wanted if sha not in found]
    for start in range(0, len(missing), CHUNK):
        chunk = missing[start:start + CHUNK]
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "log", "--no-walk=unsorted", "--no-show-signature", "--encoding=UTF-8",
             "--no-renames", "--diff-merges=first-parent", "--name-only", "-z", "--format=%x01%H%x00%B%x00",
             "--end-of-options", *chunk, "--"],
            capture_output=True,
            env=git_history.environment(history=True),
        )
        if proc.returncode:
            detail = proc.stderr.decode("utf-8", errors="replace").strip()[-4096:]
            raise window.GitError(f"git could not read commit-attributed pull requests: {detail or proc.returncode}")
        records = proc.stdout.split(b"\x01")[1:]
        if len(records) != len(chunk):
            raise window.GitError("invalid framing while reading commit-attributed pull requests")
        for record, sha in zip(records, chunk):
            fields = record.split(b"\0")
            if len(fields) < 2 or fields[0] != sha.encode("ascii"):
                raise window.GitError(f"commit {sha[:12]}: invalid framing in its message or paths")
            try:
                message = fields[1].decode("utf-8")
                # `-z` ends the message record with a newline before the first path.
                paths = [path.decode("utf-8").lstrip("\n") for path in fields[2:]]
            except UnicodeError:
                raise window.GitError(f"commit {sha[:12]}: commit text is not valid UTF-8") from None
            subject, _, body = message.partition("\n\n")
            found[sha] = (subject, body, sorted({path for path in paths if path}))
    if len(_cache) + len(missing) > MAX_CACHED:
        _cache.clear()
    _cache.update(((root, sha), found[sha]) for sha in missing)
    return found


def read_message(repo_dir, sha):
    """`sha`'s message without its changed paths. Raises `UnicodeError` if it is not UTF-8."""
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "log", "-1", "--no-show-signature", "--encoding=UTF-8", "--format=%B",
         "--end-of-options", sha, "--"],
        capture_output=True,
        env=git_history.environment(history=True),
    )
    if proc.returncode:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()[-4096:]
        raise window.GitError(f"git could not read commit {sha[:12]}: {detail or proc.returncode}")
    return proc.stdout.decode("utf-8")


def commentary(repo_dir, from_sha, to_sha, keys, **history):
    """`pr_details`-shaped rows for commit-attributed pull requests in `(from_sha, to_sha]`, newest first.

    A pull request's commentary is its merged commit message, the description its roadmap was read
    from, so no forge is asked. `history` is the window's (`history_options_from_record` for a
    native plan). Each row names the repository the key cites; the report repository's own pull
    requests come from `pr_details`.
    """
    wanted = list(dict.fromkeys(keys))
    if any(not isinstance(key, str) for key in wanted):
        raise ValueError("commentary reads commit-attributed pull requests only")
    landed = {}
    for sha, key in window.first_parent_prs(repo_dir, f"{from_sha}..{to_sha}", **history):
        if key in wanted:
            landed.setdefault(key, []).append(sha)
    missing = [key for key in wanted if key not in landed]
    if missing:
        raise window.GitError(f"{missing[0]} did not land in {from_sha[:12]}..{to_sha[:12]}")
    from tauceti_tools.ci_candidate import RepositoryIdentity

    rows = []
    for key, shas in landed.items():
        citation = PullSource.parse(key)
        subject, _, body = read_message(repo_dir, shas[-1]).partition("\n\n")
        title = re.sub(rf"\s*\(#{citation.number}\)\Z", "", " ".join(subject.split()))
        rows.append({
            "number": key,
            "title": title,
            "body": body.strip(),
            "merged_at": window.commit_date(repo_dir, shas[0]),
            "url": citation.repository.pull_url(citation.number),
            "repository": RepositoryIdentity(citation.repository, citation.native_id).record(),
        })
    return rows


class Attribution:
    """Commit attribution for one planning round, read from `first_parent_prs` rows.

    Only the history a report needs is read: its window, or for a roadmap's first report all history
    through the documented commit. With no commit source configured nothing is read and every answer
    is empty. Each pull request is classified once a round, however many windows it falls in.
    """

    def __init__(self, repo_dir, areas, *, tip=None, history=None, roadmap_labels=None):
        """`roadmap_labels(numbers)` returns `{number: roadmap label names}` for the report repository's
        pull requests, None for a number that is not one; without it `unlabelled` finds nothing."""
        try:
            self.enabled = bool(commit_sources())
        except ProvenanceError as error:
            raise window.GitError(str(error)) from None
        self.repo_dir, self.areas, self.tip = repo_dir, set(areas), tip
        self.history = dict(history or {})
        self._area_of = {}
        self._roadmap_labels, self._labels = roadmap_labels, {}

    def in_window(self, area, from_sha, to_sha):
        """`{key: earliest commit}` for the area's commit-attributed pull requests in `(from_sha, to_sha]`."""
        if not self.enabled:
            return {}
        rows = window.first_parent_prs(self.repo_dir, f"{from_sha}..{to_sha}", **self.history)
        return self._select(rows, area, start=from_sha, end=to_sha)

    def through(self, area, upto):
        """The same over all first-parent history through `upto`, to place a roadmap's first window."""
        if not self.enabled:
            return {}
        rows = window.first_parent_prs(self.repo_dir, upto, **self.history)
        return self._select(rows, area, start=None, end=upto)

    def unlabelled(self, area, from_sha, to_sha, labelled):
        """`{number: None}` for the report repository's pull requests in `(from_sha, to_sha]` that carry
        no roadmap label and whose merged commits name `area`, shaped like a label history.

        `labelled` holds the numbers the area's label history already accounts for; their commits
        are not read. The forge is asked about each one classified to `area`. Any other roadmap
        label, `roadmap/none` and `roadmap/Unknown` included, keeps what it says; the area's own
        label counts (a cached history can lag it); a number that is no pull request is left out.
        A roadmap's first window is still placed by its labelled and commit-attributed work.
        """
        if self._roadmap_labels is None:
            return {}
        groups = {}
        rows = window.first_parent_prs(self.repo_dir, f"{from_sha}..{to_sha}", **self.history)
        for sha, key in rows:
            if isinstance(key, int) and key not in labelled:
                groups.setdefault(key, []).append(sha)
        areas = self._classify(groups, rows, from_sha, to_sha)
        named = sorted(key for key in groups if areas[key] == area)
        unknown = [key for key in named if key not in self._labels]
        if unknown:
            found = self._roadmap_labels(unknown)
            self._labels.update({key: found[key] for key in unknown})
        own = (LABEL_PREFIX + area).casefold()
        return {key: None for key in named
                if self._labels[key] is not None and all(name.casefold() == own for name in self._labels[key])}

    def _select(self, rows, area, *, start, end):
        groups = {}
        for sha, key in rows:
            if isinstance(key, str):
                groups.setdefault(key, []).append(sha)
        areas = self._classify(groups, rows, start, end)
        # Rows are newest first, so each group ends with its earliest commit.
        return {key: shas[-1] for key, shas in groups.items() if areas[key] == area}

    def _classify(self, groups, rows, start, end):
        """`{key: area or None}` for each group of commits. An answer is kept for the commits it was
        read from: another window can hold other landings of the same pull request."""
        groups = dict(groups)
        # The queue lands a split pull request as consecutive commits, which can cross either end of
        # the range. Reading the rest of that run makes every window classify it the same way.
        if rows:
            oldest_sha, oldest_key = rows[-1]
            if start is not None and oldest_key in groups and window.first_parent_before(
                    self.repo_dir, oldest_sha) == window.immutable_revision(self.repo_dir, start):
                groups[oldest_key] = groups[oldest_key] + self._run(oldest_key, self._before(start))
            newest_sha, newest_key = rows[0]
            if self.tip and newest_key in groups and newest_sha == window.immutable_revision(self.repo_dir, end):
                groups[newest_key] = self._run(newest_key, self._after(end)) + groups[newest_key]
        pending = {key: shas for key, shas in groups.items() if (key, tuple(shas)) not in self._area_of}
        commits = read_commits(self.repo_dir, [sha for shas in pending.values() for sha in shas])
        classify = _labeller().classify
        for key, shas in pending.items():
            paths = sorted({path for sha in shas for path in commits[sha][2]})
            try:
                labels = {classify(commits[sha][0], commits[sha][1], paths, self.areas) for sha in shas}
            except (TypeError, ValueError, AttributeError, KeyError):
                # The labeller trips on some malformed markers (a `focus` that is not a string).
                # Such a description names no roadmap; it must not end the round for the others.
                labels = set()
            label = labels.pop() if len(labels) == 1 else ""
            area = label[len(LABEL_PREFIX):] if label.startswith(LABEL_PREFIX) else None
            self._area_of[key, tuple(shas)] = area if area in self.areas else None
        return {key: self._area_of[key, tuple(shas)] for key, shas in groups.items()}

    def _before(self, start):
        return window.git(["rev-list", "--first-parent", f"--max-count={MAX_SPLIT}", start, "--"],
                          self.repo_dir).split()

    def _after(self, end):
        shas = window.git(["rev-list", "--first-parent", "--reverse", f"{end}..{self.tip}", "--"],
                          self.repo_dir).split()[:MAX_SPLIT]
        if shas and window.first_parent_before(self.repo_dir, shas[0]) != window.immutable_revision(self.repo_dir, end):
            return []
        return shas

    def _run(self, key, shas):
        """The leading commits of `shas` that cite `key`, in the same order. Anything else ends the run,
        including a commit whose message does not parse or decode: it lies outside the reported range,
        so only its message is read, one commit at a time."""
        if isinstance(key, int):
            # The report repository's numbers follow the window's own rules (namespace, migration),
            # read one commit at a time so that nothing beyond the run can affect it.
            run = []
            for sha in shas:
                try:
                    parent = window.first_parent_before(self.repo_dir, sha)
                    rows = window.first_parent_prs(self.repo_dir, f"{parent}..{sha}", **self.history)
                except window.GitError:
                    break
                if [number for _, number in rows] != [key]:
                    break
                run.append(sha)
            return run
        overrides = (self.history.get("migration") or window.current_migration()).commits
        run = []
        for sha in shas:
            try:
                citation = overrides[sha] if sha in overrides else commit_source(read_message(self.repo_dir, sha))
            except (ProvenanceError, UnicodeError):
                break
            if citation is None or citation.key != key:
                break
            run.append(sha)
        return run
