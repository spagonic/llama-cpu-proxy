"""Local GGUF model & shard management with path-traversal protection."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

SHARD_RE = re.compile(r"^(?P<stem>.+)-(?P<idx>\d{5})-of-(?P<total>\d{5})\.gguf$")


@dataclass(frozen=True)
class ModelEntry:
    name: str
    entry_path: str
    files: list[str]
    shard_count: int
    total_size_mb: float

    @property
    def is_sharded(self) -> bool:
        return self.shard_count > 1

    def fits_in_ram(self, ram_budget_mb: int) -> bool:
        return self.total_size_mb <= ram_budget_mb

    def to_dict(self) -> dict:
        data = asdict(self)
        data["is_sharded"] = self.is_sharded
        return data


def resolve_safe_path(base_dir: Path, candidate: str | Path) -> Path:
    """Resolve `candidate` ensuring it stays strictly inside `base_dir`."""
    base = base_dir.resolve()
    raw = Path(candidate)
    resolved = (raw if raw.is_absolute() else base / raw).resolve()
    if resolved != base and not resolved.is_relative_to(base):
        raise ValueError(f"Path escapes allowed directory {base}: {candidate}")
    return resolved


def scan_models(models_dir: Path) -> list[ModelEntry]:
    """Scan a directory for single or split GGUF models, grouping shards together."""
    root = models_dir.resolve()
    if not root.is_dir():
        return []

    groups: dict[str, list[tuple[int, Path]]] = {}
    singles: list[Path] = []
    for path in sorted(root.rglob("*.gguf")):
        if not path.is_file():
            continue
        m = SHARD_RE.match(path.name)
        if m:
            key = str((path.parent / m.group("stem")).resolve())
            groups.setdefault(key, []).append((int(m.group("idx")), path))
        else:
            singles.append(path)

    entries: list[ModelEntry] = []
    for path in singles:
        size_mb = round(path.stat().st_size / (1024 * 1024), 1)
        entries.append(
            ModelEntry(
                name=path.stem,
                entry_path=str(path),
                files=[str(path)],
                shard_count=1,
                total_size_mb=size_mb,
            )
        )

    for key, parts in sorted(groups.items()):
        parts.sort(key=lambda item: item[0])
        ordered_files = [p for _, p in parts]
        total_mb = round(sum(p.stat().st_size for p in ordered_files) / (1024 * 1024), 1)
        entries.append(
            ModelEntry(
                name=Path(key).name,
                entry_path=str(ordered_files[0]),
                files=[str(p) for p in ordered_files],
                shard_count=len(ordered_files),
                total_size_mb=total_mb,
            )
        )
    entries.sort(key=lambda e: e.name.lower())
    return entries


def split_plan_args(
    split_bin: Path,
    source_gguf: Path,
    out_prefix: Path,
    max_size_mb: int = 512,
) -> list[str]:
    """Build safe argument list for `llama-gguf-split`."""
    if max_size_mb < 64:
        raise ValueError("max_size_mb must be >= 64 MB")
    return [
        str(split_bin),
        "--split",
        "--split-max-size",
        f"{max_size_mb}M",
        str(source_gguf),
        str(out_prefix),
    ]
