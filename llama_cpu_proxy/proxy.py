"""Transparent HTTP proxy optimizing MCP tools and context size for llama-server.

Runs in front of loopback `llama-server` (e.g. 127.0.0.1:8001) and streams SSE
responses with:
- Lazy MCP tool pruning (strips unused `tools` schemas on offline/chat turns)
- Lossless JSON Schema minification when tools ARE active
- Historical & oversized `role: "tool"` output compaction
- Immediate upstream TCP RST abort when browser clicks Stop / disconnects
"""

from __future__ import annotations

import hmac
import http.client
import json
import re
import socket
import struct
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .agent import validate_loopback_url
from .memory import MemoryStore
from .tools import BuiltinToolRegistry

URL_RE = re.compile(r"https?://[^\s<>'\"()]+")
DOMAIN_RE = re.compile(
    r"\b[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.(?:it|com|org|net|io|dev|eu|ai|co|uk|de|fr|es|ch|gov|edu)\b",
    re.IGNORECASE,
)
TOOL_INTENT_RE = re.compile(
    r"\b(cerca|ricerca|ricerche|search|trova|find|verifica|controlla|check|leggi|read|apri|open|"
    r"scarica|download|fetch|scrape|naviga|browse|sito|site|pagina|page|web|online|internet|"
    r"notizie|news|meteo|weather|prezzo|price|ultima\s+versione|latest\s+version|current\s+version|"
    r"mcp|tool|funzion[ei]\s+estern|chiama|exec|esegui|eseguirlo|eseguilo|prova|provalo|provarlo|"
    r"testa|testalo|testarlo|run|python|calcola|compute|simula|debug|"
    r"ricorda|ricordati|ricordami|memorizza|salva|salvalo|dimentica|aggiorna|aggiornati|impara|"
    r"memoria|memory|remember|forget|learn|preferenz[ae]|"
    r"file|cartella|folder|email|mail|calendario|calendar|database|sql|github|commit|repo|issue)\b",
    re.IGNORECASE,
)
HOP_BY_HOP = {"connection", "keep-alive", "transfer-encoding", "proxy-authenticate", "proxy-authorization", "te", "trailers", "upgrade"}
MAX_REQUEST_BYTES = 2 * 1024 * 1024  # 2 MiB hard cap against OOM on 8 GiB hosts
DEFAULT_MAX_TOKENS_CAP = 1024
MAX_ACTIVE_TOOL_CHARS = 6000
MAX_OLD_TOOL_CHARS = 800
DEFAULT_MAX_HISTORY_MSGS = 8
DEFAULT_MAX_HISTORY_CHARS = 4500
DEFAULT_MAX_ACTIVE_TOOLS = 2
DEFAULT_RECALL_TOP_K = 2
CAVEMAN_SYSTEM_PROMPT = (
    "Rispondi in modalità ultra-concisa (stile caveman): elimina articoli, convenevoli e giri di parole. "
    "Usa frasi telegrafiche o elenchi brevi. Mantieni esatti comandi, path e codice."
)
BUILTIN_TOOLS_SYSTEM_HINT = (
    "Hai accesso a tool locali (run_python per eseguire/testare codice Python in sandbox, "
    "memory_save/memory_search/memory_delete per salvare e cercare fatti tra chat): "
    "usali quando l'utente chiede di provare codice o ricordare/cercare/aggiornare informazioni."
)
_RECALL_TOKEN_RE = re.compile(r"[a-z0-9àèéìòù_-]{3,}", re.IGNORECASE)
_RECALL_STOPWORDS = frozenset(
    {
        "che", "chi", "con", "del", "della", "delle", "dello", "degli", "per",
        "una", "uno", "gli", "nel", "nella", "sul", "sulla", "come", "cosa",
        "qual", "quale", "sono", "era", "stato", "non", "piu", "più", "dopo",
        "the", "and", "for", "with", "that", "this", "what", "how", "are",
    }
)
_SCHEMA_BLOAT_KEYS = frozenset({"title", "$schema", "examples", "example"})
_WS_COLLAPSE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-z0-9_]{4,}", re.IGNORECASE)
_SEARCH_QUERY_RE = re.compile(
    r"\b(cerca|ricerca|ricerche|search|trova|find|web|online|internet|notizie|news|meteo|weather|prezzo|price|verifica)\b",
    re.IGNORECASE,
)
_SEARCH_TOOL_RE = re.compile(r"(search|query|web|find|brave|tavily|google|bing|news)", re.IGNORECASE)
_FETCH_TOOL_RE = re.compile(r"(fetch|url|http|page|read|scrape|browse|visit|extract|content)", re.IGNORECASE)
_CODE_QUERY_RE = re.compile(
    r"\b(exec|esegui|eseguirlo|eseguilo|prova|provalo|provarlo|testa|testalo|testarlo|run|python|codice|script|calcola|compute|simula|debug)\b",
    re.IGNORECASE,
)
_CODE_TOOL_RE = re.compile(r"(python|sandbox|exec|code|eval|calc)", re.IGNORECASE)
_MEMORY_QUERY_RE = re.compile(
    r"\b(ricorda|ricordati|ricordami|memorizza|salva|salvalo|dimentica|aggiorna|aggiornati|impara|memoria|memory|remember|forget|learn|preferenz[ae])\b",
    re.IGNORECASE,
)
_MEMORY_SAVE_QUERY_RE = re.compile(
    r"\b(ricordati|memorizza|salva|salvalo|aggiorna|aggiornati|impara|remember|save|learn|preferenz[ae])\b",
    re.IGNORECASE,
)
_MEMORY_DELETE_QUERY_RE = re.compile(r"\b(dimentica|cancella|elimina|rimuovi|forget|delete|remove)\b", re.IGNORECASE)
_MEMORY_TOOL_RE = re.compile(r"(memory|remember|recall|fact)", re.IGNORECASE)


