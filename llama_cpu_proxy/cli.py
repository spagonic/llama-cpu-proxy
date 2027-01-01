"""CLI entry point for llama-cpu-proxy."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .agent import run_agent_loop
from .bench import BenchProfile, benchmark_profiles, pick_best
from .memory import DEFAULT_MEMORY_DB, MemoryStore
from .proxy import run_proxy
from .tools import BuiltinToolRegistry, DEFAULT_PYTHON_TIMEOUT_S
from .engine import (
    DEFAULT_LLAMA_BIN_DIR,
    DEFAULT_MODELS_DIR,
    EngineConfig,
    build_cli_cmd,
    build_server_cmd,
    find_binary,
    run_checked,
)
from .hardware import probe_hardware
from .models import resolve_safe_path, scan_models, split_plan_args


def _emit(payload: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    for key, val in payload.items():
        print(f"{key}: {val}")


def cmd_status(args: argparse.Namespace) -> int:
    hw = probe_hardware(args.models_dir)
    bins = {
        name: str(p) if (p := find_binary(name, Path(args.bin_dir))) else None
        for name in ("llama-server", "llama-cli", "llama-bench", "llama-gguf-split")
    }
    payload = {
        "version": __version__,
        "hardware": hw.to_dict(),
        "models_dir": str(Path(args.models_dir).resolve()),
        "binaries": bins,
    }
    if args.json:
        _emit(payload, True)
    else:
        print(f"llama-cpu-proxy v{__version__}")
        print(f"CPU      : {hw.cpu_model} ({hw.cpu_cores} cores, flags={','.join(hw.cpu_flags)})")
        print(f"RAM      : {hw.ram_available_mb} MB free / {hw.ram_total_mb} MB total (budget={hw.ram_budget_mb()} MB)")
        print(f"Disk     : {hw.disk_free_mb} MB free")
        gpus = ", ".join(f"{d.name} [{d.platform}]" for d in hw.opencl_devices if d.is_gpu) or "none"
        print(f"OpenCL   : {gpus}")
        print(f"Threads  : recommended={hw.recommended_threads}")
        for name, path in bins.items():
            print(f"Binary   : {name} -> {path or 'MISSING'}")
    return 0


def cmd_models(args: argparse.Namespace) -> int:
    hw = probe_hardware(args.models_dir)
    budget = hw.ram_budget_mb()
    entries = scan_models(Path(args.models_dir))
    if args.json:
        print(json.dumps({"ram_budget_mb": budget, "models": [e.to_dict() for e in entries]}, indent=2))
        return 0
    if not entries:
        print(f"No .gguf models found in {Path(args.models_dir).resolve()}")
        return 0
    print(f"Models in {Path(args.models_dir).resolve()} (RAM budget: {budget} MB)")
    for e in entries:
        fit = "RAM" if e.fits_in_ram(budget) else "DISK-PAGING"
        print(f"- {e.name}: {e.total_size_mb} MB, shards={e.shard_count}, mode={fit} ({e.entry_path})")
    return 0


def cmd_split(args: argparse.Namespace) -> int:
    split_bin = find_binary("llama-gguf-split", Path(args.bin_dir))
    if not split_bin:
        print("ERROR: llama-gguf-split not found", file=sys.stderr)
        return 1
    models_dir = Path(args.models_dir).resolve()
    src = resolve_safe_path(models_dir, args.source)
    out_prefix = resolve_safe_path(models_dir, args.out_prefix)
    if not src.is_file():
        print(f"ERROR: source model not found: {src}", file=sys.stderr)
        return 1
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    cmd = split_plan_args(split_bin, src, out_prefix, max_size_mb=args.max_size_mb)
    if args.dry_run:
        print("DRY-RUN:", " ".join(cmd))
        return 0
    proc = run_checked(cmd, timeout_s=600)
    if proc.returncode != 0:
        print(proc.stderr or proc.stdout, file=sys.stderr)
        return proc.returncode
    print(proc.stdout.strip() or f"Split completed -> {out_prefix}-00001-of-*.gguf")
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    bench_bin = find_binary("llama-bench", Path(args.bin_dir))
    if not bench_bin:
        print("ERROR: llama-bench not found", file=sys.stderr)
        return 1
    hw = probe_hardware(args.models_dir)
    model_path = Path(args.model).resolve()
    if not model_path.is_file():
        print(f"ERROR: model not found: {model_path}", file=sys.stderr)
        return 1
    threads = args.threads or hw.recommended_threads
    profiles = [
        BenchProfile("cpu-default", 0, "auto", "f16", "f16"),
        BenchProfile("cpu-fa-q8", 0, "on", "q8_0", "q8_0"),
        BenchProfile("cpu-fa-q4", 0, "on", "q4_0", "q4_0"),
    ]
    if args.include_gpu and hw.has_gpu:
        profiles.extend(
            [
                BenchProfile("hybrid-8", 8, "on", "q8_0", "q8_0"),
                BenchProfile("gpu-all", 99, "on", "q8_0", "q8_0"),
            ]
        )
    results = benchmark_profiles(bench_bin, model_path, threads=threads, profiles=profiles)
    best = pick_best(results)
    if args.json:
        print(
            json.dumps(
                {"results": [r.to_dict() for r in results], "best": best.to_dict() if best else None},
                indent=2,
            )
        )
        return 0
    for r in results:
        if r.ok:
            print(f"- {r.label} (ngl={r.gpu_layers}, t={r.threads}): pp={r.pp_tps} tok/s, tg={r.tg_tps} tok/s")
        else:
            print(f"- {r.label} (ngl={r.gpu_layers}): ERROR {r.error}")
    if best:
        print(f"Best: {best.label} (ngl={best.gpu_layers}, tg={best.tg_tps} tok/s, pp={best.pp_tps} tok/s)")
    return 0 if best else 1


def cmd_serve(args: argparse.Namespace) -> int:
    server_bin = find_binary("llama-server", Path(args.bin_dir))
    if not server_bin:
        print("ERROR: llama-server not found", file=sys.stderr)
        return 1
    hw = probe_hardware(args.models_dir)
    cfg = EngineConfig(
        model_path=Path(args.model).resolve(),
        threads=args.threads or hw.recommended_threads,
        ctx_size=args.ctx_size,
        parallel=args.parallel,
        batch_size=args.batch_size,
        ubatch_size=args.ubatch_size,
        gpu_layers=args.gpu_layers,
        mmap=not args.no_mmap,
        flash_attn=args.flash_attn,
        cache_type_k=args.cache_type_k,
        cache_type_v=args.cache_type_v,
        cache_reuse=args.cache_reuse,
        cache_ram_mib=args.cache_ram,
        cache_disk_path=Path(args.cache_disk).resolve() if args.cache_disk else None,
        cache_disk_max_mib=args.cache_disk_max_size,
        cache_disk_min_tokens=args.cache_disk_min_tokens,
        context_shift=not args.no_context_shift,
        slot_save_path=Path(args.slot_save_path).resolve() if args.slot_save_path else None,
        draft_model=Path(args.draft_model).resolve() if args.draft_model else None,
        draft_max=args.draft_max,
        host=args.host,
        port=args.port,
    )
    cmd = build_server_cmd(server_bin, cfg)
    if args.dry_run:
        print("DRY-RUN:", " ".join(cmd))
        return 0
    if not cfg.model_path.is_file():
        print(f"ERROR: model not found: {cfg.model_path}", file=sys.stderr)
        return 1
    os.execv(str(server_bin), cmd)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cli_bin = find_binary("llama-completion", Path(args.bin_dir)) or find_binary("llama-cli", Path(args.bin_dir))
    if not cli_bin:
        print("ERROR: llama-completion / llama-cli not found", file=sys.stderr)
        return 1
    hw = probe_hardware(args.models_dir)
    cfg = EngineConfig(
        model_path=Path(args.model).resolve(),
        threads=args.threads or hw.recommended_threads,
        ctx_size=args.ctx_size,
        gpu_layers=args.gpu_layers,
        mmap=not args.no_mmap,
        flash_attn=args.flash_attn,
        cache_type_k=args.cache_type_k,
        cache_type_v=args.cache_type_v,
    )
    cmd = build_cli_cmd(cli_bin, cfg, prompt=args.prompt, n_predict=args.n_predict)
    if args.dry_run:
        print("DRY-RUN:", " ".join(cmd))
        return 0
    if not cfg.model_path.is_file():
        print(f"ERROR: model not found: {cfg.model_path}", file=sys.stderr)
        return 1
    os.execv(str(cli_bin), cmd)
    return 0


def cmd_agent(args: argparse.Namespace) -> int:
    trace = run_agent_loop(
        task=args.task,
        workspace=Path(args.workspace).resolve(),
        endpoint=args.endpoint,
        max_steps=args.max_steps,
        max_tokens=args.max_tokens,
        self_verify=not args.no_verify,
    )
    if args.json:
        print(json.dumps({"steps": trace.steps, "final_answer": trace.final_answer}, indent=2, ensure_ascii=False))
        return 0
    for s in trace.steps:
        if s["action"] == "tool":
            print(f"[step {s['step']}] TOOL {s['tool']} {s['args']} -> {s['observation'][:200]}")
        else:
            print(f"[step {s['step']}] {s['action'].upper()}")
    print("\n" + trace.final_answer)
    return 0


def cmd_proxy(args: argparse.Namespace) -> int:
    bearer_token = args.api_key or os.environ.get("LLAMA_CPU_PROXY_API_KEY") or None
    memory_store: MemoryStore | None = None
    mem_arg = (args.memory_db or "").strip()
    if mem_arg.lower() != "none":
        if mem_arg:
            memory_store = MemoryStore(mem_arg)
        elif args.builtin_tools:
            memory_store = MemoryStore(DEFAULT_MEMORY_DB)
    tool_registry: BuiltinToolRegistry | None = None
    if args.builtin_tools:
        tool_registry = BuiltinToolRegistry(
            enable_python=not args.no_python_tool,
            memory_store=memory_store,
            python_timeout_s=args.python_timeout,
        )
    run_proxy(
        host=args.host,
        port=args.port,
        upstream=args.upstream,
        bearer_token=bearer_token,
        prune_tools=not args.no_prune_tools,
        caveman=args.caveman,
        max_tokens_cap=args.max_tokens_cap,
        tool_registry=tool_registry,
        memory_store=memory_store,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="llama-cpu-proxy", description="llama-cpu-proxy LLM engine manager (llama.cpp + mmap + OpenCL)")
    p.add_argument("--bin-dir", default=str(DEFAULT_LLAMA_BIN_DIR), help="Path to llama.cpp bin directory")
    p.add_argument("--models-dir", default=str(DEFAULT_MODELS_DIR), help="Directory containing .gguf models")
    sub = p.add_subparsers(dest="command", required=True)

    s_status = sub.add_parser("status", help="Show hardware, RAM budget, OpenCL GPU, and binaries")
    s_status.add_argument("--json", action="store_true")
    s_status.set_defaults(func=cmd_status)

    s_models = sub.add_parser("models", help="List single and sharded GGUF models")
    s_models.add_argument("--json", action="store_true")
    s_models.set_defaults(func=cmd_models)

    s_split = sub.add_parser("split", help="Split a GGUF model into smaller disk shards")
    s_split.add_argument("source", help="Source .gguf path inside models-dir")
    s_split.add_argument("out_prefix", help="Output shard prefix inside models-dir")
    s_split.add_argument("--max-size-mb", type=int, default=512)
    s_split.add_argument("--dry-run", action="store_true")
    s_split.set_defaults(func=cmd_split)

    s_bench = sub.add_parser("bench", help="Benchmark CPU KV/FA optimizations and optional OpenCL GPU")
    s_bench.add_argument("model", help="Path to .gguf model (or first shard)")
    s_bench.add_argument("--threads", type=int, default=0)
    s_bench.add_argument("--include-gpu", action="store_true", help="Also benchmark hybrid/OpenCL GPU")
    s_bench.add_argument("--json", action="store_true")
    s_bench.set_defaults(func=cmd_bench)

    s_serve = sub.add_parser("serve", help="Start OpenAI-compatible llama-server on loopback")
    s_serve.add_argument("model", help="Path to .gguf model (or first shard)")
    s_serve.add_argument("--threads", type=int, default=0)
    s_serve.add_argument("--ctx-size", type=int, default=16384)
    s_serve.add_argument("--parallel", type=int, default=1)
    s_serve.add_argument("--batch-size", type=int, default=256)
    s_serve.add_argument("--ubatch-size", type=int, default=256)
    s_serve.add_argument("--no-context-shift", action="store_true", help="Disable automatic KV context shifting")
    s_serve.add_argument("--gpu-layers", type=int, default=0)
    s_serve.add_argument("--flash-attn", choices=("on", "off", "auto"), default="on")
    s_serve.add_argument("--cache-type-k", default="q8_0")
    s_serve.add_argument("--cache-type-v", default="q4_0")
    s_serve.add_argument("--cache-reuse", type=int, default=256)
    s_serve.add_argument("--cache-ram", type=int, default=512, help="Max RAM prompt cache in MiB (prevents 8GiB default swap)")
    s_serve.add_argument("--cache-disk", default="", help="Persistent disk prompt cache directory (survives restarts)")
    s_serve.add_argument("--cache-disk-max-size", type=int, default=2048)
    s_serve.add_argument("--cache-disk-min-tokens", type=int, default=256)
    s_serve.add_argument("--slot-save-path", default="")
    s_serve.add_argument("--draft-model", default="", help="Draft GGUF for speculative decoding")
    s_serve.add_argument("--draft-max", type=int, default=8)
    s_serve.add_argument("--no-mmap", action="store_true")
    s_serve.add_argument("--host", default="127.0.0.1")
    s_serve.add_argument("--port", type=int, default=8091)
    s_serve.add_argument("--dry-run", action="store_true")
    s_serve.set_defaults(func=cmd_serve)

    s_run = sub.add_parser("run", help="Run a one-shot prompt via llama-completion")
    s_run.add_argument("model", help="Path to .gguf model (or first shard)")
    s_run.add_argument("-p", "--prompt", required=True)
    s_run.add_argument("-n", "--n-predict", type=int, default=256)
    s_run.add_argument("--threads", type=int, default=0)
    s_run.add_argument("--ctx-size", type=int, default=16384)
    s_run.add_argument("--gpu-layers", type=int, default=0)
    s_run.add_argument("--flash-attn", choices=("on", "off", "auto"), default="on")
    s_run.add_argument("--cache-type-k", default="q8_0")
    s_run.add_argument("--cache-type-v", default="q8_0")
    s_run.add_argument("--no-mmap", action="store_true")
    s_run.add_argument("--dry-run", action="store_true")
    s_run.set_defaults(func=cmd_run)

    s_agent = sub.add_parser("agent", help="Run sandboxed agentic loop against loopback llama-cpu-proxy serve")
    s_agent.add_argument("task", help="Task description for the local agent")
    s_agent.add_argument("--workspace", default=".", help="Workspace root for read-only tools")
    s_agent.add_argument("--endpoint", default="http://127.0.0.1:8091/v1/chat/completions")
    s_agent.add_argument("--max-steps", type=int, default=4)
    s_agent.add_argument("--max-tokens", type=int, default=384)
    s_agent.add_argument("--no-verify", action="store_true", help="Skip self-verification pass")
    s_agent.add_argument("--json", action="store_true")
    s_agent.set_defaults(func=cmd_agent)

    s_proxy = sub.add_parser("proxy", help="Run MCP & context optimization proxy in front of loopback llama-server")
    s_proxy.add_argument("--host", default="127.0.0.1")
    s_proxy.add_argument("--port", type=int, default=8000)
    s_proxy.add_argument("--upstream", default="http://127.0.0.1:8001")
    s_proxy.add_argument("--api-key", default="", help="Optional Bearer token (or LLAMA_CPU_PROXY_API_KEY env)")
    s_proxy.add_argument("--no-prune-tools", action="store_true", help="Disable lazy MCP tool schema pruning")
    s_proxy.add_argument("--caveman", action="store_true", help="Inject concise Caveman system directive server-side")
    s_proxy.add_argument("--max-tokens-cap", type=int, default=1024, help="Default max_tokens cap when unset/unlimited (0 disables)")
    s_proxy.add_argument("--builtin-tools", action="store_true", help="Expose native /tools endpoint (sandboxed run_python + SQLite memory)")
    s_proxy.add_argument("--no-python-tool", action="store_true", help="Disable run_python when --builtin-tools is enabled")
    s_proxy.add_argument("--memory-db", default="", help="SQLite FTS5 memory DB path (defaults to ~/.local/share/llama-cpu-proxy/memory.db with --builtin-tools; 'none' disables)")
    s_proxy.add_argument("--python-timeout", type=int, default=DEFAULT_PYTHON_TIMEOUT_S, help="Timeout in seconds for run_python sandbox")
    s_proxy.set_defaults(func=cmd_proxy)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
