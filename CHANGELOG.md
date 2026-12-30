# Changelog

All notable changes to `llama-cpu-proxy` are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-30

### Added
- Zero-dependency Python 3.10+ package (`llama_cpu_proxy/`) managing hardware probing, GGUF models/shards, benchmarks, local read-only agent loop, and optimizing HTTP/SSE proxy.
- Lazy MCP tool pruning, top-2 per-tool selection, lossless JSON Schema minification, and `role: "tool"` output compaction (`llama_cpu_proxy/proxy.py`).
- Rolling history window (`8` messages / `4,500` chars) with pre-`user` keyword recall preserving KV prefix cache (`3/3` recall on 30-message chats).
- Server-side `--caveman` mode for ultra-concise replies (`-78.4%` output tokens, `3.82×` faster on Intel N100).
- Optional Bearer authentication (`--api-key` / `LLAMA_CPU_PROXY_API_KEY`), strict `Content-Length` bounds (`2 MiB`), metadata-only JSON logging, and TCP `RST` upstream abort on client disconnect.
- Reproducible benchmark suite (`scripts/bench_full.py`) with documented results (`S1–S4`, `ik_llama.cpp -rtr`, KV profiles, `GGML_LTO=OFF` vs `ON`, `--caveman`).
- Symmetric documentation in English (`README.md`, `docs/en/`) and Italian (`README.it.md`, `docs/it/`).
- Standard packaging (`pyproject.toml`, `LICENSE`), GitHub Actions CI (`ci.yml`), and automated tag-based Release workflow (`release.yml`).