def parse_content_length(header_val: str | None) -> int:
    """Parse and validate non-negative Content-Length header."""
    if header_val is None or header_val.strip() == "":
        return 0
    val = int(header_val.strip())
    if val < 0:
        raise ValueError("negative Content-Length")
    return val


def _compact_desc(text: str, limit: int) -> str:
    collapsed = _WS_COLLAPSE_RE.sub(" ", text).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"


def _minify_schema_node(node: Any) -> Any:
    if isinstance(node, list):
        return [_minify_schema_node(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for k, v in node.items():
        if k in _SCHEMA_BLOAT_KEYS:
            continue
        if k == "description" and isinstance(v, str):
            short = _compact_desc(v, 96)
            if short:
                out[k] = short
            continue
        out[k] = _minify_schema_node(v)
    return out


def compact_tools(tools: list[Any]) -> list[Any]:
    """Minify MCP/OpenAI tool JSON schemas without altering names, types, enums, or required fields."""
    compacted: list[Any] = []
    for tool in tools:
        if not isinstance(tool, dict):
            compacted.append(tool)
            continue
        t_copy = dict(tool)
        fn = t_copy.get("function")
        if isinstance(fn, dict):
            fn_copy = dict(fn)
            if isinstance(fn_copy.get("description"), str):
                fn_copy["description"] = _compact_desc(fn_copy["description"], 180)
            if isinstance(fn_copy.get("parameters"), dict):
                fn_copy["parameters"] = _minify_schema_node(fn_copy["parameters"])
            t_copy["function"] = fn_copy
        compacted.append(t_copy)
    return compacted


def compact_tool_messages(
    messages: list[dict[str, Any]],
    *,
    max_active_chars: int = MAX_ACTIVE_TOOL_CHARS,
    max_old_chars: int = MAX_OLD_TOOL_CHARS,
) -> tuple[list[dict[str, Any]], int]:
    """Compact historical and oversized `role == 'tool'` payloads to protect CPU prefill & KV RAM."""
    last_user_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], dict) and messages[i].get("role") == "user":
            last_user_idx = i
            break

    saved_chars = 0
    out: list[dict[str, Any]] = []
    for idx, msg in enumerate(messages):
        if not isinstance(msg, dict) or msg.get("role") != "tool":
            out.append(msg)
            continue
        content = msg.get("content")
        if not isinstance(content, str):
            out.append(msg)
            continue
        is_old = last_user_idx >= 0 and idx < last_user_idx
        limit = max_old_chars if is_old else max_active_chars
        if len(content) > limit:
            tag = "\n...[old tool output compacted]" if is_old else "\n...[tool output truncated]"
            trimmed = content[:limit] + tag
            saved_chars += max(0, len(content) - len(trimmed))
            m_copy = dict(msg)
            m_copy["content"] = trimmed
            out.append(m_copy)
        else:
            out.append(msg)
    return out, saved_chars


