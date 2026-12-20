"""Commit windows: turning a range of TauCeti history into the set of PRs it contains.

A window is the half-open commit range `(from_sha, to_sha]` on the docs-tracking branch (see
`CODE_REF`). `from_sha` is the previous section's `to_sha`, so consecutive windows tile exactly with
no gap and no overlap, and the identity of a window does not depend on anyone's clock.

Timestamps are used only for display and for the "is an update due" cadence, never as the cursor.
A cursor made of timestamps is wrong in a way that loses work silently: a worker whose clock runs
fast stores a cursor in the future, and PRs merged in the interval then carry merge times *before*
the stored cursor and are never reported by any later window.

Pure functions take text and lists; the two that shell out to `git` are marked.
"""

import os
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from tauceti_tools.forge import GITHUB, RepositoryRef

from . import git_history
from .provenance import (MigrationMap, ProvenanceError, commit_sources, configured_migration, resolve_source,
                         same_source, subject_number)

_HISTORY_ROUND = ContextVar("progress_history_round", default=None)
_HISTORY_CHAIN = ContextVar("progress_history_chain", default=None)
_HISTORY_PRS = ContextVar("progress_history_prs", default=None)
_MIGRATION = ContextVar("progress_history_migration", default=None)
MAX_HISTORY_ENTRIES = 4
MAX_HISTORY_ROWS = 100_000


def history_round(function):
    """Memoize immutable local history only for one planning round, within fixed bounds."""
    @wraps(function)
    def run(*args, **kwargs):
        migration = current_migration()
        token = _HISTORY_ROUND.set({})
        chain = _HISTORY_CHAIN.set({})
        prs = _HISTORY_PRS.set({})
        policy = _MIGRATION.set(migration)
        try:
            return function(*args, **kwargs)
        finally:
            _HISTORY_ROUND.reset(token)
            _HISTORY_CHAIN.reset(chain)
            _HISTORY_PRS.reset(prs)
            _MIGRATION.reset(policy)
    return run


def _chain_rows(repo_dir, revision):
    """`git_history.read(repo_dir, revision)` cut from the round's first-parent chain, or None.

    A planning round asks for the history of the tip, of every roadmap's cursor and of every window
    between the two. All of them lie on the tip's first-parent chain, 54,000 commits in 2026-12, so
    the round keeps the longest chain it has read and answers the rest from it. A commit on the chain
    has the chain from there on as its own first-parent history; and for `a..b` with both on the
    chain, the commits of the chain older than `a` are `a`'s ancestors and the newer ones are not,
    so the range is the chain from `b` down to `a`, or nothing if `a` is the newer. Anything else is
    not answered here.
    """
    chain = (_HISTORY_CHAIN.get() or {}).get(os.path.abspath(repo_dir))
    if chain is None:
        return None
    rows, position = chain
    parts = revision.split("..")
    end = position.get(parts[-1])
    if end is None:
        return None
    if len(parts) == 1:
        return rows[end:]
    start = position.get(parts[0])
    return None if start is None else rows[end:max(start, end)]


def _keep_chain(repo_dir, revision, rows):
    """Keep `rows`, a commit's whole first-parent history, if it is the longest of the round."""
    chains = _HISTORY_CHAIN.get()
    if chains is None or ".." in revision or not 0 < len(rows) <= MAX_HISTORY_ROWS:
        return
    key = os.path.abspath(repo_dir)
    if key not in chains or len(chains[key][0]) < len(rows):
        chains.clear()  # one chain a round, of one repository
        chains[key] = (tuple(rows), {row.sha: index for index, row in enumerate(rows)})


def current_migration():
    return _MIGRATION.get() if _MIGRATION.get() is not None else configured_migration()


@contextmanager
def using_migration(migration):
    if not isinstance(migration, MigrationMap):
        raise GitError("history needs an explicit migration snapshot")
    token = _MIGRATION.set(migration)
    try:
        yield
    finally:
        _MIGRATION.reset(token)


