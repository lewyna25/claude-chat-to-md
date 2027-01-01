# claude-chat-to-md

Convert [Claude Code](https://docs.anthropic.com/en/docs/claude-code) chat sessions to clean, readable Markdown — including subagent conversations.

Claude Code persists full chat history as JSONL files under `~/.claude/projects/`. This tool reads those files and produces well-formatted Markdown with proper headings, code blocks, and collapsible sections for tool results and subagent conversations.

## Claude Code skill

`plugin/export-chat` is a Claude Code plugin with one skill. In any session, type `/export-chat` or ask "download this conversation as Markdown" to get the window's complete history, untruncated, as a file. That includes messages from before compactions and earlier sessions in the same window (after `/clear`, `/resume` or `/branch`), merged in the order they happened.

In cloud sessions, the machine's log can lack the beginning of a long conversation. The skill checks for that and then builds the file from claude.ai's own copy, the one the browser shows. It can also export your other cloud sessions that way, by title or link. Add "messages and tool headers" for one line per tool call instead of its details, or "messages only" to leave tool calls out.

To install it for one machine, copy the skill folder:

```bash
mkdir -p ~/.claude/skills
cp -r plugin/export-chat/skills/export-chat ~/.claude/skills/
```

The skill runs the same script as the command-line tool below.

## Chrome script for long cloud sessions

`browser/export-chat.js` saves a cloud session from the browser, without using Claude. It includes every message, and one line per tool call. Open the session at `claude.ai/code/session_...` in Chrome, press F12, paste the whole file into the Console and press Enter. It only reads, using your own sign-in, and the file is built in your browser. It relies on how claude.ai loads history, which is undocumented and can change.

Anthropic's [consumer terms](https://www.anthropic.com/legal/consumer-terms) restrict automated access to claude.ai and have no stated exception for saving your own conversations, so consider the skill or the official data export first.

## Install the command-line tool

```bash
pipx install claude-chat-to-md
```

Or with pip:

```bash
pip install claude-chat-to-md
```

Or run directly from source:

```bash
git clone https://github.com/luckynick/claude-chat-to-md.git
cd claude-chat-to-md
pip install -e .
```

## Usage

### List sessions

```bash
claude-chat-to-md --list
```

```
#    Date                 ID           Title                                              Project
------------------------------------------------------------------------------------------------------------------------
1    2025-10-15 14:30     a1b2c3d4..   Refactor auth middleware                            dev/myapp
2    2025-10-14 09:15     e5f6a7b8..   Add user settings page                              dev/myapp
3    2025-10-13 16:45     c9d0e1f2..   Debug CI pipeline                                   dev/infra
```

### Convert a session

```bash
# By index (from --list)
claude-chat-to-md 1 -o chat.md

# By UUID prefix
claude-chat-to-md a1b2c3 -o chat.md

# By title substring
claude-chat-to-md "auth middleware" -o chat.md

# Most recent session
claude-chat-to-md --latest -o chat.md
```

### Filter by project

```bash
claude-chat-to-md --list --project myapp
claude-chat-to-md --latest --project myapp -o chat.md
```

### Export all sessions

```bash
claude-chat-to-md --all --output-dir ./exports/
```

### Options

| Flag | Description |
|---|---|
| `--list`, `-l` | List all available sessions |
| `--latest` | Convert the most recent session |
| `--current` | Convert the whole Claude Code window the command is run from |
| `--server-copy ID` | Used by the skill: convert a cloud session from pages Claude fetched |
| `--session-only` | With `--current`: only the current session |
| `--all` | Convert all sessions |
| `--project`, `-p` | Filter sessions by project path substring |
| `--output`, `-o` | Output file (default: stdout) |
| `--output-dir`, `-d` | Output directory; files are named automatically |
| `--no-subagents` | Exclude subagent conversations |
| `--no-tool-results` | Exclude tool call results |
| `--tool-lines` | Messages, plus one line per tool call saying what it did |
| `--messages-only` | Only user and assistant text |
| `--timezone` | Show times in this zone, e.g. `Europe/Copenhagen` (default: the machine's) |
| `--full` | Don't shorten long tool input or output |

## Output format

- **Times** → every turn's heading, e.g. `## User · 2026-01-01 10:00:00 UTC`
- **User messages** → `## User` sections
- **Assistant messages** → `## Assistant` sections with text and tool calls
- **Tool results** → collapsible `<details>` blocks
- **Subagent conversations** → collapsible `<details>` blocks with full prompt/response
- **Code** → fenced code blocks with language hints
- **Diffs** → displayed as unified diff format
- System tags (`<ide_opened_file>`, `<system-reminder>`) are stripped

## How it works

Claude Code stores sessions at:

```
~/.claude/projects/<encoded-project-path>/<session-uuid>.jsonl
```

Each line is a JSON object: `user` messages, `assistant` messages (with tool_use blocks), `tool_result` responses, and metadata. Subagent conversations live in a `subagents/` subdirectory alongside the main session.

## Requirements

Python 3.10+ — no external dependencies.
