"""Auto-benchmark CPU vs OpenCL hybrid/GPU configs using llama-bench."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from .engine import build_bench_cmd, run_checked


@dataclass(frozen=True)
class BenchResult:
    label: str
    gpu_layers: int
    threads: int
    pp_tps: float
    tg_tps: float
    ok: bool
    error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def parse_llama_bench_json(raw: str) -> tuple[float, float]:
    """Extract prompt-processing (pp) and token-generation (tg) tok/s from llama-bench JSON."""
    data = json.loads(raw)
    pp = 0.0
    tg = 0.0
    for row in data:
        if row.get("n_prompt", 0) > 0 and row.get("n_gen", 0) == 0:
            pp = max(pp, float(row.get("avg_ts", 0.0)))
        elif row.get("n_gen", 0) > 0:
            tg = max(tg, float(row.get("avg_ts", 0.0)))
    return round(pp, 2), round(tg, 2)


@dataclass(frozen=True)
class BenchProfile:
    label: str
    gpu_layers: int
    flash_attn: str = "auto"
    cache_type_k: str = "f16"
    cache_type_v: str = "f16"


def benchmark_profiles(
    bench_bin: Path,
    model_path: Path,
    threads: int,
    profiles: list[BenchProfile] | None = None,
    timeout_s: int = 240,
) -> list[BenchResult]:
    """Run llama-bench across CPU, modern KV/FA, and optional GPU profiles."""
    targets = profiles or [
        BenchProfile("cpu-default", 0, "auto", "f16", "f16"),
        BenchProfile("cpu-fa-q8", 0, "on", "q8_0", "q8_0"),
        BenchProfile("cpu-fa-q4", 0, "on", "q4_0", "q4_0"),
    ]
    results: list[BenchResult] = []
    for prof in targets:
        cmd = build_bench_cmd(
            bench_bin,
            model_path,
            threads=threads,
            gpu_layers=prof.gpu_layers,
            flash_attn=prof.flash_attn,
            cache_type_k=prof.cache_type_k,
            cache_type_v=prof.cache_type_v,
        )
        try:
            proc = run_checked(cmd, timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001
            results.append(
                BenchResult(
                    label=prof.label,
                    gpu_layers=prof.gpu_layers,
                    threads=threads,
                    pp_tps=0.0,
                    tg_tps=0.0,
                    ok=False,
                    error=str(exc),
                )
            )
            continue
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()[:300]
            results.append(
                BenchResult(
                    label=prof.label,
                    gpu_layers=prof.gpu_layers,
                    threads=threads,
                    pp_tps=0.0,
                    tg_tps=0.0,
                    ok=False,
                    error=err,
                )
            )
            continue
        try:
            pp, tg = parse_llama_bench_json(proc.stdout)
            results.append(
                BenchResult(
                    label=prof.label,
                    gpu_layers=prof.gpu_layers,
                    threads=threads,
                    pp_tps=pp,
                    tg_tps=tg,
                    ok=True,
                )
            )
        except (ValueError, KeyError, TypeError) as exc:
            results.append(
                BenchResult(
                    label=prof.label,
                    gpu_layers=prof.gpu_layers,
                    threads=threads,
                    pp_tps=0.0,
                    tg_tps=0.0,
                    ok=False,
                    error=f"parse error: {exc}",
                )
            )
    return results


def pick_best(results: list[BenchResult]) -> BenchResult | None:
    ok_rows = [r for r in results if r.ok]
    if not ok_rows:
        return None
    return max(ok_rows, key=lambda r: (r.tg_tps, r.pp_tps))
