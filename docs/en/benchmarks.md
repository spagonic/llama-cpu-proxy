# Benchmark Suite

All numbers on this page are **real measurements** taken on the reference hardware:
- **CPU**: Intel N100 (4 cores, 6W TDP, `AVX2`/`AVX-VNNI`, CPU-only `-ngl 0`)
- **RAM**: 8 GB (shared memory)
- **Model**: `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` (`2.32 GiB`)
- **Engine profile**: `-t 4 -c 16384 -np 1 -b 256 -ub 256 -fa on -ctk q8_0 -ctv q4_0 --cache-ram 512 --reasoning off`

---

## 1. Visual Summary (total latency in seconds — lower is better)

```mermaid
xychart-beta
    title "Total Latency (s): Direct Baseline vs llama-cpu-proxy + ik_llama.cpp -rtr"
    x-axis ["Chat + 6 MCP (S1)", "30-msg Recall (S3 cold)", "160-tok Reply (S4)", "Caveman 4 Questions"]
    y-axis "Seconds (s)" 0 --> 250
    bar [82.56, 42.08, 163.89, 242.0]
    bar [1.53, 5.04, 28.03, 63.39]
```

> First bar = unoptimized baseline; second bar = with `llama-cpu-proxy` (`proxy` / `--caveman` / `ik_llama.cpp -rtr`).

---

## 2. Suite S1 — Plain Chat with 6 MCP Tools Attached

Simulates a Web UI attaching 6 MCP tool schemas (`~6.8 KB`) to plain offline questions.

| Case | Prompt tok | Prefill (ms) | Decode (`t/s`) | Total (s) | Result |
|---|---:|---:|---:|---:|---|
| `S1_math_raw_6tools` (direct) | `1,580` | `82,135.8` | `5.03` | **`82.56s`** | PASS (`42`) |
| `S1_math_proxy_live` (`:8000`) | **`25`** | **`1,166.6`** | **`6.38`** | **`1.53s`** | PASS (`42`, **`54×` faster**) |
| `S1_code_raw_6tools` (cached from math) | `1,577` | `2,145.2` | `4.72` | `3.87s` | OK |
| `S1_code_proxy_live` (`:8000`) | **`22`** | **`1,125.9`** | **`6.54`** | **`1.79s`** | OK (`+38.6%` decode) |

---

## 3. Suite S2 — MCP Tool Calling & Large Tool Outputs

| Case | Prompt tok | Prefill (ms) | Decode (`t/s`) | Total (s) | Result |
|---|---:|---:|---:|---:|---|
| `S2_search_raw_6tools` (cache hit) | `1,575` | `1,716.9` | `4.63` | `8.88s` | PASS (`exa_web_search`) |
| `S2_search_proxy_live` (cold) | **`345`** (`-78%`) | `11,711.7` | **`5.58`** | `17.68s` | PASS (`exa_web_search`) |
| `S2_url_proxy_live` | **`308`** | `7,010.9` | **`5.24`** | `11.42s` | PASS (`browser_snapshot`) |
| `S2_tooldump_raw` (`>8 KB` dump) | — | — | — | **`>240s`** | **TIMEOUT** |

---

## 4. Suite S3 — Long-Chat Recall (30 messages, 3 facts in turns 1–3)

Facts planted in turns 1–3: project code (`ALPHA-742`), DB port (`5439`), deploy owner (`Giulia Rossi`).

| Fact | `full30` (833–840 tok) | `win8` no-recall (203–210 tok) | `proxy_C3` vanilla (cache=184) | **`proxy_C3` + `ik_llama.cpp -rtr`** |
|---|---|---|---|---|
| Orion (`ALPHA-742`) | PASS (`42.08s` cold) | **FAIL** | PASS (`5.44s`, `5.73 t/s`) | **PASS (`5.04s`, `7.75 t/s`)** |
| DB Port (`5439`) | PASS (`2.05s` warm) | **FAIL** (hallucinated) | PASS (`4.29s`, `6.17 t/s`) | **PASS (`4.36s`, `7.20 t/s`)** |
| Deploy (`Giulia Rossi`) | PASS (`2.67s` warm) | **FAIL** | PASS (`4.58s`, `4.65 t/s`) | **PASS (`4.66s`, `8.69 t/s`)** |
| **Total recall** | **3/3 (100%)** | **0/3 (0%)** | **3/3 (100%)** | **3/3 (100%)** |

> Inserting the recalled turn **immediately before the latest user message** (instead of right after `system`) increased cache hits from `22` to `184` tokens (`8.4×`) and cut latency from `12s` to `4.3–5.0s` (`-68%` tokens vs `full30`).

---

