#!/usr/bin/env python3
"""Convert Claude Code chat sessions (.jsonl) to Markdown.

Reads session JSONL files from ~/.claude/projects/ and produces clean,
readable Markdown — including subagent conversations.

Usage:
    # List all sessions
    claude-chat-to-md --list

    # Convert a specific session (by UUID or partial match)
    claude-chat-to-md 2354ca15

    # Convert the most recent session for a project
    claude-chat-to-md --latest --project myapp

    # Convert all sessions
    claude-chat-to-md --all

    # Convert everything in the Claude Code window this is run from, untruncated
    claude-chat-to-md --current --full --output-dir ~/Downloads

    # Output to a specific file
    claude-chat-to-md 2354ca15 -o chat.md
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import TextIO
from zoneinfo import ZoneInfo


CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
PROJECTS_DIR = CLAUDE_DIR / "projects"

# The subagent tool has been recorded under both names.
AGENT_TOOLS = ("Agent", "Task")

COMPACT_SUMMARY_START = "This session is being continued from a previous conversation"

MISSING_HISTORY = (
    "messages from before a compaction are not in the logs on this machine, "
    "so only their summary is included."
)


@dataclass
class SessionInfo:
    """Metadata about a discovered session."""

    path: Path
    session_id: str
    project_path: str
    title: str | None = None
    timestamp: str | None = None
    subagent_dir: Path | None = None
    cwd: str | None = None

    @property
    def display_project(self) -> str:
        """Project path: the recorded working directory, else the encoded name.

        The directory name can't be decoded reliably, because '/', '-' and '.'
        are all encoded as '-'.
        """
        return self.cwd or self.project_path


@dataclass
class Options:
    """What to include in the Markdown."""

    subagents: bool = True
    tool_calls: bool = True
    tool_results: bool = True
    tool_lines: bool = False  # one line per tool call, without its details
    full: bool = False  # never shorten long tool input or output
    tz: tzinfo | None = None  # for displayed times; None is this machine's


def read_records(path: Path) -> list[dict]:
    """Read a JSONL file, skipping malformed lines and repeated records."""
    records = []
    seen: set[str] = set()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            uid = obj.get("uuid")
            if uid:
                if uid in seen:
                    continue
                seen.add(uid)
            records.append(obj)
    return records


def load_session(jsonl_file: Path) -> SessionInfo:
    """Read a session's metadata."""
    info = SessionInfo(
        path=jsonl_file,
        session_id=jsonl_file.stem,
        project_path=jsonl_file.parent.name,
    )
    subagent_dir = jsonl_file.parent / jsonl_file.stem / "subagents"
    if subagent_dir.is_dir():
        info.subagent_dir = subagent_dir

    try:
        records = read_records(jsonl_file)
    except OSError:
        return info
    custom_title = None
    for obj in records:
        # Titles can be rewritten during a session; the last one wins, and
        # one the user chose beats a generated one.
        if obj.get("type") == "ai-title":
            info.title = obj.get("aiTitle") or info.title
        elif obj.get("type") == "custom-title":
            custom_title = obj.get("customTitle") or custom_title
        info.timestamp = info.timestamp or obj.get("timestamp")
        info.cwd = info.cwd or obj.get("cwd")
    info.title = custom_title or info.title
    return info


def discover_sessions() -> list[SessionInfo]:
    """Find all session JSONL files under ~/.claude/projects/."""
    sessions = [
        load_session(f)
        for f in PROJECTS_DIR.glob("*/*.jsonl")
        if not f.stem.startswith("agent-")
    ]
    sessions.sort(key=lambda s: s.timestamp or "", reverse=True)
    return sessions