# Windows track the `docgen` branch of TauCeti, NOT `main`.
#
# `docgen` follows the most recent commit on `main` for which the API documentation has actually been
# published. Reporting against it means every declaration a report can mention already has a page, so
# a link to it is guaranteed to resolve. Reporting against `main` would routinely name results whose
# documentation had not been built yet, and every such link would 404 until the next docs build.
#
# The cost is latency: a report describes the project as of the last published docs build rather than
# the tip. That is the right trade for a document whose whole purpose is to be readable, and the
# header records the exact commit either way, so nothing is misdated.
CODE_REF = os.environ.get("TAUCETI_DOCS_REF", "origin/docgen")


class GitError(RuntimeError):
    """A git invocation failed. Callers treat this as "cannot decide", never as "nothing to do"."""


def git(args, repo_dir):
    """Run git in `repo_dir` and return stdout. Raises GitError on a non-zero exit."""
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        env=git_history.environment(),
    )
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.returncode}")
    return proc.stdout


def pr_number_of_subject(subject):
    """The PR number a commit subject records, or None."""
    return subject_number(subject)


def pr_numbers_from_log(log_text):
    """PR numbers from `git log --format=%s` output, in the order given, deduped.

    Order is preserved (newest first as git emits it) because the caller reports the newest
    window boundary from the first entry.
    """
    out = []
    seen = set()
    for line in log_text.splitlines():
        n = pr_number_of_subject(line.strip())
        if n is not None and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def is_ancestor(repo_dir, maybe_ancestor, descendant):
    """Is `maybe_ancestor` an ancestor of `descendant`?

    Asserted before every window: if the stored cursor is not an ancestor of the observed head,
    the history was rewritten or the cursor refers to another repository, and computing a range
    from it would silently produce nonsense.
    """
    # Two commits of the round's chain: the older is the ancestor. git takes 0.15 s to say so on
    # TauCeti, and a planning round asks some three thousand times.
    chain = (_HISTORY_CHAIN.get() or {}).get(os.path.abspath(repo_dir))
    if chain is not None and maybe_ancestor in chain[1] and descendant in chain[1]:
        return chain[1][maybe_ancestor] >= chain[1][descendant]
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "merge-base", "--is-ancestor", maybe_ancestor, descendant],
        capture_output=True,
        text=True,
        env=git_history.environment(),
    )
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    raise GitError(f"git merge-base failed: {proc.stderr.strip() or proc.returncode}")


def has_commit(repo_dir, sha):
    """Is `sha` an object this checkout actually holds?

    Asked before any ancestry question about a SHA that came from GitHub rather than from git, because
    `merge-base` does not answer "no" for a commit it has never heard of -- it fails, and a failure
    here aborts a whole plan. A pull request that merged after the last fetch is exactly that case,
    and it is ordinary rather than exceptional.
    """
    return subprocess.run(
        ["git", "-C", str(repo_dir), "cat-file", "-e", f"{sha}^{{commit}}"],
        capture_output=True,
        env=git_history.environment(),
    ).returncode == 0


def immutable_revision(repo_dir, revision):
    """Resolve each endpoint once before combining different history observations."""
    parts = revision.split("..")
    if len(parts) not in (1, 2) or any(not part for part in parts):
        raise GitError("history requires a commit or a two-commit range")
    return "..".join(git(["rev-parse", "--verify", "--end-of-options", part + "^{commit}"], repo_dir).strip()
                    for part in parts)