## 5. Suite S4 — Sustained Decode (`max_tokens=160`)

| Case | Prompt tok | Prefill (ms) | Gen tok | Decode (`t/s`) | Total (s) |
|---|---:|---:|---:|---:|---:|
| `S4_decode_short_160tok` (proxy) | **`28`** | **`1,438.0`** | `160` | **`5.98`** | **`28.03s`** |
| `S4_decode_heavy_160tok` (raw 30 msg + 6 tools) | `2,390` | `137,776.5` | `101` | `3.83` | `163.89s` |

---

## 6. C++ Engine Comparison (sequential, zero CPU contention)

Run with `llama-bench -m Qwen3-4B-Instruct-2507-Q4_K_M.gguf -t 4 -ngl 0 -fa 1 -ctk q8_0 -ctv q4_0 -p 256 -n 64 -r 1` with the server stopped:

| Engine | `pp256` (prefill) | `tg64` (decode) | Delta vs vanilla |
|---|---:|---:|---|
| `llama.cpp` vanilla | `22.97 t/s` | `5.49 t/s` | baseline |
| `ik_llama.cpp` default | **`24.98 t/s`** | `5.90 t/s` | **`+8.8%` pp / `+7.5%` tg** |
| **`ik_llama.cpp -rtr`** | `24.80 t/s` | **`6.03 t/s`** | **`+8.0%` pp / `+9.8%` tg** |

`GGML_LTO` comparison on `ik_llama.cpp -rtr` (`-p 256 -n 64 -r 3`, sequential, server stopped, `commit 9bf1721`):

| Build | `pp256` (prefill) | `tg64` (decode) | Delta vs `OFF` |
|---|---:|---:|---|
| **`build` (`GGML_LTO=OFF`)** | **`24.59 ± 0.06 t/s`** | **`5.94 ± 0.30 t/s`** | **baseline (production)** |
| `build-lto` (`GGML_LTO=ON`) | `24.50 ± 0.14 t/s` | `5.80 ± 0.38 t/s` | `-0.37%` pp / `-2.36%` tg (rejected) |

> Verified SIMD/flag audit on N100: `gcc -march=native` defines `__AVX2__`, `__AVXVNNI__`, `__FMA__`, and `__tune_alderlake__`, which enables `HAVE_VNNI256` in `iqk_config.h` for `Q4_K_R4` kernels (`-rtr`). `GGML_CPU_INTEL_CLIENT` requires `AVX-512` (`HAVE_FANCY_SIMD`), which is not present on N100.

KV cache profile comparison (CPU Flash Attention, `llama.cpp`):

| `cache-type-k` | `cache-type-v` | `pp256` | `tg64` | Notes |
|---|---|---:|---:|---|
| `q8_0` | `q8_0` | `21.64 t/s` | `6.18 t/s` | `3.65 GiB` RSS, swaps with default cache |
| **`q8_0`** | **`q4_0`** | **`22.15 t/s`** | **`6.11 t/s`** | **Production choice** (`-50%` V-cache, `0 kB` swap) |
| `q4_0` | `q4_0` | `21.83 t/s` | `6.07 t/s` | Slightly more compact |
| `q4_0` | `q8_0` | `22.16 t/s` | `5.29 t/s` | `-14.4%` asymmetric penalty — avoid |

---

## 7. `--caveman` Benchmark (`max_tokens=350`, `temp=0.0`)

4 realistic questions (Docker, Python JSON, `systemd` diagnostics, TCP vs UDP) on `llama-cpu-proxy proxy` + `ik_llama.cpp -rtr`:

| Question | Standard (`tok` / `s`) | **Caveman (`tok` / `s`)** | Speedup |
|---|---:|---:|---:|
| `Q1_docker` | `350` / `59.86s` | **`125` / `24.81s`** | **`2.4×`** |
| `Q2_python_json` | `350` / `61.94s` | **`41` / `10.87s`** | **`5.7×`** |
| `Q3_systemd` | `350` / `60.69s` | **`34` / `9.62s`** | **`6.3×`** |
| `Q4_tcp_udp` | `350` / `59.51s` | **`102` / `18.09s`** | **`3.3×`** |
| **Total** | **`1,400` / `242.00s`** | **`302` / `63.39s`** | **`3.82×` (`-78.4%` tok)** |

---

## 8. Reproducing the Suite

```bash
# Full suite (S1-S4) with JSON report
PYTHONPATH=. python3 scripts/bench_full.py --out tmp/bench_full_report.json

# 30-message recall test only (S3)
PYTHONPATH=. python3 scripts/bench_full.py --only S3 --timeout 180

# Engine profile benchmark via llama-bench
python3 -m llama_cpu_proxy.cli bench ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf
```
