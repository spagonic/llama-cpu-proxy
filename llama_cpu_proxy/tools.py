"""Built-in sandboxed tools exposed via llama.cpp Web UI `/tools` contract.

Zero third-party dependencies (Python stdlib only):
- `run_python`: executes Python in an isolated temp dir with `unshare -rn` network
  isolation (when available), `python3 -I`, POSIX `rlimit` caps, and a strict
  `sys.addaudithook` blocking subprocesses, sockets, and filesystem access outside
  the sandbox temp directory.
- `memory_save` / `memory_search` / `memory_delete`: persistent SQLite FTS5 memory
  shared across chats.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

from .memory import MemoryStore

MAX_CODE_CHARS = 8000
MAX_OUTPUT_CHARS = 4000
DEFAULT_PYTHON_TIMEOUT_S = 8
DEFAULT_PYTHON_CPU_S = 5
DEFAULT_PYTHON_MEM_BYTES = 256 * 1024 * 1024
DEFAULT_PYTHON_FSIZE_BYTES = 1 * 1024 * 1024
DEFAULT_PYTHON_NOFILE = 32

_UNSHARE_NET_AVAILABLE: bool | None = None

_SANDBOX_BOOTSTRAP = r'''
import ast
import os
import resource
import sys
import sysconfig

TMPDIR = os.path.realpath(os.environ["LCP_SANDBOX_DIR"])
CPU_S = int(os.environ.get("LCP_CPU_S", "5"))
MEM_B = int(os.environ.get("LCP_MEM_B", str(256 * 1024 * 1024)))
FSIZE_B = int(os.environ.get("LCP_FSIZE_B", str(1 * 1024 * 1024)))
NOFILE = int(os.environ.get("LCP_NOFILE", "32"))

for lim, val in (
    (resource.RLIMIT_CPU, (CPU_S, CPU_S)),
    (resource.RLIMIT_AS, (MEM_B, MEM_B)),
    (resource.RLIMIT_FSIZE, (FSIZE_B, FSIZE_B)),
    (resource.RLIMIT_NOFILE, (NOFILE, NOFILE)),
):
    try:
        resource.setrlimit(lim, val)
    except (OSError, ValueError):
        pass

code = sys.stdin.read()

_dynamic_ro = []
for _p in (
    *sys.path,
    sysconfig.get_path("stdlib") or "",
    sysconfig.get_path("platstdlib") or "",
):
    if not _p:
        continue
    _rp = os.path.realpath(_p)
    if _rp not in ("/", "/usr", TMPDIR):
        _dynamic_ro.append(_rp)

ALLOWED_RO_PATHS = tuple(
    dict.fromkeys(
        [
            *_dynamic_ro,
            "/usr/lib/python3",
            "/usr/local/lib/python3",
            "/usr/lib/x86_64-linux-gnu",
            "/usr/lib/aarch64-linux-gnu",
            "/lib",
            "/usr/share/zoneinfo",
            "/etc/localtime",
            "/dev/null",
            "/dev/urandom",
        ]
    )
)

BLOCKED_EVENTS = frozenset(
    {
        "subprocess.Popen",
        "os.system",
        "os.popen",
        "os.fork",
        "os.forkpty",
        "os.spawn",
        "os.exec",
        "posix.fork",
        "pty.spawn",
        "multiprocessing.popen",
        "socket.connect",
        "socket.bind",
        "socket.getaddrinfo",
        "socket.sendmsg",
        "socket.sendto",
        "urllib.Request",
        "http.client.connect",
        "ftplib.connect",
        "smtplib.connect",
        "ctypes.dlopen",
        "ctypes.dlsym",
        "webbrowser.open",
        "os.kill",
        "os.killpg",
        "os.chmod",
        "os.chown",
        "os.link",
        "os.symlink",
    }
)

SANDBOX_WRITE_EVENTS = frozenset(
    {
        "os.remove",
        "os.unlink",
        "os.rmdir",
        "os.mkdir",
        "os.rename",
        "os.replace",
        "shutil.rmtree",
    }
)


def _in_sandbox(raw_path: object) -> bool:
    try:
        real = os.path.realpath(os.fsdecode(raw_path))
    except (TypeError, ValueError, OSError):
        return False
    return real == TMPDIR or real.startswith(TMPDIR + os.sep)


def _is_allowed_ro(raw_path: object) -> bool:
    try:
        real = os.path.realpath(os.fsdecode(raw_path))
    except (TypeError, ValueError, OSError):
        return False
    return any(real == p or real.startswith(p + os.sep) for p in ALLOWED_RO_PATHS)


def _audit(event: str, args: tuple) -> None:
    if event in BLOCKED_EVENTS:
        raise PermissionError(f"Blocked in sandbox: {event}")
    if event == "open":
        path, mode, flags = args
        if path is None or isinstance(path, int):
            return
        if _in_sandbox(path):
            return
        is_write = False
        if isinstance(mode, str) and any(ch in mode for ch in ("w", "a", "x", "+")):
            is_write = True
        if isinstance(flags, int) and (flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
            is_write = True
        if not is_write and _is_allowed_ro(path):
            return
        raise PermissionError("File access outside sandbox denied")
    if event in SANDBOX_WRITE_EVENTS:
        for arg in args:
            if isinstance(arg, (str, bytes, os.PathLike)) and not _in_sandbox(arg):
                raise PermissionError(f"Write outside sandbox denied: {event}")
    if event in ("os.listdir", "os.scandir"):
        target = args[0] if args else "."
        if target is None or isinstance(target, int):
            return
        if not (_in_sandbox(target) or _is_allowed_ro(target)):
            raise PermissionError(f"Directory listing outside sandbox denied: {event}")


sys.addaudithook(_audit)
tree = ast.parse(code, "<sandbox>", "exec")
ns = {"__name__": "__main__"}
if tree.body and isinstance(tree.body[-1], ast.Expr):
    last_expr = ast.Expression(tree.body.pop().value)
    if tree.body:
        exec(compile(tree, "<sandbox>", "exec"), ns)
    val = eval(compile(last_expr, "<sandbox>", "eval"), ns)
    if val is not None:
        print(val)
else:
    exec(compile(tree, "<sandbox>", "exec"), ns)
'''


def _has_unshare_net() -> bool:
    global _UNSHARE_NET_AVAILABLE
    if _UNSHARE_NET_AVAILABLE is not None:
        return _UNSHARE_NET_AVAILABLE
    unshare_bin = shutil.which("unshare")
    if not unshare_bin:
        _UNSHARE_NET_AVAILABLE = False
        return False
    try:
        proc = subprocess.run(
            [unshare_bin, "-rn", "/bin/true"],
            capture_output=True,
            timeout=3,
            check=False,
        )
        _UNSHARE_NET_AVAILABLE = proc.returncode == 0
    except OSError:
        _UNSHARE_NET_AVAILABLE = False
    return _UNSHARE_NET_AVAILABLE


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"


def run_python_sandbox(
    code: str,
    *,
    timeout_s: int = DEFAULT_PYTHON_TIMEOUT_S,
    cpu_s: int = DEFAULT_PYTHON_CPU_S,
    mem_bytes: int = DEFAULT_PYTHON_MEM_BYTES,
) -> dict[str, Any]:
    """Execute Python code in an isolated sandbox and return stdout/stderr/exit_code."""
    if not isinstance(code, str) or not code.strip():
        return {"ok": False, "error": "code must be a non-empty string"}
    if len(code) > MAX_CODE_CHARS:
        return {"ok": False, "error": f"code exceeds max length ({MAX_CODE_CHARS} chars)"}

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="lcp_sandbox_") as tmpdir:
        runner_path = os.path.join(tmpdir, "_lcp_runner.py")
        with open(runner_path, "w", encoding="utf-8") as fh:
            fh.write(_SANDBOX_BOOTSTRAP)
        os.chmod(runner_path, 0o600)

        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": tmpdir,
            "TMPDIR": tmpdir,
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "LCP_SANDBOX_DIR": tmpdir,
            "LCP_CPU_S": str(cpu_s),
            "LCP_MEM_B": str(mem_bytes),
            "LCP_FSIZE_B": str(DEFAULT_PYTHON_FSIZE_BYTES),
            "LCP_NOFILE": str(DEFAULT_PYTHON_NOFILE),
        }
        cmd = [sys.executable, "-I", runner_path]
        if _has_unshare_net():
            cmd = [shutil.which("unshare") or "unshare", "-rn", *cmd]

        try:
            proc = subprocess.run(
                cmd,
                input=code,
                text=True,
                capture_output=True,
                timeout=timeout_s,
                cwd=tmpdir,
                env=env,
                shell=False,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error": f"Execution timed out after {timeout_s}s",
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
        except OSError as exc:
            return {
                "ok": False,
                "error": f"Sandbox launch failed: {exc}",
                "duration_ms": int((time.monotonic() - started) * 1000),
            }

        duration_ms = int((time.monotonic() - started) * 1000)
        stdout = _truncate(proc.stdout or "")
        stderr = _truncate(proc.stderr or "")
        parts = [f"exit_code: {proc.returncode} ({duration_ms} ms)"]
        if stdout:
            parts.append(f"stdout:\n{stdout.rstrip()}")
        if stderr:
            if "SyntaxError:" in stderr:
                stderr = stderr.rstrip() + "\nTip: use \\n for newlines and ASCII operators (<=, >=, !=)."
            parts.append(f"stderr:\n{stderr.rstrip()}")
        if not stdout and not stderr:
            parts.append("stdout: (empty)")
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "duration_ms": duration_ms,
            "text": "\n".join(parts),
        }


class BuiltinToolRegistry:
    """Registry serving llama.cpp Web UI `/tools` GET/POST contract."""

    def __init__(
        self,
        *,
        enable_python: bool = True,
        memory_store: MemoryStore | None = None,
        python_timeout_s: int = DEFAULT_PYTHON_TIMEOUT_S,
    ) -> None:
        self.enable_python = enable_python
        self.memory_store = memory_store
        self.python_timeout_s = python_timeout_s

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        if self.enable_python:
            tools.append(
                {
                    "display_name": "Run Python (Sandbox)",
                    "tool": "run_python",
                    "type": "builtin",
                    "permissions": {"write": True},
                    "definition": {
                        "type": "function",
                        "function": {
                            "name": "run_python",
                            "description": (
                                "Execute Python 3 code in an offline sandbox to run, test, calculate, "
                                "or verify scripts. Returns exit_code, stdout, and stderr."
                            ),
                            "parameters": {
                                "type": "object",
                                "properties": {
                                    "code": {
                                        "type": "string",
                                        "description": "Valid Python 3 code using \\n for newlines and ASCII operators (<=, >=, !=).",
                                    }
                                },
                                "required": ["code"],
                            },
                        },
                    },
                }
            )
        if self.memory_store is not None:
            tools.extend(
                [
                    {
                        "display_name": "Save Memory",
                        "tool": "memory_save",
                        "type": "builtin",
                        "permissions": {"write": True},
                        "definition": {
                            "type": "function",
                            "function": {
                                "name": "memory_save",
                                "description": (
                                    "Save a fact, user preference, or learned note to persistent "
                                    "cross-chat memory so it is remembered in future conversations."
                                ),
                                "parameters": {
                                    "type": "object",
                                    "properties": {
                                        "fact": {
                                            "type": "string",
                                            "description": "Concise fact or preference to remember.",
                                        },
                                        "tags": {
                                            "type": "string",
                                            "description": "Optional comma-separated keywords/tags.",
                                        },
                                    },
                                    "required": ["fact"],
                                },
                            },
                        },
                    },
                    {
                        "display_name": "Search Memory",
                        "tool": "memory_search",
                        "type": "builtin",
                        "permissions": {"write": False},
                        "definition": {
                            "type": "function",
                            "function": {
                                "name": "memory_search",
                                "description": (
                                    "Search persistent cross-chat memory for saved facts, preferences, "
                                    "or notes. Leave query empty to list the most recent memories."
                                ),
                                "parameters": {
                                    "type": "object",
                                    "properties": {
                                        "query": {
                                            "type": "string",
                                            "description": "Keywords to search (empty lists latest).",
                                        },
                                        "limit": {
                                            "type": "integer",
                                            "description": "Max results (1-20, default 5).",
                                        },
                                    },
                                    "required": [],
                                },
                            },
                        },
                    },
                    {
                        "display_name": "Delete Memory",
                        "tool": "memory_delete",
                        "type": "builtin",
                        "permissions": {"write": True},
                        "definition": {
                            "type": "function",
                            "function": {
                                "name": "memory_delete",
                                "description": "Delete an outdated or incorrect saved memory by its numeric ID.",
                                "parameters": {
                                    "type": "object",
                                    "properties": {
                                        "id": {
                                            "type": "integer",
                                            "description": "Numeric ID of the memory entry to remove.",
                                        }
                                    },
                                    "required": ["id"],
                                },
                            },
                        },
                    },
                ]
            )
        return tools

    def execute(self, tool_name: str, params: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Execute a built-in tool. Returns `(response_json, ok)`."""
        if not isinstance(params, dict):
            return {"error": "params must be a JSON object"}, False

        if tool_name == "run_python" and self.enable_python:
            code = params.get("code", "")
            res = run_python_sandbox(code, timeout_s=self.python_timeout_s)
            if "error" in res:
                return {"error": res["error"]}, False
            return {"plain_text_response": res["text"]}, bool(res["ok"])

        if self.memory_store is not None:
            if tool_name == "memory_save":
                try:
                    saved = self.memory_store.save(
                        str(params.get("fact", "")),
                        params.get("tags", ""),
                    )
                except ValueError as exc:
                    return {"error": str(exc)}, False
                status = "Updated existing memory" if saved.get("deduplicated") else "Saved memory"
                return {
                    "plain_text_response": f"{status} #{saved['id']}: {saved['fact']}"
                }, True

            if tool_name == "memory_search":
                query = str(params.get("query", "") or "")
                try:
                    limit = int(params.get("limit", 5) or 5)
                except (TypeError, ValueError):
                    limit = 5
                items = self.memory_store.search(query, limit=limit)
                if not items:
                    return {"plain_text_response": "No matching memories found."}, True
                lines = [
                    f"#{it['id']}: {it['fact']}" + (f" [{it['tags']}]" if it.get("tags") else "")
                    for it in items
                ]
                return {"plain_text_response": "\n".join(lines)}, True

            if tool_name == "memory_delete":
                try:
                    mid = int(params.get("id"))
                except (TypeError, ValueError):
                    return {"error": "id must be an integer"}, False
                deleted = self.memory_store.delete(mid)
                if not deleted:
                    return {"error": f"Memory #{mid} not found"}, False
                return {"plain_text_response": f"Deleted memory #{mid}"}, True

        return {"error": f"Unknown or disabled tool: {tool_name}"}, False
