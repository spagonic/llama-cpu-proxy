"""Unit tests for llama-cpu-proxy engine manager."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from llama_cpu_proxy.bench import BenchResult, parse_llama_bench_json, pick_best
from llama_cpu_proxy.engine import EngineConfig, build_bench_cmd, build_server_cmd
from llama_cpu_proxy.hardware import parse_clinfo_list, parse_cpuinfo, parse_meminfo
from llama_cpu_proxy.models import resolve_safe_path, scan_models, split_plan_args


class HardwareParsingTests(unittest.TestCase):
    def test_parse_cpuinfo_and_meminfo(self) -> None:
        cpu = "model name\t: Intel(R) N100\nflags\t: fpu avx2 fma f16c avx_vnni sse4_2\n"
        model, flags = parse_cpuinfo(cpu)
        self.assertEqual(model, "Intel(R) N100")
        self.assertEqual(flags, ["avx2", "avx_vnni", "f16c", "fma"])

        mem = "MemTotal:        8388608 kB\nMemAvailable:    7000000 kB\nSwapTotal:       2097152 kB\n"
        total, avail, swap = parse_meminfo(mem)
        self.assertEqual(total, 8192)
        self.assertEqual(avail, 6835)
        self.assertEqual(swap, 2048)

    def test_parse_clinfo_list(self) -> None:
        raw = "Platform #0: Intel(R) OpenCL HD Graphics\n `-- Device #0: Intel(R) Graphics [0x46d1]\n"
        devices = parse_clinfo_list(raw)
        self.assertEqual(len(devices), 1)
        self.assertTrue(devices[0].is_gpu)
        self.assertEqual(devices[0].name, "Intel(R) Graphics [0x46d1]")


class ModelsTests(unittest.TestCase):
    def test_scan_groups_shards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tiny.gguf").write_bytes(b"a" * 1024)
            (root / "big-00001-of-00002.gguf").write_bytes(b"b" * 2048)
            (root / "big-00002-of-00002.gguf").write_bytes(b"c" * 2048)
            entries = scan_models(root)
            self.assertEqual([e.name for e in entries], ["big", "tiny"])
            self.assertTrue(entries[0].is_sharded)
            self.assertEqual(entries[0].shard_count, 2)
            self.assertTrue(entries[0].entry_path.endswith("big-00001-of-00002.gguf"))

    def test_resolve_safe_path_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "models"
            root.mkdir()
            self.assertEqual(resolve_safe_path(root, "a/b.gguf"), (root / "a/b.gguf").resolve())
            with self.assertRaises(ValueError):
                resolve_safe_path(root, "../secret.gguf")

    def test_split_plan_args(self) -> None:
        args = split_plan_args(Path("/opt/bin/llama-gguf-split"), Path("in.gguf"), Path("out/m"), 512)
        self.assertEqual(args, ["/opt/bin/llama-gguf-split", "--split", "--split-max-size", "512M", "in.gguf", "out/m"])
        with self.assertRaises(ValueError):
            split_plan_args(Path("split"), Path("in.gguf"), Path("out"), 16)


class EngineAndBenchTests(unittest.TestCase):
    def test_server_cmd_enforces_loopback_and_mmap(self) -> None:
        cfg = EngineConfig(
            model_path=Path("/models/m.gguf"),
            threads=4,
            ctx_size=2048,
            gpu_layers=0,
            flash_attn="on",
            cache_type_k="q8_0",
            cache_type_v="q8_0",
            cache_reuse=256,
            slot_save_path=Path("/tmp/slots"),
            draft_model=Path("/models/draft.gguf"),
            draft_max=6,
        )
        cmd = build_server_cmd(Path("/opt/llama.cpp/build/bin/llama-server"), cfg)
        self.assertIn("--host", cmd)
        self.assertIn("127.0.0.1", cmd)
        self.assertIn("8091", cmd)
        self.assertIn("-fa", cmd)
        self.assertIn("on", cmd)
        self.assertIn("-ctk", cmd)
        self.assertIn("q8_0", cmd)
        self.assertIn("-np", cmd)
        self.assertIn("1", cmd)
        self.assertIn("--cache-reuse", cmd)
        self.assertIn("--slot-save-path", cmd)
        self.assertIn("--spec-draft-model", cmd)
        self.assertNotIn("--no-mmap", cmd)
        default_cfg = EngineConfig(model_path=Path("/models/m.gguf"))
        self.assertEqual(default_cfg.ctx_size, 16384)
        self.assertEqual(default_cfg.parallel, 1)
        self.assertEqual(default_cfg.cache_type_k, "q8_0")
        self.assertEqual(default_cfg.cache_type_v, "q4_0")
        self.assertEqual(default_cfg.cache_ram_mib, 512)
        self.assertTrue(default_cfg.context_shift)
        disk_cmd = build_server_cmd(
            Path("llama-server"),
            EngineConfig(
                model_path=Path("m.gguf"),
                cache_disk_path=Path("/tmp/pcache"),
                context_shift=True,
            ),
        )
        self.assertIn("--context-shift", disk_cmd)
        self.assertIn("--cache-ram", disk_cmd)
        self.assertIn("--cache-disk", disk_cmd)
        self.assertIn("/tmp/pcache", disk_cmd)
        with self.assertRaises(ValueError):
            build_server_cmd(Path("llama-server"), EngineConfig(model_path=Path("m.gguf"), parallel=0))
        with self.assertRaises(ValueError):
            build_server_cmd(Path("llama-server"), EngineConfig(model_path=Path("m.gguf"), host="0.0.0.0"))
        with self.assertRaises(ValueError):
            build_server_cmd(Path("llama-server"), EngineConfig(model_path=Path("m.gguf"), cache_type_k="bogus"))

    def test_bench_parse_and_pick_best(self) -> None:
        raw = '[{"n_prompt": 128, "n_gen": 0, "avg_ts": 45.2}, {"n_prompt": 0, "n_gen": 64, "avg_ts": 12.7}]'
        pp, tg = parse_llama_bench_json(raw)
        self.assertEqual((pp, tg), (45.2, 12.7))
        cmd = build_bench_cmd(Path("llama-bench"), Path("m.gguf"), threads=4, gpu_layers=0)
        self.assertIn("json", cmd)
        best = pick_best(
            [
                BenchResult("cpu", 0, 4, 30.0, 10.5, True),
                BenchResult("gpu-all", 99, 4, 50.0, 12.1, True),
                BenchResult("broken", 8, 4, 0.0, 0.0, False, "oom"),
            ]
        )
        assert best is not None
        self.assertEqual(best.label, "gpu-all")


if __name__ == "__main__":
    unittest.main()
