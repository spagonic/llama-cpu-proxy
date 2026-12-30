#!/usr/bin/env python3
"""Comprehensive end-to-end benchmark suite for llama-cpu-proxy (proxy vs direct llama-server)."""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from llama_cpu_proxy.proxy import compact_history, optimize_chat_payload


def make_realistic_tools() -> list[dict[str, Any]]:
    doc_browser = (
        "Interact with browser page DOM, extract visible text, links, buttons, and structured metadata safely. "
        "Supports selectors, snapshots, and incremental scrolling for web inspection. "
    ) * 5
    doc_exa = (
        "Search the web using Exa semantic search engine and return ranked titles, URLs, and snippet excerpts. "
        "Use for current events, documentation lookups, and online fact verification. "
    ) * 4
    return [
        {
            "type": "function",
            "function": {
                "name": "browser_click",
                "description": doc_browser,
                "parameters": {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "title": "ClickArgs",
                    "type": "object",
                    "properties": {
                        "selector": {
                            "title": "Selector",
                            "type": "string",
                            "description": "CSS selector identifying the clickable element on the page. " * 3,
                            "examples": ["#submit-btn", "a.nav-link"],
                        }
                    },
                    "required": ["selector"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "browser_snapshot",
                "description": doc_browser,
                "parameters": {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "title": "SnapshotArgs",
                    "type": "object",
                    "properties": {
                        "max_chars": {
                            "title": "MaxChars",
                            "type": "integer",
                            "description": "Maximum number of characters to return from page text. " * 3,
                        }
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "browser_scroll",
                "description": doc_browser,
                "parameters": {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "title": "ScrollArgs",
                    "type": "object",
                    "properties": {
                        "pixels": {
                            "title": "Pixels",
                            "type": "integer",
                            "description": "Number of vertical pixels to scroll down or up. " * 3,
                        }
                    },
                    "required": ["pixels"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "exa_web_search",
                "description": doc_exa,
                "parameters": {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "title": "ExaSearchArgs",
                    "type": "object",
                    "properties": {
                        "query": {
                            "title": "Query",
                            "type": "string",
                            "description": "Natural language semantic search query string. " * 3,
                            "examples": ["latest python release", "llama.cpp kv cache"],
                        },
                        "num_results": {
                            "title": "NumResults",
                            "type": "integer",
                            "description": "Number of ranked search results to return. " * 2,
                        },
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "exa_get_contents",
                "description": "Fetch full cleaned text content from URLs returned by Exa search. " * 4,
                "parameters": {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "title": "ExaContentsArgs",
                    "type": "object",
                    "properties": {
                        "urls": {
                            "title": "URLs",
                            "type": "array",
                            "description": "List of public HTTP/HTTPS URLs to fetch text from. " * 3,
                        }
                    },
                    "required": ["urls"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "exa_find_similar",
                "description": "Find semantically similar web pages given a reference URL. " * 4,
                "parameters": {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "title": "ExaSimilarArgs",
                    "type": "object",
                    "properties": {
                        "url": {
                            "title": "URL",
                            "type": "string",
                            "description": "Reference URL to discover related pages. " * 3,
                        }
                    },
                    "required": ["url"],
                },
            },
        },
    ]


def make_30msg_history() -> list[dict[str, str]]:
    """30-message Italian chat with 3 distinct facts buried in turns 1-3."""
    msgs: list[dict[str, str]] = [
        {"role": "system", "content": "Sei un assistente tecnico conciso. Rispondi in italiano."},
        {"role": "user", "content": "Nota 1: il codice del progetto Orion è ALPHA-742."},
        {"role": "assistant", "content": "Registrato: codice progetto Orion = ALPHA-742."},
        {"role": "user", "content": "Nota 2: la porta del database staging è 5439."},
        {"role": "assistant", "content": "Registrato: porta database staging = 5439."},
        {"role": "user", "content": "Nota 3: la referente per il deploy produzione è Giulia Rossi."},
        {"role": "assistant", "content": "Registrato: referente deploy produzione = Giulia Rossi."},
    ]
    fillers = [
        ("Cos'è un indice B-tree?", "Una struttura ad albero bilanciato usata nei DB relazionali per accelerare ricerche e ordinamenti."),
        ("Differenza tra TCP e UDP?", "TCP garantisce consegna ordinata con handshake; UDP è connectionless e più veloce ma inaffidabile."),
        ("Cos'è Docker?", "Isola processi Linux tramite namespace e cgroups condividendo il kernel dell'host."),
        ("Cosa significa idempotenza REST?", "Ripetere la stessa richiesta più volte lascia lo stato del server identico alla prima."),
        ("Cos'è un reverse proxy?", "Intermedia client e backend gestendo TLS, caching, routing e bilanciamento del carico."),
        ("Processo vs thread?", "I processi hanno memoria separata; i thread condividono lo spazio di indirizzamento."),
        ("Cos'è TLS 1.3?", "Protocollo crittografico moderno con handshake ridotto a 1-RTT e cifratura più sicura."),
        ("Cosa fa DNS?", "Traduce nomi di dominio leggibili in indirizzi IP tramite cache gerarchiche."),
        ("Cos'è Redis?", "Archivio chiave-valore in-memory usato per cache, code e sessioni ad alta velocità."),
        ("Cos'è Kubernetes?", "Orchestratore di container che gestisce scheduling, scaling e auto-riparazione."),
        ("Cos'è la normalizzazione SQL?", "Suddivide tabelle per eliminare ridondanze e prevenire anomalie di aggiornamento."),
        ("Cos'è una pipeline CI?", "Automatizza build, lint, test e controlli sicurezza ad ogni modifica del repository."),
    ]
    for q, a in fillers:
        msgs.append({"role": "user", "content": q})
        msgs.append({"role": "assistant", "content": a + " È un concetto base dell'ingegneria del software moderna."})
    return msgs


def make_tool_history_payload(tools: list[dict[str, Any]], max_tokens: int) -> dict[str, Any]:
    old_dump = "RISULTATO_STORICO_VECCHIO: documentazione generica pagina archiviata. " * 60
    active_dump = "RISULTATO_ATTIVO_EXA: Python 3.13 è stato rilasciato con free-threading sperimentale e JIT. " * 55
    return {
        "messages": [
            {"role": "system", "content": "Sei un assistente conciso."},
            {"role": "user", "content": "Cerca documentazione vecchia"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "exa_web_search", "arguments": '{"query":"old"}'}}]},
            {"role": "tool", "tool_call_id": "c1", "content": old_dump},
            {"role": "assistant", "content": "Ecco il riepilogo vecchio."},
            {"role": "user", "content": "Cerca online ultima versione Python e riassumila in 1 frase"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "exa_web_search", "arguments": '{"query":"python latest"}'}}]},
            {"role": "tool", "tool_call_id": "c2", "content": active_dump},
        ],
        "tools": tools,
        "temperature": 0.0,
        "max_tokens": max_tokens,
    }


def call_llm(endpoint: str, payload: dict[str, Any], timeout_s: int = 240) -> dict[str, Any]:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=raw,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310
        data = json.loads(resp.read().decode("utf-8"))
    elapsed = time.monotonic() - t0
    timings = data.get("timings", {})
    usage = data.get("usage", {})
    msg = data["choices"][0]["message"]
    content = str(msg.get("content", "")).strip()
    tool_calls = msg.get("tool_calls") or []
    if not content and tool_calls:
        content = "TOOL_CALL:" + ",".join(tc["function"]["name"] for tc in tool_calls)
    return {
        "bytes_sent": len(raw),
        "elapsed_s": round(elapsed, 2),
        "prompt_tokens": int(usage.get("prompt_tokens", timings.get("prompt_n", 0)) or 0),
        "cache_n": int(timings.get("cache_n", 0) or 0),
        "pp_ms": round(float(timings.get("prompt_ms", 0.0) or 0.0), 1),
        "pp_tps": round(float(timings.get("prompt_per_second", 0.0) or 0.0), 2),
        "gen_tokens": int(usage.get("completion_tokens", timings.get("predicted_n", 0)) or 0),
        "eval_ms": round(float(timings.get("predicted_ms", 0.0) or 0.0), 1),
        "tg_tps": round(float(timings.get("predicted_per_second", 0.0) or 0.0), 2),
        "answer": content.replace("\n", " ")[:120],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Comprehensive llama-cpu-proxy benchmark suite.")
    parser.add_argument("--direct", default="http://127.0.0.1:8001/v1/chat/completions", help="Direct llama-server URL")
    parser.add_argument("--proxy", default="http://127.0.0.1:8000/v1/chat/completions", help="llama-cpu-proxy proxy URL")
    parser.add_argument("--out", default="tmp/bench_full_report.json", help="Output JSON report path")
    parser.add_argument("--only", default="", help="Comma-separated suite filter (e.g. S3,S4)")
    parser.add_argument("--timeout", type=int, default=240, help="Per-case HTTP timeout seconds")
    args = parser.parse_args()

    tools = make_realistic_tools()
    base_30 = make_30msg_history()

    cases: list[tuple[str, str, str, dict[str, Any], str | None]] = []

    # Suite 1: Offline chat + 6 bloated MCP tools (raw direct vs live proxy)
    p_math = {
        "messages": [{"role": "user", "content": "Quanto fa 6 * 7? Rispondi solo con il numero."}],
        "tools": tools,
        "temperature": 0.0,
        "max_tokens": 16,
    }
    cases.append(("S1_math_raw_6tools", "S1", args.direct, p_math, "42"))
    cases.append(("S1_math_proxy_live", "S1", args.proxy, p_math, "42"))

    p_code = {
        "messages": [{"role": "user", "content": "Scrivi una riga Python per invertire una lista `x`."}],
        "tools": tools,
        "temperature": 0.0,
        "max_tokens": 48,
    }
    cases.append(("S1_code_raw_6tools", "S1", args.direct, p_code, None))
    cases.append(("S1_code_proxy_live", "S1", args.proxy, p_code, None))

    # Suite 2: Tool calling & oversized tool output compaction
    p_search = {
        "messages": [{"role": "user", "content": "Cerca online l'ultima versione di Python."}],
        "tools": tools,
        "temperature": 0.0,
        "max_tokens": 48,
    }
    cases.append(("S2_search_raw_6tools", "S2", args.direct, p_search, "TOOL_CALL:"))
    cases.append(("S2_search_proxy_live", "S2", args.proxy, p_search, "TOOL_CALL:"))

    p_url = {
        "messages": [{"role": "user", "content": "Leggi la pagina https://example.com e riassumi."}],
        "tools": tools,
        "temperature": 0.0,
        "max_tokens": 48,
    }
    cases.append(("S2_url_proxy_live", "S2", args.proxy, p_url, "TOOL_CALL:"))

    p_toolhist = make_tool_history_payload(tools, max_tokens=64)
    cases.append(("S2_tooldump_raw", "S2", args.direct, p_toolhist, "3.13"))
    cases.append(("S2_tooldump_proxy_live", "S2", args.proxy, p_toolhist, "3.13"))

    # Suite 3: 30-message history recall across 3 buried facts
    recall_checks = [
        ("orion", "Qual è il codice del progetto Orion che ti ho dato? Solo il codice.", "ALPHA-742"),
        ("dbport", "Qual è la porta del database staging? Solo il numero.", "5439"),
        ("deploy", "Chi è la referente per il deploy produzione? Solo nome e cognome.", "Giulia Rossi"),
    ]
    for tag, question, needle in recall_checks:
        full_msgs = base_30 + [{"role": "user", "content": question}]
        win_only, _ = compact_history(full_msgs, max_messages=8, max_chars=4500, recall_top_k=0)
        cases.append((f"S3_{tag}_full30", "S3", args.direct, {"messages": full_msgs, "temperature": 0.0, "max_tokens": 24}, needle))
        cases.append((f"S3_{tag}_win8_no_recall", "S3", args.direct, {"messages": win_only, "temperature": 0.0, "max_tokens": 24}, needle))
        cases.append((f"S3_{tag}_proxy_C3", "S3", args.proxy, {"messages": full_msgs, "temperature": 0.0, "max_tokens": 24}, needle))

    # Suite 4: Sustained decode throughput (max_tokens=160) at short vs heavy context
    cases.append(
        (
            "S4_decode_short_160tok",
            "S4",
            args.proxy,
            {
                "messages": [{"role": "user", "content": "Spiega in modo chiaro e strutturato come funziona il caching HTTP."}],
                "tools": tools,
                "temperature": 0.0,
                "max_tokens": 160,
            },
            None,
        )
    )
    cases.append(
        (
            "S4_decode_heavy_160tok",
            "S4",
            args.direct,
            {
                "messages": base_30 + [{"role": "user", "content": "Riassumi i temi tecnici discussi in 5 punti brevi."}],
                "tools": tools,
                "temperature": 0.0,
                "max_tokens": 160,
            },
            None,
        )
    )

    print(f"{'CASE':<28} {'SUITE':<4} {'BYTES':>6} {'PROMPT':>6} {'CACHE':>5} {'PP_MS':>8} {'GEN':>4} {'TG_TPS':>6} {'TOT_S':>6} {'CHK':<5} ANSWER", flush=True)
    print("-" * 130, flush=True)

    allowed_suites = {s.strip() for s in args.only.split(",") if s.strip()} if args.only else None
    rows: list[dict[str, Any]] = []
    for name, suite, endpoint, payload, expected in cases:
        if allowed_suites and suite not in allowed_suites:
            continue
        if name == "S2_tooldump_raw" and args.timeout <= 240 and not allowed_suites:
            pass
        try:
            res = call_llm(endpoint, payload, timeout_s=args.timeout)
        except Exception as exc:  # noqa: BLE001
            row = {
                "case": name,
                "suite": suite,
                "endpoint": "proxy" if endpoint == args.proxy else "direct",
                "check": "TMOUT",
                "bytes_sent": len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
                "elapsed_s": float(args.timeout),
                "prompt_tokens": 0,
                "cache_n": 0,
                "pp_ms": 0.0,
                "pp_tps": 0.0,
                "gen_tokens": 0,
                "eval_ms": 0.0,
                "tg_tps": 0.0,
                "answer": str(exc)[:60],
            }
            rows.append(row)
            print(f"{name:<28} {suite:<4} {row['bytes_sent']:>6} {'-':>6} {'-':>5} {'-':>8} {'-':>4} {'-':>6} {row['elapsed_s']:>6.2f} TMOUT {row['answer'][:38]}", flush=True)
            continue
        if expected is None:
            chk = "OK"
        elif expected.lower() in res["answer"].lower():
            chk = "PASS"
        else:
            chk = "FAIL"
        row = {"case": name, "suite": suite, "endpoint": "proxy" if endpoint == args.proxy else "direct", "check": chk, **res}
        rows.append(row)
        print(
            f"{name:<28} {suite:<4} {res['bytes_sent']:>6} {res['prompt_tokens']:>6} {res['cache_n']:>5} "
            f"{res['pp_ms']:>8.1f} {res['gen_tokens']:>4} {res['tg_tps']:>6.2f} {res['elapsed_s']:>6.2f} "
            f"{chk:<5} {res['answer'][:38]}",
            flush=True,
        )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"), "rows": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved report -> {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
