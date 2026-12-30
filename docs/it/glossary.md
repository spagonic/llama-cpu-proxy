# Glossario

Definizioni essenziali dei termini usati in codice e documentazione di `llama-cpu-proxy`.

| Termine | Definizione | Dove si trova |
|---|---|---|
| **Lazy MCP Pruning** | Rimozione degli schemi JSON dei tool MCP dalle richieste che non richiedono strumenti esterni (`0` tool inviati). | `should_include_tools` (`llama_cpu_proxy/proxy.py`) |
| **Per-Tool Filtering** | Selezione dei soli `2` tool più pertinenti alla domanda corrente (quando non c'è già un loop tool aperto). | `select_relevant_tools` (`llama_cpu_proxy/proxy.py`) |
| **Schema Minification** | Eliminazione di metadati JSON Schema non funzionali (`$schema`, `title`, `examples`, `example`) e taglio delle descrizioni lunghe senza alterare nomi, tipi o `required`. | `compact_tools` (`llama_cpu_proxy/proxy.py`) |
| **Finestra mobile + recall** | Invio degli ultimi `8` messaggi (`≤ 4.500` char) più fino a `2` vecchi messaggi pertinenti per parole chiave, inseriti **prima dell'ultima domanda**. | `compact_history`, `recall_relevant_turns` (`llama_cpu_proxy/proxy.py`) |
| **KV Prefix Cache (LCP)** | Riuso dei token iniziali già calcolati in RAM dal motore LLM finché il prefisso resta identico. | `llama-server` / `ik_llama.cpp` (`--cache-ram`) |
| **Modalità Caveman** | Direttiva di sistema sintetica (`--caveman`) che riduce del `~78%` i token di risposta eliminando prosa superflua. | `CAVEMAN_SYSTEM_PROMPT`, `inject_caveman_prompt` (`llama_cpu_proxy/proxy.py`) |
| **Context Shift** | Spostamento automatico dei token più vecchi fuori dalla KV cache quando la generazione raggiunge `-c 16384`. | `--context-shift on` |
| **Run-Time Repack (`-rtr`)** | Ottimizzazione di `ik_llama.cpp` che riorganizza in memoria i tensori per velocizzare i kernel CPU. | `ik_llama.cpp` (`llama-server`) |
| **Shard GGUF** | Modello `.gguf` diviso in più file (`-00001-of-0000N.gguf`) per gestione disco/memoria. | `scan_models`, `split_plan_args` (`llama_cpu_proxy/models.py`) |
| **TCP RST Abort** | Invio di un reset socket (`SO_LINGER(1,0)`) al motore quando il client chiude lo stream, così la CPU si ferma subito. | `_abort_upstream_socket` (`llama_cpu_proxy/proxy.py`) |
