# Verified Technical Lessons

Concise log of real issues, verified root causes, and permanent fixes.

## 1. Asymmetric KV quantization and `--cache-ram` swapping
- **Symptom**: With `-c 16384 -ctk q8_0 -ctv q8_0` and the default `--cache-ram` (`8192` MiB), `llama-server` pushed `~38 MiB` into swap (`5,476` major page faults). Meanwhile `-ctk q4_0 -ctv q8_0` suffered a `-14.4%` decode penalty (`5.29` vs `6.18 t/s`).
- **Fix**: Use `-ctk q8_0 -ctv q4_0 --cache-ram 512` → `VmSwap: 0 kB`, `-275 MiB` RSS, halved V-cache, and unchanged throughput (`pp256=22.15`, `tg64=6.11 t/s`).

## 2. MCP schemas and long history saturate CPU prefill
- **Symptom**: Short prompts sent from a Web UI with MCP tools attached took minutes (`1.6 t/s` decode around ~6k tokens).
- **Fix**: Lazy tool pruning (`0` on plain questions, max `2` minified when needed), compaction of past `role: "tool"` outputs (`≤ 800` chars), and a rolling `≤ 8` message window (`≤ 4,500` chars) in `llama_cpu_proxy/proxy.py`.

## 3. Recall placement and KV cache invalidation
- **Symptom**: A bare 8-message window failed `3/3` questions on early facts (hallucinating values). Placing recalled turns right after `system` restored `3/3` recall but dropped cache hits (`cache=22`, `~12s` per turn).
- **Fix**: Insert recalled turns **immediately before the latest `user` message**: cache hits rose from `22` to `184` tokens (`8.4×`), latency dropped from `12s` to `4.3–5.0s`, and recall stayed `3/3`.

## 4. `ik_llama.cpp` serves the legacy Web UI without `--webui llamacpp`
- **Symptom**: After switching to `ik_llama.cpp`, MCP settings and previous conversations disappeared from the browser UI.
- **Fix**: Start `ik_llama.cpp` with `--webui llamacpp --webui-mcp-proxy` and hard-refresh the browser (`Ctrl+Shift+R`).

## 5. Verbose answers dominate perceived CPU latency
- **Symptom**: At `6–8 t/s`, a verbose `350`-token answer takes `~60s`.
- **Fix**: Enable `--caveman` on `llama-cpu-proxy proxy`: `-78.4%` generated tokens (`1,400 → 302`) and **`3.82×`** real speedup (`242s → 63s` across 4 questions).

## 6. Large batch sizes (`-b 2048`) freeze progress updates and Stop
- **Symptom**: With `-b 2048`, the progress bar and cancellation did not respond for ~2 minutes during long prefills.
- **Fix**: Use `-b 256 -ub 256` for ~11s responsiveness, plus TCP `RST` (`SO_LINGER(1,0)`) from the proxy on client disconnect.

## 7. `GGML_LTO=ON` and `GGML_CPU_INTEL_CLIENT` do not help on N100
- **Symptom**: Auditing build flags left `OFF` in `ik_llama.cpp`.
- **Measured result**: Sequential `-rtr 1 -p 256 -n 64 -r 3` benchmark gave `GGML_LTO=ON` at `24.50 ± 0.14` / `5.80 ± 0.38 t/s` vs `OFF` at `24.59 ± 0.06` / `5.94 ± 0.30 t/s` (`-0.37%` pp / `-2.36%` tg; temporary build removed). `GGML_CPU_INTEL_CLIENT` only activates under `HAVE_FANCY_SIMD` (`AVX-512`), absent on N100. `-DGGML_NATIVE=ON` already enables `HAVE_VNNI256` (`__AVXVNNI__`).

## 8. `-rtr` weight swap-out after idle and LXC host CPU contention
- **Symptom**: After ~17h idle on a shared 4-core N100 host (`load 15.66`, CPU PSI `some avg60=45%`), a 96-token proxied request dropped to `4.38 t/s` prefill (`21.9s`) and `1.71 t/s` decode (`0.44 t/s` shown in UI right after prefill).
- **Cause**: `-rtr` stores repacked tensors in anonymous RAM (`3.26 GiB` `Pss_Anon`), so without cgroup protection the kernel swapped out `226 MiB` (`48,032` major page faults). Meanwhile, `-t 4` stalls all 4 threads at every layer barrier whenever another VM/CT preempts even 1 host core.
- **Fix**: Added `MemorySwapMax=0` + `MemoryLow=3500M` (cgroup v2) to the engine `systemd` unit (`VmSwap: 0 kB`); on the host side, avoid concurrent CPU saturation or use `-t 3` when the host is persistently shared.

## 9. `ik_llama.cpp` tool calling requires `--jinja` + REPL eval in `run_python`
- **Symptom**: With `/tools` enabled, `POST /v1/chat/completions` containing `tools` returned `500` (`tools param requires --jinja flag`). Once `--jinja` was added, `Qwen3-4B` called `run_python` with bare expressions like `sum(range(1, 11))` without `print(...)`, returning `stdout: (empty)`.
- **Fix**: Added `--jinja` to the `llama-server` service and REPL-style evaluation of the final `ast.Expr` in `run_python_sandbox` (`llama_cpu_proxy/tools.py`).