def reachable_commits(repo_dir, revision, *, first_parent=False):
    """Immutable ancestry, sharing the existing bounded round cache."""
    revision = immutable_revision(repo_dir, revision)
    cache = _HISTORY_ROUND.get()
    key = ("reachable", os.path.abspath(repo_dir), revision, first_parent)
    if cache is not None and key in cache:
        saved = cache.pop(key)
        cache[key] = saved
        return saved
    rows = frozenset(git(["rev-list", *(["--first-parent"] if first_parent else []), revision, "--"],
                         repo_dir).splitlines())
    if cache is not None and len(rows) <= MAX_HISTORY_ROWS \
            and git(["rev-parse", "--is-shallow-repository"], repo_dir).strip() == "false":
        while cache and (len(cache) >= MAX_HISTORY_ENTRIES or sum(map(len, cache.values())) + len(rows) > MAX_HISTORY_ROWS):
            del cache[next(iter(cache))]
        cache[key] = rows
    return rows


def first_parent_sources(repo_dir, revision, *, repository=None, legacy_repository=None, legacy_through=None,
                         migration=None, include_uncited=False, passed=False, repository_id=None):
    """Qualified citations from complete commit messages, newest first.

    NUL framing preserves body lines; a repair may have appended notes after its
    provenance trailers. A qualified native citation never loses its origin.

    `passed` is for `citation_only_prs`: a commit that cannot be read is left out, not refused,
    and each row gains a third field, whether the commit's subject carries no number.
    """
    # Use the same revision contract with or without the round cache.
    revision = immutable_revision(repo_dir, revision)
    legacy_tip = None
    if legacy_through is not None:
        if not isinstance(repository, RepositoryRef) or not isinstance(legacy_repository, RepositoryRef):
            raise GitError("cutover history needs both qualified repository namespaces")
        if git(["rev-parse", "--is-shallow-repository"], repo_dir).strip() != "false":
            raise GitError("cutover history requires a full-history checkout")
        boundary = immutable_revision(repo_dir, legacy_through)
        if boundary != legacy_through:
            raise GitError("cutover requires an immutable commit SHA")
        tip = revision.split("..")[-1]
        # One chain suffices: either this is an older retained tip, or the
        # cutover must occur on its first-parent chain. Avoid retaining both
        # full ancestry sets alongside the message rows and merge guard set.
        legacy_tip = is_ancestor(repo_dir, tip, boundary)
        chain_tip, required = (boundary, tip) if legacy_tip else (tip, boundary)
        if required not in reachable_commits(repo_dir, chain_tip, first_parent=True):
            raise GitError("cutover commit does not belong to this first-parent history")
    cache = _HISTORY_ROUND.get()
    cache_key = None
    if cache is not None and git(["rev-parse", "--is-shallow-repository"], repo_dir).strip() == "false":
        cache_key = (os.path.abspath(repo_dir), revision, legacy_repository)
        if cache_key in cache:
            saved = cache.pop(cache_key)
            cache[cache_key] = saved
            return _sources(saved, legacy_repository, migration, include_uncited=include_uncited,
                            repository=repository, legacy_through=legacy_through, legacy_tip=legacy_tip,
                            passed=passed)
        rows = _chain_rows(repo_dir, revision)
        if rows is not None:
            return _sources(rows, legacy_repository, migration, include_uncited=include_uncited,
                            repository=repository, legacy_through=legacy_through, legacy_tip=legacy_tip,
                            passed=passed)
    try:
        rows = git_history.read(repo_dir, revision)
    except (git_history.HistoryReadError, OSError) as error:
        raise GitError(str(error)) from None
    if cache_key is not None:
        _keep_chain(repo_dir, revision, rows)
    if cache_key is not None and len(rows) <= MAX_HISTORY_ROWS:
        while cache and (len(cache) >= MAX_HISTORY_ENTRIES or sum(map(len, cache.values())) + len(rows) > MAX_HISTORY_ROWS):
            del cache[next(iter(cache))]
        cache[cache_key] = tuple(rows)
    return _sources(rows, legacy_repository, migration, include_uncited=include_uncited,
                    repository=repository, legacy_through=legacy_through, legacy_tip=legacy_tip,
                    passed=passed)


