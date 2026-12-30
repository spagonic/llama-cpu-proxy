"""Unit tests for llama-cpu-proxy agentic loop, compaction, and safe tools."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from llama_cpu_proxy.agent import (
    _SafeRedirectHandler,
    compact_messages,
    execute_tool,
    parse_tool_call,
    safe_calc,
    strip_html_text,
    validate_loopback_url,
    validate_public_url,
)


class AgentTests(unittest.TestCase):
    def test_safe_calc(self) -> None:
        self.assertEqual(safe_calc("2 * (3 + 4)"), "14")
        self.assertEqual(safe_calc("-5 + 2.5"), "-2.5")
        with self.assertRaises(ValueError):
            safe_calc("__import__('os').system('id')")
        with self.assertRaises(ValueError):
            safe_calc("2 ** 1000")

    def test_parse_tool_call(self) -> None:
        reply = 'Checking...\n```tool\n{"name": "calc", "args": {"expr": "6*7"}}\n```'
        self.assertEqual(parse_tool_call(reply), ("calc", {"expr": "6*7"}))
        self.assertIsNone(parse_tool_call("Just a final answer."))

    def test_execute_tool_sandbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "note.txt").write_text("alpha\nbeta needle\ngamma\n", encoding="utf-8")
            self.assertIn("note.txt", execute_tool(root, "list_files", {"path": "."}))
            self.assertIn("beta needle", execute_tool(root, "read_file", {"path": "note.txt"}))
            self.assertIn("note.txt:2", execute_tool(root, "search_text", {"query": "needle"}))
            self.assertTrue(execute_tool(root, "read_file", {"path": "../etc/passwd"}).startswith("ERROR:"))

    def test_compact_messages_keeps_head_and_tail(self) -> None:
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "task"},
            {"role": "assistant", "content": "a" * 500},
            {"role": "user", "content": "b" * 500},
            {"role": "assistant", "content": "latest"},
            {"role": "user", "content": "follow-up"},
        ]
        out = compact_messages(msgs, max_chars=400)
        self.assertEqual(out[0]["content"], "sys")
        self.assertEqual(out[-1]["content"], "follow-up")
        self.assertIn("[compacted]", out[2]["content"])

    def test_validate_loopback_url(self) -> None:
        self.assertEqual(
            validate_loopback_url("http://127.0.0.1:8080/v1/chat/completions"),
            "http://127.0.0.1:8080/v1/chat/completions",
        )
        with self.assertRaises(ValueError):
            validate_loopback_url("http://example.com/v1/chat/completions")

    def test_web_helpers_and_ssrf_guard(self) -> None:
        self.assertEqual(strip_html_text("<html><script>x()</script><p>Hello &amp; <b>world</b></p></html>"), "Hello & world")
        for bad in ("file:///etc/passwd", "http://127.0.0.1:8000/", "http://169.254.169.254/latest/meta-data/", "http://10.0.0.1/"):
            with self.assertRaises(ValueError):
                validate_public_url(bad)

        handler = _SafeRedirectHandler(max_redirects=2)
        with self.assertRaises(ValueError):
            handler.redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1:8001/props")


if __name__ == "__main__":
    unittest.main()
