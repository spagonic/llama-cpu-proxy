# Security (Secure by Design)

Security controls actually implemented in `llama-cpu-proxy`:

## 1. Network Isolation and Authentication
- **Loopback-only engine**: `EngineConfig.validate()` in `llama_cpu_proxy/engine.py` rejects hosts other than `127.0.0.1`, `localhost`, or `::1`.
- **Constrained proxy upstream**: `make_handler()` in `llama_cpu_proxy/proxy.py` validates `upstream_url` via `validate_loopback_url()`.
- **Optional Bearer auth**: `llama-cpu-proxy proxy` accepts `--api-key` or `LLAMA_CPU_PROXY_API_KEY`; comparison uses constant-time `hmac.compare_digest` (`/health` exempt).
- **No secrets in repo**: never commit tokens or `.env` files; commits are checked by the `secret_guard.py` pre-commit hook.

## 2. HTTP Request Protection (`llama_cpu_proxy/proxy.py`)
- **`Content-Length` validation**: `parse_content_length()` rejects non-numeric or negative headers with `400 Bad Request`.
- **Body size limit**: `MAX_REQUEST_BYTES = 2 * 1024 * 1024` (`2 MiB`) protects low-RAM hosts from OOM (`413 Payload Too Large`).
- **Disconnect handling**: `BrokenPipeError` and `ConnectionResetError` are caught cleanly without tracebacks and send TCP `RST` (`SO_LINGER(1,0)`) upstream to free CPU immediately.
- **No sensitive content in logs**: `llama-cpu-proxy proxy` writes only numeric/flag metadata to `stderr` (`msgs_in`, `msgs`, `dropped_msgs`, `tools_in`, `tools_kept`, `reason`, `saved_tool_chars`, `capped_tokens`, `caveman`, `bytes_in`, `bytes_out`).

## 3. Local Agent Sandbox (`llama_cpu_proxy/agent.py`, `llama_cpu_proxy/models.py`)
- **Path traversal**: `resolve_safe_path()` enforces `Path.is_relative_to()` so every path stays inside the allowed directory (`workspace` or `models-dir`).
- **Read-only tools**: `execute_tool()` exposes only `list_files`, `read_file`, `search_text`, `calc`, and `fetch_url` (no file writes or shell execution).
- **Safe calculator**: `safe_calc()` evaluates arithmetic via `ast.parse(..., mode="eval")`, allowing only numeric literals/arithmetic operators and capping exponents (`abs(right) <= 100`).
- **SSRF protection with redirect checks**: `validate_public_url()` blocks schemes other than `http`/`https`, `localhost`, and private/loopback/link-local/multicast/reserved IPs. `_SafeRedirectHandler` re-validates every redirect hop (max `3` redirects).
- **No `shell=True`**: every subprocess in `llama_cpu_proxy/engine.py` and `llama_cpu_proxy/hardware.py` uses explicit argument lists with timeouts.

## 4. Built-in Tools Sandbox (`/tools`, `llama_cpu_proxy/tools.py`, `llama_cpu_proxy/memory.py`)
- **Explicit opt-in**: `/tools` is disabled by default and enabled only via `--builtin-tools` (plus Web UI user confirmation before execution).
- **`run_python` sandbox**: ephemeral temp directory, minimal secret-free env, kernel network namespace isolation (`unshare -rn` when available), `python3 -I`, POSIX `rlimit` caps (`CPU=5s`, `AS=256 MiB`, `FSIZE=1 MiB`, `NOFILE=32`), wall-clock timeout (`8s`), and `sys.addaudithook` blocking subprocesses, sockets, `ctypes`, and filesystem access outside the sandbox.
- **Persistent memory (`MemoryStore`)**: strictly parameterized SQLite queries, alphanumeric FTS5 query sanitizer, `0700` DB directory, metadata-only proxy logs (`event: "tool_exec"`, never logging code or memory contents).

## 5. Known Limits
- When `LLAMA_CPU_PROXY_API_KEY` is unset and `llama-cpu-proxy proxy` binds to `0.0.0.0`, anyone on the LAN can call the endpoint. Set `LLAMA_CPU_PROXY_API_KEY` or bind to `127.0.0.1` on untrusted networks.
- `--webui-mcp-proxy` on `ik_llama.cpp` exposes an experimental CORS proxy (`/cors-proxy`): enable it only on trusted networks.