def _sources(rows, legacy_repository, migration=None, *, include_uncited=False, repository=None,
             legacy_through=None, legacy_tip=None, passed=False):
    out = []
    migration = migration if migration is not None else current_migration()
    legacy = legacy_through is None or legacy_tip
    for row in rows:
        # Rows are newest first. If a newer window excludes the boundary,
        # every remaining first-parent row is native. Otherwise the boundary
        # itself and all following rows belong to the legacy namespace.
        if row.sha == legacy_through:
            legacy = True
        try:
            if row.sha in migration.commits:
                citation = migration.commits[row.sha]
            else:
                if row.error:
                    raise ProvenanceError(row.error)
                namespace = legacy_repository if legacy else repository
                citation = resolve_source(row.citation, row.number, namespace)
        except ProvenanceError as error:
            if passed:
                continue
            raise GitError(f"commit {row.sha[:12]}: {error}") from None
        if passed:
            if citation is not None:
                out.append((row.sha, citation, row.number is None))
        elif citation is not None or include_uncited:
            out.append((row.sha, citation))
    return out


def citation_number(citation, *, repository=None, repository_id=None, migration=None, **_history):
    """How `first_parent_prs` names the pull request `citation` cites, with the same defaults: its
    report-repository number, directly or through the migration map, else the qualified key of a
    commit source. Raises GitError for a citation it would refuse."""
    if repository is None:
        from .gh import CODE_REPO
        try:
            repository = RepositoryRef(GITHUB, CODE_REPO)
        except ValueError:
            raise GitError("configured report repository is invalid") from None
    migration = migration if migration is not None else current_migration()
    try:
        try:
            return migration.number(citation, repository, repository_id)
        except ProvenanceError:
            if (citation.repository.key, citation.native_id) not in commit_sources():
                raise
            return citation.key
    except ProvenanceError as error:
        raise GitError(str(error)) from None


def first_parent_prs(repo_dir, revision, *, repository=None, legacy_repository=None, legacy_through=None,
                     migration=None, include_uncited=False, repository_id=None):
    """Current-source numbers only after origin checking or an explicit import map.

    A citation from a commit-attributed source (`provenance.commit_sources`) has no report number;
    it is returned as its qualified key, a string, and never collides with an integer.
    """
    if repository is None:
        from .gh import CODE_REPO
        try:
            repository = RepositoryRef(GITHUB, CODE_REPO)
        except ValueError:
            raise GitError("configured report repository is invalid") from None
    if not isinstance(repository, RepositoryRef):
        raise GitError("report repository must be qualified")
    if legacy_repository is None and repository.forge == GITHUB:
        legacy_repository = repository
    migration = migration if migration is not None else current_migration()
    if not isinstance(migration, MigrationMap):
        raise GitError("report migration must be an explicit source map")
    try:
        sources = commit_sources()
    except ProvenanceError as error:
        raise GitError(str(error)) from None
    # A commit's whole history is asked for once per roadmap with the same arguments (the tip, by
    # `unaccounted_prs`, `earliest_merged`, `bootstrap_from_sha`), and resolving 54,000 citations
    # each time was a third of a planning round. The answer holds a reference to the migration map
    # so that its identity cannot be reused within the round.
    memo, key = _HISTORY_PRS.get(), None
    if memo is not None and ".." not in revision:
        # Read the history of the commit the key names: a ref can move between two resolutions.
        revision = immutable_revision(repo_dir, revision)
        key = (os.path.abspath(repo_dir), revision, repository, legacy_repository,
               legacy_through, id(migration), sources, include_uncited, repository_id)
        if key in memo:
            return list(memo[key][1])
    out = []
    seen = {}
    for sha, citation in first_parent_sources(repo_dir, revision, repository=repository,
                                               legacy_repository=legacy_repository, legacy_through=legacy_through,
                                               migration=migration, include_uncited=include_uncited):
        if citation is None:
            out.append((sha, None))
            continue
        try:
            try:
                number = migration.number(citation, repository, repository_id)
            except ProvenanceError:
                if (citation.repository.key, citation.native_id) not in sources:
                    raise
                number = citation.key
            if number in seen and seen[number] != citation:
                raise ProvenanceError("distinct source citations map to the same report PR number")
            seen[number] = citation
            out.append((sha, number))
        except ProvenanceError as error:
            raise GitError(f"commit {sha[:12]}: {error}") from None
    if key is not None and len(out) <= MAX_HISTORY_ROWS \
            and (_HISTORY_CHAIN.get() or {}).get(key[0], ((), {}))[1].get(key[1]) is not None:
        while len(memo) >= MAX_HISTORY_ENTRIES:
            del memo[next(iter(memo))]
        memo[key] = (migration, tuple(out))
    return out