def current_session() -> SessionInfo | None:
    """The session this process was started from, by its exact ID."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not sid:
        return None
    for path in PROJECTS_DIR.glob("*/*.jsonl"):
        if path.stem == sid:
            return load_session(path)
    return None


def window_keys(path: Path) -> set[str]:
    """IDs that tie a session to the others from the same window.

    `/clear`, `/resume` and `/branch` move a window to another session file.
    Records keep the ID of the session the window started with in `session_id`
    (`sessionId` is the file's own). Cloud sessions record the conversation's
    URL instead. Records copied in by a branch describe the original's window,
    so they don't count. Compaction needs no link: it stays in the same file.
    """
    keys = {path.stem}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"session_id"' not in line and '"remote_session_change"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict) or rec.get("forkedFrom"):
                    continue
                attachment = rec.get("attachment")
                url = None
                if isinstance(attachment, dict) and attachment.get("type") == "remote_session_change":
                    url = attachment.get("url")
                keys |= {k for k in (rec.get("session_id"), url) if isinstance(k, str) and k}
    except OSError:
        pass
    return keys


def window_sessions(current: SessionInfo) -> list[SessionInfo]:
    """Every session linked, directly or through others, to the current one."""
    others = {
        path: window_keys(path)
        for path in PROJECTS_DIR.glob("*/*.jsonl")
        if path != current.path and not path.stem.startswith("agent-")
    }
    keys = window_keys(current.path)
    found = [current]
    while True:
        linked = [path for path, k in others.items() if k & keys]
        if not linked:
            break
        for path in linked:
            keys |= others.pop(path)
            found.append(load_session(path))
    found.sort(key=lambda s: s.timestamp or "")
    return found


def fence(text: str, lang: str = "") -> str:
    """Wrap text in a code fence longer than any backtick run inside it."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{lang}\n{text}\n{ticks}"


def details(summary: str, body: str) -> str:
    """A collapsible section."""
    return f"<details><summary>{html.escape(summary)}</summary>\n\n{body}\n\n</details>"


def shorten_lines(text: str, keep: int) -> str:
    """Keep the first and last `keep` lines of a long text."""
    lines = text.split("\n")
    if len(lines) <= keep * 2:
        return text
    omitted = f"\n\n... ({len(lines) - keep * 2} lines omitted) ...\n\n"
    return "\n".join(lines[:keep]) + omitted + "\n".join(lines[-keep:])


def format_timestamp(ts: str | None, fmt: str, tz: tzinfo | None = None) -> str:
    """Format an ISO timestamp, or return "" if there is none to format."""
    try:
        dt = datetime.fromisoformat((ts or "").replace("Z", "+00:00"))
        return dt.astimezone(tz).strftime(fmt)
    except (ValueError, OverflowError):
        return ""


def shorten_chars(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def format_tool_use(content_block: dict, full: bool = False) -> str:
    """Format a tool_use content block as Markdown."""
    name = content_block.get("name", "Unknown")
    inp = content_block.get("input", {})

    lines = [f"**Tool: {name}**"]

    if name == "Bash":
        cmd = inp.get("command", "")
        desc = inp.get("description", "")
        if desc:
            lines.append(f"*{desc}*")
        lines.append(fence(cmd, "bash"))
    elif name == "Read":
        fp = inp.get("file_path", "")
        lines.append(f"Reading `{fp}`")
    elif name == "Write":
        fp = inp.get("file_path", "")
        content = inp.get("content", "")
        lines.append(f"Writing `{fp}`")
        if content:
            preview = content if full else shorten_lines(content, 15)
            lines.append(fence(preview, Path(fp).suffix.lstrip(".")))
    elif name == "Edit":
        fp = inp.get("file_path", "")
        old = inp.get("old_string", "")
        new = inp.get("new_string", "")
        lines.append(f"Editing `{fp}`")
        if old or new:
            diff = [f"- {ol}" for ol in old.split("\n")] if old else []
            diff += [f"+ {nl}" for nl in new.split("\n")] if new else []
            lines.append(fence("\n".join(diff), "diff"))
    elif name == "Grep":
        pattern = inp.get("pattern", "")
        path = inp.get("path", ".")
        lines.append(f"Searching for `{pattern}` in `{path}`")
    elif name == "Glob":
        pattern = inp.get("pattern", "")
        lines.append(f"Finding files matching `{pattern}`")
    elif name in AGENT_TOOLS:
        desc = inp.get("description", "")
        subtype = inp.get("subagent_type", "general-purpose")
        lines.append(f"Spawning **{subtype}** agent: *{desc}*")
        prompt = inp.get("prompt", "")
        if prompt:
            if not full:
                prompt = shorten_chars(prompt, 500)
            lines.append("\n" + "\n".join(f"> {pl}" for pl in prompt.split("\n")))
    elif name in ("WebSearch", "WebFetch"):
        query = inp.get("query", inp.get("url", ""))
        lines.append(f"`{query}`")
    else:
        # Generic: show input as JSON
        if inp:
            text = json.dumps(inp, indent=2, ensure_ascii=False)
            lines.append(fence(text if full else shorten_chars(text, 500), "json"))

    return "\n".join(lines)


def tool_line(block: dict, rec: dict) -> str:
    """One line saying what a tool call did."""
    name = block.get("name", "Tool")
    inp = block.get("input") or {}

    def code(text: object) -> str:
        line = (str(text or "").strip().splitlines() or [""])[0]
        return "`" + shorten_chars(line, 100).replace("`", "'") + "`"

    if name == "AskUserQuestion":
        questions = [q.get("question", "") for q in inp.get("questions") or [] if isinstance(q, dict)]
        return "Asked: " + " / ".join(questions)
    if name == "SendUserFile":
        return "Sent " + ", ".join(code(str(f).split("/")[-1]) for f in inp.get("files") or [])
    if inp.get("description"):
        return f"{str(inp['description']).strip().splitlines()[0]} ({name})"
    if name == "Bash":
        # A leading "cd somewhere &&" says nothing about the action.
        return "Ran " + code(re.sub(r"^\s*cd\s+\S+\s*(?:&&|;)\s*", "", inp.get("command", "")))
    known = {
        "Read": ("Read", "file_path"),
        "Write": ("Wrote", "file_path"),
        "Edit": ("Edited", "file_path"),
        "NotebookEdit": ("Edited", "notebook_path"),
        "Grep": ("Searched for", "pattern"),
        "Glob": ("Looked for files", "pattern"),
        "WebSearch": ("Searched the web for", "query"),
        "WebFetch": ("Opened", "url"),
        "Skill": ("Used skill", "skill"),
    }
    if name in known:
        verb, key = known[name]
        return f"{verb} {code(inp.get(key))}"
    for meta in rec.get("tool_use_meta") or []:
        if isinstance(meta, dict) and meta.get("id") == block.get("id") and meta.get("display_name"):
            return ": ".join(filter(None, (meta.get("server_display_name"), meta["display_name"])))
    mcp = re.match(r"mcp__(.+?)__(.+)", name)
    return f"{mcp[1]}: {mcp[2]}".replace("_", " ") if mcp else name


def user_answers(rec: dict) -> str:
    """What the user answered when Claude asked with a question card."""
    result = rec.get("toolUseResult") or rec.get("tool_use_result")
    answers = result.get("answers") if isinstance(result, dict) else None
    if not isinstance(answers, dict):
        return ""
    return "\n\n".join(f"**{q}**\n{a}" for q, a in answers.items())


def format_tool_result(content_block: dict, full: bool = False) -> str:
    """Format a tool_result content block as Markdown."""
    content = content_block.get("content", "")
    is_error = content_block.get("is_error", False)

    if isinstance(content, list):
        # Content can be a list of text/image blocks
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item["text"])
            elif isinstance(item, dict) and item.get("type") == "image":
                parts.append("*[image]*")
            else:
                parts.append(str(item))
        content = "\n".join(parts)

    if not content:
        return ""

    prefix = "**Error:**\n" if is_error else ""
    if not full:
        content = shorten_lines(content, 25)
    return prefix + fence(content)


def clean_user_text(text: str) -> str:
    """Drop text the harness added to a user message; show slash commands as typed."""
    for tag in ("ide_opened_file", "system-reminder"):
        text = re.sub(rf"<{tag}>.*?</{tag}>", "", text, flags=re.DOTALL)
    command = re.search(r"<command-name>(.*?)</command-name>", text, re.DOTALL)
    if command:
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.DOTALL)
        text = f"{command[1].strip()} {args[1].strip() if args else ''}"
    return text.strip()


