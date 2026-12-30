# Benchmark Suite

Tutti i numeri in questa pagina sono **misurazioni reali** eseguite su hardware di riferimento:
- **CPU**: Intel N100 (4 core, 6W TDP, `AVX2`/`AVX-VNNI`, solo CPU `-ngl 0`)
- **RAM**: 8 GB (memoria condivisa)
- **Modello**: `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` (`2.32 GiB`)
- **Profilo motore**: `-t 4 -c 16384 -np 1 -b 256 -ub 256 -fa on -ctk q8_0 -ctv q4_0 --cache-ram 512 --reasoning off`

---

## 1. Riepilogo visivo (latenza in secondi — più basso è meglio)

```mermaid
xychart-beta
    title "Latenza totale (s): Senza Proxy vs llama-cpu-proxy Proxy + ik_llama.cpp -rtr"
    x-axis ["Chat + 6 MCP (S1)", "Recall 30 msg (S3 cold)", "Risposta 160 tok (S4)", "Caveman 4 domande"]
    y-axis "Secondi (s)" 0 --> 250
    bar [82.56, 42.08, 163.89, 242.0]
    bar [1.53, 5.04, 28.03, 63.39]
```

> Prima barra = baseline senza ottimizzazioni; seconda barra = con `llama-cpu-proxy` (`proxy` / `--caveman` / `ik_llama.cpp -rtr`).

---

## 2. Suite S1 — Chat normale con 6 tool MCP collegati

Simula una Web UI che allega 6 schemi tool MCP (`~6.8 KB`) a normali domande offline.

| Caso | Prompt tok | Prefill (ms) | Decode (`t/s`) | Totale (s) | Esito |
|---|---:|---:|---:|---:|---|
| `S1_math_raw_6tools` (diretto) | `1.580` | `82.135,8` | `5.03` | **`82.56s`** | PASS (`42`) |
| `S1_math_proxy_live` (`:8000`) | **`25`** | **`1.166,6`** | **`6.38`** | **`1.53s`** | PASS (`42`, **`54×` più veloce**) |
| `S1_code_raw_6tools` (cache da math) | `1.577` | `2.145,2` | `4.72` | `3.87s` | OK |
| `S1_code_proxy_live` (`:8000`) | **`22`** | **`1.125,9`** | **`6.54`** | **`1.79s`** | OK (`+38.6%` decode) |

---

## 3. Suite S2 — Tool calling MCP & dump output tool

| Caso | Prompt tok | Prefill (ms) | Decode (`t/s`) | Totale (s) | Esito |
|---|---:|---:|---:|---:|---|
| `S2_search_raw_6tools` (cache hit) | `1.575` | `1.716,9` | `4.63` | `8.88s` | PASS (`exa_web_search`) |
| `S2_search_proxy_live` (cold) | **`345`** (`-78%`) | `11.711,7` | **`5.58`** | `17.68s` | PASS (`exa_web_search`) |
| `S2_url_proxy_live` | **`308`** | `7.010,9` | **`5.24`** | `11.42s` | PASS (`browser_snapshot`) |
| `S2_tooldump_raw` (`>8 KB` dump) | — | — | — | **`>240s`** | **TIMEOUT** |

---

## 4. Suite S3 — Memoria su chat lunga (30 messaggi, 3 fatti nei turni 1–3)

Fatti nascosti nei turni 1–3: codice progetto (`ALPHA-742`), porta DB (`5439`), referente deploy (`Giulia Rossi`).

| Fatto | `full30` (833–840 tok) | `win8` senza recall (203–210 tok) | `proxy_C3` vanilla (cache=184) | **`proxy_C3` + `ik_llama.cpp -rtr`** |
|---|---|---|---|---|
| Orion (`ALPHA-742`) | PASS (`42.08s` cold) | **FAIL** | PASS (`5.44s`, `5.73 t/s`) | **PASS (`5.04s`, `7.75 t/s`)** |
| Porta DB (`5439`) | PASS (`2.05s` warm) | **FAIL** (allucinato) | PASS (`4.29s`, `6.17 t/s`) | **PASS (`4.36s`, `7.20 t/s`)** |
| Deploy (`Giulia Rossi`) | PASS (`2.67s` warm) | **FAIL** | PASS (`4.58s`, `4.65 t/s`) | **PASS (`4.66s`, `8.69 t/s`)** |
| **Recall totale** | **3/3 (100%)** | **0/3 (0%)** | **3/3 (100%)** | **3/3 (100%)** |

> Inserire la nota recuperata **subito prima dell'ultima domanda** (anziché dopo `system`) ha alzato il cache hit da `22` a `184` token (`8.4×`) e tagliato la latenza da `12s` a `4.3–5.0s` (`-68%` token rispetto a `full30`).

---

