# Architecture of `llama-cpu-proxy`

## 1. Purpose and Design Principles
`llama-cpu-proxy` runs local LLMs smoothly on **low-RAM, CPU-only hardware** (for example, 4-core x86_64, 8 GB RAM) while keeping latency and memory flat even with MCP tools attached and long conversations.

- **Zero Python dependencies**: all modules in `llama_cpu_proxy/` use only the Python 3.10+ standard library.
- **External inference engine**: delegates model execution to `ik_llama.cpp` (recommended) or `llama.cpp` over an OpenAI-compatible HTTP endpoint (`/v1/chat/completions`).
- **Secure by default**: no `shell=True`, loopback-only binding for `llama-cpu-proxy serve`, path-traversal validation, read-only agent sandbox, and SSRF guard with redirect re-validation for `llama-cpu-proxy agent`.

## 2. Module Map (`llama_cpu_proxy/`)

| Module | Key Functions / Classes | Responsibility |
|---|---|---|
| `llama_cpu_proxy/__init__.py` | `__version__` | Package version (`0.1.0`). |
| `llama_cpu_proxy/hardware.py` | `HardwareProfile`, `OpenCLDevice`, `parse_cpuinfo`, `parse_meminfo`, `parse_clinfo_list`, `probe_opencl`, `probe_hardware` | Reads `/proc/cpuinfo`, `/proc/meminfo`, disk space, and `clinfo -l`; computes `ram_budget_mb()` (reserving 1,024 MB for the OS) and `recommended_threads` (`cores` if ≤4, else `cores - 1`). |
| `llama_cpu_proxy/models.py` | `ModelEntry`, `SHARD_RE`, `resolve_safe_path`, `scan_models`, `split_plan_args` | Scans single or sharded `.gguf` files (`-00001-of-0000N.gguf`), blocks path traversal outside the models directory, and builds arguments for `llama-gguf-split`. |
| `llama_cpu_proxy/engine.py` | `EngineConfig`, `VALID_KV_TYPES`, `VALID_FA_MODES`, `find_binary`, `build_server_cmd`, `build_cli_cmd`, `build_bench_cmd`, `run_checked` | Builds validated argument vectors for `llama-server`, `llama-completion`/`llama-cli`, and `llama-bench`. Server defaults: `127.0.0.1:8091`, `ctx_size=16384`, `parallel=1`, `batch_size=256`, `ubatch_size=256`, `flash_attn="on"`, `cache_type_k="q8_0"`, `cache_type_v="q4_0"`, `cache_ram_mib=512`, `context_shift=True`, `mmap=True`. |
| `llama_cpu_proxy/bench.py` | `BenchProfile`, `BenchResult`, `parse_llama_bench_json`, `benchmark_profiles`, `pick_best` | Runs `llama-bench -o json` across CPU profiles (`f16`, `q8_0`, `q4_0`) and optional hybrid/GPU profiles, selecting the best by `(tg_tps, pp_tps)`. |
| `llama_cpu_proxy/agent.py` | `SYSTEM_PROMPT`, `AgentTrace`, `safe_calc`, `validate_public_url`, `_SafeRedirectHandler`, `fetch_url`, `parse_tool_call`, `execute_tool`, `compact_messages`, `validate_loopback_url`, `call_chat_completion`, `run_agent_loop` | Read-only agentic loop (`list_files`, `read_file`, `search_text`, `calc`, `fetch_url`) against a strictly loopback endpoint, with automatic compaction and optional `self_verify`. |
| `llama_cpu_proxy/memory.py` | `MemoryStore`, `DEFAULT_MEMORY_DB` | Persistent cross-chat memory backed by SQLite FTS5 (`WAL`, parameterized SQL, deduplication, BM25 `recall_message`). |
| `llama_cpu_proxy/tools.py` | `BuiltinToolRegistry`, `run_python_sandbox` | Native Web UI tools (`GET/POST /tools`): sandboxed `run_python` (`unshare -rn`, `python3 -I`, `rlimit`, `sys.addaudithook`) plus `memory_save` / `memory_search` / `memory_delete`. |
| `llama_cpu_proxy/proxy.py` | `parse_content_length`, `compact_tools`, `compact_tool_messages`, `recall_relevant_turns`, `compact_history`, `should_include_tools`, `select_relevant_tools`, `inject_caveman_prompt`, `inject_memory_recall`, `optimize_chat_payload`, `make_handler`, `run_proxy` | Transparent HTTP/SSE proxy in front of `llama-server`: input guards, lazy MCP pruning/filtering/minification, rolling window + pre-`user` recall, automatic cross-chat memory recall, native `/tools` endpoint, `--caveman` mode, `max_tokens=1024` cap, metadata-only JSON logging, and TCP `RST` abort on disconnect. |
| `llama_cpu_proxy/cli.py` | `build_parser`, `main`, `cmd_*` | CLI entry point for `status`, `models`, `split`, `bench`, `serve`, `run`, `agent`, `proxy`. |

## 3. Runtime Flow