def tag_text(text: str, tag: str) -> str:
    match = re.search(rf"<{tag}>(.*?)</{tag}>", text, re.DOTALL)
    return re.sub(r"\x1b\[[0-9;]*m", "", match[1]).strip() if match else ""


def format_local_output(text: str) -> str:
    """Output of a slash command or a `!` command, or "" if there is none."""
    tags = ("local-command-stdout", "local-command-stderr", "bash-stdout", "bash-stderr")
    return "\n".join(filter(None, (tag_text(text, t) for t in tags)))


def as_blocks(content: list | str | None) -> list[dict]:
    """Normalize message content, which may be a plain string, to blocks."""
    if isinstance(content, str):
        content = [content]
    return [
        {"type": "text", "text": b} if isinstance(b, str) else b
        for b in content or []
        if isinstance(b, (str, dict))
    ]


def merge_records(sessions: list[SessionInfo]) -> list[tuple[SessionInfo, dict]]:
    """All records in the order they happened, each message once.

    A branch starts with copies of the original's messages; the original's own
    are preferred. Order within a file is kept even if timestamps disagree.
    """
    keyed = []
    for session in sessions:
        latest = ""
        for rec in read_records(session.path):
            latest = max(latest, rec.get("timestamp") or "")
            keyed.append((latest, session, rec))
    originals = {r["uuid"] for _, _, r in keyed if r.get("uuid") and not r.get("forkedFrom")}
    keyed.sort(key=lambda k: k[0])

    merged = []
    copied: set[str] = set()
    for _, session, rec in keyed:
        if rec.get("forkedFrom") and rec.get("uuid"):
            if rec["uuid"] in originals or rec["uuid"] in copied:
                continue
            copied.add(rec["uuid"])
        merged.append((session, rec))
    return merged


