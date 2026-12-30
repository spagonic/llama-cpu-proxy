"""Zero-dependency agentic loop with safe read-only tools, compaction, and self-verify.

Connects strictly to a loopback OpenAI-compatible endpoint (e.g. `llama-cpu-proxy serve`).
"""

from __future__ import annotations

import ast
import html
import ipaddress
import json
import operator
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import resolve_safe_path

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
_BIN_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

SYSTEM_PROMPT = (
    "You are llama-cpu-proxy local agent. You may call tools using JSON blocks:\n"
    '```tool\n{"name": "<tool>", "args": {...}}\n```\n'
    "Available tools (read-only sandbox):\n"
    '- list_files {"path": "."} -> list entries under workspace\n'
    '- read_file {"path": "file", "max_lines": 80} -> read text file\n'
    '- search_text {"query": "text", "path": "."} -> case-insensitive grep\n'
    '- calc {"expr": "2*(3+4)"} -> safe arithmetic evaluator\n'
    '- fetch_url {"url": "https://..."} -> fetch public web page text safely (blocks private IPs)\n'
    "When you have enough verified facts, reply with a concise FINAL ANSWER without a tool block."
)

TOOL_BLOCK_RE = re.compile(r"```tool\s*(\{.*?\})\s*```", re.DOTALL)
_TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"\s+")


def strip_html_text(raw_html: str) -> str:
    cleaned = _TAG_RE.sub(" ", raw_html)
    return _WS_RE.sub(" ", html.unescape(cleaned)).strip()


