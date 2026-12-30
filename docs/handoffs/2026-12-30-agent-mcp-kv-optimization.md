# Handoff — MCP Optimization, DuckDuckGo Removal, KV-Cache C3 Recall & Full Benchmarks
- **Date**: 2026-12-30
- **Author**: agent
- **Status**: Ready for Review
- **Summary**: Resolved 4k context errors, eliminated legacy DuckDuckGo scraping (delegating online search directly to the integrated Web UI MCP server), hardened `llama_cpu_proxy/proxy.py` and `llama_cpu_proxy/agent.py`, tuned the `llama-server` systemd unit for Intel N100 (zero swap, 16k single-slot, disk prompt cache, `-b 256 -ub 256`), implemented KV-cache-friendly `C3` history recall (`3/3` recall, `cache=184`), and promoted `scripts/bench_full.py`.
- **Modified Files**:
  - `llama_cpu_proxy/proxy.py`, `llama_cpu_proxy/agent.py`, `llama_cpu_proxy/engine.py`, `llama_cpu_proxy/cli.py`
  - `tests/test_proxy.py`, `tests/test_agent.py`, `tests/test_llama_cpu_proxy.py`
  - `scripts/bench_full.py`
  - `README.md`, `docs/architecture.md`, `docs/decisions.md`, `docs/lessons.md`, `docs/glossary.md`, `docs/runbook.md`, `docs/security.md`
  - Systemd: `llama-server` engine service (`:8001`), `llama-cpu-proxy` service (`:8000`)
- **Verified Results**:
  - Unit tests: `18/18 OK`
  - Offline chat + 6 MCP tools (`S1`): `82.56s` → **`1.53s`** (`54x` speedup)
  - 30-msg recall (`S3`): `win8` `0/3 FAIL` vs **`C3` `3/3 PASS`** (`4.29–5.44s`, `cache=184`, `-68%` tok)
  - Sustained decode (`S4`, 160 tok): `163.89s` (`3.83 t/s`) → **`28.03s` (`5.98 t/s`)**
  - Host RAM: `VmRSS=3.38 GiB`, **`VmSwap=0 kB`**
- **Open Threads / Next Steps**:
  1. Optional: enable `LLAMA_CPU_PROXY_API_KEY` on the proxy systemd service for LAN authentication.
  2. Optional: run `harnkit update` to sync workspace `v1.5.1` → `v1.5.2`.
  3. Commit/push only after explicit user authorization.
