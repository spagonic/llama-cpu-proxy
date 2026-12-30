"""Hardware probing and safe memory budgeting (CPU, RAM, disk, OpenCL)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class OpenCLDevice:
    platform: str
    name: str
    is_gpu: bool


@dataclass(frozen=True)
class HardwareProfile:
    cpu_model: str
    cpu_cores: int
    cpu_flags: list[str]
    ram_total_mb: int
    ram_available_mb: int
    swap_total_mb: int
    disk_free_mb: int
    opencl_devices: list[OpenCLDevice]

    @property
    def has_avx2(self) -> bool:
        return "avx2" in self.cpu_flags

    @property
    def has_avx_vnni(self) -> bool:
        return "avx_vnni" in self.cpu_flags

    @property
    def has_gpu(self) -> bool:
        return any(d.is_gpu for d in self.opencl_devices)

    @property
    def recommended_threads(self) -> int:
        # Leave 0-1 core margin only on large CPUs; on 4-core N100 use all 4 cores.
        if self.cpu_cores <= 4:
            return max(1, self.cpu_cores)
        return max(1, self.cpu_cores - 1)

    def ram_budget_mb(self, reserve_mb: int = 1024) -> int:
        """Safe RAM budget for model pages/KV cache without pushing the OS to OOM."""
        return max(256, self.ram_available_mb - reserve_mb)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["has_avx2"] = self.has_avx2
        data["has_avx_vnni"] = self.has_avx_vnni
        data["has_gpu"] = self.has_gpu
        data["recommended_threads"] = self.recommended_threads
        data["ram_budget_mb"] = self.ram_budget_mb()
        return data


def parse_cpuinfo(text: str) -> tuple[str, list[str]]:
    model = "unknown"
    flags: set[str] = set()
    wanted = {"avx", "avx2", "avx_vnni", "avx512f", "fma", "f16c", "bmi2"}
    for line in text.splitlines():
        if line.startswith("model name") and model == "unknown":
            parts = line.split(":", 1)
            if len(parts) == 2:
                model = parts[1].strip()
        elif line.startswith("flags"):
            parts = line.split(":", 1)
            if len(parts) == 2:
                for tok in parts[1].split():
                    if tok in wanted:
                        flags.add(tok)
    return model, sorted(flags)


def parse_meminfo(text: str) -> tuple[int, int, int]:
    values_kb: dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z_()]+):\s+(\d+)\s+kB$", line.strip())
        if m:
            values_kb[m.group(1)] = int(m.group(2))
    return (
        values_kb.get("MemTotal", 0) // 1024,
        values_kb.get("MemAvailable", 0) // 1024,
        values_kb.get("SwapTotal", 0) // 1024,
    )


def parse_clinfo_list(text: str) -> list[OpenCLDevice]:
    devices: list[OpenCLDevice] = []
    platform = "unknown"
    for line in text.splitlines():
        pm = re.match(r"^\s*Platform #\d+:\s*(.+)$", line)
        if pm:
            platform = pm.group(1).strip()
            continue
        dm = re.match(r"^[\s`|\\-]+Device #\d+:\s*(.+)$", line)
        if dm:
            name = dm.group(1).strip()
            combined = f"{platform} {name}".lower()
            is_gpu = any(k in combined for k in ("graphics", "gpu", "arc", "iris", "uhd", "hd"))
            devices.append(OpenCLDevice(platform=platform, name=name, is_gpu=is_gpu))
    return devices


def probe_opencl() -> list[OpenCLDevice]:
    clinfo = shutil.which("clinfo")
    if not clinfo:
        return []
    try:
        res = subprocess.run(
            [clinfo, "-l"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_clinfo_list(res.stdout)


def probe_hardware(disk_path: str | Path = ".") -> HardwareProfile:
    cpu_text = ""
    mem_text = ""
    try:
        cpu_text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        pass
    try:
        mem_text = Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        pass

    cpu_model, cpu_flags = parse_cpuinfo(cpu_text)
    ram_total_mb, ram_available_mb, swap_total_mb = parse_meminfo(mem_text)
    target = Path(disk_path).resolve()
    disk_free_mb = shutil.disk_usage(target if target.exists() else Path(".")).free // (1024 * 1024)
    return HardwareProfile(
        cpu_model=cpu_model,
        cpu_cores=os.cpu_count() or 1,
        cpu_flags=cpu_flags,
        ram_total_mb=ram_total_mb,
        ram_available_mb=ram_available_mb,
        swap_total_mb=swap_total_mb,
        disk_free_mb=disk_free_mb,
        opencl_devices=probe_opencl(),
    )
