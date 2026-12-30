# Glossary

Essential definitions for terms used across the `llama-cpu-proxy` codebase and documentation.

| Term | Definition | Where it lives |
|---|---|---|
| **Lazy MCP Pruning** | Drops JSON schemas for MCP tools on requests that do not need external tools (`0` tools forwarded). | `should_include_tools` (`llama_cpu_proxy/proxy.py`) |
| **Per-Tool Filtering** | Selects only the top `2` relevant tools for the current prompt when not already inside a tool loop. | `select_relevant_tools` (`llama_cpu_proxy/proxy.py`) |
| **Schema Minification** | Strips non-functional JSON Schema metadata (`$schema`, `title`, `examples`, `example`) and trims long descriptions without changing names, types, or `required`. | `compact_tools` (`llama_cpu_proxy/proxy.py`) |
| **Rolling Window + Recall** | Sends the last `8` messages (`≤ 4,500` chars) plus up to `2` older keyword-matching turns inserted **before the latest question**. | `compact_history`, `recall_relevant_turns` (`llama_cpu_proxy/proxy.py`) |
| **KV Prefix Cache (LCP)** | Reuses already-computed leading prompt tokens in engine RAM as long as the prefix stays identical. | `llama-server` / `ik_llama.cpp` (`--cache-ram`) |
| **Caveman Mode** | Concise system directive (`--caveman`) that cuts output tokens by `~78%` by removing filler prose. | `CAVEMAN_SYSTEM_PROMPT`, `inject_caveman_prompt` (`llama_cpu_proxy/proxy.py`) |
| **Context Shift** | Automatically shifts the oldest tokens out of the KV cache when generation reaches `-c 16384`. | `--context-shift on` |
| **Run-Time Repack (`-rtr`)** | `ik_llama.cpp` optimization that repacks quantized tensors in memory to speed up CPU kernels. | `ik_llama.cpp` (`llama-server`) |
| **GGUF Shard** | A `.gguf` model split across multiple files (`-00001-of-0000N.gguf`) for easier disk/memory handling. | `scan_models`, `split_plan_args` (`llama_cpu_proxy/models.py`) |
| **TCP RST Abort** | Sends a socket reset (`SO_LINGER(1,0)`) to the engine when the client closes the stream so CPU generation stops immediately. | `_abort_upstream_socket` (`llama_cpu_proxy/proxy.py`) |