def has_missing_history(records: list[dict]) -> bool:
    """Whether a compaction points back to messages that are not in the logs."""
    uuids = {r.get("uuid") for r in records}
    return any(
        r.get("subtype") == "compact_boundary"
        and r.get("logicalParentUuid")
        and r["logicalParentUuid"] not in uuids
        for r in records
    )


def render_records(
    entries: list[tuple[SessionInfo | None, dict]],
    opts: Options,
    subagents: dict[str, str] | None = None,
    user_heading: str = "## User",
    assistant_heading: str = "## Assistant",
) -> str:
    """Render records as Markdown, with a time-stamped heading for each turn.

    A turn is one user message, or everything Claude did up to the next one.
    A divider marks each point where the window moved to another session.
    `subagents` maps the ID of an agent tool call to that agent's Markdown.
    """
    out: list[str] = []
    speaker = None
    several = len({id(session) for session, _ in entries}) > 1
    shown = None
    list_end = -1  # index in `out` of an open list of tool lines

    def add(who: str, text: str, new_turn: bool = False) -> None:
        nonlocal speaker
        if not text.strip():
            return
        if who != speaker or new_turn:
            heading = user_heading if who == "user" else assistant_heading
            time = format_timestamp(rec.get("timestamp"), "%Y-%m-%d %H:%M:%S %Z", opts.tz)
            out.append(f"{heading} · {time}" if time else heading)
            speaker = who
        out.append(text)

    for session, rec in entries:
        if rec.get("subtype") == "compact_boundary":
            out.append("---\n\n*Context compacted here*")
            speaker = None
            continue
        role = rec.get("type")
        content = (rec.get("message") or {}).get("content")
        attachment = rec.get("attachment")
        if role == "attachment" and isinstance(attachment, dict):
            # Messages sent while Claude was working are stored as attachments.
            if attachment.get("type") != "queued_command":
                continue
            role, content = "user", attachment.get("prompt")
        if role == "system" and rec.get("subtype") == "local_command":
            role, content = "user", rec.get("content")
        # isMeta marks text the harness injected, such as a skill's instructions.
        if role not in ("user", "assistant") or rec.get("isMeta"):
            continue

        if several and session is not shown:
            shown = session
            speaker = None
            title = session.title or "Untitled"
            out.append(f"---\n\n**Session: {title}** (`{session.session_id}`)")

        for index, block in enumerate(as_blocks(content)):
            kind = block.get("type")
            if kind == "text":
                text = block.get("text", "")
                start = text.lstrip()
                if role == "assistant":
                    add("assistant", text.strip())
                elif rec.get("isCompactSummary"):
                    add("assistant", details("Summary of earlier context", text))
                elif start.startswith(("<task-notification", "<agent-message")):
                    if opts.tool_results:
                        add("assistant", details("Background agent or task update", fence(text)))
                elif start.startswith("<bash-input>"):
                    add("user", fence("! " + tag_text(text, "bash-input"), "bash"), index == 0)
                elif start.startswith(("<local-command-std", "<bash-std")):
                    output = format_local_output(text)
                    if output and opts.tool_results:
                        add("user", details("Command output", fence(output)))
                else:
                    add("user", clean_user_text(text), index == 0)
            elif kind in ("image", "document"):
                add(role, f"*[{kind}]*", role == "user" and index == 0)
            elif kind == "tool_use":
                if opts.tool_lines:
                    line = f"- ▸ {tool_line(block, rec)}"
                    if speaker == "assistant" and list_end == len(out) - 1:
                        out[-1] += "\n" + line
                    else:
                        add("assistant", line)
                    list_end = len(out) - 1
                elif opts.tool_calls:
                    add("assistant", format_tool_use(block, opts.full))
                if subagents and block.get("id") in subagents:
                    add("assistant", details("Subagent conversation", subagents[block["id"]]))
            elif kind == "tool_result" and not opts.tool_results:
                add("user", user_answers(rec), True)
            elif kind == "tool_result":
                result = format_tool_result(block, opts.full)
                if result:
                    add("assistant", details("Tool result", result))

    return "\n\n".join(out)


