"""Unit and security tests for persistent SQLite FTS5 memory and sandboxed /tools."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from llama_cpu_proxy.memory import MemoryStore
from llama_cpu_proxy.proxy import _ReuseThreadingHTTPServer, make_handler, optimize_chat_payload, select_relevant_tools, should_include_tools
from llama_cpu_proxy.tools import BuiltinToolRegistry, run_python_sandbox


class TestMemoryStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "memory.db"
        self.store = MemoryStore(self.db_path)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_save_search_dedup_and_delete(self) -> None:
        r1 = self.store.save("L'host Proxmox si chiama oxwen e usa Intel N100", tags="infra, proxmox")
        self.assertFalse(r1["deduplicated"])
        self.assertEqual(self.store.count(), 1)

        r2 = self.store.save("L'host Proxmox si chiama oxwen e usa Intel N100", tags="infra")
        self.assertTrue(r2["deduplicated"])
        self.assertEqual(r1["id"], r2["id"])
        self.assertEqual(self.store.count(), 1)

        self.store.save("Preferisco codice Python senza dipendenze esterne", tags="python")
        hits = self.store.search("proxmox N100")
        self.assertEqual(len(hits), 1)
        self.assertIn("oxwen", hits[0]["fact"])

        # Malformed FTS5 syntax must never raise
        weird = self.store.search('proxmox AND ("broken: OR *')
        self.assertEqual(len(weird), 1)

        # Empty query lists latest
        recent = self.store.search("")
        self.assertEqual(len(recent), 2)

        # Recall note formatting
        note = self.store.recall_message("Quale CPU usa Proxmox?")
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["role"], "system")
        self.assertIn("oxwen", note["content"])

        self.assertTrue(self.store.delete(r1["id"]))
        self.assertFalse(self.store.delete(r1["id"]))
        self.assertEqual(self.store.count(), 1)

    def test_validation(self) -> None:
        with self.assertRaises(ValueError):
            self.store.save("   ")
        with self.assertRaises(ValueError):
            self.store.save("x" * 1001)


class TestPythonSandbox(unittest.TestCase):
    def test_runs_valid_python_and_stdlib(self) -> None:
        code = "import random, math\nrandom.seed(1)\nprint(math.factorial(5), random.randint(1, 10))"
        res = run_python_sandbox(code, timeout_s=5)
        self.assertTrue(res["ok"], res)
        self.assertIn("120", res["text"])

    def test_repl_last_expression_prints_value(self) -> None:
        res = run_python_sandbox("sum(range(1, 11))", timeout_s=5)
        self.assertTrue(res["ok"], res)
        self.assertIn("55", res["text"])

    def test_blocks_filesystem_escape(self) -> None:
        res = run_python_sandbox("print(open('/etc/passwd').read())", timeout_s=5)
        self.assertFalse(res["ok"])
        self.assertIn("PermissionError", res["text"])

    def test_blocks_subprocess_and_os_system(self) -> None:
        res1 = run_python_sandbox("import subprocess; subprocess.run(['id'])", timeout_s=5)
        self.assertFalse(res1["ok"])
        self.assertIn("PermissionError", res1["text"])

        res2 = run_python_sandbox("import os; os.system('id')", timeout_s=5)
        self.assertFalse(res2["ok"])
        self.assertIn("PermissionError", res2["text"])

    def test_blocks_network(self) -> None:
        res = run_python_sandbox(
            "import socket; s=socket.socket(); s.settimeout(1); s.connect(('1.1.1.1', 80))",
            timeout_s=5,
        )
        self.assertFalse(res["ok"])
        self.assertTrue("PermissionError" in res["text"] or "OSError" in res["text"])

    def test_enforces_timeout(self) -> None:
        res = run_python_sandbox("while True:\n    pass", timeout_s=1, cpu_s=1)
        self.assertFalse(res["ok"])

    def test_allows_temp_file_in_sandbox_cwd(self) -> None:
        code = "with open('out.txt', 'w') as f:\n    f.write('hello')\nprint(open('out.txt').read())"
        res = run_python_sandbox(code, timeout_s=5)
        self.assertTrue(res["ok"], res)
        self.assertIn("hello", res["text"])


class TestBuiltinToolsAndProxyRouting(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self._tmp.name) / "mem.db")
        self.registry = BuiltinToolRegistry(enable_python=True, memory_store=self.store, python_timeout_s=5)
        self.tool_defs = [item["definition"] for item in self.registry.list_tools()]

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_intent_routing_and_lazy_pruning(self) -> None:
        keep_plain, reason_plain = should_include_tools([{"role": "user", "content": "Ciao come stai?"}], self.tool_defs)
        self.assertFalse(keep_plain)
        self.assertEqual(reason_plain, "pruned_lazy")

        keep_code, _ = should_include_tools([{"role": "user", "content": "riesci a provarlo?"}], self.tool_defs)
        self.assertTrue(keep_code)
        picked_code = select_relevant_tools([{"role": "user", "content": "riesci a provarlo?"}], self.tool_defs, max_tools=2)
        picked_names = [t["function"]["name"] for t in picked_code]
        self.assertIn("run_python", picked_names)

        keep_mem, _ = should_include_tools([{"role": "user", "content": "ricordati che uso Proxmox"}], self.tool_defs)
        self.assertTrue(keep_mem)
        picked_mem = select_relevant_tools([{"role": "user", "content": "ricordati che uso Proxmox"}], self.tool_defs, max_tools=2)
        picked_mem_names = [t["function"]["name"] for t in picked_mem]
        self.assertIn("memory_save", picked_mem_names)

    def test_active_tool_loop_preserves_tool_subset_for_kv_cache(self) -> None:
        extra = [
            {"type": "function", "function": {"name": "exa_web_search", "description": "Search the web", "parameters": {}}},
            {"type": "function", "function": {"name": "browser_snapshot", "description": "Fetch web page", "parameters": {}}},
        ]
        six_tools = self.tool_defs + extra
        turn1 = [{"role": "user", "content": "Scrivi e prova in Python un albero di Natale"}]
        picked1 = [t["function"]["name"] for t in select_relevant_tools(turn1, six_tools, max_tools=2)]

        turn2 = turn1 + [
            {"role": "assistant", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "run_python", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "1", "content": "exit_code: 0\nstdout:\nok"},
        ]
        picked2 = [t["function"]["name"] for t in select_relevant_tools(turn2, six_tools, max_tools=2)]
        self.assertEqual(len(picked2), 2)
        self.assertIn("run_python", picked2)
        self.assertEqual(picked1, picked2)

    def test_auto_memory_recall_before_last_user(self) -> None:
        self.store.save("Il gateway Home Assistant gira su Raspberry Pi", tags="ha")
        payload = {
            "messages": [
                {"role": "user", "content": "Ciao"},
                {"role": "assistant", "content": "Ciao!"},
                {"role": "user", "content": "Dove gira Home Assistant?"},
            ]
        }
        out, changed, meta = optimize_chat_payload(
            payload,
            caveman=True,
            memory_store=self.store,
            builtin_tools_hint=True,
        )
        self.assertTrue(changed)
        self.assertTrue(meta["memory_recalled"])
        msgs = out["messages"]
        # Leading system has caveman + builtin tools hint; memory note sits immediately before last user turn
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("run_python", msgs[0]["content"])
        self.assertEqual(msgs[-1]["role"], "user")
        self.assertEqual(msgs[-2]["role"], "system")
        self.assertIn("Raspberry Pi", msgs[-2]["content"])

    def test_http_tools_endpoint(self) -> None:
        handler = make_handler("http://127.0.0.1:8001", tool_registry=self.registry)
        srv = _ReuseThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/tools")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            listed = json.loads(resp.read().decode("utf-8"))
            names = {item["tool"] for item in listed}
            self.assertEqual(names, {"run_python", "memory_save", "memory_search", "memory_delete"})

            # Execute run_python
            body = json.dumps({"tool": "run_python", "params": {"code": "print(6 * 7)"}})
            conn.request("POST", "/tools", body=body, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertIn("42", res["plain_text_response"])

            # Execute memory_save & memory_search
            body = json.dumps({"tool": "memory_save", "params": {"fact": "Porta proxy 8000", "tags": "net"}})
            conn.request("POST", "/tools", body=body, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertIn("Saved memory #1", res["plain_text_response"])

            body = json.dumps({"tool": "memory_search", "params": {"query": "proxy"}})
            conn.request("POST", "/tools", body=body, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertIn("Porta proxy 8000", res["plain_text_response"])
            conn.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
