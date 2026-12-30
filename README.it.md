[English](README.md) | **Italiano**

# llama-cpu-proxy

[![CI](https://github.com/spagonic/llama-cpu-proxy/actions/workflows/ci.yml/badge.svg)](https://github.com/spagonic/llama-cpu-proxy/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/spagonic/llama-cpu-proxy)](https://github.com/spagonic/llama-cpu-proxy/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

**Fai girare modelli LLM in locale su macchine con poca RAM e solo CPU (es. Intel N100, 8 GB RAM) — anche con tool MCP collegati.**

`llama-cpu-proxy` è un manager Python 3.10+ senza dipendenze esterne e un proxy HTTP/SSE ottimizzatore che si mette davanti a `ik_llama.cpp` o `llama.cpp`. Tiene la RAM stabile, evita errori di contesto pieno, elimina l'overhead dei tool MCP inutilizzati, mantiene le chat veloci senza dimenticare i dettagli iniziali e può attivare risposte ultra-concise (`--caveman`) per abbattere i tempi di generazione su CPU.

---

## Perché un proxy? (`llama.cpp` gira già su 8 GB)

`llama.cpp` / `ik_llama.cpp` da soli girano tranquillamente in 8 GB di RAM per chat brevi e pulite (`3.32 GiB` RSS, `0 kB` swap). Il collo di bottiglia è la **latenza CPU**, non la RAM, quando una Web UI manda richieste pesanti:
- **Schemi MCP sempre allegati** (~`1.550` token a ogni messaggio) → `82.56s` solo per rispondere `"6*7"` contro **`1.53s`** via proxy (**`54×` più veloce**).
- **Output tool grandi (`>8 KB`) e chat lunghe** → timeout `>240s` o perdita di memoria con tagli secchi; il proxy compatta i vecchi `role: "tool"` e mantiene recall `3/3` in `4.36–5.04s`.
- **Risposte verbose a ~`6 t/s`** → `350` token richiedono `~60s`; `--caveman` taglia i token di output del **`78.4%`** (**`3.82×` più veloce**).
- **Stop immediato** → invia TCP `RST` (`SO_LINGER(1,0)`) per fermare subito la generazione quando chiudi o premi Stop nel browser.

Se usi solo client CLI/API puliti senza MCP e con chat brevi, puoi puntare direttamente a `ik_llama.cpp -rtr` su `:8001` senza proxy.

---

## Benefici misurati

Benchmark su Intel N100 (4 core, 8 GB RAM, solo CPU) con `Qwen3-4B-Instruct-2507-Q4_K_M`:

| Scenario | Base | Con proxy `llama-cpu-proxy` + `ik_llama.cpp -rtr` | Guadagno |
|---|---:|---:|---|
| Chat normale con 6 tool MCP collegati (a freddo) | `82.56s` (`1.580` tok) | **`1.53s`** (`25` tok) | **`54×` più veloce** |
| Chat da 30 messaggi (ricordo fatti nei turni 1–3) | `42.08s` (o `0/3` se tagliata) | **`4.36–5.04s`** (`3/3` ricordati) | **`8–9×` più veloce, `-68%` tok** |
| Risposte concise (`--caveman`, 4 domande) | `242.00s` (`1.400` tok) | **`63.39s`** (`302` tok) | **`3.82×` più veloce (`-78.4%` tok)** |
| Velocità generazione (`tg`) | `1.6 t/s` gonfia / `5.5 t/s` base | **`7.2–8.7 t/s`** | **Fino a `5×` più veloce** |
| Risposta lunga (`160` token) | `163.89s` | **`28.03s`** | **`5.8×` più veloce** |
| RAM / Swap server | `3.65 GiB` + `38 MiB` swap | **`3.32 GiB`**, **`0 kB` swap** | **Zero swap su disco** |

---

## Architettura

```mermaid
flowchart LR
    UI["Browser Web UI / Client API"] -->|":8000"| Proxy["Proxy llama-cpu-proxy (llama_cpu_proxy/proxy.py)"]
    Proxy -->|":8001 (solo locale)"| Engine["ik_llama.cpp / llama.cpp"]
    Engine --> Model["Modello GGUF (Q4_K_M, mmap CPU)"]
```

Ogni `POST /v1/chat/completions` passa da `llama_cpu_proxy/proxy.py`:
1. **Controlli di sicurezza** — auth Bearer opzionale (`LLAMA_CPU_PROXY_API_KEY`), limite rigoroso `Content-Length` (`2 MiB` max).
2. **Compattazione output tool** — riduce i vecchi `role: "tool"` a `800` caratteri e quello attivo a `6.000`.
3. **Finestra mobile + recupero mirato** — invia gli ultimi `8` messaggi (`≤ 4.500` char) più fino a `2` vecchi messaggi che contengono parole chiave della domanda attuale, inseriti **subito prima dell'ultima domanda** per preservare la KV cache del prefisso. *(Il browser conserva comunque tutta la chat.)*
4. **Modalità Caveman opzionale (`--caveman`)** — aggiunge una direttiva di sintesi idempotente nel `system` prompt iniziale.
5. **Invio pigro dei tool MCP e minificazione schemi** — rimuove tutti i `tools` sulle domande normali; mantiene solo i `2` tool più pertinenti (togliendo `$schema`/`title`/`examples` e accorciando le descrizioni) quando servono ricerca, URL o continuazione di un loop tool.
6. **Cap di sicurezza e stop immediato** — limita `max_tokens` illimitati a `1.024`, scrive log JSON solo con metadati e invia TCP `RST` (`SO_LINGER(1,0)`) al motore se il client si disconnette o clicca Stop.

Per diagrammi completi e dettagli di ogni modulo vedi [docs/it/architecture.md](docs/it/architecture.md).

---

## Installazione

### Prerequisiti
- **Linux** (x86_64 con AVX2 / AVX-VNNI consigliato)
- **Python 3.10+** (solo libreria standard — nessun `pip install`)
- **Motore di inferenza**: [`ik_llama.cpp`](https://github.com/ikawrakow/ik_llama.cpp) (consigliato, ~8–10% più veloce su CPU) oppure [`llama.cpp`](https://github.com/ggml-org/llama.cpp)

### 1. Clona `llama-cpu-proxy`
```bash
git clone https://github.com/spagonic/llama-cpu-proxy.git
cd llama-cpu-proxy
```

### 2. Compila `ik_llama.cpp` (solo CPU)
```bash
sudo apt-get update && sudo apt-get install -y build-essential cmake git
sudo mkdir -p /opt/ik_llama.cpp && sudo chown "$USER":"$USER" /opt/ik_llama.cpp
git clone --depth 1 https://github.com/ikawrakow/ik_llama.cpp.git /opt/ik_llama.cpp
cd /opt/ik_llama.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=ON
cmake --build build --target llama-server llama-bench --config Release -j4
```

### 3. Scarica un modello GGUF
Copia il file `.gguf` in `~/models/`. Su 8 GB RAM solo CPU, **`Qwen3-4B-Instruct-2507-Q4_K_M.gguf`** (~2.3 GiB) è il compromesso consigliato tra qualità, tool calling e velocità.

---

## Avvio rapido

**Terminale 1 — Motore LLM (solo locale, porta `8001`):**
```bash
/opt/ik_llama.cpp/build/bin/llama-server \
  -m ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
  -t 4 -c 16384 -np 1 -b 256 -ub 256 -ngl 0 -rtr \
  -fa on -ctk q8_0 -ctv q4_0 --cache-ram 512 \
  --context-shift on --reasoning off \
  --webui llamacpp --webui-mcp-proxy \
  --host 127.0.0.1 --port 8001
```

**Terminale 2 — Proxy ottimizzatore `llama-cpu-proxy` (porta `8000`):**
```bash
python3 -m llama_cpu_proxy.cli proxy \
  --host 127.0.0.1 --port 8000 \
  --upstream http://127.0.0.1:8001 \
  --caveman
```

Apri **`http://127.0.0.1:8000`** nel browser.

---

## Comandi CLI

| Comando | Descrizione |
|---|---|
| `llama-cpu-proxy status` | Ispeziona CPU/flag, budget RAM, disco, GPU OpenCL e binari motore |
| `llama-cpu-proxy models` | Elenca modelli GGUF singoli o divisi in shard in `~/models` |
| `llama-cpu-proxy split <src> <prefix>` | Divide un modello GGUF in shard su disco (`llama-gguf-split`) |
| `llama-cpu-proxy bench <modello>` | Benchmark profili CPU, Flash Attention, KV quantizzata e GPU OpenCL |
| `llama-cpu-proxy serve <modello>` | Avvia direttamente `llama-server` su loopback (`127.0.0.1:8091`, `-c 16384 -np 1`) |
| `llama-cpu-proxy run <modello> -p "..."` | Esegue un prompt singolo via `llama-completion` / `llama-cli` |
| `llama-cpu-proxy agent "<task>"` | Ciclo agentico locale in sola lettura (`Plan → Act → Observe → Verify`) |
| `llama-cpu-proxy proxy` | Avvia il proxy HTTP/SSE (`--caveman`, `--no-prune-tools`, `--max-tokens-cap`, `--api-key`) |

Eseguibili con `python3 -m llama_cpu_proxy.cli <comando>`.

---

## Test e Benchmark

```bash
python3 -m unittest discover -s tests -v
PYTHONPATH=. python3 scripts/bench_full.py --only S3 --timeout 180
```

## Variabili d'ambiente

| Variabile | Scopo | Default |
|---|---|---|
| `LLAMA_CPU_PROXY_BIN_DIR` | Cartella binari `llama.cpp` | `/opt/llama.cpp/build/bin` |
| `LLAMA_CPU_PROXY_MODELS_DIR` | Cartella modelli `.gguf` | `~/models` |
| `LLAMA_CPU_PROXY_API_KEY` | Token Bearer opzionale per `llama-cpu-proxy proxy` (`/health` escluso) | *(disabilitato)* |

## Documentazione
- [docs/it/architecture.md](docs/it/architecture.md) — Architettura, moduli, diagrammi e logiche del proxy/agente
- [docs/it/benchmarks.md](docs/it/benchmarks.md) — Suite benchmark completa (`S1–S4`, motori, profili KV, `GGML_LTO`, `--caveman`) con grafici
- [docs/it/runbook.md](docs/it/runbook.md) — Setup, servizi systemd, benchmark e troubleshooting
- [docs/it/security.md](docs/it/security.md) — Controlli di sicurezza implementati nel codice
- [docs/it/decisions.md](docs/it/decisions.md) — Decisioni architetturali (`ADR-001`–`ADR-007`)
- [docs/it/lessons.md](docs/it/lessons.md) — Problemi verificati, cause reali e soluzioni
- [docs/it/glossary.md](docs/it/glossary.md) — Glossario dei termini

Documentazione in inglese: [README.md](README.md) · [docs/en/](docs/en/)
