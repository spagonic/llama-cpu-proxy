# Architettura di `llama-cpu-proxy`

## 1. Obiettivo e principi
`llama-cpu-proxy` consente di usare modelli LLM locali su **hardware con poca RAM e solo CPU** (es. 4 core x86_64, 8 GB RAM) mantenendo basse latenza e memoria anche con tool MCP e chat lunghe.

- **Zero dipendenze Python**: tutti i moduli in `llama_cpu_proxy/` usano esclusivamente la standard library di Python 3.10+.
- **Motore esterno**: delega l'inferenza a `ik_llama.cpp` (consigliato) o `llama.cpp` via endpoint HTTP OpenAI-compatible (`/v1/chat/completions`).
- **Sicurezza di default**: nessuna chiamata `shell=True`, binding loopback per `llama-cpu-proxy serve`, validazione path traversal, sandbox in sola lettura e guardia SSRF con verifica redirect per `llama-cpu-proxy agent`.

## 2. Mappa dei moduli (`llama_cpu_proxy/`)

| Modulo | Funzioni / Classi principali | Responsabilità |
|---|---|---|
| `llama_cpu_proxy/__init__.py` | `__version__` | Versione package (`0.1.0`). |
| `llama_cpu_proxy/hardware.py` | `HardwareProfile`, `OpenCLDevice`, `parse_cpuinfo`, `parse_meminfo`, `parse_clinfo_list`, `probe_opencl`, `probe_hardware` | Legge `/proc/cpuinfo`, `/proc/meminfo`, spazio disco e `clinfo -l`; calcola `ram_budget_mb()` (riservando 1024 MB al sistema) e `recommended_threads` (`cores` se ≤4, altrimenti `cores - 1`). |
| `llama_cpu_proxy/models.py` | `ModelEntry`, `SHARD_RE`, `resolve_safe_path`, `scan_models`, `split_plan_args` | Scansiona file `.gguf` singoli o shard (`-00001-of-0000N.gguf`), impedisce path traversal fuori dalla cartella modelli e genera gli argomenti per `llama-gguf-split`. |
| `llama_cpu_proxy/engine.py` | `EngineConfig`, `VALID_KV_TYPES`, `VALID_FA_MODES`, `find_binary`, `build_server_cmd`, `build_cli_cmd`, `build_bench_cmd`, `run_checked` | Costruisce vettori di argomenti validati per `llama-server`, `llama-completion`/`llama-cli` e `llama-bench`. Default server: `127.0.0.1:8091`, `ctx_size=16384`, `parallel=1`, `batch_size=256`, `ubatch_size=256`, `flash_attn="on"`, `cache_type_k="q8_0"`, `cache_type_v="q4_0"`, `cache_ram_mib=512`, `context_shift=True`, `mmap=True`. |
| `llama_cpu_proxy/bench.py` | `BenchProfile`, `BenchResult`, `parse_llama_bench_json`, `benchmark_profiles`, `pick_best` | Esegue `llama-bench -o json` su profili CPU (`f16`, `q8_0`, `q4_0`) ed eventualmente hybrid/GPU, selezionando il profilo migliore per `(tg_tps, pp_tps)`. |
| `llama_cpu_proxy/agent.py` | `SYSTEM_PROMPT`, `AgentTrace`, `safe_calc`, `validate_public_url`, `_SafeRedirectHandler`, `fetch_url`, `parse_tool_call`, `execute_tool`, `compact_messages`, `validate_loopback_url`, `call_chat_completion`, `run_agent_loop` | Ciclo agentico in sola lettura (`list_files`, `read_file`, `search_text`, `calc`, `fetch_url`) su endpoint strettamente loopback, con compattazione automatica e `self_verify` opzionale. |
| `llama_cpu_proxy/memory.py` | `MemoryStore`, `DEFAULT_MEMORY_DB` | Memoria persistente cross-chat basata su SQLite FTS5 (`WAL`, query parametrizzate, deduplica, `recall_message` BM25). |
| `llama_cpu_proxy/tools.py` | `BuiltinToolRegistry`, `run_python_sandbox` | Tool nativi Web UI (`GET/POST /tools`): `run_python` in sandbox (`unshare -rn`, `python3 -I`, `rlimit`, `sys.addaudithook`) e `memory_save` / `memory_search` / `memory_delete`. |
| `llama_cpu_proxy/proxy.py` | `parse_content_length`, `compact_tools`, `compact_tool_messages`, `recall_relevant_turns`, `compact_history`, `should_include_tools`, `select_relevant_tools`, `inject_caveman_prompt`, `inject_memory_recall`, `optimize_chat_payload`, `make_handler`, `run_proxy` | Proxy HTTP/SSE trasparente davanti a `llama-server`: sicurezza base, pruning/selezione/minificazione MCP, finestra mobile + recupero pre-`user`, auto-recall memoria persistente, endpoint nativo `/tools`, modalità `--caveman`, cap `max_tokens=1024`, telemetria JSON senza contenuti utente, abort TCP `RST` su disconnessione. |
| `llama_cpu_proxy/cli.py` | `build_parser`, `main`, `cmd_*` | Entry point CLI per `status`, `models`, `split`, `bench`, `serve`, `run`, `agent`, `proxy`. |

## 3. Flusso di runtime

