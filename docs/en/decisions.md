# Architecture Decision Records (ADR)

| ID | Date | Status | Title |
|---|---|---|---|
| ADR-001 | 2026-12-29 | Accepted | Zero-dependency Python stdlib manager over `llama.cpp` |
| ADR-002 | 2026-12-29 | Accepted | CPU-only (`-ngl 0`) with `Qwen3-4B-Instruct-2507-Q4_K_M` on 8 GB RAM |
| ADR-003 | 2026-12-29 | Accepted | Proxy `:8000` → loopback engine `:8001` (CLI default `:8091`) |
| ADR-004 | 2026-12-30 | Accepted | Single-slot `16384` context, KV `-ctk q8_0 -ctv q4_0`, `--cache-ram 512`, lazy MCP pruning/minification |
| ADR-005 | 2026-12-30 | Accepted | Pre-`user` keyword recall, `-b 256 -ub 256`, and `scripts/bench_full.py` suite |
| ADR-006 | 2026-12-30 | Accepted | Production on `ik_llama.cpp -rtr` (`GGML_LTO=OFF`) with `--webui llamacpp --webui-mcp-proxy` |
| ADR-007 | 2026-12-30 | Accepted | Server-side Caveman mode (`--caveman`) in `llama-cpu-proxy proxy` |

---

## ADR-001 — Zero-dependency Python stdlib manager over `llama.cpp`
- **Decision**: Use a zero-dependency Python 3.10+ package (`llama_cpu_proxy/`) to manage hardware probing, GGUF models, benchmarks, the optimizing proxy, and the local agent over native C++ binaries.
- **Rationale**: Minimal memory footprint on low-RAM hosts and direct access to AVX2/AVX-VNNI kernels, `mmap`, and an OpenAI-compatible server.

## ADR-002 — CPU-only (`-ngl 0`) with `Qwen3-4B-Instruct-2507-Q4_K_M`
- **Decision**: Default to CPU-only with `--reasoning off` on shared-memory hosts (Intel N100, 8 GB RAM).
- **Rationale**: Shared DDR bandwidth caps iGPU offload below native CPU throughput (`AVX2/AVX-VNNI`).

## ADR-003 — Proxy `:8000` → loopback engine `:8001`
- **Decision**: Keep the engine bound strictly to `127.0.0.1` (`:8001` in service, `:8091` from CLI `llama-cpu-proxy serve`). Client traffic enters via `llama-cpu-proxy proxy` (`:8000`).
- **Rationale**: Security isolation and a single place for payload optimization, body limits, and stream abort handling.

## ADR-004 — Single-slot `16384`, KV `q8_0/q4_0`, `--cache-ram 512`, and MCP optimization
- **Decision**: Run `-c 16384 -np 1 -fa on -ctk q8_0 -ctv q4_0 --cache-ram 512 --context-shift on` and apply lazy MCP pruning, top-2 selection, JSON Schema minification, `role: "tool"` compaction, `max_tokens=1024` cap, and TCP `RST` abort in `llama_cpu_proxy/proxy.py`.
- **Rationale**: Eliminates context-overflow errors, drops swap to zero on 8 GB hosts, and speeds up plain chat with 6 MCP tools attached from `82.56s` to `1.53s` (`54×`).

## ADR-005 — Pre-`user` recall placement and `-b 256 -ub 256`
- **Decision**: Insert the top `2` recalled older turns immediately before the latest `user` message (never after `system`) and use `256/256` batch sizes. Promote `scripts/bench_full.py`.
- **Rationale**: Preserves `3/3` recall on 30-message chats (vs `0/3` with a bare window), lifts KV cache hits (`22 → 184` tokens), cuts latency (`12s → 4.3–5.0s`), and keeps progress bar and Stop responsive.

## ADR-006 — Production on `ik_llama.cpp -rtr` with modern Web UI
- **Decision**: Run `/opt/ik_llama.cpp/build/bin/llama-server` with `-rtr --webui llamacpp --webui-mcp-proxy` and `GGML_LTO=OFF` (default), keeping `/opt/llama.cpp` available for instant rollback.
- **Rationale**: Uncontended sequential benchmarks measured `ik_llama.cpp -rtr` at `+8.0%` prefill and `+9.8%` decode (live `S3`: `7.20–8.69 t/s`, `VmRSS=3.32 GiB`, `0 kB` swap) while preserving the modern Svelte Web UI with MCP. `GGML_LTO=ON` was tested and rejected (`24.50/5.80` vs `24.59/5.94 t/s`, `-0.37%`/`-2.36%`). `-DGGML_NATIVE=ON` already enables `HAVE_VNNI256` (`__AVXVNNI__`) for `Q4_K_R4` kernels.

## ADR-007 — Server-side Caveman mode (`--caveman`)
- **Decision**: Add `--caveman` to `llama-cpu-proxy proxy` to idempotently inject `CAVEMAN_SYSTEM_PROMPT` into the leading `system` message; enable it on the proxy service.
- **Rationale**: Live benchmark across 4 realistic questions (`max_tokens=350`, `temp=0.0`): **`-78.4%` output tokens** (`1,400 → 302`), total time reduced from **`242.00s` to `63.39s` (`3.82×` faster)** while keeping commands and code intact.
