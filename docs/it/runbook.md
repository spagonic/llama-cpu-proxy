# Runbook Operativo

## 1. Prerequisiti e build del motore (`ik_llama.cpp`)

```bash
sudo apt-get update && sudo apt-get install -y build-essential cmake git
sudo mkdir -p /opt/ik_llama.cpp && sudo chown "$USER":"$USER" /opt/ik_llama.cpp
git clone --depth 1 https://github.com/ikawrakow/ik_llama.cpp.git /opt/ik_llama.cpp
cd /opt/ik_llama.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=ON
cmake --build build --target llama-server llama-bench --config Release -j4
```

> Nota: mantenere `GGML_LTO=OFF` (default). Su N100 `-DGGML_LTO=ON` non dà guadagno misurato (`24.50/5.80` vs `24.59/5.94 t/s`, vedi [benchmarks.md](benchmarks.md)).

## 2. Comandi CLI principali

```bash
python3 -m llama_cpu_proxy.cli status
python3 -m llama_cpu_proxy.cli models
python3 -m llama_cpu_proxy.cli split model.gguf shards/model --max-size-mb 512 --dry-run
python3 -m llama_cpu_proxy.cli bench ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf
python3 -m llama_cpu_proxy.cli serve ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf --port 8091
python3 -m llama_cpu_proxy.cli proxy --host 127.0.0.1 --port 8000 --upstream http://127.0.0.1:8001 --caveman
python3 -m llama_cpu_proxy.cli agent "Elenca i file in llama_cpu_proxy/ e spiega cosa fa bench.py" --workspace . --endpoint http://127.0.0.1:8091/v1/chat/completions
```

Opzioni utili di `llama-cpu-proxy proxy`:
- `--caveman`: attiva direttiva ultra-concisa lato server (`-78%` token output).
- `--builtin-tools`: espone endpoint nativo `/tools` per la Web UI (`run_python` in sandbox + `memory_save`/`memory_search`/`memory_delete` su SQLite FTS5) con auto-recall cross-chat.
- `--memory-db PATH`: percorso DB SQLite FTS5 (default `~/.local/share/llama-cpu-proxy/memory.db` con `--builtin-tools`; `none` disabilita).
- `--no-python-tool`: disabilita `run_python` mantenendo solo i tool di memoria.
- `--no-prune-tools`: disabilita pruning e filtro per-tool degli schemi MCP.
- `--max-tokens-cap N`: imposta cap di default quando `max_tokens` è assente o `≤ 0` (`0` disabilita).
- `--api-key TOKEN`: abilita autenticazione Bearer (oppure via env `LLAMA_CPU_PROXY_API_KEY`).

## 3. Servizi `systemd` di riferimento

- **Motore LLM (`llama-cpu-engine.service`, `127.0.0.1:8001`)**:
  ```bash
  /opt/ik_llama.cpp/build/bin/llama-server \
    -m ~/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
    -t 4 -c 16384 -np 1 -b 256 -ub 256 -ngl 0 -rtr \
    -fa on -ctk q8_0 -ctv q4_0 --cache-ram 512 \
    --slot-save-path ~/.cache/llama-cpu-proxy/slots \
    --context-shift on --reasoning off --jinja \
    --webui llamacpp --webui-mcp-proxy \
    --host 127.0.0.1 --port 8001
  ```
  > Direttive `[Service]` consigliate con `-rtr` (pesi ripacchettati in RAM anonima): `Nice=-5`, `MemorySwapMax=0`, `MemoryLow=3500M` (cgroup v2) per impedire lo swap-out del modello dopo periodi di inattività. `--jinja` è obbligatorio per abilitare il tool calling OpenAI.
- **Proxy (`llama-cpu-proxy.service`, `0.0.0.0:8000`)**:
  ```bash
  /usr/bin/python3 -m llama_cpu_proxy.cli proxy \
    --host 0.0.0.0 --port 8000 \
    --upstream http://127.0.0.1:8001 --caveman --builtin-tools
  ```
- Rollback rapido a `llama.cpp` vanilla: puntare `ExecStart` del motore a `/opt/llama.cpp/build/bin/llama-server` (rimuovendo `-rtr` e `--webui llamacpp --webui-mcp-proxy`).

## 4. Test e Benchmark

```bash
python3 -m unittest discover -s tests -v
PYTHONPATH=. python3 scripts/bench_full.py --only S3 --timeout 180
PYTHONPATH=. python3 scripts/bench_full.py --out tmp/bench_full_report.json
```

## 5. Variabili d'ambiente

| Variabile | Scopo | Default |
|---|---|---|
| `LLAMA_CPU_PROXY_BIN_DIR` | Cartella binari `llama.cpp` | `/opt/llama.cpp/build/bin` |
| `LLAMA_CPU_PROXY_MODELS_DIR` | Cartella modelli `.gguf` | `~/models` |
| `LLAMA_CPU_PROXY_API_KEY` | Token Bearer opzionale per `llama-cpu-proxy proxy` | *(disabilitato)* |

## 6. Troubleshooting

| Sintomo | Causa probabile | Soluzione |
|---|---|---|
| Errore `exceeds available context size` | Prompt singolo superiore a `-c` | Verifica `-c 16384` su `llama-server` e che il browser punti al proxy (`:8000`), non direttamente a `:8001`. |
| Risposta lenta con MCP attivo | Schemi MCP o cronologia passati senza proxy | Instrada il browser su `llama-cpu-proxy proxy` (`:8000`) con pruning attivo (default). |
| Web UI `ik_llama.cpp` senza MCP | Mancano i flag del frontend moderno | Aggiungi `--webui llamacpp --webui-mcp-proxy` al servizio `llama-server` e fai `Ctrl+Shift+R`. |
| Errore CORS su server MCP esterno | Browser blocca richiesta cross-origin | Abilita `Use llama-server proxy` nelle impostazioni del server MCP nella Web UI. |
| Risposta troppo verbosa su CPU | Output non vincolato | Avvia `llama-cpu-proxy proxy` con `--caveman`. |
| `413 Payload Too Large` su POST | Body richiesta > `2 MiB` | Riduci la cronologia/allegati o usa il proxy per compattare. |
| Generazione prosegue dopo Stop | Connessione client diretta a `llama-server` | Passa da `llama-cpu-proxy proxy` (invia TCP `RST` su disconnessione). |
| Calo improvviso a `<2 t/s` o prefill >20s | Swap-out dei pesi `-rtr` dopo idle oppure contesa CPU host (LXC/VM) | Imposta `MemorySwapMax=0` + `MemoryLow=3500M` sull'unit `systemd` del motore; controlla `/proc/pressure/cpu` e `uptime` (su host conteso valuta `-t 3`). |
