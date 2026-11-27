"""测试辅助：用最小记录集构造采集文件，避免测试依赖外部分发生成器。"""

from __future__ import annotations

import itertools
import json
import os
import shutil
from pathlib import Path


from gameperf.capture import load_capture
from gameperf.detect import DetectConfig, detect_all
from gameperf.rules import evaluate

DEFAULT_COUNTERS = ["ft", "cpu_main", "gpu", "gc", "gc_ms", "dc", "phys", "ui",
                    "script", "mem"]

# 宿主沙箱只保证工作区可写，系统临时目录会被拒绝（WinError 5），
# 所以测试临时目录必须落在包目录下。
TMP_ROOT = Path(__file__).resolve().parents[1] / ".test-tmp"


class TempDir:
    """工作区内的临时目录。

    不能用 tempfile.mkdtemp：它在 Windows 上创建的目录带了受限 ACL，本进程随后
    无法在其下继续建子目录（WinError 5，宿主沙箱下必然复现）。
    """

    _counter = itertools.count()

    def __init__(self, prefix: str = "t"):
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.path = TMP_ROOT / f"{prefix}-{os.getpid()}-{next(self._counter)}"
        self.path.mkdir(exist_ok=True)

    def cleanup(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


def session(**over) -> dict:
    header = {
        "type": "session", "schema": "gameperf.capture/1", "tool": "unity",
        "tool_version": "test", "target_fps": 60,
        "counters": list(DEFAULT_COUNTERS),
        "app": {"name": "TestGame", "version": "1.0", "build": "b1"},
        "device": {"model": "TestDevice", "ram_mb": 4000},
    }
    header.update(over)
    return header


def frame(index: int, t: float, ft: float, **metrics) -> dict:
    rec = {"type": "frame", "i": index, "t": round(t, 4), "ft": round(ft, 3)}
    for key, value in metrics.items():
        if value is not None:
            rec[key] = value
    return rec


def steady(index: int, t: float, ft: float = 16.67, **over) -> dict:
    """一帧"正常 60FPS"采样，可选覆盖个别指标。"""
    metrics = {"cpu_main": 8.0, "gpu": 11.0, "gc": 8192, "gc_ms": 0.0,
               "dc": 380, "phys": 0.9, "ui": 1.1, "script": 4.2, "mem": 400_000_000}
    metrics.update(over)
    return frame(index, t, ft, **metrics)


def write_capture(tmp_path: Path, records: list[dict], name: str = "cap.jsonl") -> str:
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
                    encoding="utf-8")
    return str(path)


def write_raw(tmp_path: Path, text: str, name: str = "raw.jsonl") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def build_series(n: int, ft_fn, metric_fn=None) -> list[dict]:
    """按给定帧耗时函数铺一串帧，t 由 ft 累加，metric_fn(i, t) 可覆盖指标。"""
    records = []
    t = 0.0
    for i in range(n):
        ft = ft_fn(i)
        extra = metric_fn(i, t) if metric_fn else {}
        records.append(steady(i, t, ft, **extra))
        t += ft / 1000.0
    return records


def analyze(records: list[dict], tmp_path: Path, cfg: DetectConfig | None = None,
            name: str = "cap.jsonl"):
    path = write_capture(tmp_path, records, name)
    cap = load_capture(path)
    det = detect_all(cap, cfg or DetectConfig())
    findings, ctx = evaluate(cap, det)
    return cap, det, findings, ctx