def convert_subagent(jsonl_path: Path, meta: dict, opts: Options) -> str:
    """Convert a subagent session into a Markdown section."""
    body = render_records(
        [(None, rec) for rec in read_records(jsonl_path)],
        opts,
        user_heading="**Prompt:**",
        assistant_heading="**Subagent:**",
    )
    return (
        f"#### Subagent: {meta.get('description') or jsonl_path.stem}\n\n"
        f"*Type: {meta.get('agentType', 'unknown')}*\n\n{body}"
    )


def match_subagents(
    records: list[dict], files: dict[str, dict]
) -> dict[str, str]:
    """Map agent tool call IDs to subagent IDs.

    `files` maps each subagent ID to its metadata. An ID recorded in the log
    decides; a description is used only if no recorded ID settles it.
    """
    calls: dict[str, str] = {}
    matched: dict[str, str] = {}
    for rec in records:
        result = rec.get("toolUseResult")
        agent_id = result.get("agentId") if isinstance(result, dict) else None
        for block in as_blocks((rec.get("message") or {}).get("content")):
            if block.get("type") == "tool_use" and block.get("name") in AGENT_TOOLS:
                calls[block.get("id", "")] = (block.get("input") or {}).get("description", "")
            elif block.get("type") == "tool_result" and agent_id in files:
                matched[block.get("tool_use_id", "")] = agent_id
    for agent_id, meta in files.items():
        if meta.get("toolUseId") in calls:
            matched.setdefault(meta["toolUseId"], agent_id)
    for call_id, description in calls.items():
        if call_id in matched or not description:
            continue
        for agent_id, meta in files.items():
            if agent_id not in matched.values() and meta.get("description") == description:
                matched[call_id] = agent_id
                break
    return matched


def load_subagents(session: SessionInfo) -> dict[str, dict]:
    """A session's subagent IDs and metadata; the metadata file may be missing."""
    files: dict[str, dict] = {}
    if not session.subagent_dir:
        return files
    for path in sorted(session.subagent_dir.glob("agent-*.jsonl")):
        meta = {}
        try:
            meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
        files[path.stem[len("agent-"):]] = meta if isinstance(meta, dict) else {}
    return files