def citation_only_prs(repo_dir, revision, *, repository=None, legacy_repository=None, legacy_through=None,
                      migration=None, repository_id=None, numbered=False):
    """`(sha, number)` for first-parent commits that name their PR only in `Source-PR`, newest first.
    With `numbered`, commits whose subject carries the number are returned as well.

    For finding work a subject-only reader passed, across history every earlier plan has already
    accepted. So it must not refuse where they did not: a commit whose citation is unreadable or
    foreign with no migration is left out. So is a number that two distinct citations reach, and
    there a commit with a numbered subject counts as a citation though it is never returned.
    """
    if repository is None:
        from .gh import CODE_REPO
        try:
            repository = RepositoryRef(GITHUB, CODE_REPO)
        except ValueError:
            raise GitError("configured report repository is invalid") from None
    if not isinstance(repository, RepositoryRef):
        raise GitError("report repository must be qualified")
    if legacy_repository is None and repository.forge == GITHUB:
        legacy_repository = repository
    migration = migration if migration is not None else current_migration()
    if not isinstance(migration, MigrationMap):
        raise GitError("report migration must be an explicit source map")
    rows, cited = [], {}
    for sha, citation, unnumbered in first_parent_sources(
            repo_dir, revision, repository=repository, legacy_repository=legacy_repository,
            legacy_through=legacy_through, migration=migration, passed=True):
        try:
            number = migration.number(citation, repository, repository_id)
        except ProvenanceError:
            continue
        cited.setdefault(number, set()).add(citation)
        if unnumbered or numbered:
            rows.append((sha, number))
    return [(sha, number) for sha, number in rows if len(cited[number]) == 1]


def window_prs(repo_dir, from_sha, to_sha, *, repository=None, legacy_repository=None, legacy_through=None, migration=None,
               repository_id=None):
    """PR numbers merged in `(from_sha, to_sha]`, newest first.

    `--first-parent` is deliberate: it walks the mainline only, so a PR's own internal commits
    (which may themselves mention other PR numbers) never leak into the window.
    """
    if not is_ancestor(repo_dir, from_sha, to_sha):
        raise GitError(
            f"{from_sha[:7]} is not an ancestor of {to_sha[:7]}; the cursor does not belong to "
            f"this history (rewritten branch, or a cursor from another repository)"
        )
    rows = first_parent_prs(repo_dir, f"{from_sha}..{to_sha}", repository=repository,
                           legacy_repository=legacy_repository, legacy_through=legacy_through, migration=migration,
                           repository_id=repository_id)
    return list(dict.fromkeys(number for _sha, number in rows))


def head_sha(repo_dir, ref=CODE_REF):
    """One observed SHA for `ref` (the docs-tracking branch by default). Read once per plan and reused
    everywhere downstream, so the PR set and the recorded `to_sha` describe the same history."""
    return git(["rev-parse", ref], repo_dir).strip()


def first_parent_before(repo_dir, sha):
    """The first parent of `sha`, for bootstrapping a window that should *include* `sha`.

    A window is half-open, so to report the earliest PR of an area its `from_sha` must be that
    commit's parent rather than the commit itself. Without this the first PR of every area would
    be silently dropped.
    """
    out = git(["rev-parse", f"{sha}^"], repo_dir).strip()
    return out


