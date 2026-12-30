"""Unit tests for llama-cpu-proxy MCP & context optimization proxy."""

from __future__ import annotations

import unittest

from llama_cpu_proxy.proxy import (
    CAVEMAN_SYSTEM_PROMPT,
    MAX_REQUEST_BYTES,
    compact_history,
    compact_tool_messages,
    compact_tools,
    inject_caveman_prompt,
    optimize_chat_payload,
    parse_content_length,
    select_relevant_tools,
    should_include_tools,
)


class ProxyTests(unittest.TestCase):
    def test_parse_content_length_bounds(self) -> None:
        self.assertEqual(parse_content_length(None), 0)
        self.assertEqual(parse_content_length(""), 0)
        self.assertEqual(parse_content_length("1024"), 1024)
        self.assertGreater(MAX_REQUEST_BYTES, 1024)
        with self.assertRaises(ValueError):
            parse_content_length("-5")
        with self.assertRaises(ValueError):
            parse_content_length("abc")

    def test_lazy_mcp_tool_pruning(self) -> None:
        tools = [
            {
                "type": "function",
                "function": {"name": "mcp_search", "description": "x" * 2000, "parameters": {}},
            }
        ]
        payload = {
            "messages": [{"role": "user", "content": "Spiega cos'è un microservizio"}],
            "tools": tools,
            "tool_choice": "auto",
        }
        out, changed, meta = optimize_chat_payload(payload, prune_tools=True)
        self.assertTrue(changed)
        self.assertNotIn("tools", out)
        self.assertNotIn("tool_choice", out)
        self.assertEqual((meta["tools_in"], meta["tools_kept"], meta["reason"]), (1, 0, "pruned_lazy"))

        self.assertEqual(should_include_tools([{"role": "user", "content": "verifica cosa dice spagoni.it"}], tools), (True, "domain"))
        self.assertEqual(should_include_tools([{"role": "user", "content": "cerca ultime notizie"}], tools), (True, "intent_keyword"))
        self.assertEqual(should_include_tools([{"role": "tool", "content": "result"}], tools), (True, "active_tool_loop"))
        self.assertEqual(should_include_tools([{"role": "user", "content": "usa mcp_search"}], tools), (True, "tool_name"))

    def test_schema_minification_and_max_tokens_cap(self) -> None:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "mcp_search",
                    "description": "Search via MCP   with   extra whitespace " + ("z" * 300),
                    "parameters": {
                        "$schema": "http://json-schema.org/draft-07/schema#",
                        "title": "SearchArgs",
                        "type": "object",
                        "properties": {
                            "query": {
                                "title": "Query",
                                "type": "string",
                                "description": "Query string " + ("y" * 200),
                                "examples": ["claude latest"],
                            }
                        },
                        "required": ["query"],
                    },
                },
            }
        ]
        minified = compact_tools(tools)
        params = minified[0]["function"]["parameters"]
        self.assertNotIn("$schema", params)
        self.assertNotIn("title", params)
        self.assertNotIn("examples", params["properties"]["query"])
        self.assertEqual(params["required"], ["query"])
        self.assertLessEqual(len(minified[0]["function"]["description"]), 180)
        self.assertLessEqual(len(params["properties"]["query"]["description"]), 96)

        payload = {
            "messages": [{"role": "user", "content": "cerca online ultima versione di claude"}],
            "tools": tools,
            "max_tokens": -1,
        }
        out, changed, meta = optimize_chat_payload(payload, prune_tools=True, max_tokens_cap=1024)
        self.assertTrue(changed)
        self.assertEqual(meta["tools_kept"], 1)
        self.assertTrue(meta["capped_tokens"])
        self.assertEqual(out["max_tokens"], 1024)

    def test_compact_tool_messages_old_vs_active(self) -> None:
        msgs = [
            {"role": "user", "content": "turn 1"},
            {"role": "tool", "content": "A" * 3000},
            {"role": "assistant", "content": "ans 1"},
            {"role": "user", "content": "turn 2"},
            {"role": "tool", "content": "B" * 2500},
        ]
        compacted, saved = compact_tool_messages(msgs, max_active_chars=4000, max_old_chars=500)
        self.assertGreater(saved, 2000)
        self.assertIn("[old tool output compacted]", compacted[1]["content"])
        self.assertEqual(compacted[4]["content"], "B" * 2500)

    def test_history_windowing_and_per_tool_selection(self) -> None:
        # 21-message conversation -> windowed cleanly at user boundary to <= 8 messages
        msgs = [{"role": "system", "content": "sys"}]
        for i in range(10):
            msgs.append({"role": "user", "content": f"domanda vecchia {i} " + ("x" * 400)})
            msgs.append({"role": "assistant", "content": f"risposta vecchia {i} " + ("y" * 400)})
        msgs.append({"role": "user", "content": "adesso con gli mcp puoi fare le ricerche online?"})
        self.assertEqual(len(msgs), 22)

        windowed, dropped = compact_history(msgs, max_messages=8, max_chars=4500)
        self.assertGreater(dropped, 10)
        self.assertEqual(windowed[0]["role"], "system")
        self.assertEqual(windowed[1]["role"], "user")
        self.assertEqual(windowed[-1]["content"], "adesso con gli mcp puoi fare le ricerche online?")
        self.assertLessEqual(len(windowed), 9)

        # C3 recall: key fact from turn 1 is recovered even after windowing
        recall_msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "Nota: il codice progetto Orion è ALPHA-742"},
            {"role": "assistant", "content": "Ricevuto ALPHA-742"},
        ]
        for i in range(8):
            recall_msgs.append({"role": "user", "content": f"Argomento filler {i} su TCP e Docker"})
            recall_msgs.append({"role": "assistant", "content": f"Risposta filler {i} su container e rete"})
        recall_msgs.append({"role": "user", "content": "Qual è il codice del progetto Orion?"})
        recalled_out, recalled_dropped = compact_history(recall_msgs, max_messages=8, max_chars=4500, recall_top_k=2)
        self.assertGreater(recalled_dropped, 8)
        self.assertEqual(recalled_out[-2]["role"], "system")
        self.assertIn("ALPHA-742", recalled_out[-2]["content"])
        self.assertEqual(recalled_out[-1]["role"], "user")

        # 6 MCP tools -> selects only top 2 relevant search/web tools
        six_tools = [
            {"type": "function", "function": {"name": "get_time", "description": "Current clock", "parameters": {}}},
            {"type": "function", "function": {"name": "brave_web_search", "description": "Search the web online", "parameters": {}}},
            {"type": "function", "function": {"name": "read_file", "description": "Read local file", "parameters": {}}},
            {"type": "function", "function": {"name": "fetch_webpage", "description": "Fetch URL page content", "parameters": {}}},
            {"type": "function", "function": {"name": "list_dir", "description": "List folder", "parameters": {}}},
            {"type": "function", "function": {"name": "sqlite_exec", "description": "Query database", "parameters": {}}},
        ]
        selected = select_relevant_tools(windowed, six_tools, max_tools=2)
        self.assertEqual(len(selected), 2)
        self.assertEqual(selected[0]["function"]["name"], "brave_web_search")

        out, changed, meta = optimize_chat_payload({"messages": msgs, "tools": six_tools}, prune_tools=True)
        self.assertTrue(changed)
        self.assertEqual(meta["msgs_in"], 22)
        self.assertLessEqual(meta["msgs"], 9)
        self.assertEqual(meta["tools_in"], 6)
        self.assertEqual(meta["tools_kept"], 2)

    def test_inject_caveman_prompt_and_idempotence(self) -> None:
        # No leading system -> prepend one
        out, changed = inject_caveman_prompt([{"role": "user", "content": "Cos'è Docker?"}])
        self.assertTrue(changed)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["role"], "system")
        self.assertEqual(out[0]["content"], CAVEMAN_SYSTEM_PROMPT)

        # Already present -> idempotent no-op
        out2, changed2 = inject_caveman_prompt(out)
        self.assertFalse(changed2)
        self.assertEqual(out2, out)

        # Existing system -> append without adding a second system role
        merged, changed3 = inject_caveman_prompt(
            [{"role": "system", "content": "Sei esperto Linux."}, {"role": "user", "content": "ciao"}]
        )
        self.assertTrue(changed3)
        self.assertEqual(len(merged), 2)
        self.assertTrue(merged[0]["content"].startswith("Sei esperto Linux."))
        self.assertIn("stile caveman", merged[0]["content"].lower())

        # Via optimize_chat_payload
        opt, opt_changed, meta = optimize_chat_payload(
            {"messages": [{"role": "user", "content": "Spiega TCP"}]},
            caveman=True,
        )
        self.assertTrue(opt_changed)
        self.assertTrue(meta["caveman"])
        self.assertEqual(opt["messages"][0]["role"], "system")


if __name__ == "__main__":
    unittest.main()
