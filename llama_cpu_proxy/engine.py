"""llama.cpp process wrapper with mmap zero-copy, loopback binding, and safe exec."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEFAULT_LLAMA_BIN_DIR = Path(os.environ.get("LLAMA_CPU_PROXY_BIN_DIR", "/opt/llama.cpp/build/bin"))
DEFAULT_MODELS_DIR = Path(os.environ.get("LLAMA_CPU_PROXY_MODELS_DIR", str(Path.home() / "models")))


VALID_KV_TYPES = ("f16", "f32", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0")
VALID_FA_MODES = ("on", "off", "auto")


@dataclass(frozen=True)
class EngineConfig:
    model_path: Path
    threads: int = 4
    ctx_size: int = 16384
    parallel: int = 1
    gpu_layers: int = 0
    batch_size: int = 256
    ubatch_size: int = 256
    mmap: bool = True
    mlock: bool = False
    flash_attn: str = "on"
    cache_type_k: str = "q8_0"
    cache_type_v: str = "q4_0"
    cache_reuse: int = 256
    cache_ram_mib: int = 512
    cache_disk_path: Path | None = None
    cache_disk_max_mib: int = 2048
    cache_disk_min_tokens: int = 256
    context_shift: bool = True
    slot_save_path: Path | None = None
    draft_model: Path | None = None
    draft_max: int = 8
    host: str = "127.0.0.1"
    port: int = 8091

    def validate(self) -> None:
        if self.threads < 1:
            raise ValueError("threads must be >= 1")
        if self.ctx_size < 128:
            raise ValueError("ctx_size must be >= 128")
        if self.parallel < 1:
            raise ValueError("parallel must be >= 1")
        if self.batch_size < 32 or self.ubatch_size < 32:
            raise ValueError("batch_size and ubatch_size must be >= 32")
        if self.gpu_layers < 0:
            raise ValueError("gpu_layers must be >= 0")
        if self.flash_attn not in VALID_FA_MODES:
            raise ValueError(f"flash_attn must be one of {VALID_FA_MODES}")
        if self.cache_type_k not in VALID_KV_TYPES:
            raise ValueError(f"cache_type_k must be one of {VALID_KV_TYPES}")
        if self.cache_type_v not in VALID_KV_TYPES:
            raise ValueError(f"cache_type_v must be one of {VALID_KV_TYPES}")
        if self.cache_reuse < 0:
            raise ValueError("cache_reuse must be >= 0")
        if self.cache_ram_mib < -1:
            raise ValueError("cache_ram_mib must be >= -1")
        if self.cache_disk_max_mib < -1:
            raise ValueError("cache_disk_max_mib must be >= -1")
        if self.cache_disk_min_tokens < 1:
            raise ValueError("cache_disk_min_tokens must be >= 1")
        if self.draft_max < 1:
            raise ValueError("draft_max must be >= 1")
        if self.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"Refusing non-loopback bind host by default: {self.host}")
        if not (1 <= self.port <= 65535):
            raise ValueError("port must be in 1..65535")


def find_binary(name: str, bin_dir: Path = DEFAULT_LLAMA_BIN_DIR) -> Path | None:
    candidate = bin_dir / name
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return candidate
    found = shutil.which(name)
    return Path(found) if found else None


def build_server_cmd(server_bin: Path, cfg: EngineConfig) -> list[str]:
    """Build safe argument vector for `llama-server` (never uses shell=True)."""
    cfg.validate()
    cmd = [
        str(server_bin),
        "-m",
        str(cfg.model_path),
        "-t",
        str(cfg.threads),
        "-c",
        str(cfg.ctx_size),
        "-np",
        str(cfg.parallel),
        "-b",
        str(cfg.batch_size),
        "-ub",
        str(cfg.ubatch_size),
        "-ngl",
        str(cfg.gpu_layers),
        "-fa",
        cfg.flash_attn,
        "-ctk",
        cfg.cache_type_k,
        "-ctv",
        cfg.cache_type_v,
        "--cache-ram",
        str(cfg.cache_ram_mib),
        "--host",
        cfg.host,
        "--port",
        str(cfg.port),
    ]
    if cfg.cache_reuse > 0:
        cmd.extend(["--cache-reuse", str(cfg.cache_reuse)])
    if cfg.cache_disk_path is not None:
        cmd.extend(
            [
                "--cache-disk",
                str(cfg.cache_disk_path),
                "--cache-disk-max-size",
                str(cfg.cache_disk_max_mib),
                "--cache-disk-min-tokens",
                str(cfg.cache_disk_min_tokens),
            ]
        )
    if cfg.context_shift:
        cmd.append("--context-shift")
    if cfg.slot_save_path is not None:
        cmd.extend(["--slot-save-path", str(cfg.slot_save_path)])
    if cfg.draft_model is not None:
        cmd.extend(
            [
                "--spec-draft-model",
                str(cfg.draft_model),
                "--spec-draft-n-max",
                str(cfg.draft_max),
            ]
        )
    if not cfg.mmap:
        cmd.append("--no-mmap")
    if cfg.mlock:
        cmd.append("--mlock")
    return cmd


def build_cli_cmd(cli_bin: Path, cfg: EngineConfig, prompt: str, n_predict: int = 256) -> list[str]:
    cfg.validate()
    cmd = [
        str(cli_bin),
        "-m",
        str(cfg.model_path),
        "-t",
        str(cfg.threads),
        "-c",
        str(cfg.ctx_size),
        "-b",
        str(cfg.batch_size),
        "-ngl",
        str(cfg.gpu_layers),
        "-fa",
        cfg.flash_attn,
        "-ctk",
        cfg.cache_type_k,
        "-ctv",
        cfg.cache_type_v,
        "-n",
        str(n_predict),
        "-no-cnv",
        "-p",
        prompt,
    ]
    if not cfg.mmap:
        cmd.append("--no-mmap")
    if cfg.mlock:
        cmd.append("--mlock")
    return cmd


def build_bench_cmd(
    bench_bin: Path,
    model_path: Path,
    threads: int,
    gpu_layers: int,
    p_tokens: int = 128,
    n_tokens: int = 64,
    reps: int = 1,
    flash_attn: str = "auto",
    cache_type_k: str = "f16",
    cache_type_v: str = "f16",
) -> list[str]:
    return [
        str(bench_bin),
        "-m",
        str(model_path),
        "-t",
        str(threads),
        "-ngl",
        str(gpu_layers),
        "-fa",
        flash_attn,
        "-ctk",
        cache_type_k,
        "-ctv",
        cache_type_v,
        "-p",
        str(p_tokens),
        "-n",
        str(n_tokens),
        "-r",
        str(reps),
        "-o",
        "json",
    ]


def run_checked(cmd: list[str], timeout_s: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
