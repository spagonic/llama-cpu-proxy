# Lezioni Tecniche Verificate

Raccolta concisa di problemi reali, cause verificate e soluzioni permanenti.

## 1. Quantizzazione KV asimmetrica e swap da `--cache-ram`
- **Sintomo**: Con `-c 16384 -ctk q8_0 -ctv q8_0` e `--cache-ram` di default (`8192` MiB), `llama-server` mandava `~38 MiB` in swap (`5.476` major page fault). Inoltre `-ctk q4_0 -ctv q8_0` perdeva `-14.4%` in decode (`5.29` vs `6.18 t/s`).
- **Soluzione**: Usare `-ctk q8_0 -ctv q4_0 --cache-ram 512` → `VmSwap: 0 kB`, `-275 MiB` RSS, V-cache dimezzata e throughput intatto (`pp256=22.15`, `tg64=6.11 t/s`).

## 2. Schemi MCP e cronologia lunga saturano la CPU
- **Sintomo**: Richieste brevi da Web UI con tool MCP allegati impiegavano minuti (`1.6 t/s` decode a ~6k token).
- **Soluzione**: Pruning pigro dei tool (`0` su domande normali, max `2` minificati quando servono), compattazione `role: "tool"` vecchi (`≤ 800` char) e finestra mobile `≤ 8` messaggi (`≤ 4.500` char) in `llama_cpu_proxy/proxy.py`.

## 3. Posizione della nota di recupero e invalidazione KV cache
- **Sintomo**: Una finestra secca di 8 messaggi fallisce `3/3` domande su fatti iniziali (allucinando valori). Aggiungere il recupero subito dopo `system` ripristinava `3/3` recall ma azzerava gli hit di cache (`cache=22`, `~12s` a turno).
- **Soluzione**: Inserire la nota recuperata **subito prima dell'ultimo messaggio `user`**: cache hit `22 → 184` token (`8.4×`), latenza `12s → 4.3–5.0s`, recall `3/3`.

## 4. `ik_llama.cpp` serve la vecchia Web UI senza `--webui llamacpp`
- **Sintomo**: Passando a `ik_llama.cpp` scomparivano impostazioni MCP e conversazioni precedenti.
- **Soluzione**: Avviare `ik_llama.cpp` con `--webui llamacpp --webui-mcp-proxy` e forzare `Ctrl+Shift+R` nel browser.

## 5. Risposte verbose sono il principale collo di bottiglia percepito su CPU
- **Sintomo**: A `6–8 t/s`, una risposta prolissa da `350` token richiede `~60s`.
- **Soluzione**: Attivare `--caveman` su `llama-cpu-proxy proxy`: `-78.4%` token generati (`1.400 → 302`) e speedup reale **`3.82×`** (`242s → 63s` su 4 domande).

## 6. Batch grandi (`-b 2048`) bloccano progress e Stop
- **Sintomo**: Con `-b 2048`, la barra di avanzamento e la cancellazione non rispondevano per ~2 minuti durante prefill lunghi.
- **Soluzione**: Usare `-b 256 -ub 256` per feedback e cancellazione ogni ~11s, più TCP `RST` (`SO_LINGER(1,0)`) dal proxy su disconnessione client.

## 7. `GGML_LTO=ON` e `GGML_CPU_INTEL_CLIENT` non migliorano N100
- **Sintomo**: Verifica di eventuali flag di compilazione lasciati `OFF` su `ik_llama.cpp`.
- **Risultato misurato**: Benchmark sequenziale `-rtr 1 -p 256 -n 64 -r 3` ha dato `GGML_LTO=ON` a `24.50 ± 0.14` / `5.80 ± 0.38 t/s` contro `OFF` a `24.59 ± 0.06` / `5.94 ± 0.30 t/s` (`-0.37%` pp / `-2.36%` tg; build temporanea rimossa). `GGML_CPU_INTEL_CLIENT` agisce solo sotto `HAVE_FANCY_SIMD` (`AVX-512`), assente su N100. `-DGGML_NATIVE=ON` abilita già `HAVE_VNNI256` (`__AVXVNNI__`).

## 8. Swap-out dei pesi `-rtr` dopo idle e contesa CPU in LXC
- **Sintomo**: Dopo ~17h di inattività su host N100 condiviso (`load 15.66`, PSI CPU `some avg60=45%`), una richiesta da 96 token con proxy attivo è scesa a `4.38 t/s` prefill (`21.9s`) e `1.71 t/s` decode (`0.44 t/s` mostrati in UI subito dopo il prefill).
- **Causa**: Con `-rtr` i tensori ripacchettati stanno in RAM anonima (`3.26 GiB` `Pss_Anon`), quindi senza limiti cgroup il kernel aveva swappato `226 MiB` (`48.032` major page fault). In parallelo, con `-t 4` la preemption di anche 1 core da parte di altre VM/CT sull'host blocca la barriera di tutti i 4 thread a ogni layer.
- **Soluzione**: Aggiunto `MemorySwapMax=0` + `MemoryLow=3500M` (cgroup v2) sull'unit `systemd` del motore (`VmSwap: 0 kB`); lato host, evitare saturazione CPU concorrente o usare `-t 3` se l'host è costantemente condiviso.

## 9. Tool calling `ik_llama.cpp` richiede `--jinja` + valutazione REPL in `run_python`
- **Sintomo**: Con `/tools` attivo, `POST /v1/chat/completions` con `tools` restituiva `500` (`tools param requires --jinja flag`). Una volta abilitato `--jinja`, `Qwen3-4B` invocava `run_python` con espressioni nude tipo `sum(range(1, 11))` senza `print(...)`, producendo `stdout: (empty)`.
- **Soluzione**: Aggiunto `--jinja` al servizio `llama-server` e valutazione REPL dell'ultimo `ast.Expr` nel bootstrap di `run_python_sandbox` (`llama_cpu_proxy/tools.py`).