```mermaid
flowchart LR
    Client["Browser Web UI / API Client"] -->|":8000"| Proxy["llama-cpu-proxy proxy"]
    Proxy -->|":8001 (loopback)"| Server["ik_llama.cpp / llama.cpp"]
    Server --> Model["GGUF Model (Q4_K_M, mmap)"]
    Server --> KV["KV Cache (16k, q8_0/q4_0, RAM 512 MiB)"]
```

- With `ik_llama.cpp`, enable `--webui llamacpp --webui-mcp-proxy` to expose the modern Web UI with MCP support and `/cors-proxy`.
- The Web UI keeps the full conversation client-side (IndexedDB); the proxy optimizes only the request payload sent to the engine for the current turn.

## 4. Internal Pipeline of `llama_cpu_proxy/proxy.py`

Every `POST /v1/chat/completions` flows through these stages in order (`optimize_chat_payload`):

```mermaid
flowchart TD
    A["POST /v1/chat/completions"] --> B["Optional Bearer auth (/health exempt) + Content-Length <= 2 MiB"]
    B --> C["compact_tool_messages: old role=tool <= 800 chars, active <= 6000 chars"]
    C --> D["compact_history: last 8 msgs (<= 4500 chars) + top-2 older matching msgs before latest user"]
    D --> E["inject_caveman_prompt (only when --caveman is enabled, idempotent in leading system)"]
    E --> F{"tools present?"}
    F -->|"No / unnecessary"| G["Drop tools, tool_choice, parallel_tool_calls"]
    F -->|"Needed"| H["select_relevant_tools (max 2 outside tool loop) + compact_tools"]
    G --> I["Cap max_tokens=1024 when missing or <= 0"]
    H --> I
    I --> J["Metadata-only JSON log on stderr + forward with TCP_NODELAY"]
    J --> K{"Client disconnect / Stop?"}
    K -->|Yes| L["SO_LINGER(1,0) TCP RST -> immediate CPU stop"]
    K -->|No| M["Transparent SSE streaming"]
```

### Critical Logic Details
- **Lazy tool forwarding (`should_include_tools`)**: keeps `tools` only when:
  1. one of the last 2 messages has `role == "tool"` or `tool_calls` (active tool loop);
  2. the latest `user` message contains a URL (`URL_RE`) or domain (`DOMAIN_RE`);
  3. the latest `user` message matches tool/action intent keywords (`TOOL_INTENT_RE`);
  4. the latest `user` message explicitly names a tool (length ≥ 4 chars).
- **Schema minification (`compact_tools`)**: strips `$schema`, `title`, `examples`, and `example`, and trims descriptions (`180` chars per tool, `96` chars per parameter) while preserving names, types, enums, and `required`.
- **Zero-extra-LLM-call recall (`recall_relevant_turns`)**: extracts English/Italian stopword-filtered keywords from turns outside the rolling window and inserts the top `2` matching turns **immediately before the latest `user` message**.

```mermaid
flowchart LR
    subgraph Bad["Top insertion (breaks KV cache)"]
        direction LR
        S1["system"] --> R1["variable recalls"] --> H1["recent msgs (recomputed)"] --> U1["latest prompt"]
    end
    subgraph Good["Pre-user insertion (preserves KV cache)"]
        direction LR
        S2["system"] --> H2["recent msgs (cache HIT)"] --> R2["variable recalls"] --> U2["latest prompt"]
    end
```

- **Caveman mode (`inject_caveman_prompt`)**: when `--caveman` is enabled, appends `CAVEMAN_SYSTEM_PROMPT` to the leading `system` message (or creates one if absent). It is idempotent and keeps the static prefix unchanged so KV prefix caching stays intact.

## 5. Agentic Loop (`llama_cpu_proxy/agent.py`)

```mermaid
sequenceDiagram
    participant U as User (CLI)
    participant A as llama-cpu-proxy agent
    participant M as Loopback LLM
    participant T as Read-only tools

    U->>A: task + workspace
    loop 1..max_steps
        A->>M: compact_messages() -> /v1/chat/completions
        M-->>A: text or ```tool JSON block
        alt Tool block
            A->>T: execute_tool (sandbox)
            T-->>A: observation (truncated to max_chars=2000)
        else Final answer
            A->>A: break
        end
    end
    opt self_verify=True
        A->>M: verify answer against observations
        M-->>A: verified final answer
    end
    A-->>U: AgentTrace(steps, final_answer)
```

## 6. Technical Constraints
- On shared-memory CPUs, DDR bandwidth caps both prefill and token decode; `AVX2/AVX-VNNI` (`-ngl 0`) outperforms iGPU offload on decode.
- Asymmetric KV quantization (`-ctk q8_0 -ctv q4_0`) halves V-cache RAM relative to `q8_0/q8_0` while preserving quality and throughput.
- `llama-cpu-proxy proxy` emits compact JSON (`separators=(",", ":")`) and logs only numeric/flag metadata to `stderr` (never prompts or replies).
