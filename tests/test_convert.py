"""Run with: python -m unittest discover tests"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).parents[1]
    / "plugin/export-chat/skills/export-chat/scripts/claude_chat_to_md.py"
)
TS = "2026-01-01T10:00:00Z"


def user(content, **extra):
    return {"type": "user", "timestamp": TS, "cwd": "/work/my-app.x",
            "message": {"content": content}, **extra}


def assistant(*blocks):
    return {"type": "assistant", "timestamp": TS, "message": {"content": list(blocks)}}


def text(t):
    return {"type": "text", "text": t}


def tool(name, id="t", **inp):
    return {"type": "tool_use", "id": id, "name": name, "input": inp}


def result(content, id="t", **extra):
    return user([{"type": "tool_result", "tool_use_id": id, "content": content}], **extra)


class ConvertTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.project = self.tmp / "projects/-work-my-app-x"

    def log(self, name, *records):
        path = self.project / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [r if isinstance(r, str) else json.dumps(r, ensure_ascii=False) for r in records]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def run_cli(self, *args, code=0, **env):
        env = {**os.environ, "CLAUDE_CONFIG_DIR": str(self.tmp),
               "CLAUDE_CODE_SESSION_ID": "s1", "PYTHONIOENCODING": "utf-8", "TZ": "UTC", **env}
        p = subprocess.run([sys.executable, str(SCRIPT), *args], env=env,
                           capture_output=True, encoding="utf-8")
        self.assertEqual(p.returncode, code, p.stderr)
        return p.stdout

    def test_current_picks_exact_session(self):
        self.log("s1", user("mine"))
        self.log("s2", user("other", timestamp="2027-01-01T00:00:00Z"))
        out = self.run_cli("--current")
        self.assertIn("mine", out)
        self.assertNotIn("other", out)
        self.run_cli("--current", code=1, CLAUDE_CODE_SESSION_ID="nope")

    def test_full_keeps_everything(self):
        long = "\n".join(f"line{i}" for i in range(200))
        self.log("s1", assistant(tool("Write", file_path="a.py", content=long),
                                 tool("Other", x="y" * 900 + "END")), result(long))
        self.assertIn("lines omitted", self.run_cli("--current"))
        out = self.run_cli("--current", "--full")
        self.assertEqual(out.count("line100\n"), 2)
        self.assertIn("END", out)
        self.assertNotIn("omitted", out)

    def test_fence_outgrows_content(self):
        self.log("s1", result("a\n```py\nx\n```\nb"))
        self.assertIn("````\na\n```py\nx\n```\nb\n````", self.run_cli("--current"))

    def test_harness_text_and_queued_messages(self):
        self.log("s1", user("hi <system-reminder>HIDDEN</system-reminder>"),
                 user("SKILL BODY", isMeta=True),
                 user("<command-name>/foo</command-name><command-args>bar</command-args>"),
                 assistant(text("use <system-reminder>x</system-reminder>")),
                 {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "wait"}},
                 user([{"type": "image", "source": {}}]))
        out = self.run_cli("--current")
        for gone in ("HIDDEN", "SKILL BODY"):
            self.assertNotIn(gone, out)
        for kept in ("/foo bar", "use <system-reminder>x", "wait", "*[image]*"):
            self.assertIn(kept, out)

    def test_one_heading_per_turn(self):
        self.log("s1", user("q"), assistant(text("a")), assistant(tool("Bash", command="ls")),
                 result("r"), assistant(text("b")))
        self.assertEqual(self.run_cli("--current").count("## Assistant"), 1)

    def test_turns_are_timestamped(self):
        self.log("s1", user("q1"), user("q2", timestamp="2026-01-01T23:30:05.123Z"),
                 assistant(text("a")), user("q3", timestamp=None))
        out = self.run_cli("--current")
        self.assertIn("## User · 2026-01-01 10:00:00 UTC\n\nq1", out)
        self.assertIn("## User · 2026-01-01 23:30:05 UTC\n\nq2", out)
        self.assertIn("## Assistant · 2026-01-01 10:00:00 UTC\n\na", out)
        self.assertIn("## User\n\nq3", out)
        out = self.run_cli("--current", "--timezone", "Europe/Copenhagen")
        self.assertIn("## User · 2026-01-02 00:30:05 CET\n\nq2", out)
        self.run_cli("--current", "--timezone", "Nope/Nope", code=2)

    def test_messages_only(self):
        self.log("s1", user("q"), assistant(text("a"), tool("Bash", command="CMD")), result("RES"))
        out = self.run_cli("--current", "--messages-only")
        self.assertIn("a", out)
        self.assertNotIn("CMD", out)
        self.assertNotIn("RES", out)

    def test_tool_lines(self):
        self.log("s1", user("q"), assistant(text("a")),
                 assistant(tool("Bash", "t1", command="cd /x && ls\nSECRET")), result("RES", "t1"),
                 assistant(tool("Edit", "t2", file_path="n.md", old_string="OLD")), result("RES", "t2"),
                 assistant(tool("Bash", "t3", command="SECRET", description="Check it")),
                 assistant(tool("AskUserQuestion", "t4", questions=[{"question": "Which?"}])),
                 result("RES", "t4", toolUseResult={"answers": {"Which?": "That one"}}),
                 assistant(tool("mcp__my_app__do_it", "t5"), text("b")))
        out = self.run_cli("--current", "--tool-lines")
        self.assertIn("a\n\n- ▸ Ran `ls`\n- ▸ Edited `n.md`\n- ▸ Check it (Bash)\n- ▸ Asked: Which?\n\n## User", out)
        self.assertIn("**Which?**\nThat one", out)
        self.assertIn("- ▸ my app: do it\n\nb", out)
        for gone in ("SECRET", "RES", "OLD"):
            self.assertNotIn(gone, out)

    def test_subagents_matched_once_and_never_dropped(self):
        self.log("s1",
                 assistant(tool("Agent", "t1", description="Same")),
                 assistant(tool("Agent", "t2", description="Same")),
                 result("done", "t1", toolUseResult={"agentId": "b"}),
                 result("done", "t2", toolUseResult={"agentId": "a"}))
        for name in "abc":
            path = self.log(f"s1/subagents/agent-{name}", user(f"BODY-{name}"), result("SUBRESULT"))
            if name != "c":
                path.with_suffix(".meta.json").write_text('{"description": "Same"}')
        out = self.run_cli("--current")
        for name in "abc":
            self.assertEqual(out.count(f"BODY-{name}"), 1)
        self.assertLess(out.index("BODY-b"), out.index("BODY-a"))
        self.assertLess(out.index("Other subagent"), out.index("BODY-c"))
        self.assertNotIn("SUBRESULT", self.run_cli("--current", "--no-tool-results"))

    def test_window_spans_clear_branch_and_compaction(self):
        def at(minute, rec, **extra):
            return {**rec, "timestamp": f"2026-01-01T10:{minute:02}:00Z",
                    "uuid": f"u{minute}", **extra}

        # Window started as s0: compacted, cleared to s1, branched to s2, back to s1.
        self.log("s0", at(1, user("ONE")), at(2, assistant(text("TWO")), session_id="s0"),
                 at(3, {"type": "system", "subtype": "compact_boundary"}, logicalParentUuid="u2"),
                 at(4, user("SUMMARY"), isCompactSummary=True))
        self.log("s1", at(5, user("THREE")), at(6, assistant(text("FOUR")), session_id="s0"),
                 at(9, user("SEVEN")))
        fork = {"forkedFrom": {"sessionId": "s1"}}
        self.log("s2", at(5, user("THREE"), **fork),
                 at(6, assistant(text("FOUR")), session_id="s0", **fork),
                 at(7, user("FIVE")), at(8, assistant(text("SIX")), session_id="s0"))
        # Another window: a fork made elsewhere, and an unrelated session.
        self.log("x1", at(6, assistant(text("FOUR")), session_id="s0", **fork),
                 at(10, assistant(text("ELSEWHERE")), session_id="x1"))
        self.log("x2", at(11, assistant(text("UNRELATED")), session_id="x2"))

        out = self.run_cli("--current")
        words = ["ONE", "TWO", "compacted here", "SUMMARY", "THREE", "FOUR", "FIVE", "SIX", "SEVEN"]
        positions = [out.index(w) for w in words]
        self.assertEqual(positions, sorted(positions))
        for w in words:
            self.assertEqual(out.count(w), 1, w)
        self.assertNotIn("ELSEWHERE", out)
        self.assertNotIn("UNRELATED", out)
        self.assertNotIn("Incomplete", out)
        self.assertNotIn("ONE", self.run_cli("--current", "--session-only"))

    def test_cloud_sessions_linked_by_url(self):
        def link(url):
            return {"type": "attachment", "attachment": {"type": "remote_session_change", "url": url}}
        self.log("s0", user("EARLIER"), link("https://x/1"))
        self.log("s1", user("NOW"), link("https://x/1"))
        self.log("s2", user("OTHER"), link("https://x/2"))
        self.log("s3", user("LOCAL"), link(None))
        out = self.run_cli("--current")
        self.assertIn("EARLIER", out)
        self.assertNotIn("OTHER", out)
        self.assertNotIn("LOCAL", out)

    def test_server_copy(self):
        def ev(n, kind, content, **extra):
            return {"created_at": f"2026-01-01T10:0{n}:00Z", kind: {
                "uuid": f"e{n}", "internal_anthropic_catchall": {"message": {"content": content}, **extra}}}

        def call(i, **inp):
            return assistant(tool("mcp__x__list_events", f"c{i}", session_id="session_abcdefgh1", **inp))

        new = {"ccr": {"has_more": True, "first_id": "e3", "data": [
            ev(3, "assistant", [tool("Agent", "a1", description="d")]),
            ev(4, "user", "SUBPROMPT", parent_tool_use_id="a1"),
            ev(5, "user", [text("INJECTED")], isSynthetic=True),
            ev(6, "user", "LAST")]}}
        old = {"ccr": {"has_more": False, "first_id": "e1", "data": [
            ev(1, "user", "FIRST"), 
            {"system": {"uuid": "e0", "internal_anthropic_catchall": {"message": "status"}}},
            ev(2, "assistant", [text("SECOND")])]}}
        saved = self.tmp / "page.txt"
        saved.write_text('<other-session nonce="1">\n' + json.dumps(old) + "\n</other-session>")
        args = ("--current", "--server-copy", "session_abcdefgh1")
        self.log("s1", user("go"))
        self.assertIn("Fetch the first page", self.run_cli(*args, code=3))
        self.log("s1", call(1), result(json.dumps(new), "c1"))
        self.assertIn("before_id=e3", self.run_cli(*args, code=3))
        self.log("s1", call(1), result([text(json.dumps(new))], "c1"), call(2, before_id="e3"),
                 result(f"<persisted-output>\nFull output saved to: {saved}\n", "c2"))
        out = self.run_cli(*args, "--title", "T")
        positions = [out.index(w) for w in ("# T", "FIRST", "SECOND", "SUBPROMPT", "LAST")]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("## User · 2026-01-01 10:01:00 UTC\n\nFIRST", out)
        self.assertNotIn("INJECTED", out)
        self.assertNotIn("SUBPROMPT", self.run_cli(*args, "--messages-only"))

    def test_missing_history_is_flagged(self):
        self.log("s1", {"type": "system", "subtype": "compact_boundary", "logicalParentUuid": "gone"},
                 user("later"))
        self.assertIn("Incomplete", self.run_cli("--current"))

    def test_all_writes_one_file_per_session(self):
        for sid in ("s1", "s2"):
            self.log(sid, "{bad", {"type": "ai-title", "aiTitle": "a:b/c"}, user("é✓"))
        out = self.tmp / "out"
        self.run_cli("--all", "-d", str(out), LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         ["2026-01-01-a-b-c-s1.md", "2026-01-01-a-b-c-s2.md"])
        self.assertIn("é✓", (out / "2026-01-01-a-b-c-s1.md").read_text(encoding="utf-8"))

    def test_project_filter_uses_real_path(self):
        self.log("s1", user("q"))
        self.assertIn("work/my-app.x", self.run_cli("--list", "--project", "work/my-app.x"))


if __name__ == "__main__":
    unittest.main()
