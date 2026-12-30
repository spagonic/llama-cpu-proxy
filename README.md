**English** | [Italiano](README.it.md)

# llama-cpu-proxy

[![CI](https://github.com/spagonic/llama-cpu-proxy/actions/workflows/ci.yml/badge.svg)](https://github.com/spagonic/llama-cpu-proxy/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/spagonic/llama-cpu-proxy)](https://github.com/spagonic/llama-cpu-proxy/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

**Run local LLMs fast on low-RAM, CPU-only machines (e.g. Intel N100, 8 GB RAM) — even with MCP tools connected.**

`llama-cpu-proxy` is a zero-dependency Python 3.10+ manager and optimizing HTTP/SSE proxy that sits in front of `ik_llama.cpp` or `llama.cpp`. It keeps RAM usage flat, prevents context-overflow errors, cuts unused MCP tool overhead, keeps chat history fast without forgetting earlier facts, and optionally enforces concise replies (`--caveman`) to slash CPU generation time.

---

## Why a Proxy? (`llama.cpp` already runs in 8 GB)

`llama.cpp` / `ik_llama.cpp` alone run comfortably inside 8 GB RAM for short, plain chats (`3.32 GiB` RSS, `0 kB` swap). The bottleneck is **CPU latency**, not RAM, when a browser Web UI sends heavy requests:
- **Always-on MCP schemas** (~`1,550` tokens on every message) → `82.56s` just to answer `"6*7"` vs **`1.53s`** via proxy (**`54×` faster**).
- **Large tool outputs (`>8 KB`) & long history** → `>240s` timeouts or lost facts when blindly truncated; proxy compacts old tool outputs and keeps `3/3` keyword recall in `4.36–5.04s`.
- **Verbose replies at ~`6 t/s`** → `350` tokens take `~60s`; `--caveman` cuts output tokens by **`78.4%`** (**`3.82×` faster**).
- **Instant Stop** → sends TCP `RST` (`SO_LINGER(1,0)`) so generation stops immediately when the browser disconnects.

If you only use a clean CLI/API client with no MCP tools and short prompts, you can connect directly to `ik_llama.cpp -rtr` on `:8001` and skip the proxy.

---

## Measured Benefits

Benchmarked on Intel N100 (4 cores, 8 GB RAM, CPU-only) with `Qwen3-4B-Instruct-2507-Q4_K_M`:

| Scenario | Baseline | With `llama-cpu-proxy` proxy + `ik_llama.cpp -rtr` | Gain |
|---|---:|---:|---|
| Chat with 6 MCP tools attached (cold) | `82.56s` (`1,580` tok) | **`1.53s`** (`25` tok) | **`54×` faster** |
| 30-message chat (recall facts from turns 1–3) | `42.08s` (or `0/3` if truncated) | **`4.36–5.04s`** (`3/3` recalled) | **`8–9×` faster, `-68%` tok** |
| Concise replies (`--caveman`, 4 questions) | `242.00s` (`1,400` tok) | **`63.39s`** (`302` tok) | **`3.82×` faster (`-78.4%` tok)** |
| Decode speed (`tg`) | `1.6 t/s` bloated / `5.5 t/s` vanilla | **`7.2–8.7 t/s`** | **Up to `5×` faster** |
| Long reply (`160` tokens) | `163.89s` | **`28.03s`** | **`5.8×` faster** |
| Server RAM / Swap | `3.65 GiB` + `38 MiB` swap | **`3.32 GiB`**, **`0 kB` swap** | **No swap thrashing** |

---

## Architecture

```mermaid
flowchart LR
    UI["Browser Web UI / API Client"] -->|":8000"| Proxy["llama-cpu-proxy Proxy (llama_cpu_proxy/proxy.py)"]
    Proxy -->|":8001 (loopback)"| Engine["ik_llama.cpp / llama.cpp"]
    Engine --> Model["GGUF Model (Q4_K_M, CPU mmap)"]
```

Every `POST /v1/chat/completions` passes through `llama_cpu_proxy/proxy.py`:
1. **Security bounds** — optional Bearer auth (`LLAMA_CPU_PROXY_API_KEY`), strict `Content-Length` check (`2 MiB` max).
2. **Tool-output compaction** — trims past `role: "tool"` outputs to `800` chars and active ones to `6,000` chars.
3. **Rolling history + keyword recall** — sends the last `8` messages (`≤ 4,500` chars) plus up to `2` older keyword-matching turns inserted **right before the latest `user` message** to preserve KV prefix caching. *(Your browser still holds the full chat.)*
4. **Optional Caveman mode (`--caveman`)** — injects an idempotent concise-reply directive into the leading `system` message.
5. **Lazy MCP tool pruning & schema minification** — drops all `tools` on plain questions; keeps only the top `2` relevant tools (with stripped `$schema`/`title`/`examples` and shortened descriptions) when the prompt needs search, URLs, or continues a tool loop.
6. **Safety cap & instant abort** — defaults unlimited `max_tokens` to `1,024`, logs metadata-only JSON, and sends TCP `RST` (`SO_LINGER(1,0)`) to the engine if the client disconnects or clicks Stop.

See [docs/en/architecture.md](docs/en/architecture.md) for full diagrams and module internals.

---

## Installation

### Prerequisites
- **Linux** (x86_64 with AVX2 / AVX-VNNI recommended)
- **Python 3.10+** (standard library only — no `pip install`)
- **Inference engine**: [`ik_llama.cpp`](https://github.com/ikawrakow/ik_llama.cpp) (recommended, ~8–10% faster on CPU) or [`llama.cpp`](https://github.com/ggml-org/llama.cpp)

### 1. Clone `llama-cpu-proxy`
```bash
git clone https://github.com/spagonic/llama-cpu-proxy.git
cd llama-cpu-proxy
```

### 2. Build `ik_llama.cpp` (CPU-only)
```bash
sudo apt-get update && sudo apt-get install -y build-essential cmake git
sudo mkdir -p /opt/ik_llama.cpp && sudo chown "$USER":"$USER" /opt/ik_llama.cpp
git clone --depth 1 https://github.com/ikawrakow/ik_llama.cpp.git /opt/ik_llama.cpp
cd /opt/ik_llama.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=ON
cmake --build build --target llama-server llama-bench --config Release -j4
```

### 3. Download a GGUF Model
Place your `.gguf` file in `~/models/`. For 8 GB RAM CPU-only, **`Qwen3-4B-Instruct-2507-Q4_K_M.gguf`** (~2.3 GiB) is the recommended balance of quality, tool calling, and speed.

---

## Quick Start

**Terminal 1 — Inference server (loopback only, port `8001`):**
```bash
/opt/ik_llama.cpp/build/bin/llama-server \
  -m ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
  -t 4 -c 16384 -np 1 -b 256 -ub 256 -ngl 0 -rtr \
  -fa on -ctk q8_0 -ctv q4_0 --cache-ram 512 \
  --context-shift on --reasoning off \
  --webui llamacpp --webui-mcp-proxy \
  --host 127.0.0.1 --port 8001
```

**Terminal 2 — `llama-cpu-proxy` optimizing proxy (port `8000`):**
```bash
python3 -m llama_cpu_proxy.cli proxy \
  --host 127.0.0.1 --port 8000 \
  --upstream http://127.0.0.1:8001 \
  --caveman
```

Open **`http://127.0.0.1:8000`** in your browser.

---

## CLI Commands

| Command | Description |
|---|---|
| `llama-cpu-proxy status` | Probe CPU model/flags, RAM budget, disk space, OpenCL GPUs, and engine binaries |
| `llama-cpu-proxy models` | List single and sharded (`.gguf` split) models in `~/models` |
| `llama-cpu-proxy split <src> <prefix>` | Split a GGUF model into smaller disk shards (`llama-gguf-split`) |
| `llama-cpu-proxy bench <model>` | Benchmark CPU, Flash Attention, KV quantization, and optional OpenCL GPU |
| `llama-cpu-proxy serve <model>` | Launch loopback `llama-server` directly (defaults: `127.0.0.1:8091`, `-c 16384 -np 1`) |
| `llama-cpu-proxy run <model> -p "..."` | Run a one-shot prompt via `llama-completion` / `llama-cli` |
| `llama-cpu-proxy agent "<task>"` | Run a sandboxed, read-only local agent loop (`Plan → Act → Observe → Verify`) |
| `llama-cpu-proxy proxy` | Start the optimizing HTTP/SSE proxy (`--caveman`, `--no-prune-tools`, `--max-tokens-cap`, `--api-key`) |

Invoke via `python3 -m llama_cpu_proxy.cli <command>`.

---

## Tests & Benchmarks

```bash
python3 -m unittest discover -s tests -v
PYTHONPATH=. python3 scripts/bench_full.py --only S3 --timeout 180
```

## Environment Variables

| Variable | Purpose | Default |
|---|---|---|
| `LLAMA_CPU_PROXY_BIN_DIR` | Directory containing `llama.cpp` binaries | `/opt/llama.cpp/build/bin` |
| `LLAMA_CPU_PROXY_MODELS_DIR` | Directory containing `.gguf` models | `~/models` |
| `LLAMA_CPU_PROXY_API_KEY` | Optional Bearer token for `llama-cpu-proxy proxy` (`/health` exempt) | *(disabled)* |

## Documentation
- [docs/en/architecture.md](docs/en/architecture.md) — Architecture, modules, diagrams, and proxy/agent logic
- [docs/en/benchmarks.md](docs/en/benchmarks.md) — Full benchmark suite (`S1–S4`, engines, KV profiles, `GGML_LTO`, `--caveman`) with charts
- [docs/en/runbook.md](docs/en/runbook.md) — Setup, systemd services, benchmarks, and troubleshooting
- [docs/en/security.md](docs/en/security.md) — Security controls implemented in code
- [docs/en/decisions.md](docs/en/decisions.md) — Architecture Decision Records (`ADR-001`–`ADR-007`)
- [docs/en/lessons.md](docs/en/lessons.md) — Verified technical lessons and root causes
- [docs/en/glossary.md](docs/en/glossary.md) — Key terms and definitions

Italian documentation: [README.it.md](README.it.md) · [docs/it/](docs/it/)