```mermaid
flowchart LR
    Client["Browser Web UI / Client API"] -->|":8000"| Proxy["llama-cpu-proxy proxy"]
    Proxy -->|":8001 (loopback)"| Server["ik_llama.cpp / llama.cpp"]
    Server --> Model["Modello GGUF (Q4_K_M, mmap)"]
    Server --> KV["KV Cache (16k, q8_0/q4_0, RAM 512 MiB)"]
```

- Con `ik_llama.cpp` abilitare `--webui llamacpp --webui-mcp-proxy` per esporre la Web UI moderna con supporto MCP e rotta `/cors-proxy`.
- La Web UI conserva la conversazione completa lato client (IndexedDB); il proxy ottimizza solo il payload inviato al motore per il turno corrente.

## 4. Pipeline interna di `llama_cpu_proxy/proxy.py`

Ogni `POST /v1/chat/completions` passa in ordine attraverso questi stadi (`optimize_chat_payload`):

```mermaid
flowchart TD
    A["POST /v1/chat/completions"] --> B["Auth Bearer opzionale (exempt /health) + check Content-Length <= 2 MiB"]
    B --> C["compact_tool_messages: vecchi role=tool <= 800 char, attivi <= 6000 char"]
    C --> D["compact_history: ultimi 8 msg (<= 4500 char) + top-2 vecchi msg pertinenti prima dell'ultimo user"]
    D --> E["inject_caveman_prompt (solo se --caveman, idempotente nel system iniziale)"]
    E --> F{"tools presenti?"}
    F -->|"No / non servono"| G["Rimuove tools, tool_choice, parallel_tool_calls"]
    F -->|"Servono"| H["select_relevant_tools (max 2, fuori loop tool) + compact_tools"]
    G --> I["Cap max_tokens=1024 se assente o <= 0"]
    H --> I
    I --> J["Log JSON metadata-only su stderr + inoltro con TCP_NODELAY"]
    J --> K{"Disconnessione client / Stop?"}
    K -->|Si| L["SO_LINGER(1,0) TCP RST -> arresto CPU immediato"]
    K -->|No| M["Streaming SSE trasparente"]
```

### Dettagli critici delle logiche
- **Invio pigro dei tool (`should_include_tools`)**: mantiene `tools` solo se:
  1. uno degli ultimi 2 messaggi ha `role == "tool"` o `tool_calls` (loop tool in corso);
  2. l'ultimo messaggio `user` contiene un URL (`URL_RE`) o un dominio (`DOMAIN_RE`);
  3. l'ultimo messaggio `user` contiene parole chiave d'azione/strumenti (`TOOL_INTENT_RE`);
  4. l'ultimo messaggio `user` nomina esplicitamente un tool (lunghezza ≥4 caratteri).
- **Minificazione schema (`compact_tools`)**: rimuove `$schema`, `title`, `examples`, `example` e riduce le descrizioni (`180` char per tool, `96` char per parametro) lasciando intatti nomi, tipi, enum e campi `required`.
- **Recupero senza chiamate LLM extra (`recall_relevant_turns`)**: estrae parole chiave filtrate da stopword italiane/inglesi dai turni esclusi dalla finestra e inserisce i `2` turni migliori **immediatamente prima dell'ultimo messaggio `user`**.

```mermaid
flowchart LR
    subgraph Bad["Inserimento in cima (rompe la cache)"]
        direction LR
        S1["system"] --> R1["ricordi variabili"] --> H1["ultimi messaggi (ricalcolati)"] --> U1["ultima domanda"]
    end
    subgraph Good["Inserimento prima dell'ultima domanda (riusa la cache)"]
        direction LR
        S2["system"] --> H2["ultimi messaggi (cache HIT)"] --> R2["ricordi variabili"] --> U2["ultima domanda"]
    end
```

- **Modalità Caveman (`inject_caveman_prompt`)**: quando `--caveman` è attivo, appende `CAVEMAN_SYSTEM_PROMPT` al primo messaggio `system` (o ne crea uno se assente). È idempotente e mantiene il prefisso statico, quindi non invalida la KV cache.

## 5. Ciclo agentico (`llama_cpu_proxy/agent.py`)

```mermaid
sequenceDiagram
    participant U as Utente (CLI)
    participant A as llama-cpu-proxy agent
    participant M as LLM loopback
    participant T as Tool sola lettura

    U->>A: task + workspace
    loop 1..max_steps
        A->>M: compact_messages() -> /v1/chat/completions
        M-->>A: testo oppure blocco ```tool JSON
        alt Blocco tool
            A->>T: execute_tool (sandbox)
            T-->>A: osservazione (troncata a max_chars=2000)
        else Risposta finale
            A->>A: break
        end
    end
    opt self_verify=True
        A->>M: verifica risposta rispetto alle osservazioni
        M-->>A: risposta finale verificata
    end
    A-->>U: AgentTrace(steps, final_answer)
```

## 6. Vincoli tecnici
- Su CPU a memoria condivisa, la banda DDR limita sia prefill sia generazione token; `AVX2/AVX-VNNI` (`-ngl 0`) rende più dell'offload iGPU su decode.
- La quantizzazione KV asimmetrica `-ctk q8_0 -ctv q4_0` dimezza la RAM della V-cache rispetto a `q8_0/q8_0` preservando qualità e throughput.
- `llama-cpu-proxy proxy` emette JSON compatto (`separators=(",", ":")`) e logga solo metadati numerici/flag su `stderr` (mai prompt o risposte).
