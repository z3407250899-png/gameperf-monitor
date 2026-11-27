"""波动检测：滑动窗口 + 自适应阈值，定位卡顿尖峰、持续低帧区间与网络异常。

设计要点
--------
1. 阈值不是固定常数：用居中滑动中位数作为"当地正常帧耗时"，阈值取
   "帧预算的倍数"与"局部中位数的倍数"中的较大者。这样 30fps 场景不会被
   误判成持续卡顿，而 60fps 场景里 40ms 的尖峰一定会被抓到。
2. 合并间隙：同一段卡顿内部偶尔夹一两个正常帧（渲染器重试、合批偶尔成功）
   必须合并成一段，否则报告会碎成上百条无意义条目。
3. 网络采样与帧率不同频，按时间对齐，不做插值。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import series
from .capture import Capture, Frame


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return lo if v < lo else hi if v > hi else v


def fps_of(frame_ms: float) -> float:
    return 1000.0 / frame_ms if frame_ms > 0 else 0.0


@dataclass
class DetectConfig:
    """检测参数。全部可被 CLI 覆盖，报告里回显实际生效值。"""

    baseline_window: int = 61          # 局部中位数窗口（帧，约 1s@60fps）
    hitch_budget_factor: float = 1.5   # 超过帧预算多少倍算尖峰
    hitch_median_factor: float = 1.6   # 超过当地中位数多少倍算尖峰
    hitch_min_excess_ms: float = 3.0   # 至少要超出预算这么多毫秒，压制噪声
    merge_gap_s: float = 0.12          # 卡顿段内部允许的最大空隙
    stutter_window: int = 30           # 持续低帧窗口（帧）
    stutter_over_fraction: float = 0.5 # 窗口内超预算帧占比阈值
    low_fps_ratio: float = 0.85        # 低于目标帧率该比例算"低帧"
    stutter_min_duration_s: float = 0.4
    gc_rel_factor: float = 3.0         # GC 分配超过局部中位数倍数
    gc_min_bytes: float = 256 * 1024   # GC 分配绝对下限
    gc_ms_threshold: float = 1.0       # 单帧 GC 时间上限
    net_rtt_abs_ms: float = 20.0
    net_jitter_abs_ms: float = 10.0
    net_loss_pct: float = 1.0
    net_robust_k: float = 3.0
    net_min_samples: int = 5
    scene_load_settle_s: float = 0.5   # 场景切换后多少秒内的卡顿归为加载

    def to_dict(self) -> dict[str, float | int]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


@dataclass
class Hitch:
    """一段卡顿（可能只因一帧超预算而起，也可能是连续数帧）。"""

    start: float
    end: float
    first_frame: int
    last_frame: int
    peak_ms: float
    peak_t: float
    over_frames: int          # 区间内超过阈值的帧数
    excess_ms: float          # 累计超出框架预算的毫秒数
    scene: str | None

    @property
    def duration_ms(self) -> float:
        return (self.end - self.start) * 1000.0

    def to_dict(self) -> dict:
        return {
            "start": round(self.start, 3), "end": round(self.end, 3),
            "duration_ms": round(self.duration_ms, 2),
            "frames": [self.first_frame, self.last_frame],
            "over_frames": self.over_frames,
            "peak_ms": round(self.peak_ms, 2),
            "peak_t": round(self.peak_t, 3),
            "excess_ms": round(self.excess_ms, 2),
            "scene": self.scene,
        }


@dataclass
class StutterInterval:
    """持续低帧区间。"""

    start: float
    end: float
    first_frame: int
    last_frame: int
    avg_fps: float
    min_fps: float
    avg_ft: float
    scene: str | None

    def to_dict(self) -> dict:
        return {
            "start": round(self.start, 3), "end": round(self.end, 3),
            "duration_s": round(self.end - self.start, 3),
            "frames": [self.first_frame, self.last_frame],
            "avg_fps": round(self.avg_fps, 1), "min_fps": round(self.min_fps, 1),
            "avg_frame_ms": round(self.avg_ft, 2), "scene": self.scene,
        }


@dataclass
class GcSpike:
    t: float
    frame: int
    alloc_bytes: float | None
    gc_ms: float | None
    baseline_bytes: float | None

    def to_dict(self) -> dict:
        return {
            "t": round(self.t, 3), "frame": self.frame,
            "alloc_kb": None if self.alloc_bytes is None else round(self.alloc_bytes / 1024.0, 1),
            "gc_ms": None if self.gc_ms is None else round(self.gc_ms, 2),
            "baseline_kb": None if self.baseline_bytes is None else round(self.baseline_bytes / 1024.0, 1),
        }


@dataclass
class NetAnomaly:
    start: float
    end: float
    kind: str              # latency_spike | jitter_spike | packet_loss
    peak: float
    baseline: float | None
    samples: int

    def to_dict(self) -> dict:
        return {
            "start": round(self.start, 3), "end": round(self.end, 3),
            "duration_s": round(self.end - self.start, 3),
            "kind": self.kind, "peak": round(self.peak, 2),
            "baseline": None if self.baseline is None else round(self.baseline, 2),
            "samples": self.samples,
        }


@dataclass
class SceneLoad:
    t: float
    name: str | None
    duration_ms: float | None
    settle_end: float

    def to_dict(self) -> dict:
        return {"t": round(self.t, 3), "name": self.name,
                "duration_ms": None if self.duration_ms is None else round(self.duration_ms, 1)}


@dataclass
class Stats:
    frames: int = 0
    duration_s: float = 0.0
    target_fps: float = 60.0
    budget_ms: float = 16.667
    avg_fps: float = 0.0
    p1_fps: float = 0.0
    p5_fps: float = 0.0
    avg_ft: float = 0.0
    p50_ft: float = 0.0
    p95_ft: float = 0.0
    p99_ft: float = 0.0
    max_ft: float = 0.0
    cv: float = 0.0                # 帧耗时变异系数 = stdev/mean
    over_budget_pct: float = 0.0
    hitch_count: int = 0
    hitch_rate_per_min: float = 0.0
    hitch_time_s: float = 0.0
    stutter_count: int = 0
    stutter_time_s: float = 0.0
    score: int = 100
    verdict: str = "good"

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in self.__dataclass_fields__}
        for k in ("budget_ms", "avg_ft", "p50_ft", "p95_ft", "p99_ft", "max_ft",
                  "avg_fps", "p1_fps", "p5_fps", "cv", "over_budget_pct",
                  "hitch_rate_per_min", "hitch_time_s", "stutter_time_s", "duration_s"):
            d[k] = round(d[k], 3)
        return d


@dataclass
class Detections:
    cfg: DetectConfig
    stats: Stats
    hitches: list[Hitch] = field(default_factory=list)
    stutters: list[StutterInterval] = field(default_factory=list)
    gc_spikes: list[GcSpike] = field(default_factory=list)
    net_anomalies: list[NetAnomaly] = field(default_factory=list)
    scene_loads: list[SceneLoad] = field(default_factory=list)
    baseline_ft: list[float] = field(default_factory=list)   # 每帧当地中位数（图表基准线）
    threshold_ft: list[float] = field(default_factory=list)  # 每帧生效阈值

    def to_dict(self) -> dict:
        return {
            "config": {k: (round(v, 3) if isinstance(v, float) else v)
                       for k, v in self.cfg.to_dict().items()},
            "stats": self.stats.to_dict(),
            "hitches": [h.to_dict() for h in self.hitches],
            "stutter_intervals": [s.to_dict() for s in self.stutters],
            "gc_spikes": [g.to_dict() for g in self.gc_spikes],
            "net_anomalies": [n.to_dict() for n in self.net_anomalies],
            "scene_loads": [s.to_dict() for s in self.scene_loads],
        }


# --------------------------------------------------------------------------
# 阈值与检测
# --------------------------------------------------------------------------

def hitch_thresholds(cap: Capture, cfg: DetectConfig) -> tuple[list[float], list[float]]:
    """返回 (当地中位数, 阈值) 两条与帧对齐的序列。"""
    ft = [f.ft for f in cap.frames]
    baseline = series.rolling_median(ft, cfg.baseline_window)
    budget = cap.budget_ms
    thresholds: list[float] = []
    for base in baseline:
        thresholds.append(max(
            budget * cfg.hitch_budget_factor,
            base * cfg.hitch_median_factor,
            budget + cfg.hitch_min_excess_ms,
        ))
    return baseline, thresholds


def _group_runs(flags: list[bool], gap: int) -> list[tuple[int, int]]:
    """把布尔序列里连续（允许 <=gap 的空隙）的 True 归成 [start, end] 闭区间。"""
    runs: list[tuple[int, int]] = []
    start = -1
    last = -1
    for i, on in enumerate(flags):
        if not on:
            continue
        if start < 0:
            start = i
        elif i - last - 1 > gap:
            runs.append((start, last))
            start = i
        last = i
    if start >= 0:
        runs.append((start, last))
    return runs


def detect_hitches(cap: Capture, cfg: DetectConfig,
                   thresholds: list[float]) -> list[Hitch]:
    frames = cap.frames
    flags = [f.ft > thresholds[i] for i, f in enumerate(frames)]
    # 允许的空隙按时间折算成帧数
    med_ft = series.median([f.ft for f in frames]) or cap.budget_ms
    gap_frames = max(0, int(round(cfg.merge_gap_s * 1000.0 / med_ft)))
    budget = cap.budget_ms
    out: list[Hitch] = []
    for i0, i1 in _group_runs(flags, gap_frames):
        peak_i = max(range(i0, i1 + 1), key=lambda i: frames[i].ft)
        over = sum(1 for i in range(i0, i1 + 1) if flags[i])
        excess = math.fsum(max(0.0, frames[i].ft - budget) for i in range(i0, i1 + 1))
        out.append(Hitch(
            start=frames[i0].t, end=frames[i1].t,
            first_frame=frames[i0].index, last_frame=frames[i1].index,
            peak_ms=frames[peak_i].ft, peak_t=frames[peak_i].t,
            over_frames=over, excess_ms=excess,
            scene=frames[peak_i].scene,
        ))
    return out


def detect_stutter(cap: Capture, cfg: DetectConfig) -> list[StutterInterval]:
    frames = cap.frames
    n = len(frames)
    if n < cfg.stutter_window:
        return []
    budget = cap.budget_ms
    low_ceiling_ms = budget / max(0.1, cfg.low_fps_ratio)
    over = [f.ft > low_ceiling_ms for f in frames]

    win = cfg.stutter_window
    need = cfg.stutter_over_fraction * win
    flagged = [False] * n
    running = sum(1 for i in range(win) if over[i])
    if running >= need:
        flagged[0] = True
    for i in range(win, n):
        running += (1 if over[i] else 0) - (1 if over[i - win] else 0)
        flagged[i - win // 2] = running >= need

    gap_frames = max(1, int(round(cfg.merge_gap_s * 1000.0 / series.median([f.ft for f in frames] or [budget]))))
    out: list[StutterInterval] = []
    for i0, i1 in _group_runs(flagged, gap_frames):
        span = frames[i1].t - frames[i0].t
        if span < cfg.stutter_min_duration_s:
            continue
        seg = [f.ft for f in frames[i0:i1 + 1]]
        out.append(StutterInterval(
            start=frames[i0].t, end=frames[i1].t,
            first_frame=frames[i0].index, last_frame=frames[i1].index,
            avg_fps=1000.0 / (math.fsum(seg) / len(seg)),
            min_fps=min(fps_of(v) for v in seg),
            avg_ft=math.fsum(seg) / len(seg),
            scene=frames[(i0 + i1) // 2].scene,
        ))
    return out


def detect_gc(cap: Capture, cfg: DetectConfig) -> list[GcSpike]:
    spikes: list[GcSpike] = []
    alloc = cap.series("gc")
    gc_ms = cap.series("gc_ms")

    if alloc is not None:
        base = series.rolling_median(alloc, cfg.baseline_window)
        for i, value in enumerate(alloc):
            limit = max(base[i] * cfg.gc_rel_factor, cfg.gc_min_bytes)
            if value > limit:
                spikes.append(GcSpike(
                    t=cap.frames[i].t, frame=cap.frames[i].index,
                    alloc_bytes=value, gc_ms=None if gc_ms is None else gc_ms[i],
                    baseline_bytes=base[i],
                ))
    if gc_ms is not None:
        base_ms = series.rolling_median(gc_ms, cfg.baseline_window)
        known = {s.frame for s in spikes}
        for i, value in enumerate(gc_ms):
            if cap.frames[i].index in known:
                continue
            limit = max(base_ms[i] * 3.0, cfg.gc_ms_threshold)
            if value > limit:
                spikes.append(GcSpike(
                    t=cap.frames[i].t, frame=cap.frames[i].index,
                    alloc_bytes=None, gc_ms=value, baseline_bytes=None,
                ))
    spikes.sort(key=lambda s: s.t)
    return spikes


def detect_net(cap: Capture, cfg: DetectConfig) -> list[NetAnomaly]:
    samples = [s for s in cap.net if s.rtt is not None or s.jitter is not None or s.loss_pct is not None]
    if len(samples) < cfg.net_min_samples:
        return []

    def section(kind: str, hit_idx: list[int], peak: float, baseline: float | None,
                gap_s: float = 0.35) -> list[NetAnomaly]:
        out: list[NetAnomaly] = []
        if not hit_idx:
            return out
        start = prev = hit_idx[0]
        count = 1
        for i in hit_idx[1:]:
            if samples[i].t - samples[prev].t > gap_s:
                out.append(NetAnomaly(samples[start].t, samples[prev].t, kind,
                                      peak, baseline, count))
                start, count = i, 0
            prev = i
            count += 1
        out.append(NetAnomaly(samples[start].t, samples[prev].t, kind, peak, baseline, count))
        return out

    out: list[NetAnomaly] = []
    rtts = [s.rtt for s in samples if s.rtt is not None]
    if len(rtts) >= cfg.net_min_samples:
        base = series.median(rtts) or 0.0
        spread = series.mad(rtts, base)
        limit = base + max(cfg.net_robust_k * spread, cfg.net_rtt_abs_ms)
        hits = [i for i, s in enumerate(samples) if s.rtt is not None and s.rtt > limit]
        if hits:
            peak = max(samples[i].rtt for i in hits)  # type: ignore[type-var]
            out.extend(section("latency_spike", hits, peak, base))

    jitters = [s.jitter for s in samples if s.jitter is not None]
    if len(jitters) >= cfg.net_min_samples:
        base = series.median(jitters) or 0.0
        limit = base + max(cfg.net_robust_k * series.mad(jitters, base), cfg.net_jitter_abs_ms)
        hits = [i for i, s in enumerate(samples) if s.jitter is not None and s.jitter > limit]
        if hits:
            peak = max(samples[i].jitter for i in hits)  # type: ignore[type-var]
            out.extend(section("jitter_spike", hits, peak, base))

    hits = [i for i, s in enumerate(samples) if s.loss_pct is not None and s.loss_pct > cfg.net_loss_pct]
    if hits:
        peak = max(samples[i].loss_pct for i in hits)  # type: ignore[type-var]
        out.extend(section("packet_loss", hits, peak, None))

    out.sort(key=lambda a: a.start)
    return out


def detect_scene_loads(cap: Capture, cfg: DetectConfig) -> list[SceneLoad]:
    out: list[SceneLoad] = []
    for ev in cap.events:
        if ev.kind != "scene_load":
            continue
        span = (ev.duration_ms or 0.0) / 1000.0
        out.append(SceneLoad(
            t=ev.t, name=ev.name, duration_ms=ev.duration_ms,
            settle_end=ev.t + max(span, cfg.scene_load_settle_s),
        ))
    return out


def compute_stats(cap: Capture, hitches: list[Hitch],
                  stutters: list[StutterInterval]) -> Stats:
    ft = [f.ft for f in cap.frames]
    st = Stats(frames=len(ft), duration_s=cap.duration_s,
               target_fps=cap.target_fps, budget_ms=cap.budget_ms)
    if not ft:
        st.score, st.verdict = 0, "no_data"
        return st

    fps = [fps_of(v) for v in ft]
    ft_sorted = sorted(ft)
    fps_sorted = sorted(fps)
    st.avg_fps = series.mean(fps) or 0.0
    st.p1_fps = series.percentile_sorted(fps_sorted, 1.0) or 0.0
    st.p5_fps = series.percentile_sorted(fps_sorted, 5.0) or 0.0
    st.avg_ft = series.mean(ft) or 0.0
    st.p50_ft = series.percentile_sorted(ft_sorted, 50.0) or 0.0
    st.p95_ft = series.percentile_sorted(ft_sorted, 95.0) or 0.0
    st.p99_ft = series.percentile_sorted(ft_sorted, 99.0) or 0.0
    st.max_ft = ft_sorted[-1]
    mean_ft = st.avg_ft or 1.0
    avg_for_cv = st.avg_ft or 1.0
    st.cv = math.sqrt(math.fsum((v - avg_for_cv) ** 2 for v in ft) / max(len(ft) - 1, 1)) / mean_ft
    # 留 10% 容差：帧耗时在预算附近抖动属正常量化/调度噪声，不构成"超预算"
    st.over_budget_pct = 100.0 * sum(1 for v in ft if v > cap.budget_ms * 1.1) / len(ft)
    st.hitch_count = len(hitches)
    st.hitch_time_s = math.fsum(h.duration_ms for h in hitches) / 1000.0
    minutes = max(cap.duration_s / 60.0, 1e-6)
    st.hitch_rate_per_min = st.hitch_count / minutes
    st.stutter_count = len(stutters)
    st.stutter_time_s = math.fsum(s.end - s.start for s in stutters)

    # 评分：帧率达成、平滑度、尾部延迟、持续低帧时间四维加权
    fps_score = _clamp(100.0 * st.avg_fps / st.target_fps)
    smooth_score = _clamp(100.0 - st.hitch_rate_per_min * 4.0)
    tail_score = _clamp(100.0 - (st.p99_ft / cap.budget_ms - 1.0) * 50.0)
    stutter_pct = 100.0 * st.stutter_time_s / max(cap.duration_s, 1e-6)
    stutter_score = _clamp(100.0 - stutter_pct * 5.0)
    st.score = int(round(0.35 * fps_score + 0.30 * smooth_score
                         + 0.20 * tail_score + 0.15 * stutter_score))
    st.verdict = ("good" if st.score >= 85 else "fair" if st.score >= 70
                  else "poor" if st.score >= 50 else "bad")
    return st


def detect_all(cap: Capture, cfg: DetectConfig | None = None) -> Detections:
    cfg = cfg or DetectConfig()
    baseline, thresholds = hitch_thresholds(cap, cfg)
    hitches = detect_hitches(cap, cfg, thresholds)
    stutters = detect_stutter(cap, cfg)
    det = Detections(
        cfg=cfg,
        stats=compute_stats(cap, hitches, stutters),
        hitches=hitches,
        stutters=stutters,
        gc_spikes=detect_gc(cap, cfg),
        net_anomalies=detect_net(cap, cfg),
        scene_loads=detect_scene_loads(cap, cfg),
        baseline_ft=baseline,
        threshold_ft=thresholds,
    )
    return det