def validate_public_url(url: str) -> str:
    """Validate URL is http(s) and does not resolve to loopback/private/link-local IPs (SSRF guard)."""
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Unsupported or invalid URL: {url}")
    host = parsed.hostname
    if host.lower() in ("localhost", "ip6-localhost"):
        raise ValueError(f"Blocked private host: {host}")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise ValueError(f"DNS lookup failed for {host}: {exc}") from exc
    for info in infos:
        ip_str = info[4][0]
        ip = ipaddress.ip_address(ip_str)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            raise ValueError(f"Blocked non-public IP {ip_str} for host {host}")
    return url.strip()


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that re-validates every hop against SSRF rules."""

    def __init__(self, max_redirects: int = 3) -> None:
        self._max_redirects = max_redirects
        self._seen = 0

    def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> urllib.request.Request | None:  # noqa: E501
        self._seen += 1
        if self._seen > self._max_redirects:
            raise ValueError(f"Too many redirects (>{self._max_redirects})")
        safe_target = validate_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, safe_target)


def fetch_url(url: str, max_chars: int = 2000, timeout_s: int = 12) -> str:
    """Fetch a public HTTP(S) page safely with SSRF protection (incl. redirects) and byte cap."""
    safe_url = validate_public_url(url)
    req = urllib.request.Request(safe_url, headers={"User-Agent": "llama-cpu-proxy-agent/0.1"}, method="GET")
    opener = urllib.request.build_opener(_SafeRedirectHandler(max_redirects=3))
    with opener.open(req, timeout=timeout_s) as resp:  # noqa: S310
        raw = resp.read(128 * 1024).decode("utf-8", errors="ignore")
    return strip_html_text(raw)[:max_chars]


def _eval_ast(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_ast(node.left)
        right = _eval_ast(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("exponent too large")
        return float(_BIN_OPS[type(node.op)](left, right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return float(_UNARY_OPS[type(node.op)](_eval_ast(node.operand)))
    raise ValueError(f"unsupported expression node: {type(node).__name__}")


def safe_calc(expr: str) -> str:
    """Evaluate arithmetic expression safely without `eval()`."""
    tree = ast.parse(expr.strip(), mode="eval")
    val = _eval_ast(tree)
    return str(int(val)) if val.is_integer() else f"{val:.6g}"


def parse_tool_call(text: str) -> tuple[str, dict[str, Any]] | None:
    m = TOOL_BLOCK_RE.search(text)
    if not m:
        return None
    try:
        payload = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str):
        return None
    args = payload.get("args", {})
    if not isinstance(args, dict):
        return None
    return payload["name"], args


def execute_tool(workspace: Path, name: str, args: dict[str, Any], max_chars: int = 2000) -> str:
    """Execute a strictly read-only, workspace-sandboxed tool."""
    root = workspace.resolve()
    try:
        if name == "calc":
            return safe_calc(str(args.get("expr", "")))
        if name == "fetch_url":
            return fetch_url(str(args.get("url", "")), max_chars=max_chars)
        if name == "list_files":
            target = resolve_safe_path(root, args.get("path", "."))
            if not target.is_dir():
                return f"ERROR: not a directory: {args.get('path', '.')}"
            items = sorted(p.name + ("/" if p.is_dir() else "") for p in target.iterdir())
            return "\n".join(items[:100])[:max_chars] or "(empty)"
        if name == "read_file":
            target = resolve_safe_path(root, args.get("path", ""))
            if not target.is_file():
                return f"ERROR: file not found: {args.get('path', '')}"
            max_lines = max(1, min(int(args.get("max_lines", 80)), 200))
            lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()[:max_lines]
            return "\n".join(lines)[:max_chars]
        if name == "search_text":
            query = str(args.get("query", "")).strip()
            if not query:
                return "ERROR: empty query"
            target = resolve_safe_path(root, args.get("path", "."))
            ql = query.lower()
            hits: list[str] = []
            files = [target] if target.is_file() else sorted(target.rglob("*"))
            for f in files:
                if not f.is_file() or f.stat().st_size > 512_000:
                    continue
                if any(part.startswith(".git") for part in f.parts):
                    continue
                try:
                    for idx, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                        if ql in line.lower():
                            rel = f.relative_to(root)
                            hits.append(f"{rel}:{idx}: {line[:160]}")
                            if len(hits) >= 25:
                                return "\n".join(hits)[:max_chars]
                except OSError:
                    continue
            return "\n".join(hits)[:max_chars] if hits else "(no matches)"
        return f"ERROR: unknown tool: {name}"
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {exc}"


def compact_messages(messages: list[dict[str, str]], max_chars: int = 8000) -> list[dict[str, str]]:
    """Preserve system + initial user prompt + newest turns, compacting old tool outputs."""
    if sum(len(m.get("content", "")) for m in messages) <= max_chars or len(messages) <= 4:
        return messages
    head = messages[:2]
    tail = messages[-2:]
    middle = []
    for m in messages[2:-2]:
        content = m.get("content", "")
        if len(content) > 240:
            content = content[:200] + "\n...[compacted]"
        middle.append({"role": m["role"], "content": content})
    return head + middle + tail


def validate_loopback_url(endpoint: str) -> str:
    parsed = urllib.parse.urlparse(endpoint)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Invalid endpoint scheme: {parsed.scheme}")
    if (parsed.hostname or "") not in ALLOWED_HOSTS:
        raise ValueError(f"Refusing non-loopback endpoint: {endpoint}")
    return endpoint


def call_chat_completion(
    endpoint: str,
    messages: list[dict[str, str]],
    max_tokens: int = 384,
    temperature: float = 0.2,
    timeout_s: int = 180,
) -> str:
    url = validate_loopback_url(endpoint)
    body = json.dumps(
        {
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310
        data = json.loads(resp.read().decode("utf-8"))
    return str(data["choices"][0]["message"]["content"]).strip()


@dataclass
class AgentTrace:
    steps: list[dict[str, Any]] = field(default_factory=list)
    final_answer: str = ""


def run_agent_loop(
    task: str,
    workspace: Path,
    endpoint: str = "http://127.0.0.1:8091/v1/chat/completions",
    max_steps: int = 4,
    max_tokens: int = 384,
    self_verify: bool = True,
) -> AgentTrace:
    """Run Plan -> Act (tool) -> Observe -> optional Self-Verify loop."""
    messages: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": task},
    ]
    trace = AgentTrace()

    for step_idx in range(1, max_steps + 1):
        messages = compact_messages(messages)
        reply = call_chat_completion(endpoint, messages, max_tokens=max_tokens)
        tool = parse_tool_call(reply)
        if tool is None:
            trace.steps.append({"step": step_idx, "action": "answer", "content": reply})
            trace.final_answer = reply
            break
        name, args = tool
        obs = execute_tool(workspace, name, args)
        trace.steps.append({"step": step_idx, "action": "tool", "tool": name, "args": args, "observation": obs})
        messages.append({"role": "assistant", "content": reply})
        messages.append({"role": "user", "content": f"TOOL_RESULT ({name}):\n{obs}"})
    else:
        trace.final_answer = trace.steps[-1].get("content") or trace.steps[-1].get("observation", "")

    if self_verify and trace.final_answer:
        verify_msgs = compact_messages(
            messages
            + [
                {"role": "assistant", "content": trace.final_answer},
                {
                    "role": "user",
                    "content": (
                        "Verify your answer against tool observations above. "
                        "If anything is inaccurate or incomplete, output the corrected concise final answer; "
                        "otherwise repeat the concise verified final answer."
                    ),
                },
            ]
        )
        verified = call_chat_completion(endpoint, verify_msgs, max_tokens=max_tokens, temperature=0.0)
        trace.steps.append({"step": len(trace.steps) + 1, "action": "verify", "content": verified})
        trace.final_answer = verified

    return trace