def convert_sessions(sessions: list[SessionInfo], opts: Options) -> str:
    """Convert one session, or all the sessions of one window, to Markdown."""
    entries = merge_records(sessions)
    records = [rec for _, rec in entries]

    titled = [s.title for s in sessions if s.title]
    header = [f"**Session:** `{s.session_id}`  " for s in sessions]
    header += [f"**Project:** `{p}`  " for p in dict.fromkeys(s.display_project for s in sessions)]
    date = format_timestamp(sessions[0].timestamp, "%Y-%m-%d %H:%M %Z", opts.tz)
    if date:
        header.append(f"**Date:** {date}  ")
    parts = [f"# {titled[-1] if titled else 'Untitled Session'}", "\n".join(header)]
    if has_missing_history(records):
        parts.append(f"> **Incomplete:** {MISSING_HISTORY}")
    if len(sessions) == 1:  # several sessions each get their own divider
        parts.append("---")

    by_call: dict[str, str] = {}
    leftover: list[str] = []
    if opts.subagents:
        files: dict[str, dict] = {}
        rendered: dict[str, str] = {}
        for session in sessions:
            for aid, meta in load_subagents(session).items():
                files[aid] = meta
                rendered[aid] = convert_subagent(
                    session.subagent_dir / f"agent-{aid}.jsonl", meta, opts
                )
        matched = match_subagents(records, files)
        by_call = {call: rendered[aid] for call, aid in matched.items()}
        leftover = [md for aid, md in rendered.items() if aid not in matched.values()]

    parts.append(render_records(entries, opts, by_call))
    if leftover:
        parts.append("## Other subagent conversations")
        parts += [details("Subagent conversation", md) for md in leftover]

    return "\n\n".join(parts) + "\n"


def fetched_pages(log: Path, session_id: str) -> list[tuple[dict, dict]]:
    """Pages of a cloud session's server copy that Claude has fetched.

    Claude calls the `list_events` tool; each call and its result end up in the
    log of the session Claude is running in. Large results are saved to a file
    that the log names. Returns (tool input, page) pairs, oldest call first.
    """
    calls: dict[str, dict] = {}
    pages = []
    for rec in read_records(log):
        for block in as_blocks((rec.get("message") or {}).get("content")):
            if block.get("type") == "tool_use":
                inp = block.get("input") or {}
                if (
                    block.get("name", "").endswith("__list_events")
                    and inp.get("session_id") == session_id
                ):
                    calls[block.get("id", "")] = inp
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                text = "\n".join(
                    b.get("text", "") for b in as_blocks(block.get("content"))
                )
                saved = re.search(r"saved to:? (/\S+?\.(?:txt|json))", text[:1000])
                if saved and not text.lstrip().startswith("{"):
                    try:
                        text = Path(saved[1]).read_text(encoding="utf-8")
                    except OSError:
                        continue
                try:
                    # Other sessions' pages are wrapped in a tag.
                    page = json.loads(text[text.index("{"):text.rindex("}") + 1])
                except ValueError:
                    continue
                page = page.get("ccr", page)
                if isinstance(page.get("data"), list):
                    pages.append((calls[block["tool_use_id"]], page))
    return pages


def chain_pages(pages: list[tuple[dict, dict]]) -> tuple[list[dict], str | None]:
    """Join pages from the newest event back to the first, without gaps.

    Returns the events so far in order, and the `before_id` to fetch next: "" if there
    is no first page yet, or None once the beginning has been reached.
    """
    newest = [p for inp, p in pages if not inp.get("before_id") and not inp.get("after_id")]
    older = {inp["before_id"]: p for inp, p in pages if inp.get("before_id")}
    if not newest:
        return [], ""
    page = newest[-1]
    chain = [page]
    cursor = None
    while page.get("has_more"):
        cursor = page.get("first_id")
        if cursor not in older:
            break
        page = older.pop(cursor)
        chain.append(page)
        cursor = None
    return [event for p in reversed(chain) for event in p["data"]], cursor


def event_record(event: dict) -> dict | None:
    """Turn a server event into the shape of a log record."""
    for kind in ("user", "assistant", "system"):
        body = event.get(kind)
        if isinstance(body, dict):
            inner = body.get("internal_anthropic_catchall")
            rec = {**body, **(inner if isinstance(inner, dict) else {}), "type": kind}
            rec["timestamp"] = rec.get("timestamp") or event.get("created_at")
            message = rec.get("message")
            if not isinstance(message, dict):  # a status event, not a message
                message = rec["message"] = {}
            first = next(iter(as_blocks(message.get("content"))), {})
            if kind == "user" and first.get("text", "").startswith(COMPACT_SUMMARY_START):
                rec["isCompactSummary"] = True
            elif rec.get("isSynthetic") and first.get("type") == "text":
                rec["isMeta"] = True
            return rec
    return None


