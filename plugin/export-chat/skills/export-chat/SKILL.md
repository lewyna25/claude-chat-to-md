---
name: export-chat
description: Export the full history of the current Claude Code window, across compactions and /clear, to a Markdown file the user can download. Use when the user asks to export, download, save or archive this chat, conversation, session or transcript as Markdown or a file.
argument-hint: "[messages only | no tool results]"
allowed-tools: Bash(python3 *claude_chat_to_md.py *)
---

# Export this conversation

Convert the session logs with the bundled script. Never write the transcript
from memory: earlier turns may have been compacted out of your context, but
they are still in the logs. A window can also span several sessions
(`/clear`, `/resume` and `/branch` each switch to another log); the script finds
and merges them.

1. Pick the output directory:
   - If you have the `SendUserFile` tool, use your scratchpad directory (or a
     new `mktemp -d` directory). Don't write into the repository.
   - Otherwise use `~/Downloads` if it exists, else the current directory.

2. Run:

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/scripts/claude_chat_to_md.py" --current --full --output-dir "<directory>"
   ```

   Each turn is stamped with its time in the machine's timezone, which in a
   cloud session is UTC. If you know the user's timezone, add
   `--timezone <IANA name>`, such as `Europe/Copenhagen`. Don't guess it.

   The default is everything: messages, tool calls, tool results and subagent
   conversations, untruncated. Only if the user asked for less, add:
   - `--messages-only`: just what the user and Claude wrote
   - `--no-tool-results`: keep tool calls, leave out their output
   - `--no-subagents`: leave out subagent conversations
   - `--session-only`: just the current session, not earlier ones in the window

   The script lists the sessions it included and prints `Wrote <path>`. If it fails, report the error; do not
   substitute another session or a reconstructed transcript.

3. Deliver it. With `SendUserFile`, send that path with `display: "attach"` and
   `status: "normal"`. Otherwise give the user the full path.

4. Reply in a line or two, saying how many sessions are included if more than
   one, and passing on any `Warning:` about missing history. Unless it was messages only, mention that tool
   output is included, so they should check it for secrets before sharing.
   Don't read the file back or summarise the conversation.
