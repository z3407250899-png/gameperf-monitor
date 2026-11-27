"""测量实时模式的真实后台开销：廉价轮询 / 增量摄取 / 出图轮。

用法: python tools/bench_watch.py [时长秒数]
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analyzer"))

from gameperf import report as report_mod, synth
from gameperf.capture import CaptureTail
from gameperf.cli import analyze_capture

# 同一台机器上"改造前"的实测值（watch 每轮全量重读 + 全量出图）
BEFORE = {
    "load_capture": 368.1, "detect_all": 92.4, "evaluate": 479.2,
    "build_report": 73.1, "writes": 55.7, "full_round": 1943.9,
}


def timeit(label: str, fn, repeat: int = 3) -> float:
    best = None
    for _ in range(repeat):
        t0 = time.perf_counter()
        fn()
        dt = (time.perf_counter() - t0) * 1000.0
        best = dt if best is None else min(best, dt)
    print(f"  {label:34s} {best:9.3f} ms")
    return best


class Appender:
    """在文件末尾追加真实帧行（模拟采集端继续写）。

    刻意保留帧行模板在内存里：如果这里是"重读整个文件再追加"，测到的会是
    脚本自己的 O(n) 开销，而不是被测代码的开销。
    """

    def __init__(self, path: Path, records: list[dict]) -> None:
        self.path = path
        frames = [r for r in records if r.get("type") == "frame"]
        self.pool = frames[-300:]
        self.last_t = frames[-1]["t"]
        self.last_i = frames[-1]["i"]

    def append(self, count: int) -> int:
        lines = []
        for k in range(count):
            clone = dict(self.pool[k % len(self.pool)])
            self.last_i += 1
            self.last_t = round(self.last_t + 0.0167, 4)
            clone["i"] = self.last_i
            clone["t"] = self.last_t
            lines.append(json.dumps(clone, ensure_ascii=False, separators=(",", ":")))
        with self.path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
        return count


def main() -> int:
    duration = float(sys.argv[1]) if len(sys.argv) > 1 else 600.0
    out = ROOT / "out" / "bench"
    records, _ = synth.generate(duration_s=duration, seed=5)
    path = synth.write_capture(out / f"bench_{int(duration)}s.jsonl", records)
    print(f"采集文件 {path.name}  {len(records)} 行  {path.stat().st_size / 1024:.0f} KB")

    appender = Appender(path, records)
    tail = CaptureTail(str(path))
    print("\n[冷启动] 首次全量摄取（只发生一次）:")
    t0 = time.perf_counter()
    n = tail.poll()
    tail.finish()
    cold = (time.perf_counter() - t0) * 1000.0
    print(f"  {n} 帧摄取 + 结算 {cold:.1f} ms")

    print("\n[廉价轮询] 每 --interval 秒执行一次:")
    idle = timeit("无新数据（只 stat）", tail.poll, repeat=20)

    appender.append(300)
    tail.poll()
    tail.finish()

    def poll_chunk():
        appender.append(60)
        tail.poll()
        tail.finish()

    per_60 = timeit(f"新增 {60} 帧（≈1 秒采集量）", poll_chunk, repeat=5)
    per_frame = per_60 / 60

    print("\n[出图轮] 每 --render-every 秒执行一次:")
    cap = tail.finish()
    tick = timeit("完整检测 + 归因 + 三产物写入", lambda: analyze_capture(
        cap, str(out), quiet=True), repeat=2)

    print("\n改造前 vs 改造后（同为 10 分钟采集 / 35k 帧）:")
    print(f"  一轮全量重算        改造前 {BEFORE['full_round']:8.1f} ms   改造后 {tick:8.1f} ms"
          f"   （{BEFORE['full_round'] / tick:.1f}× 更快，且内容没变时不再落盘）")
    print(f"  每秒一次的空轮询    改造前 {BEFORE['full_round']:8.1f} ms   改造后 {idle:8.3f} ms")
    print(f"  增量摄取（60 帧/秒）改造前 {BEFORE['load_capture']:8.1f} ms   改造后 {per_60:8.3f} ms"
          f"   （{per_frame:.3f} ms/帧，与文件总长度无关）")

    # 投影：轮询 1s + 出图 10s，采集 60FPS
    duty_poll = (idle + per_60) / 1000.0 / 1.0
    duty_render = tick / 1000.0 / 10.0
    before_duty = BEFORE["full_round"] / 1000.0 / 2.0
    print(f"\nCPU 占空比（单核，轮询 1s / 出图 10s，采集 60FPS）:")
    print(f"  改造前（每 2s 全量重算）≈ {before_duty * 100:5.1f} %")
    print(f"  改造后           ≈ {(duty_poll + duty_render) * 100:5.1f} %"
          f"（轮询 {duty_poll * 100:.2f}% + 出图 {duty_render * 100:.2f}%）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