def convert_events(session: SessionInfo, events: list[dict], opts: Options) -> str:
    """Convert a cloud session's server copy to Markdown."""
    main: list[dict] = []
    nested: dict[str, list[dict]] = {}
    seen: set[str] = set()
    for event in events:
        rec = event_record(event)
        if not rec or (rec.get("uuid") and rec["uuid"] in seen):
            continue
        seen.add(rec.get("uuid") or "")
        # A subagent's messages name the tool call that started it.
        parent = rec.get("parent_tool_use_id")
        (nested.setdefault(parent, []) if parent else main).append(rec)

    by_call = {}
    if opts.subagents:
        for call, recs in nested.items():
            by_call[call] = render_records(
                [(None, r) for r in recs],
                opts,
                user_heading="**Prompt:**",
                assistant_heading="**Subagent:**",
            )
    session.timestamp = next((r["timestamp"] for r in main if r.get("timestamp")), None)
    date = format_timestamp(session.timestamp, "%Y-%m-%d %H:%M %Z", opts.tz)
    return "\n\n".join(
        [
            f"# {session.title or 'Untitled Session'}",
            f"**Session:** `{session.session_id}`  \n**Date:** {date}  ",
            "---",
            render_records([(None, r) for r in main], opts, by_call),
        ]
    ) + "\n"


def output_filename(session: SessionInfo, tz: tzinfo | None = None) -> str:
    """A portable filename, unique per session."""
    title = re.sub(r"[^\w.-]+", "-", session.title or "untitled")[:50].strip("-.")
    date = format_timestamp(session.timestamp, "%Y-%m-%d", tz)
    sid = session.session_id
    short_id = sid[-8:] if sid.startswith("session_") else sid[:8]
    return "-".join(p for p in (date, title or "untitled", short_id) if p) + ".md"


def list_sessions(sessions: list[SessionInfo], out: TextIO = sys.stdout) -> None:
    """Print a table of discovered sessions."""
    if not sessions:
        print("No sessions found.", file=out)
        return

    print(f"{'#':<4} {'Date':<20} {'ID':<12} {'Title':<50} {'Project'}", file=out)
    print("-" * 120, file=out)
    for i, s in enumerate(sessions, 1):
        ts = format_timestamp(s.timestamp, "%Y-%m-%d %H:%M")
        title = (s.title or "Untitled")[:50]
        sid = s.session_id[:10] + ".."
        proj = s.display_project
        # Shorten project path
        parts = proj.split("/")
        if len(parts) > 3:
            proj = "/".join(parts[-3:])
        print(f"{i:<4} {ts:<20} {sid:<12} {title:<50} {proj}", file=out)


