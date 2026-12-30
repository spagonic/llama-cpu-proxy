# Sicurezza (Secure by Design)

Controlli di sicurezza realmente implementati nel codice di `llama-cpu-proxy`:

## 1. Isolamento di rete e autenticazione
- **Motore locale su loopback**: `EngineConfig.validate()` in `llama_cpu_proxy/engine.py` rifiuta host diversi da `127.0.0.1`, `localhost` o `::1`.
- **Upstream proxy vincolato**: `make_handler()` in `llama_cpu_proxy/proxy.py` valida `upstream_url` tramite `validate_loopback_url()`.
- **Autenticazione Bearer opzionale**: `llama-cpu-proxy proxy` accetta `--api-key` o la variabile d'ambiente `LLAMA_CPU_PROXY_API_KEY`; il confronto avviene in tempo costante con `hmac.compare_digest` (rotta `/health` esente).
- **Nessun segreto nel repo**: mai committare token o file `.env`; i commit passano dal pre-commit hook `secret_guard.py`.

## 2. Protezione richieste HTTP (`llama_cpu_proxy/proxy.py`)
- **Validazione `Content-Length`**: `parse_content_length()` rifiuta header non numerici o negativi con `400 Bad Request`.
- **Limite dimensione body**: `MAX_REQUEST_BYTES = 2 * 1024 * 1024` (`2 MiB`) protegge host con poca RAM da attacchi OOM (`413 Payload Too Large`).
- **Gestione disconnessioni**: `BrokenPipeError` e `ConnectionResetError` vengono gestiti senza traceback e inviano TCP `RST` (`SO_LINGER(1,0)`) all'upstream per liberare subito CPU.
- **Log senza dati sensibili**: `llama-cpu-proxy proxy` scrive su `stderr` solo metadati numerici/flag (`msgs_in`, `msgs`, `dropped_msgs`, `tools_in`, `tools_kept`, `reason`, `saved_tool_chars`, `capped_tokens`, `caveman`, `bytes_in`, `bytes_out`).

## 3. Sandbox dell'agente locale (`llama_cpu_proxy/agent.py`, `llama_cpu_proxy/models.py`)
- **Path traversal**: `resolve_safe_path()` verifica con `Path.is_relative_to()` che ogni percorso rimanga dentro la cartella consentita (`workspace` o `models-dir`).
- **Tool in sola lettura**: `execute_tool()` espone solo `list_files`, `read_file`, `search_text`, `calc` e `fetch_url` (nessuna scrittura file né esecuzione comandi).
- **Calcolatore sicuro**: `safe_calc()` valuta espressioni aritmetiche tramite `ast.parse(..., mode="eval")` consentendo solo nodi numerici/operatori aritmetici e limitando gli esponenti (`abs(right) <= 100`).
- **Protezione SSRF con verifica redirect**: `validate_public_url()` blocca schemi diversi da `http`/`https`, `localhost` e IP privati/loopback/link-local/multicast/reserved. `_SafeRedirectHandler` ripete la validazione su ogni hop redirect (massimo `3` redirect).
- **Nessuna chiamata `shell=True`**: tutti i subprocessi in `llama_cpu_proxy/engine.py` e `llama_cpu_proxy/hardware.py` usano liste di argomenti esplicite con timeout.

## 4. Limiti noti
- Quando `LLAMA_CPU_PROXY_API_KEY` non è impostata e `llama-cpu-proxy proxy` ascolta su `0.0.0.0`, chiunque nella LAN può usare l'endpoint. Impostare `LLAMA_CPU_PROXY_API_KEY` o legare il proxy a `127.0.0.1` se la rete non è fidata.
- `--webui-mcp-proxy` su `ik_llama.cpp` espone un proxy CORS sperimentale (`/cors-proxy`): abilitarlo solo in reti fidate.