def commit_date(repo_dir, sha):
    """The committer date of `sha` as an ISO-8601 string, for display in headings."""
    return git(["log", "-1", "--format=%cI", sha], repo_dir).strip()


def earliest_merged(repo_dir, pr_numbers, ref=CODE_REF, *, repository=None, legacy_repository=None,
                    legacy_through=None, migration=None, repository_id=None):
    """`(pr_number, merge_sha)` for whichever of `pr_numbers` merged EARLIEST, or None.

    Earliest by position on the first-parent chain, which is the only ordering that matters here.
    Not the lowest number: numbers are assigned when a pull request is *opened*, and pull requests do
    not merge in the order they were opened. Picking the lowest number and taking the commit before
    its merge as a roadmap's starting point puts that cursor *after* any labelled pull request that
    opened later but merged sooner -- and because windows only move forward, that work is then
    unreportable for good.

    This is not hypothetical. When it was written, two of the fourteen roadmaps had a lowest-numbered
    pull request that was not their first to merge (RepresentationTheory #1227 vs #1228,
    OneParameterSemigroups #273 vs #276), so both would have silently dropped real work.
    """
    wanted = {int(n) for n in pr_numbers}
    if not wanted:
        return None
    found = None
    for sha, number in first_parent_prs(repo_dir, ref, repository=repository,
                                       legacy_repository=legacy_repository, legacy_through=legacy_through, migration=migration,
                                       repository_id=repository_id):
        if number in wanted:
            found = (number, sha)  # keep overwriting: git emits newest first, so the last is oldest
    return found


def find_merge_commit(repo_dir, pr_number, ref=CODE_REF, *, repository=None, legacy_repository=None,
                      legacy_through=None, migration=None, repository_id=None, citation=None):
    """The mainline commit that merged `pr_number`, or None.

    Used only for bootstrap, where an area's earliest labelled PR must be located in history.
    Qualified provenance and historical subjects use the same attribution as window and facts reads.

    With `citation`, `pr_number` is how `citation_number` names that pull request. A report
    repository pull request is its number, so every commit of the number landed it. A citation the
    migration map renumbers has landed only where a commit cites it itself (or a commit override
    names it): a history without it can still hold the report repository's own pull request of that
    number, and that is a different pull request. `first_parent_prs` refuses two distinct citations
    of one number in a history, so the newest commit of the number is the one to check.
    """
    for sha, number in first_parent_prs(repo_dir, ref, repository=repository,
                                       legacy_repository=legacy_repository, legacy_through=legacy_through, migration=migration,
                                       repository_id=repository_id):
        if number == pr_number:
            if citation is not None and not _landed(repo_dir, ref, sha, number, citation, repository,
                                                    legacy_repository, legacy_through, migration, repository_id):
                return None
            return sha
    return None


def _landed(repo_dir, revision, sha, number, citation, repository, legacy_repository, legacy_through, migration,
            repository_id):
    """Whether the first-parent commit `sha` of `revision`, which `first_parent_prs` (whose defaults
    this repeats) numbers `number` as it numbers `citation`, landed the pull request `citation`."""
    if isinstance(number, str):
        return True  # a commit source's key, which only its own citation is given
    if repository is None:
        from .gh import CODE_REPO
        repository = RepositoryRef(GITHUB, CODE_REPO)  # valid: first_parent_prs has just used it
    migration = migration if migration is not None else current_migration()
    if same_source(citation, repository, repository_id) \
            and migration.number(citation, repository, repository_id) == citation.number:
        return True
    if legacy_repository is None and repository.forge == GITHUB:
        legacy_repository = repository
    for row_sha, cited in first_parent_sources(repo_dir, revision, repository=repository,
                                               legacy_repository=legacy_repository,
                                               legacy_through=legacy_through, migration=migration):
        if row_sha == sha:
            return cited == citation
    return False