def _msg_char_len(msg: dict[str, Any]) -> int:
    content = msg.get("content")
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(str(p.get("text", ""))) for p in content if isinstance(p, dict))
    return 0


def _recall_tokenize(text: str) -> set[str]:
    return {w.lower() for w in _RECALL_TOKEN_RE.findall(text) if w.lower() not in _RECALL_STOPWORDS}


def recall_relevant_turns(
    old_messages: list[dict[str, Any]],
    query_text: str,
    *,
    top_k: int = DEFAULT_RECALL_TOP_K,
    max_item_chars: int = 220,
) -> dict[str, Any] | None:
    """Retrieve top-K older turns matching the current user query (zero LLM calls)."""
    if top_k <= 0 or not old_messages or not query_text:
        return None
    query_tokens = _recall_tokenize(query_text)
    if not query_tokens:
        return None
    scored: list[tuple[int, int]] = []
    for idx, msg in enumerate(old_messages):
        if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant"):
            continue
        text = _extract_user_text(msg.get("content"))
        if not text:
            continue
        score = len(query_tokens & _recall_tokenize(text))
        if score > 0:
            scored.append((score, idx))
    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], item[1]))
    chosen = sorted(idx for _, idx in scored[:top_k])
    lines = [
        f"- [{old_messages[i]['role']}] {_compact_desc(_extract_user_text(old_messages[i].get('content')), max_item_chars)}"
        for i in chosen
    ]
    return {
        "role": "system",
        "content": "Turni precedenti rilevanti recuperati dalla cronologia:\n" + "\n".join(lines),
    }


def compact_history(
    messages: list[dict[str, Any]],
    *,
    max_messages: int = DEFAULT_MAX_HISTORY_MSGS,
    max_chars: int = DEFAULT_MAX_HISTORY_CHARS,
    recall_top_k: int = DEFAULT_RECALL_TOP_K,
) -> tuple[list[dict[str, Any]], int]:
    """Bound history to recent user turns while recalling top-K relevant older turns."""
    if max_messages <= 0 or len(messages) <= max_messages:
        total = sum(_msg_char_len(m) for m in messages if isinstance(m, dict))
        if max_chars <= 0 or total <= max_chars or len(messages) <= 3:
            return messages, 0

    head: list[dict[str, Any]] = []
    idx = 0
    while idx < len(messages) and isinstance(messages[idx], dict) and messages[idx].get("role") == "system":
        head.append(messages[idx])
        idx += 1
    body = messages[idx:]
    if len(body) <= 2:
        return messages, 0

    last_user_pos = -1
    for i in range(len(body) - 1, -1, -1):
        if isinstance(body[i], dict) and body[i].get("role") == "user":
            last_user_pos = i
            break
    if last_user_pos <= 0:
        return messages, 0

    start = max(0, len(body) - max_messages) if max_messages > 0 else 0
    start = min(start, last_user_pos)
    while start < last_user_pos and (not isinstance(body[start], dict) or body[start].get("role") != "user"):
        start += 1

    if max_chars > 0:
        while start < last_user_pos:
            cur_chars = sum(_msg_char_len(m) for m in body[start:] if isinstance(m, dict))
            if cur_chars <= max_chars:
                break
            next_start = start + 1
            while next_start < last_user_pos and (
                not isinstance(body[next_start], dict) or body[next_start].get("role") != "user"
            ):
                next_start += 1
            start = next_start

    if start == 0:
        return messages, 0
    query_text = _extract_user_text(body[last_user_pos].get("content"))
    recalled = recall_relevant_turns(body[:start], query_text, top_k=recall_top_k)
    # Place recalled note right before the latest user message so the preceding
    # history prefix stays identical and preserves llama-server KV cache hits.
    kept = (
        head
        + body[start:last_user_pos]
        + ([recalled] if recalled is not None else [])
        + body[last_user_pos:]
    )
    return kept, start


