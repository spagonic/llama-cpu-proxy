# Operational Runbook

## 1. Prerequisites and Engine Build (`ik_llama.cpp`)

```bash
sudo apt-get update && sudo apt-get install -y build-essential cmake git
sudo mkdir -p /opt/ik_llama.cpp && sudo chown "$USER":"$USER" /opt/ik_llama.cpp
git clone --depth 1 https://github.com/ikawrakow/ik_llama.cpp.git /opt/ik_llama.cpp
cd /opt/ik_llama.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=ON
cmake --build build --target llama-server llama-bench --config Release -j4
```

> Note: keep `GGML_LTO=OFF` (default). On N100, `-DGGML_LTO=ON` gave no measured gain (`24.50/5.80` vs `24.59/5.94 t/s`, see [benchmarks.md](benchmarks.md)).

## 2. Core CLI Commands

```bash
python3 -m llama_cpu_proxy.cli status
python3 -m llama_cpu_proxy.cli models
python3 -m llama_cpu_proxy.cli split model.gguf shards/model --max-size-mb 512 --dry-run
python3 -m llama_cpu_proxy.cli bench ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf
python3 -m llama_cpu_proxy.cli serve ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf --port 8091
python3 -m llama_cpu_proxy.cli proxy --host 127.0.0.1 --port 8000 --upstream http://127.0.0.1:8001 --caveman
python3 -m llama_cpu_proxy.cli agent "List files in llama_cpu_proxy/ and explain bench.py" --workspace . --endpoint http://127.0.0.1:8091/v1/chat/completions
```

Useful `llama-cpu-proxy proxy` flags:
- `--caveman`: enables server-side ultra-concise replies (`-78%` output tokens).
- `--builtin-tools`: exposes native `/tools` endpoint for the Web UI (sandboxed `run_python` + SQLite FTS5 `memory_save`/`memory_search`/`memory_delete`) with cross-chat auto-recall.
- `--memory-db PATH`: SQLite FTS5 memory DB path (defaults to `~/.local/share/llama-cpu-proxy/memory.db` with `--builtin-tools`; `none` disables).
- `--no-python-tool`: disables `run_python` while keeping memory tools enabled.
- `--no-prune-tools`: disables lazy MCP pruning and per-tool filtering.
- `--max-tokens-cap N`: sets default cap when `max_tokens` is missing or `≤ 0` (`0` disables).
- `--api-key TOKEN`: enables Bearer authentication (or via `LLAMA_CPU_PROXY_API_KEY`).

## 3. Reference `systemd` Services

- **LLM engine (`llama-cpu-engine.service`, `127.0.0.1:8001`)**:
  ```bash
  /opt/ik_llama.cpp/build/bin/llama-server \
    -m ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
    -t 4 -c 16384 -np 1 -b 256 -ub 256 -ngl 0 -rtr \
    -fa on -ctk q8_0 -ctv q4_0 --cache-ram 512 \
    --slot-save-path ~/.cache/llama-cpu-proxy/slots \
    --context-shift on --reasoning off --jinja \
    --webui llamacpp --webui-mcp-proxy \
    --host 127.0.0.1 --port 8001
  ```
  > Recommended `[Service]` directives with `-rtr` (repacked weights live in anonymous RAM): `Nice=-5`, `MemorySwapMax=0`, `MemoryLow=3500M` (cgroup v2) to prevent model swap-out after idle periods. `--jinja` is required for OpenAI tool calling.
- **Proxy (`llama-cpu-proxy.service`, `0.0.0.0:8000`)**:
  ```bash
  /usr/bin/python3 -m llama_cpu_proxy.cli proxy \
    --host 0.0.0.0 --port 8000 \
    --upstream http://127.0.0.1:8001 --caveman --builtin-tools
  ```
- Quick rollback to vanilla `llama.cpp`: point the engine's `ExecStart` to `/opt/llama.cpp/build/bin/llama-server` (remove `-rtr` and `--webui llamacpp --webui-mcp-proxy`).

## 4. Tests and Benchmarks

```bash
python3 -m unittest discover -s tests -v
PYTHONPATH=. python3 scripts/bench_full.py --only S3 --timeout 180
PYTHONPATH=. python3 scripts/bench_full.py --out tmp/bench_full_report.json
```

## 5. Environment Variables

| Variable | Purpose | Default |
|---|---|---|
| `LLAMA_CPU_PROXY_BIN_DIR` | Directory containing `llama.cpp` binaries | `/opt/llama.cpp/build/bin` |
| `LLAMA_CPU_PROXY_MODELS_DIR` | Directory containing `.gguf` models | `~/models` |
| `LLAMA_CPU_PROXY_API_KEY` | Optional Bearer token for `llama-cpu-proxy proxy` | *(disabled)* |

## 6. Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| `exceeds available context size` error | Single prompt exceeds `-c` | Verify `-c 16384` on `llama-server` and point the browser to `:8000` (proxy), not `:8001`. |
| Slow reply with MCP enabled | MCP schemas or long history bypassing proxy | Route browser traffic through `llama-cpu-proxy proxy` (`:8000`) with pruning enabled (default). |
| `ik_llama.cpp` Web UI missing MCP | Modern frontend flags missing | Add `--webui llamacpp --webui-mcp-proxy` to the `llama-server` service and press `Ctrl+Shift+R`. |
| CORS error on external MCP server | Browser blocks cross-origin request | Enable `Use llama-server proxy` in the Web UI MCP server settings. |
| Verbose replies on CPU | Output length unconstrained | Start `llama-cpu-proxy proxy` with `--caveman`. |
| `413 Payload Too Large` on POST | Request body > `2 MiB` | Reduce history/attachments or route through the proxy to compact. |
| Generation continues after Stop | Client connected directly to `llama-server` | Route through `llama-cpu-proxy proxy` (sends TCP `RST` on disconnect). |
| Sudden drop to `<2 t/s` or prefill >20s | `-rtr` weight swap-out after idle or host CPU contention (LXC/VM) | Set `MemorySwapMax=0` + `MemoryLow=3500M` on the engine `systemd` unit; check `/proc/pressure/cpu` and `uptime` (consider `-t 3` on contended hosts). |
