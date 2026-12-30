# Decisioni Architetturali (ADR)

| ID | Data | Stato | Titolo |
|---|---|---|---|
| ADR-001 | 2026-12-29 | Accepted | Manager Python stdlib sopra `llama.cpp` |
| ADR-002 | 2026-12-29 | Accepted | Esecuzione CPU-only (`-ngl 0`) con `Qwen3-4B-Instruct-2507-Q4_K_M` su 8 GB RAM |
| ADR-003 | 2026-12-29 | Accepted | Proxy `:8000` → motore loopback `:8001` (CLI default `:8091`) |
| ADR-004 | 2026-12-30 | Accepted | Contesto `16384` single-slot (`-np 1`), KV `-ctk q8_0 -ctv q4_0`, `--cache-ram 512`, pruning/minificazione MCP |
| ADR-005 | 2026-12-30 | Accepted | Recupero messaggi vecchi prima dell'ultima domanda, `-b 256 -ub 256`, suite `scripts/bench_full.py` |
| ADR-006 | 2026-12-30 | Accepted | Produzione su `ik_llama.cpp -rtr` con `--webui llamacpp --webui-mcp-proxy` |
| ADR-007 | 2026-12-30 | Accepted | Modalità Caveman lato server (`--caveman`) su `llama-cpu-proxy proxy` |

---

## ADR-001 — Manager Python stdlib sopra `llama.cpp`
- **Decisione**: Usare un package Python 3.10+ zero-dipendenze (`llama_cpu_proxy/`) per gestire hardware, modelli GGUF, benchmark, proxy e agente sopra binari C++ nativi.
- **Motivazione**: Massima leggerezza su host con poca RAM e accesso immediato a kernel AVX2/AVX-VNNI, `mmap` e server OpenAI-compatible.

## ADR-002 — CPU-only (`-ngl 0`) con `Qwen3-4B-Instruct-2507-Q4_K_M`
- **Decisione**: Default CPU-only con `--reasoning off` su host a memoria condivisa (Intel N100, 8 GB RAM).
- **Motivazione**: La banda DDR condivisa limita l'offload iGPU sotto la velocità CPU nativa (`AVX2/AVX-VNNI`).

## ADR-003 — Separazione proxy `:8000` → motore loopback `:8001`
- **Decisione**: Il motore resta sempre legato a `127.0.0.1` (`:8001` in servizio, `:8091` da CLI `llama-cpu-proxy serve`). Il traffico client entra da `llama-cpu-proxy proxy` (`:8000`).
- **Motivazione**: Isolamento di sicurezza e punto unico per ottimizzazione payload, limiti dimensione e interruzione stream.

## ADR-004 — Single-slot `16384`, KV `q8_0/q4_0`, `--cache-ram 512` e ottimizzazione MCP
- **Decisione**: Configurare `-c 16384 -np 1 -fa on -ctk q8_0 -ctv q4_0 --cache-ram 512 --context-shift on` e applicare pruning MCP pigro, selezione top-2, minificazione JSON Schema, compattazione `role: "tool"`, cap `max_tokens=1024` e abort TCP `RST` in `llama_cpu_proxy/proxy.py`.
- **Motivazione**: Elimina errori di contesto pieno, azzera lo swap su host 8 GB e porta le chat normali con 6 tool MCP allegati da `82.56s` a `1.53s` (`54×`).

## ADR-005 — Recupero cronologia pre-`user` e `-b 256 -ub 256`
- **Decisione**: Inserire i `2` vecchi messaggi recuperati subito prima dell'ultimo messaggio `user` (mai in testa dopo `system`) e usare batch `256/256`. Promuovere `scripts/bench_full.py`.
- **Motivazione**: Mantiene `3/3` recall su chat da 30 messaggi (contro `0/3` di una finestra secca), aumenta gli hit KV cache (`22 → 184` token), riduce la latenza (`12s → 4.3–5.0s`) e rende reattivi barra di avanzamento e tasto Stop.

## ADR-006 — Produzione su `ik_llama.cpp -rtr` con Web UI moderna
- **Decisione**: Eseguire `/opt/ik_llama.cpp/build/bin/llama-server` con `-rtr --webui llamacpp --webui-mcp-proxy` e `GGML_LTO=OFF` (default), mantenendo `/opt/llama.cpp` per rollback immediato.
- **Motivazione**: Benchmark sequenziali senza contesa hanno misurato `ik_llama.cpp -rtr` a `+8.0%` prefill e `+9.8%` decode (live `S3`: `7.20–8.69 t/s`, `VmRSS=3.32 GiB`, `0 kB` swap), preservando la Web UI Svelte con MCP. `GGML_LTO=ON` testato e scartato (`24.50/5.80` vs `24.59/5.94 t/s`, `-0.37%`/`-2.36%`). `-DGGML_NATIVE=ON` attiva già `HAVE_VNNI256` (`__AVXVNNI__`) per i kernel `Q4_K_R4`.

## ADR-007 — Modalità Caveman lato server (`--caveman`)
- **Decisione**: Aggiungere flag `--caveman` a `llama-cpu-proxy proxy` che inietta `CAVEMAN_SYSTEM_PROMPT` nel primo messaggio `system` in modo idempotente, abilitato sul servizio proxy.
- **Motivazione**: Benchmark live su 4 domande realistiche (`max_tokens=350`, `temp=0.0`): **`-78.4%` token generati** (`1.400 → 302`), tempo totale da **`242.00s` a `63.39s` (`3.82×` più veloce)** mantenendo comandi e codice intatti.
