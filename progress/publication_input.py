"""Bind retained report commits to the inputs that produced them.

A retained branch or commit is reused without regenerating its prose, so a retry
must not describe it under a different history policy, documentation pin or window.
"""

import hashlib
import json
import re

from tauceti_tools.forge import GITHUB, RepositoryRef

from . import files, gh
from .native_source import history_options_from_record
from .provenance import MigrationMap, ProvenanceError, policy_digest

TRAILER = "TauCeti-Progress-Input: "
_TRAILER = re.compile(r"^TauCeti-Progress-Input: ([0-9a-f]{64})$", re.M)


class InputMismatch(ValueError):
    pass


def record(plan):
    """Canonical model-input identity, independent of artifact file locations."""
    source = plan.get("source")
    if "source" in plan:
        try:
            history_options_from_record(source)
        except (ValueError, TypeError):
            raise InputMismatch("invalid retained report source binding") from None
    else:
        source = {
            role: RepositoryRef(GITHUB, name).key
            for role, name in (("content", gh.CODE_REPO), ("roadmap", gh.ROADMAP_REPO))
        }
    try:
        policy = policy_digest(plan.get("history_migration_sha256", MigrationMap().digest))
    except ProvenanceError as error:
        raise InputMismatch(str(error)) from None
    documentation = plan.get("documentation")
    if documentation is not None:
        if not isinstance(documentation, dict):
            raise InputMismatch("invalid retained report documentation binding")
        documentation = {key: value for key, value in documentation.items() if key != "bundle_file"}
    try:
        prs = files.sorted_prs(plan["prs"])
    except TypeError:
        raise InputMismatch("invalid retained report pull request list") from None
    # A carried PR can land both behind the cursor and inside the window, so the PR set alone
    # does not fix which commits facts read. Missing and empty mean the same.
    try:
        carried = sorted(
            ({"number": row["number"], "sha": row["sha"], "landed": row.get("landed")}
             for row in plan.get("carried") or []),
            key=lambda row: (row["sha"], files.pr_sort_key(row["number"])),
        )
    except (TypeError, KeyError, AttributeError):
        raise InputMismatch("invalid retained report carried pull requests") from None
    return {
        "schema": "tauceti-progress.publication-input/v1",
        "source": source,
        "history_migration_sha256": policy,
        "documentation": documentation,
        **{key: plan.get(key) for key in (
            "roadmap", "from_sha", "to_sha", "status_path", "progress_path", "readme_sha", "layers", "sub_roadmaps",
        )},
        "prs": prs,
        "carried": carried,
    }


def digest(plan):
    return hashlib.sha256(json.dumps(record(plan), sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def legacy_empty(plan):
    """Reports committed before this binding remain recoverable only under the empty policy."""
    return "source" not in plan and record(plan)["history_migration_sha256"] == MigrationMap().digest


def require_message(plan, message):
    matches = _TRAILER.findall(message)
    # A malformed lookalike is not a legacy commit with an absent binding.
    mentions = [line for line in message.splitlines() if line.lstrip().casefold().startswith(TRAILER.casefold().rstrip())]
    if not mentions and legacy_empty(plan):
        return
    if len(mentions) != 1 or len(matches) != 1 or matches[0] != digest(plan):
        raise InputMismatch("retained report source or factual policy differs; preserve its prepared prose")