## 5. Suite S4 — Decode sostenuto (`max_tokens=160`)

| Caso | Prompt tok | Prefill (ms) | Gen tok | Decode (`t/s`) | Totale (s) |
|---|---:|---:|---:|---:|---:|
| `S4_decode_short_160tok` (proxy) | **`28`** | **`1.438,0`** | `160` | **`5.98`** | **`28.03s`** |
| `S4_decode_heavy_160tok` (raw 30 msg + 6 tool) | `2.390` | `137.776,5` | `101` | `3.83` | `163.89s` |

---

## 6. Confronto motori C++ (sequenziale, zero contesa CPU)

Eseguito con `llama-bench -m Qwen3-4B-Instruct-2507-Q4_K_M.gguf -t 4 -ngl 0 -fa 1 -ctk q8_0 -ctv q4_0 -p 256 -n 64 -r 1` a servizio fermo:

| Motore | `pp256` (prefill) | `tg64` (decode) | Delta vs vanilla |
|---|---:|---:|---|
| `llama.cpp` vanilla | `22.97 t/s` | `5.49 t/s` | baseline |
| `ik_llama.cpp` default | **`24.98 t/s`** | `5.90 t/s` | **`+8.8%` pp / `+7.5%` tg** |
| **`ik_llama.cpp -rtr`** | `24.80 t/s` | **`6.03 t/s`** | **`+8.0%` pp / `+9.8%` tg** |

Confronto `GGML_LTO` su `ik_llama.cpp -rtr` (`-p 256 -n 64 -r 3`, sequenziale, servizio fermo, `commit 9bf1721`):

| Build | `pp256` (prefill) | `tg64` (decode) | Delta vs `OFF` |
|---|---:|---:|---|
| **`build` (`GGML_LTO=OFF`)** | **`24.59 ± 0.06 t/s`** | **`5.94 ± 0.30 t/s`** | **baseline (in produzione)** |
| `build-lto` (`GGML_LTO=ON`) | `24.50 ± 0.14 t/s` | `5.80 ± 0.38 t/s` | `-0.37%` pp / `-2.36%` tg (scartato) |

> Audit flag/SIMD verificato su N100: `gcc -march=native` definisce `__AVX2__`, `__AVXVNNI__`, `__FMA__`, `__tune_alderlake__`, che in `iqk_config.h` attiva `HAVE_VNNI256` nei kernel `Q4_K_R4` (`-rtr`). `GGML_CPU_INTEL_CLIENT` richiede `AVX-512` (`HAVE_FANCY_SIMD`), assente su N100.

Confronto profili KV cache (Flash Attention CPU, `llama.cpp`):

| `cache-type-k` | `cache-type-v` | `pp256` | `tg64` | Note |
|---|---|---:|---:|---|
| `q8_0` | `q8_0` | `21.64 t/s` | `6.18 t/s` | `3.65 GiB` RSS, swap con cache default |
| **`q8_0`** | **`q4_0`** | **`22.15 t/s`** | **`6.11 t/s`** | **Scelto in produzione** (`-50%` V-cache, `0 kB` swap) |
| `q4_0` | `q4_0` | `21.83 t/s` | `6.07 t/s` | Leggermente più compatto |
| `q4_0` | `q8_0` | `22.16 t/s` | `5.29 t/s` | `-14.4%` penalità asimmetrica — evitare |

---

## 7. Benchmark `--caveman` (`max_tokens=350`, `temp=0.0`)

4 domande realistiche (Docker, Python JSON, diagnostica `systemd`, TCP vs UDP) su `llama-cpu-proxy proxy` + `ik_llama.cpp -rtr`:

| Domanda | Standard (`tok` / `s`) | **Caveman (`tok` / `s`)** | Speedup |
|---|---:|---:|---:|
| `Q1_docker` | `350` / `59.86s` | **`125` / `24.81s`** | **`2.4×`** |
| `Q2_python_json` | `350` / `61.94s` | **`41` / `10.87s`** | **`5.7×`** |
| `Q3_systemd` | `350` / `60.69s` | **`34` / `9.62s`** | **`6.3×`** |
| `Q4_tcp_udp` | `350` / `59.51s` | **`102` / `18.09s`** | **`3.3×`** |
| **Totale** | **`1.400` / `242.00s`** | **`302` / `63.39s`** | **`3.82×` (`-78.4%` tok)** |

---

## 8. Come riprodurre la suite

```bash
# Suite completa (S1-S4) con report JSON
PYTHONPATH=. python3 scripts/bench_full.py --out tmp/bench_full_report.json

# Solo test memoria 30 messaggi (S3)
PYTHONPATH=. python3 scripts/bench_full.py --only S3 --timeout 180

# Benchmark profilo motore con llama-bench
python3 -m llama_cpu_proxy.cli bench ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf
```