def select_relevant_tools(
    messages: list[dict[str, Any]],
    tools: list[Any],
    *,
    max_tools: int = DEFAULT_MAX_ACTIVE_TOOLS,
) -> list[Any]:
    """Select only the top matching MCP tools for the current user turn (preserving order & KV cache prefix)."""
    if max_tools <= 0 or len(tools) <= max_tools:
        return tools

    # Preserve tools actively called in the ongoing tool loop without re-injecting
    # all unused tools (which would invalidate the KV cache prefix and stall prefill).
    active_tool_names: set[str] = set()
    for msg in messages[-4:]:
        if not isinstance(msg, dict):
            continue
        tcalls = msg.get("tool_calls")
        if isinstance(tcalls, list):
            for tc in tcalls:
                if isinstance(tc, dict):
                    fn = tc.get("function")
                    if isinstance(fn, dict) and isinstance(fn.get("name"), str):
                        active_tool_names.add(fn["name"].lower())

    user_text = ""
    for i in range(len(messages) - 1, -1, -1):
        msg = messages[i]
        if isinstance(msg, dict) and msg.get("role") == "user":
            txt = _extract_user_text(msg.get("content"))
            if txt:
                user_text = txt
                break
    if not user_text and not active_tool_names:
        return tools[:max_tools]

    low = user_text.lower()
    user_words = set(_WORD_RE.findall(low))
    has_url_or_domain = bool(URL_RE.search(user_text) or DOMAIN_RE.search(user_text))
    has_search_intent = bool(_SEARCH_QUERY_RE.search(user_text))
    has_code_intent = bool(_CODE_QUERY_RE.search(user_text))
    has_memory_intent = bool(_MEMORY_QUERY_RE.search(user_text))
    has_memory_save = bool(_MEMORY_SAVE_QUERY_RE.search(user_text))
    has_memory_delete = bool(_MEMORY_DELETE_QUERY_RE.search(user_text))

    scored: list[tuple[int, int]] = []
    for idx, tool in enumerate(tools):
        if not isinstance(tool, dict):
            scored.append((0, idx))
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = str(fn.get("name", ""))
        desc = str(fn.get("description", ""))
        blob = f"{name} {desc}".lower()
        name_low = name.lower()
        score = 0
        if name_low and name_low in active_tool_names:
            score += 12
        if name and len(name) >= 3 and name_low in low:
            score += 10
        if has_url_or_domain and _FETCH_TOOL_RE.search(blob):
            score += 6
        if has_search_intent and _SEARCH_TOOL_RE.search(blob) and not _MEMORY_TOOL_RE.search(name_low):
            score += 6
        if has_code_intent and _CODE_TOOL_RE.search(blob):
            score += 8
        if has_memory_intent and _MEMORY_TOOL_RE.search(name_low):
            score += 8
            if has_memory_save and "save" in name_low:
                score += 4
            if has_memory_delete and "delete" in name_low:
                score += 4
            if not has_memory_delete and "search" in name_low:
                score += 2
        tool_words = set(_WORD_RE.findall(blob))
        score += 2 * len(user_words & tool_words)
        scored.append((score, idx))

    scored.sort(key=lambda item: (-item[0], item[1]))
    if not scored or scored[0][0] <= 0:
        return tools[:max_tools]
    chosen_indices = sorted(idx for _, idx in scored[:max_tools])
    return [tools[i] for i in chosen_indices]


def _extract_user_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return " ".join(parts).strip()
    return ""


