"""合成采集生成器：把**已知**缺陷植入时间轴，产出 (记录, 真值)。

为什么需要它
------------
分析链路的价值全在"报出来的问题是不是真的"。没有真机 Unity 时，唯一的验证
办法是自己造一份"我知道答案"的采集文件：每个缺陷的位置、类型、期望命中的规则
都写在 ground truth 里，测试断言召回（该抓的抓到）与精度（不该报的别报）。
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

SCHEMA = "gameperf.capture/1"

# 基线画像（60FPS 手游的典型值）
BASE = {
    "cpu_main": (8.4, 0.5), "gpu": (11.6, 0.7), "dc": (382.0, 18.0),
    "tris": (905_000.0, 12_000.0), "setpass": (47.0, 3.0),
    "phys": (0.92, 0.10), "ui": (1.15, 0.12), "script": (4.3, 0.35),
    "anim": (1.05, 0.09), "gc": (8_192.0, 2_048.0), "gc_ms": (0.04, 0.02),
    "mem": (430_000_000.0, 1_500_000.0),
}


@dataclass
class Defect:
    kind: str
    start: float
    end: float
    note: str = ""

    def to_dict(self) -> dict:
        return {"kind": self.kind, "start": round(self.start, 2),
                "end": round(self.end, 2), "note": self.note}


def _schedule(duration_s: float) -> list[Defect]:
    """缺陷时间表。时长不够时按比例裁掉靠后的缺陷，保证短采集也能用。"""
    all_defects = [
        Defect("scene_load", 10.0, 10.3, "场景切换到 Level02 的同步加载帧"),
        Defect("gc_spike", 18.0, 18.05, "单帧分配 3~5 MB 触发 GC 停顿"),
        Defect("sustained_low_fps", 20.0, 24.0, "GPU 打满导致的持续 34FPS"),
        Defect("gc_spike", 26.0, 26.05, "第二次 GC 分配尖峰"),
        Defect("drawcall_burst", 28.0, 30.2, "批次被打破，DrawCall 冲到 1150"),
        Defect("physics_spike", 33.0, 33.1, "物理查询突发"),
        Defect("gc_spike", 35.5, 35.55, "第三次 GC 分配尖峰"),
        Defect("ui_spike", 37.0, 37.1, "整屏 Canvas 重建"),
        Defect("gc_spike", 41.0, 41.05, "第四次 GC 分配尖峰"),
        Defect("net_spike", 45.0, 49.0, "网络延迟/抖动/丢包同时恶化"),
        Defect("gc_spike", 51.0, 51.05, "第五次 GC 分配尖峰"),
        Defect("micro_spike", 55.0, 55.05, "无指标抬升的偶发停顿（模拟 IO/编译）"),
        Defect("micro_spike", 57.5, 57.55, "第二次无指标抬升的停顿"),
    ]
    return [d for d in all_defects if d.start < duration_s - 0.5]


def generate(duration_s: float = 60.0, target_fps: float = 60.0, seed: int = 11,
             leak: bool = False, with_network: bool = True,
             scene_names: tuple[str, ...] = ("Level01", "Level02", "Level03")) -> tuple[list[dict], dict]:
    """返回 (JSONL 记录列表, ground_truth 字典)。确定性：同 seed 同结果。"""
    rng = random.Random(seed)
    defects = _schedule(duration_s)
    budget = 1000.0 / target_fps
    records: list[dict] = []
    frames: list[dict] = []
    events: list[dict] = []
    nets: list[dict] = []

    scene = scene_names[0]
    last_written_scene: str | None = None
    mem = BASE["mem"][0]
    t = 0.0
    index = 0
    net_t = 0.0
    scene_switch_t = defects[0].start if defects else duration_s
    pending = {"switch": True, "marker": True, "marker_end": True}

    def in_window(t0: float, t1: float) -> bool:
        return t0 <= t < t1

    while t < duration_s:
        m: dict[str, float] = {}
        for name, (mu, sigma) in BASE.items():
            value = rng.gauss(mu, sigma)
            m[name] = max(0.0, value)
        m["mem"] = mem
        if leak:
            mem += 1_500.0   # 每帧多留 1.5KB ≈ 5.4 MB/min 的持续增长
        m["gc"] = max(0.0, m["gc"])
        if m["gc_ms"] < 0.01:
            m["gc_ms"] = 0.0

        ft = budget + rng.gauss(0.0, 0.7) + (0.35 if rng.random() < 0.02 else 0.0)
        ft = max(budget * 0.6, ft)

        for d in defects:
            if not in_window(d.start, d.end):
                continue
            if d.kind == "scene_load":
                # 加载帧：主线程被阻塞，GPU 空闲
                ft = rng.uniform(85.0, 130.0)
                m["cpu_main"] = ft * 0.95
                m["gpu"] = rng.uniform(2.0, 4.0)
            elif d.kind == "gc_spike":
                m["gc"] = rng.uniform(2.4e6, 5.0e6)
                m["gc_ms"] = rng.uniform(4.0, 9.0)
                ft = budget + m["gc_ms"] + rng.uniform(6.0, 18.0)
                m["cpu_main"] = min(ft * 0.9, 22.0)
            elif d.kind == "sustained_low_fps":
                ft = 1000.0 / 34.0 + rng.gauss(0.0, 0.8)
                m["gpu"] = ft * 0.88
                m["cpu_main"] = rng.uniform(7.0, 9.5)
                m["dc"] = rng.uniform(600.0, 660.0)
            elif d.kind == "drawcall_burst":
                if rng.random() < 0.55:
                    ft = rng.uniform(42.0, 58.0)
                    m["dc"] = rng.uniform(1080.0, 1220.0)
                    m["setpass"] = rng.uniform(210.0, 260.0)
                    m["gpu"] = ft * 0.72
                else:
                    m["dc"] = rng.uniform(600.0, 700.0)
            elif d.kind == "physics_spike":
                m["phys"] = rng.uniform(24.0, 32.0)
                ft = m["phys"] + rng.uniform(10.0, 16.0)
                m["cpu_main"] = ft * 0.85
            elif d.kind == "ui_spike":
                m["ui"] = rng.uniform(17.0, 22.0)
                ft = m["ui"] + rng.uniform(14.0, 20.0)
                m["cpu_main"] = ft * 0.8
            elif d.kind == "micro_spike":
                ft = rng.uniform(34.0, 46.0)
                # 故意不动任何指标：模拟已采集项之外的停顿
            elif d.kind == "net_spike":
                pass  # 网络异常不改变帧指标

        record = {
            "type": "frame", "i": index, "t": round(t, 4),
            "ft": round(ft, 3),
            "cpu_main": round(m["cpu_main"], 3), "gpu": round(m["gpu"], 3),
            "gc": int(m["gc"]), "gc_ms": round(m["gc_ms"], 3),
            "dc": int(m["dc"]), "tris": int(m["tris"]), "setpass": int(m["setpass"]),
            "phys": round(m["phys"], 3), "ui": round(m["ui"], 3),
            "script": round(m["script"], 3), "anim": round(m["anim"], 3),
            "mem": int(m["mem"]),
        }
        # scene 只在变化时写（与采集端契约一致，分析器沿用上一帧）
        if scene != last_written_scene:
            record["scene"] = scene
            last_written_scene = scene
        frames.append(record)

        # 场景切换：越过阈值即触发，避免依赖"恰好命中某一帧"
        if pending["switch"] and t >= scene_switch_t:
            pending["switch"] = False
            scene = scene_names[1]
            scene_switch_t = duration_s * 2
            events.append({"type": "event", "t": round(t, 4), "kind": "scene_load",
                           "name": scene, "duration_ms": 300.0})

        if with_network and t >= net_t:
            rtt, jitter, loss = 45.0 + rng.gauss(0.0, 4.0), abs(rng.gauss(3.0, 1.0)), 0.0
            for d in defects:
                if d.kind == "net_spike" and in_window(d.start, d.end):
                    rtt = rng.uniform(280.0, 430.0)
                    jitter = rng.uniform(70.0, 120.0)
                    loss = rng.uniform(1.8, 4.5)
            nets.append({"type": "net", "t": round(t, 4), "rtt": round(rtt, 2),
                         "jitter": round(jitter, 2), "loss_pct": round(loss, 2)})
            net_t += 0.25

        # 玩法阶段埋点
        if pending["marker"] and t >= 21.0:
            pending["marker"] = False
            events.append({"type": "event", "t": round(t, 4), "kind": "marker",
                           "name": "CombatPhase"})
        if pending["marker_end"] and t >= 43.0:
            pending["marker_end"] = False
            events.append({"type": "event", "t": round(t, 4), "kind": "marker_end",
                           "name": "CombatPhase"})

        t += ft / 1000.0
        index += 1

    header = {
        "type": "session", "schema": SCHEMA, "tool": "unity",
        "tool_version": "1.0.0-sim",
        "started_at": "2026-02-11T10:22:31.512Z",
        "target_fps": target_fps,
        "app": {"name": "DshRaid", "version": "0.9.3", "build": "dev-sim"},
        "scene": scene_names[0],
        "device": {"platform": "Android", "model": "Pixel 7", "cpu": "Tensor G2",
                   "gpu": "Mali-G710", "ram_mb": 8000, "os": "Android 14"},
        "unity": {"version": "2022.3.10f1", "scripting_backend": "IL2CPP"},
        "counters": ["ft", "cpu_main", "gpu", "gc", "gc_ms", "dc", "tris",
                     "setpass", "phys", "ui", "script", "anim", "mem"],
        "notes": "synthetic capture with planted defects (seed=%d)" % seed,
    }
    records = [header] + _interleave(frames, events, nets)

    truth = {
        "generator": "gameperf.synth",
        "seed": seed,
        "duration_s": duration_s,
        "target_fps": target_fps,
        "defects": [d.to_dict() for d in defects],
        "hitch_windows": [[d.start, d.end] for d in defects
                          if d.kind in ("gc_spike", "scene_load", "physics_spike",
                                        "ui_spike", "drawcall_burst", "micro_spike")],
        "stutter_windows": [[d.start, d.end] for d in defects if d.kind == "sustained_low_fps"],
        "net_windows": [[d.start, d.end] for d in defects if d.kind == "net_spike"],
        "expect_rules": (["gc_alloc_spike", "gpu_bound", "drawcall_pressure",
                          "physics_spike", "ui_rebuild_spike", "scene_load_hitch",
                          "net_latency", "net_jitter", "net_loss",
                          "unattributed_hitches", "sustained_low_fps"]
                         + (["memory_growth"] if leak else [])),
        "forbid_rules": [] if leak else ["memory_growth"],
    }
    return records, truth


def _interleave(frames: list[dict], events: list[dict], nets: list[dict]) -> list[dict]:
    """按时间把三类记录交错排列（真实采集端就是这么写的）。"""
    merged: list[tuple[float, int, dict]] = []
    merged += [(r["t"], 1, r) for r in frames]
    merged += [(e["t"], 0, e) for e in events]
    merged += [(n["t"], 2, n) for n in nets]
    merged.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in merged]


def write_capture(path: str | Path, records: list[dict]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")))
            fh.write("\n")
    return path


def write_ground_truth(path: str | Path, truth: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