def find_session(sessions: list[SessionInfo], query: str) -> SessionInfo | None:
    """Find a session by UUID prefix or index."""
    # Try as index
    try:
        idx = int(query) - 1
        if 0 <= idx < len(sessions):
            return sessions[idx]
    except ValueError:
        pass

    # Try as UUID prefix
    for s in sessions:
        if s.session_id.startswith(query):
            return s

    # Try title substring
    for s in sessions:
        if s.title and query.lower() in s.title.lower():
            return s

    return None


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert Claude Code chat sessions to Markdown",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "session",
        nargs="?",
        help="Session UUID (prefix), index number from --list, or title substring",
    )
    parser.add_argument("--list", "-l", action="store_true", help="List all sessions")
    parser.add_argument("--latest", action="store_true", help="Convert the most recent session")
    parser.add_argument(
        "--current",
        action="store_true",
        help="Convert the Claude Code window this command is run from, including "
        "earlier sessions left with /clear, /resume or /branch",
    )
    parser.add_argument(
        "--server-copy",
        metavar="SESSION_ID",
        help="Convert a cloud session from pages Claude fetched with its list_events "
        "tool; says which page to fetch next until it has them all",
    )
    parser.add_argument("--title", help="With --server-copy: the session's title")
    parser.add_argument(
        "--session-only",
        action="store_true",
        help="With --current: only the current session, not the whole window",
    )
    parser.add_argument("--all", action="store_true", help="Convert all sessions")
    parser.add_argument("--project", "-p", help="Filter by project path substring")
    parser.add_argument("--output", "-o", help="Output file path (default: stdout)")
    parser.add_argument(
        "--no-subagents", action="store_true", help="Exclude subagent conversations"
    )
    parser.add_argument(
        "--no-tool-results", action="store_true", help="Exclude tool results"
    )
    parser.add_argument(
        "--messages-only",
        action="store_true",
        help="Only user and assistant text: no tool calls, results or subagents",
    )
    parser.add_argument(
        "--tool-lines",
        action="store_true",
        help="Messages, plus one line per tool call saying what it did; no details, "
        "results or subagents",
    )
    parser.add_argument(
        "--full", action="store_true", help="Don't shorten long tool input or output"
    )
    parser.add_argument(
        "--output-dir", "-d", help="Output directory; files are named automatically"
    )

    parser.add_argument(
        "--timezone",
        help="Show times in this zone, e.g. Europe/Copenhagen (default: this machine's)",
    )

    args = parser.parse_args()
    tz = None
    if args.timezone:
        try:
            tz = ZoneInfo(args.timezone)
        except (KeyError, ValueError, OSError):
            parser.error(f"unknown timezone: {args.timezone}")
    sessions = [] if args.current or args.server_copy else discover_sessions()

    if args.project:
        query = args.project.lower()
        sessions = [
            s
            for s in sessions
            if query in s.display_project.lower() or query in s.project_path.lower()
        ]

    if args.list:
        list_sessions(sessions)
        return

    if not args.session and not (args.latest or args.all or args.current or args.server_copy):
        parser.print_help()
        print("\nUse --list to see available sessions.", file=sys.stderr)
        sys.exit(1)

    opts = Options(
        subagents=not (args.no_subagents or args.messages_only or args.tool_lines),
        tool_calls=not args.messages_only,
        tool_results=not (args.no_tool_results or args.messages_only or args.tool_lines),
        tool_lines=args.tool_lines and not args.messages_only,
        full=args.full,
        tz=tz,
    )

    def write(path: Path, chosen: list[SessionInfo]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(convert_sessions(chosen, opts), encoding="utf-8")
        print(f"Wrote {path}", file=sys.stderr)

    if args.all:
        for s in sessions:
            write(Path(args.output_dir or ".") / output_filename(s, opts.tz), [s])
        return

    if args.current or args.server_copy:
        session = current_session()
        if not session:
            print(
                "Current session not found: CLAUDE_CODE_SESSION_ID is unset or has no "
                f"log under {PROJECTS_DIR}.",
                file=sys.stderr,
            )
            sys.exit(1)
        if args.server_copy:
            events, cursor = chain_pages(fetched_pages(session.path, args.server_copy))
            if cursor is not None:
                if events:
                    print(f"Have everything back to {events[0].get('created_at')}")
                print(f"Fetch next: before_id={cursor}" if cursor else "Fetch the first page")
                sys.exit(3)
            copy = SessionInfo(Path(), args.server_copy, "", title=args.title)
            text = convert_events(copy, events, opts)
            if args.output or args.output_dir:
                name = output_filename(copy, opts.tz)
                path = Path(args.output) if args.output else Path(args.output_dir) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                print(f"First message: {copy.timestamp}\nWrote {path}", file=sys.stderr)
            else:
                print(text)
            return
        chosen = [session] if args.session_only else window_sessions(session)
        print(f"Sessions included: {len(chosen)}", file=sys.stderr)
        for s in chosen:
            date = format_timestamp(s.timestamp, "%Y-%m-%d %H:%M", opts.tz)
            print(f"  {s.session_id[:8]}  {date}  {s.title or 'Untitled'}", file=sys.stderr)
        print(f"Log starts: {chosen[0].timestamp}", file=sys.stderr)
        if has_missing_history([rec for _, rec in merge_records(chosen)]):
            print(f"Warning: {MISSING_HISTORY}", file=sys.stderr)
    elif args.latest:
        if not sessions:
            print("No sessions found.", file=sys.stderr)
            sys.exit(1)
        session = sessions[0]
    else:
        session = find_session(sessions, args.session)
        if not session:
            print(f"Session not found: {args.session}", file=sys.stderr)
            print("Use --list to see available sessions.", file=sys.stderr)
            sys.exit(1)

    if not args.current:
        chosen = [session]
    if args.output:
        write(Path(args.output), chosen)
    elif args.output_dir:
        write(Path(args.output_dir) / output_filename(session, opts.tz), chosen)
    else:
        print(convert_sessions(chosen, opts))


if __name__ == "__main__":
    main()