def should_include_tools(messages: list[dict[str, Any]], tools: list[Any]) -> tuple[bool, str]:
    """Decide whether to forward MCP/function `tools` schemas to llama-server.

    Sending thousands of tokens of unused tool schemas on CPU-only low-RAM hosts
    destroys both prefill and decode throughput. Keep tools lazily only when the
    turn continues a tool loop or clearly asks for external/tool actions.
    """
    if not tools:
        return False, "no_tools"
    if not messages:
        return False, "no_messages"

    for msg in messages[-2:]:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "tool" or msg.get("tool_calls"):
            return True, "active_tool_loop"

    user_text = ""
    for i in range(len(messages) - 1, -1, -1):
        msg = messages[i]
        if isinstance(msg, dict) and msg.get("role") == "user":
            txt = _extract_user_text(msg.get("content"))
            if txt:
                user_text = txt
                break
    if not user_text:
        return False, "no_user_text"

    if URL_RE.search(user_text):
        return True, "url"
    if DOMAIN_RE.search(user_text):
        return True, "domain"
    if TOOL_INTENT_RE.search(user_text):
        return True, "intent_keyword"

    low = user_text.lower()
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function")
        name = fn.get("name") if isinstance(fn, dict) else tool.get("name")
        if isinstance(name, str) and len(name) >= 4 and name.lower() in low:
            return True, "tool_name"

    return False, "pruned_lazy"


def _inject_system_directive(
    messages: list[dict[str, Any]], directive: str, marker: str
) -> tuple[list[dict[str, Any]], bool]:
    if not messages:
        return [{"role": "system", "content": directive}], True
    first = messages[0]
    if isinstance(first, dict) and first.get("role") == "system":
        content = first.get("content")
        if isinstance(content, str):
            if marker in content.lower():
                return messages, False
            updated = dict(first)
            updated["content"] = f"{content.rstrip()}\n\n{directive}" if content.strip() else directive
            return [updated] + list(messages[1:]), True
    return [{"role": "system", "content": directive}] + list(messages), True


def inject_caveman_prompt(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Inject concise Caveman directive into leading system message (idempotent, cache-static)."""
    return _inject_system_directive(messages, CAVEMAN_SYSTEM_PROMPT, "stile caveman")


def inject_memory_recall(
    messages: list[dict[str, Any]],
    memory_store: MemoryStore | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Insert relevant persistent cross-chat memories right before the latest user turn (KV-cache friendly)."""
    if memory_store is None or not messages:
        return messages, False
    last_user_pos = -1
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], dict) and messages[i].get("role") == "user":
            last_user_pos = i
            break
    if last_user_pos < 0:
        return messages, False
    user_text = _extract_user_text(messages[last_user_pos].get("content"))
    note = memory_store.recall_message(user_text)
    if note is None:
        return messages, False
    return list(messages[:last_user_pos]) + [note] + list(messages[last_user_pos:]), True


