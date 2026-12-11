"""Announce a new PROGRESS.md section, or the summary it ends with, in Zulip, idempotently.

Idempotency is the whole design here, because the alternatives are both bad: post before the merge
and a failed merge announces work that never landed; post after the merge with no dedup and a
re-run of the workflow (or a retry after a lost response) posts the section twice.

So each section carries a stable id derived from its window, the id is embedded in the message, and
posting searches the topic for that id first. Re-running is then free, and a genuine transient
failure can be retried by re-running the workflow.

With `summaries`, only a section's summary is posted (summary.py), to the topic its roadmap's arXiv
class names, and a section without one posts nothing.

This runs in CI, not on the worker: the Zulip credentials are GitHub secrets, and the worker holds
none. It is also a separate job from the merge, so the App token that can write to the roadmap repo
and the Zulip key never sit in the same job.
"""

import os

import pathlib
import re

from . import files, summary as summary_mod, zulip

# The visible marker that makes a post findable. Zulip has no hidden metadata, and an HTML comment
# does not survive rendering, so the id is a short visible tag at the end of the message.
ID_PREFIX = "progress-log-id:"
SUMMARY_ID_PREFIX = "progress-summary-id:"

MAX_MESSAGE_CHARS = 8000
ROADMAP_PARENTS = (os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap"), os.environ.get("TAUCETI_COMPLETED_DIR", "Completed"))


def section_id(header):
    """A stable id for a window: `<Area>-<from7>-<to7>`."""
    return f"{header['roadmap']}-{header['from_sha'][:7]}-{header['to_sha'][:7]}"


def split_section(text):
    """`(header, prose)` for the appended text of a `PROGRESS.md` update.

    Note what `text` actually is: everything the update added to the file. For an area's *first*
    report that includes the file preamble ahead of the section, not just the section, so this cannot
    assume the text begins at the marker. It takes the prose after the last section marker's heading,
    which is right in both cases.
    """
    text, _summary = files.split_summary(text)
    headers = files.parse_sections(text)
    if len(headers) != 1:
        raise files.FormatError(f"expected exactly one section, found {len(headers)}")
    m = re.search(r"<!--tauceti-progress:v1 .*?-->[^\n]*\n", text, flags=re.S)
    if not m:
        raise files.FormatError("no section marker found in the appended text")
    body = text[m.end():]
    # Drop the `## ...` heading too; Zulip gets a lead-in of our own.
    body = re.sub(r"\A\s*##[^\n]*\n", "", body).strip()
    return headers[0], body


def split_summary_block(text):
    """`(header, lead, prose)` for the summary the appended `text` ends with, or None without one.

    `lead` is the block's heading without its `### Summary: `, the counts and dates the gate
    checked against the log.
    """
    _report, block = files.split_summary(text)
    if block is None:
        return None
    (header,) = files.parse_summaries(block)
    m = re.match(r"\n?<!--[^\n]*-->\n### Summary: ([^\n]*)\n", block)
    if not m:
        raise files.FormatError("the summary block has no '### Summary:' heading")
    return header, m.group(1), block[m.end():].strip()


def roadmap_file_url(area, filename, parent=os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap")):
    """Canonical main-branch URL for a generated roadmap file."""
    if parent not in ROADMAP_PARENTS:
        raise ValueError(f"unexpected roadmap parent: {parent}")
    return f"https://github.com/{os.environ.get('TAUCETI_ROADMAP_REPO', 'TauCetiProject/TauCetiRoadmap')}/blob/{os.environ.get('TAUCETI_BASE_BRANCH', 'main')}/{parent}/{area}/{filename}"


def unwrap_prose(prose):
    """Join source-wrapped lines in the progress report's plain prose paragraphs.

    The progress prompt requests paragraphs, not lists or other Markdown blocks. GitHub treats
    their single newlines as spaces, but Zulip renders them as hard breaks. Long documentation
    links often occupy a source line of their own, so copying the source verbatim breaks a sentence
    before and after every link. Keep blank-line paragraph boundaries and inline markup intact.
    """
    return "\n\n".join(
        " ".join(line.strip() for line in paragraph.splitlines())
        for paragraph in re.split(r"\n(?:[ \t]*\n)+", prose.strip())
    )


def render_message(header, prose, roadmap_url=None, status_url=None, roadmap_parent=os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap")):
    """The Zulip message for one section.

    Shape follows the review Kim gave Chris's bot: `TauCeti#NNN` linkifiers rather than markdown
    links, no claims about what Mathlib does or does not have, and no hidden trailing tag (Zulip
    renders none, so the id is visible).
    """
    area = header["roadmap"]
    prs = header["prs"]
    body = zulip.sanitize(unwrap_prose(prose))
    if len(body) > MAX_MESSAGE_CHARS:
        body = body[:MAX_MESSAGE_CHARS].rsplit("\n", 1)[0] + "\n\n(truncated; the full section is in `PROGRESS.md`)"
    progress_link = roadmap_url or roadmap_file_url(area, "PROGRESS.md", roadmap_parent)
    status_link = status_url or roadmap_file_url(area, "STATUS.md", roadmap_parent)
    return (
        f"**{area}** — progress on {len(prs)} merged pull requests "
        f"(`{header['from_sha'][:7]}` to `{header['to_sha'][:7]}`)\n\n"
        f"{body}\n\n"
        f"[Full progress log]({progress_link}) · [Current roadmap status]({status_link})\n"
        f"{ID_PREFIX}{section_id(header)}"
    )


def render_summary_message(header, lead, prose, roadmap_parent=os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap")):
    """The Zulip message for one summary: the counts and dates as its lead, then the links."""
    area = header["roadmap"]
    body = zulip.sanitize(unwrap_prose(prose))
    if len(body) > MAX_MESSAGE_CHARS:
        body = body[:MAX_MESSAGE_CHARS].rsplit("\n", 1)[0] + "\n\n(truncated; the full summary is in `PROGRESS.md`)"
    return (
        f"**{area}** — {lead}\n\n"
        f"{body}\n\n"
        f"[Full progress log]({roadmap_file_url(area, 'PROGRESS.md', roadmap_parent)}) · "
        f"[Current roadmap status]({roadmap_file_url(area, 'STATUS.md', roadmap_parent)})\n"
        f"{SUMMARY_ID_PREFIX}{section_id(header)}"
    )


def already_posted(client, channel, topic, sid, prefix=ID_PREFIX):
    """Has this section already been announced?

    Searches for the id and then confirms the id actually appears in the message text, because
    Zulip's search is word-based and can return near matches.
    """
    needle = f"{prefix}{sid}"
    for msg in client.search(channel, topic, sid):
        if needle in (msg.get("content") or ""):
            return msg
    return None


def run(section_file, channel=None, topic=None, roadmap_parent=os.environ.get("TAUCETI_ROADMAP_DIR", "TauCetiRoadmap"), dry_run=False,
        summaries=False, roadmap_dir=None):
    """Post the section in `section_file`. Returns a process exit code.

    With `summaries`, post the summary it ends with instead, to the topic the arXiv class in the
    `metadata.toml` of the roadmap's directory under `roadmap_dir` names, and `topic` when that
    cannot be read. Raises on a transient failure rather than swallowing it, so the workflow run goes
    red and a retry is meaningful. The dedup check above is what makes that retry safe.
    """
    channel = channel or zulip.DEFAULT_CHANNEL
    topic = topic or zulip.DEFAULT_TOPIC

    text = pathlib.Path(section_file).read_text(encoding="utf-8")
    prefix = ID_PREFIX
    if summaries:
        found = split_summary_block(text)
        if found is None:
            print("this report carries no summary; nothing to announce")
            return 0
        header, lead, prose = found
        try:
            topic = summary_mod.arxiv_topic(pathlib.Path(roadmap_dir or ".") / roadmap_parent / header["roadmap"])
        except files.FormatError as exc:
            print(f"::warning title=no arXiv topic::{exc}; posting to {topic}")
        sid, prefix = section_id(header), SUMMARY_ID_PREFIX
        message = render_summary_message(header, lead, prose, roadmap_parent=roadmap_parent)
    else:
        header, prose = split_section(text)
        sid = section_id(header)
        message = render_message(header, prose, roadmap_parent=roadmap_parent)

    if dry_run:
        print(f"[dry-run] would post to {channel} > {topic} as {sid}:\n\n{message}")
        return 0

    client = zulip.from_env()
    client.check(channel)

    existing = already_posted(client, channel, topic, sid, prefix)
    if existing is not None:
        print(f"already announced as message {existing['id']}; nothing to do")
        return 0

    mid = client.send(channel, topic, message)
    print(f"posted message {mid} for {sid}")
    return 0