def optimize_chat_payload(
    data: dict[str, Any],
    *,
    prune_tools: bool = True,
    caveman: bool = False,
    max_tokens_cap: int = DEFAULT_MAX_TOKENS_CAP,
    max_history_msgs: int = DEFAULT_MAX_HISTORY_MSGS,
    max_history_chars: int = DEFAULT_MAX_HISTORY_CHARS,
    max_active_tools: int = DEFAULT_MAX_ACTIVE_TOOLS,
    memory_store: MemoryStore | None = None,
    builtin_tools_hint: bool = False,
) -> tuple[dict[str, Any], bool, dict[str, Any]]:
    """Optimize OpenAI chat payload: history windowing, lazy MCP pruning, per-tool filtering, schema minification."""
    changed = False
    msgs = data.get("messages")
    if not isinstance(msgs, list):
        return data, False, {"msgs": 0, "tools_in": 0, "tools_kept": 0, "reason": "no_msgs"}

    msgs_in = len(msgs)
    data = dict(data)

    compacted_msgs, saved_tool_chars = compact_tool_messages(msgs)
    if saved_tool_chars > 0:
        msgs = compacted_msgs
        data["messages"] = msgs
        changed = True

    windowed_msgs, dropped_msgs = compact_history(
        msgs,
        max_messages=max_history_msgs,
        max_chars=max_history_chars,
    )
    if dropped_msgs > 0:
        msgs = windowed_msgs
        data["messages"] = msgs
        changed = True

    caveman_injected = False
    if caveman:
        msgs, caveman_injected = inject_caveman_prompt(msgs)
        if caveman_injected:
            data["messages"] = msgs
            changed = True

    if builtin_tools_hint:
        msgs, hint_injected = _inject_system_directive(msgs, BUILTIN_TOOLS_SYSTEM_HINT, "run_python")
        if hint_injected:
            data["messages"] = msgs
            changed = True

    memory_recalled = False
    if memory_store is not None:
        msgs, memory_recalled = inject_memory_recall(msgs, memory_store)
        if memory_recalled:
            data["messages"] = msgs
            changed = True

    tools = data.get("tools")
    tools_in = len(tools) if isinstance(tools, list) else 0
    tools_kept = tools_in
    reason = "pruning_disabled" if not prune_tools else "no_tools"

    if tools_in > 0:
        if prune_tools:
            keep, reason = should_include_tools(msgs, tools)
        else:
            keep = True
        if not keep:
            data.pop("tools", None)
            data.pop("tool_choice", None)
            data.pop("parallel_tool_calls", None)
            tools_kept = 0
            changed = True
        else:
            selected = select_relevant_tools(msgs, tools, max_tools=max_active_tools) if prune_tools else tools
            minified = compact_tools(selected)
            tools_kept = len(minified)
            if minified != tools:
                data["tools"] = minified
                changed = True

    capped_tokens = False
    if max_tokens_cap > 0:
        cur_max = data.get("max_tokens")
        cur_pred = data.get("n_predict")
        if (cur_max is None or (isinstance(cur_max, int) and cur_max <= 0)) and (
            cur_pred is None or (isinstance(cur_pred, int) and cur_pred <= 0)
        ):
            data["max_tokens"] = max_tokens_cap
            if "n_predict" in data:
                data["n_predict"] = max_tokens_cap
            capped_tokens = True
            changed = True

    meta = {
        "msgs_in": msgs_in,
        "msgs": len(msgs),
        "dropped_msgs": dropped_msgs,
        "tools_in": tools_in,
        "tools_kept": tools_kept,
        "reason": reason,
        "saved_tool_chars": saved_tool_chars,
        "capped_tokens": capped_tokens,
        "caveman": caveman_injected,
        "memory_recalled": memory_recalled,
    }
    return data, changed, meta


def _abort_upstream_socket(conn: http.client.HTTPConnection) -> None:
    """Send TCP RST to upstream llama-server so orphan generation stops immediately."""
    sock = getattr(conn, "sock", None)
    if sock is not None:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        except OSError:
            pass


class _ReuseThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def make_handler(
    upstream_url: str,
    bearer_token: str | None = None,
    prune_tools: bool = True,
    caveman: bool = False,
    max_tokens_cap: int = DEFAULT_MAX_TOKENS_CAP,
    tool_registry: BuiltinToolRegistry | None = None,
    memory_store: MemoryStore | None = None,
) -> type[BaseHTTPRequestHandler]:
    parsed = urllib.parse.urlparse(validate_loopback_url(upstream_url))
    up_host = parsed.hostname or "127.0.0.1"
    up_port = parsed.port or 8001
    expected_auth = f"Bearer {bearer_token}" if bearer_token else None
    effective_memory = memory_store or (tool_registry.memory_store if tool_registry is not None else None)

    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, obj: Any) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def _send_json_error(self, status: int, message: str) -> None:
            self._send_json(status, {"error": message})

        def _check_auth(self) -> bool:
            if not expected_auth:
                return True
            if self.path.startswith("/health"):
                return True
            provided = self.headers.get("Authorization", "")
            if hmac.compare_digest(provided.encode("utf-8"), expected_auth.encode("utf-8")):
                return True
            self._send_json_error(401, "unauthorized")
            return False

        def _forward(self, body: bytes | None = None) -> None:
            if not self._check_auth():
                return
            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in HOP_BY_HOP and k.lower() != "host"
            }
            headers["Host"] = f"{up_host}:{up_port}"
            if body is not None:
                headers["Content-Length"] = str(len(body))
            conn = http.client.HTTPConnection(up_host, up_port, timeout=240)
            try:
                conn.connect()
                if conn.sock is not None:
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                conn.request(self.command, self.path, body=body, headers=headers)
                resp = conn.getresponse()
                self.send_response(resp.status, resp.reason)
                is_stream = False
                for k, v in resp.getheaders():
                    kl = k.lower()
                    if kl in HOP_BY_HOP:
                        continue
                    if kl == "content-type" and "text/event-stream" in v.lower():
                        is_stream = True
                    self.send_header(k, v)
                if is_stream:
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    while True:
                        chunk = resp.read(1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                else:
                    payload = resp.read()
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                _abort_upstream_socket(conn)
                return
            except Exception as exc:  # noqa: BLE001
                self._send_json_error(502, str(exc))
            finally:
                conn.close()

        def do_GET(self) -> None:  # noqa: N802
            if tool_registry is not None and urllib.parse.urlsplit(self.path).path == "/tools":
                if not self._check_auth():
                    return
                self._send_json(200, tool_registry.list_tools())
                return
            self._forward(None)

        def do_HEAD(self) -> None:  # noqa: N802
            self._forward(None)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._forward(None)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                return
            try:
                length = parse_content_length(self.headers.get("Content-Length"))
            except ValueError:
                self._send_json_error(400, "invalid Content-Length header")
                return
            if length > MAX_REQUEST_BYTES:
                self._send_json_error(413, f"request body too large (max {MAX_REQUEST_BYTES} bytes)")
                return
            raw = self.rfile.read(length) if length > 0 else b""
            req_path = urllib.parse.urlsplit(self.path).path
            if tool_registry is not None and req_path == "/tools":
                try:
                    payload = json.loads(raw.decode("utf-8")) if raw else {}
                except (ValueError, UnicodeDecodeError):
                    self._send_json_error(400, "invalid JSON body")
                    return
                if not isinstance(payload, dict) or not isinstance(payload.get("tool"), str):
                    self._send_json_error(400, "missing tool name")
                    return
                tool_name = payload["tool"]
                params = payload.get("params", {})
                t0 = time.monotonic()
                result, ok = tool_registry.execute(tool_name, params)
                duration_ms = int((time.monotonic() - t0) * 1000)
                print(
                    json.dumps({"event": "tool_exec", "tool": tool_name, "ok": ok, "duration_ms": duration_ms}),
                    file=sys.stderr,
                    flush=True,
                )
                self._send_json(200, result)
                return
            if req_path.startswith("/v1/chat/completions") and raw:
                try:
                    data = json.loads(raw.decode("utf-8"))
                    if isinstance(data, dict) and isinstance(data.get("messages"), list):
                        bytes_in = len(raw)
                        data, changed, meta = optimize_chat_payload(
                            data,
                            prune_tools=prune_tools,
                            caveman=caveman,
                            max_tokens_cap=max_tokens_cap,
                            memory_store=effective_memory,
                            builtin_tools_hint=tool_registry is not None,
                        )
                        if changed:
                            raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                        meta.update({"event": "chat_proxy", "bytes_in": bytes_in, "bytes_out": len(raw)})
                        print(json.dumps(meta), file=sys.stderr, flush=True)
                except (ValueError, UnicodeDecodeError):
                    pass
            self._forward(raw)

    return ProxyHandler


def run_proxy(
    host: str = "127.0.0.1",
    port: int = 8000,
    upstream: str = "http://127.0.0.1:8001",
    bearer_token: str | None = None,
    prune_tools: bool = True,
    caveman: bool = False,
    max_tokens_cap: int = DEFAULT_MAX_TOKENS_CAP,
    tool_registry: BuiltinToolRegistry | None = None,
    memory_store: MemoryStore | None = None,
) -> None:
    handler = make_handler(
        upstream,
        bearer_token=bearer_token,
        prune_tools=prune_tools,
        caveman=caveman,
        max_tokens_cap=max_tokens_cap,
        tool_registry=tool_registry,
        memory_store=memory_store,
    )
    server = _ReuseThreadingHTTPServer((host, port), handler)
    server.serve_forever()
