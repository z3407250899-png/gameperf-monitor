"""规则引擎：把检测结果归因成"可疑因素"，并给出优先级。

原则
----
* 每条规则只在**对应指标真的采到了**时才下结论；指标缺失时记入 limitations，
  而不是假装"没有问题"。这是可信度差异的来源。
* 规则的输出必须带证据（帧号 + 时刻 + 数值 + 基线对比），报告里能逐条复核。
* 归因不了的卡顿单独成一条（unattributed_hitches），明确告诉使用者"这里需要
  更深的采样"，而不是硬套一个原因。
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

from . import series
from .capture import Capture
from .detect import DetectConfig, Detections, Hitch

_SEVERITY_NOTES = "severity = 0..100，由幅度/持续/频率/相关度线性组合后截断"


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return lo if v < lo else hi if v > hi else v


def _grade(score: float) -> str:
    return "P0" if score >= 60 else "P1" if score >= 42 else "P2" if score >= 24 else "P3"


@dataclass
class Finding:
    rule: str
    title: str
    severity: float
    confidence: float
    summary: str
    evidence: list[str] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)
    window: tuple[float, float] | None = None
    frames: tuple[int, int] | None = None
    related_hitches: list[dict] = field(default_factory=list)
    advice: list[dict] = field(default_factory=list)
    category: str = "other"

    @property
    def priority(self) -> str:
        return _grade(self.severity * (0.55 + 0.45 * self.confidence))

    def to_dict(self) -> dict:
        return {
            "rule": self.rule, "title": self.title, "category": self.category,
            "priority": self.priority, "severity": round(self.severity, 1),
            "confidence": round(self.confidence, 2), "summary": self.summary,
            "evidence": self.evidence, "metrics": {k: round(v, 2) for k, v in self.metrics.items()},
            "window": None if self.window is None else [round(self.window[0], 3), round(self.window[1], 3)],
            "frames": None if self.frames is None else list(self.frames),
            "related_hitches": self.related_hitches,
            "advice": self.advice,
        }


@dataclass
class RuleContext:
    cap: Capture
    det: Detections
    cfg: DetectConfig
    _baseline_arrays: dict[str, list[float] | None] = field(default_factory=dict)
    _t_index: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._t_index = [f.t for f in self.cap.frames]

    def baseline_array(self, metric: str) -> list[float] | None:
        """某指标的逐帧局部中位数（懒构建 + 缓存）。

        只有"需要逐帧比较阈值"的规则才要全量数组（GC 停顿、DrawCall）；
        其余规则用量身定的窗口参考值就够 —— 给 12 个指标全算一遍要 150ms，
        占一次重算的一半，属于纯浪费。
        """
        if metric in self._baseline_arrays:
            return self._baseline_arrays[metric]
        values = self.cap.series(metric)
        arr = (series.rolling_median(values, self.cfg.baseline_window)
               if values is not None else None)
        self._baseline_arrays[metric] = arr
        return arr

    # ---- 区间查询 ----
    def window_of(self, t0: float, t1: float) -> tuple[int, int] | None:
        if not self._t_index:
            return None
        i0 = bisect.bisect_left(self._t_index, t0)
        i1 = bisect.bisect_right(self._t_index, t1) - 1
        if i0 >= len(self._t_index) or i1 < i0:
            return None
        return i0, min(i1, len(self._t_index) - 1)

    def window_of_hitch(self, h: Hitch) -> tuple[int, int] | None:
        return self.window_of(h.start, h.end)

    def peak_ratio(self, metric: str, i0: int, i1: int) -> float | None:
        """区间内指标峰值 / 该区间"平常值"。>1 表示相对自身平常更重。

        参考值取区间两侧各半个基线窗口的中位数：中位数对窗口内那几帧尖峰不敏感，
        等价于居中滑动中位数在该处的取值，但只需 O(窗口) 而不是 O(全序列)。
        """
        values = self.cap.series(metric)
        if values is None:
            return None
        n = len(values)
        half = self.cfg.baseline_window // 2
        lo = max(0, i0 - half)
        hi = min(n, i1 + 1 + half)
        seg = values[i0:i1 + 1]
        if not seg:
            return None
        reference = series.median(values[lo:hi]) or 0.0
        if reference <= 0:
            return None
        return max(seg) / reference

    def mean_over(self, metric: str, i0: int, i1: int) -> float | None:
        values = self.cap.series(metric)
        if values is None:
            return None
        seg = values[i0:i1 + 1]
        return series.mean(seg) if seg else None

    def limitations(self) -> list[str]:
        """哪些结论因为缺指标而打折。报告里必须展示，否则读者会过度信任。"""
        out: list[str] = []
        missing = [m for m in ("gpu", "gc", "dc", "phys", "ui", "script")
                   if not self.cap.has(m)]
        if missing:
            out.append("未采集指标: " + "、".join(missing)
                       + " —— 相关归因规则未参与判定，结论覆盖面下降")
        if not self.cap.net:
            out.append("无网络采样数据 —— 网络维度未分析")
        if len(self.cap.frames) < 300:
            out.append(f"采集仅 {len(self.cap.frames)} 帧 —— 统计置信度不足，建议 ≥5 分钟")
        if not self.cap.events:
            out.append("无场景/事件埋点 —— 卡顿无法关联到玩法阶段")
        return out


# --------------------------------------------------------------------------
# 规则实现
# --------------------------------------------------------------------------

def _hitch_ref(h: Hitch) -> dict:
    return {"t": round(h.peak_t, 3), "peak_ms": round(h.peak_ms, 2),
            "frames": [h.first_frame, h.last_frame], "scene": h.scene}


def _inside(h: Hitch, frame: int, slack: int = 1) -> bool:
    return h.first_frame - slack <= frame <= h.last_frame + slack


def rule_gc_alloc(ctx: RuleContext) -> list[Finding]:
    spikes = ctx.det.gc_spikes
    if not spikes or not ctx.cap.has("gc"):
        return []
    hitches = ctx.det.hitches
    near = [s for s in spikes if any(_inside(h, s.frame) for h in hitches)]
    ratios = [s.alloc_bytes / s.baseline_bytes for s in spikes
              if s.alloc_bytes and s.baseline_bytes and s.baseline_bytes > 0]
    peak_ratio = max(ratios) if ratios else 1.0
    total_mb = math.fsum(s.alloc_bytes or 0.0 for s in spikes) / (1024 * 1024)
    corr = len(near) / len(spikes)
    severity = _clamp(18 + 40 * corr + min(len(spikes), 8) * 2.2
                      + min(math.log2(peak_ratio + 1.0), 6.0) * 2.5)
    worst = max(spikes, key=lambda s: (s.alloc_bytes or 0.0))
    evidence = [
        f"共 {len(spikes)} 帧出现托管分配尖峰，合计 {total_mb:.1f} MB",
        f"其中 {len(near)} 帧（{corr * 100:.0f}%）落在卡顿段内或其相邻帧 —— "
        f"{'强烈指向 GC' if corr >= 0.5 else '相关性一般，可能不是主因'}",
        f"最严重一帧：t={worst.t:.2f}s（第 {worst.frame} 帧）分配 "
        f"{(worst.alloc_bytes or 0) / 1024:.0f} KB，当地基线 "
        f"{(worst.baseline_bytes or 0) / 1024:.0f} KB",
    ]
    return [Finding(
        rule="gc_alloc_spike", category="memory", title="托管堆分配尖峰触发 GC 卡顿",
        severity=severity, confidence=0.9 if corr >= 0.5 else 0.65,
        summary=(f"检测到 {len(spikes)} 次分配尖峰，{len(near)} 次与卡顿重合；"
                 f"峰值达基线 {peak_ratio:.0f} 倍。" if ratios else
                 f"检测到 {len(spikes)} 次分配尖峰，{len(near)} 次与卡顿重合。"),
        evidence=evidence,
        metrics={"spikes": len(spikes), "spikes_in_hitch": len(near),
                 "peak_ratio": peak_ratio, "total_mb": total_mb},
        window=(worst.t - 0.5, worst.t + 0.5),
        frames=(worst.frame, worst.frame),
        related_hitches=[_hitch_ref(h) for h in hitches if any(_inside(h, s.frame) for s in spikes)][:10],
    )]


def rule_gc_collect(ctx: RuleContext) -> list[Finding]:
    if not ctx.cap.has("gc_ms"):
        return []
    values = ctx.cap.series("gc_ms") or []
    base = ctx.baseline_array("gc_ms") or []
    hits = [i for i, v in enumerate(values) if v > max(base[i] * 3.0, ctx.cfg.gc_ms_threshold)]
    if not hits:
        return []
    total = math.fsum(values[i] for i in hits)
    worst = max(hits, key=lambda i: values[i])
    severity = _clamp(25 + min(total * 4.0, 45) + min(len(hits), 10) * 2.0)
    return [Finding(
        rule="gc_collect_stall", category="memory", title="单帧 GC 停顿偏长",
        severity=severity, confidence=0.85,
        summary=f"{len(hits)} 帧 GC 耗时超阈值，累计 {total:.1f} ms；最长一帧 {values[worst]:.1f} ms。",
        evidence=[
            f"第 {ctx.cap.frames[worst].index} 帧（t={ctx.cap.frames[worst].t:.2f}s）GC 耗时 {values[worst]:.2f} ms",
            f"累计 GC 停顿 {total:.1f} ms，占采集时长 {ctx.cap.duration_s:.1f}s 的 "
            f"{total / max(ctx.cap.duration_s * 1000, 1) * 100:.2f}%",
        ],
        metrics={"spikes": len(hits), "total_ms": total, "worst_ms": values[worst]},
        window=(ctx.cap.frames[worst].t - 0.3, ctx.cap.frames[worst].t + 0.3),
        frames=(ctx.cap.frames[worst].index, ctx.cap.frames[worst].index),
    )]


def _attributable(ctx: RuleContext, metric: str, min_ratio: float) -> list[tuple[Hitch, float]]:
    """返回"该指标显著抬升"的卡顿段及其抬升倍数。"""
    out: list[tuple[Hitch, float]] = []
    if not ctx.cap.has(metric):
        return out
    for h in ctx.det.hitches:
        window = ctx.window_of_hitch(h)
        if window is None:
            continue
        ratio = ctx.peak_ratio(metric, *window)
        if ratio is not None and ratio >= min_ratio:
            out.append((h, ratio))
    return out


def rule_gpu_bound(ctx: RuleContext) -> list[Finding]:
    if not ctx.cap.has("gpu") or not ctx.cap.has("cpu_main"):
        return []
    ft = ctx.cap.series("ft") or []
    gpu = ctx.cap.series("gpu") or []
    cpu = ctx.cap.series("cpu_main") or []
    findings: list[Finding] = []
    for st in ctx.det.stutters:
        window = ctx.window_of(st.start, st.end)
        if window is None:
            continue
        i0, i1 = window
        g = series.mean(gpu[i0:i1 + 1]) or 0.0
        c = series.mean(cpu[i0:i1 + 1]) or 0.0
        f = series.mean(ft[i0:i1 + 1]) or 1.0
        share = g / f if f else 0.0
        if share < 0.6:
            continue
        severity = _clamp(40 + share * 40 + min((f - ctx.cap.budget_ms) / ctx.cap.budget_ms * 30, 20))
        findings.append(Finding(
            rule="gpu_bound", category="rendering", title="GPU 瓶颈导致的持续低帧",
            severity=severity, confidence=0.85 if share >= 0.75 else 0.6,
            summary=(f"{st.start:.1f}s–{st.end:.1f}s 帧率降至 {st.avg_fps:.0f} FPS，"
                     f"GPU 耗时 {g:.1f} ms 占帧耗时 {f:.1f} ms 的 {share * 100:.0f}%。"),
            evidence=[
                f"区间内平均 GPU {g:.2f} ms / 平均帧耗时 {f:.2f} ms / 主线程 {c:.2f} ms",
                f"主线程占比仅 {c / f * 100:.0f}%，说明时间花在 GPU 上而不是逻辑上" if c / f < 0.6 else "",
                f"持续 {st.end - st.start:.1f}s，最低 {st.min_fps:.0f} FPS",
                f"场景：{st.scene or '未知'}",
            ],
            metrics={"gpu_share": share, "gpu_ms": g, "cpu_ms": c, "frame_ms": f},
            window=(st.start, st.end),
            frames=(st.first_frame, st.last_frame),
        ))
    return [f for f in findings if f is not None]


def rule_cpu_bound(ctx: RuleContext) -> list[Finding]:
    if not ctx.cap.has("cpu_main"):
        return []
    ft = ctx.cap.series("ft") or []
    cpu = ctx.cap.series("cpu_main") or []
    findings: list[Finding] = []
    for st in ctx.det.stutters:
        window = ctx.window_of(st.start, st.end)
        if window is None:
            continue
        i0, i1 = window
        c = series.mean(cpu[i0:i1 + 1]) or 0.0
        f = series.mean(ft[i0:i1 + 1]) or 1.0
        share = c / f if f else 0.0
        if share < 0.7:
            continue
        findings.append(Finding(
            rule="cpu_bound", category="cpu", title="主线程瓶颈导致的持续低帧",
            severity=_clamp(35 + share * 45),
            confidence=0.8,
            summary=f"{st.start:.1f}s–{st.end:.1f}s 主线程占帧耗时 {share * 100:.0f}%。",
            evidence=[f"区间内平均主线程 {c:.2f} ms / 平均帧耗时 {f:.2f} ms",
                      f"持续 {st.end - st.start:.1f}s，最低 {st.min_fps:.0f} FPS"],
            metrics={"cpu_share": share, "cpu_ms": c, "frame_ms": f},
            window=(st.start, st.end), frames=(st.first_frame, st.last_frame),
        ))
    return findings


def rule_drawcall(ctx: RuleContext) -> list[Finding]:
    if not ctx.cap.has("dc"):
        return []
    values = ctx.cap.series("dc") or []
    if not values:
        return []
    base = ctx.baseline_array("dc") or []
    peak = max(values)
    p95 = series.p95(values) or 0.0
    # 先把"DrawCall 相对自身基线明显抬升"的帧挑出来，再看它们落在哪些卡顿段里
    spike_frames = [i for i, v in enumerate(values)
                    if v > max((base[i] if i < len(base) else 0.0) * 2.0, p95 * 1.5)]
    near = [h for h in ctx.det.hitches
            if any(_inside(h, ctx.cap.frames[i].index) for i in spike_frames)]
    pressured = p95 >= 500
    if not pressured and not near:
        return []
    peak_i = values.index(peak)
    severity = _clamp(15 + min(p95 / 20.0, 40) + len(near) * 4.0)
    return [Finding(
        rule="drawcall_pressure", category="rendering", title="DrawCall 过高 / 尖峰",
        severity=severity, confidence=0.75 if pressured else 0.55,
        summary=f"DrawCall p95={p95:.0f}，峰值 {peak:.0f}（第 {ctx.cap.frames[peak_i].index} 帧）；"
                f"{len(near)} 段卡顿伴随 DrawCall 抬升。",
        evidence=[
            f"平均 {series.mean(values):.0f}，p95 {p95:.0f}，峰值 {peak:.0f} "
            f"@ t={ctx.cap.frames[peak_i].t:.2f}s",
            "移动端单帧 DrawCall 建议 < 150~250，主机/PC < 1000~2000" if p95 >= 500 else "峰值异常但均值可控，疑似批次被打破",
            f"{len(near)} 段卡顿期间 DrawCall 超过自身基线 2 倍",
        ],
        metrics={"dc_p95": p95, "dc_peak": peak, "hitches_linked": len(near)},
        window=(ctx.cap.frames[peak_i].t - 0.5, ctx.cap.frames[peak_i].t + 0.5),
        frames=(ctx.cap.frames[peak_i].index, ctx.cap.frames[peak_i].index),
        related_hitches=[_hitch_ref(h) for h in near][:10],
    )]


def rule_setpass(ctx: RuleContext) -> list[Finding]:
    if not (ctx.cap.has("setpass") and ctx.cap.has("dc")):
        return []
    setpass = ctx.cap.series("setpass") or []
    dc = ctx.cap.series("dc") or []
    pairs = [(s, d) for s, d in zip(setpass, dc) if d > 0]
    if not pairs:
        return []
    ratio = series.mean([s / d for s, d in pairs]) or 0.0
    # 0.2 的门槛刻意偏保守：移动端常见 40~60 SetPass / 400 DrawCall（≈0.12）
    # 属于正常区间，报出来只会稀释真正的问题
    if ratio < 0.2 or (series.mean(setpass) or 0) < 60:
        return []
    return [Finding(
        rule="setpass_churn", category="rendering", title="SetPass 切换频繁，合批被打破",
        severity=_clamp(20 + ratio * 250),
        confidence=0.7,
        summary=f"SetPass/DrawCall ≈ {ratio:.2f}（均值 {series.mean(setpass):.0f} 次切换 / "
                f"{series.mean(dc):.0f} 次绘制），说明每批平均只画了 {1 / max(ratio, 1e-6):.1f} 个物体。",
        evidence=[
            f"平均 SetPass {series.mean(setpass):.0f}，平均 DrawCall {series.mean(dc):.0f}",
            "健康值通常 SetPass/DrawCall < 0.1；偏高意味着材质/Shader 变体或排序频繁打断合批",
        ],
        metrics={"setpass_per_drawcall": ratio},
    )]


def _spike_rule(ctx: RuleContext, metric: str, rule: str, title: str, category: str,
                min_ratio: float, unit: str, notes: list[str]) -> list[Finding]:
    linked = _attributable(ctx, metric, min_ratio)
    if not linked:
        return []
    peak = max(r for _, r in linked)
    worst_h = max(linked, key=lambda p: p[1])[0]
    severity = _clamp(18 + len(linked) * 6.0 + min(math.log2(peak + 1.0), 6.0) * 6.0)
    return [Finding(
        rule=rule, category=category, title=title,
        severity=severity, confidence=0.72 if len(linked) >= 3 else 0.55,
        summary=f"{len(linked)} 段卡顿期间 {metric} 抬升，最高达自身基线 {peak:.1f} 倍。",
        evidence=[
            f"最严重一段：t={worst_h.peak_t:.2f}s 峰值 {worst_h.peak_ms:.1f} ms 帧耗时，"
            f"同期 {metric} 抬升 {peak:.1f} 倍",
            f"平均 {metric} {series.mean(ctx.cap.series(metric) or [0]) or 0:.2f} {unit}",
            *notes,
        ],
        metrics={"linked_hitches": len(linked), "peak_ratio": peak},
        window=(worst_h.start, worst_h.end),
        frames=(worst_h.first_frame, worst_h.last_frame),
        related_hitches=[_hitch_ref(h) for h, _ in linked][:10],
    )]


def rule_physics(ctx: RuleContext) -> list[Finding]:
    return _spike_rule(ctx, "phys", "physics_spike", "物理计算尖峰", "cpu", 3.0, "ms", [
        "常见原因：FixedUpdate 里做射线/重叠检测、刚体数量突增、碰撞体网格复杂、"
        "Auto Sync Transforms 开启导致变换强制同步",
    ])


def rule_ui(ctx: RuleContext) -> list[Finding]:
    return _spike_rule(ctx, "ui", "ui_rebuild_spike", "UI / Canvas 重建尖峰", "ui", 3.0, "ms", [
        "常见原因：整屏 Canvas 因单个元素变化整体重建、每帧修改文本/图片触发顶点重算、"
        "LayoutGroup/ContentSizeFitter 造成布局抖动",
    ])


def rule_script(ctx: RuleContext) -> list[Finding]:
    return _spike_rule(ctx, "script", "script_hotspot", "脚本逻辑尖峰", "cpu", 3.0, "ms", [
        "常见原因：Update 中 LINQ/字符串拼接/Find/GetComponent、大量 MonoBehaviour 空 Update、"
        "同步资源加载、序列化/反序列化突发",
    ])


def rule_scene_load(ctx: RuleContext) -> list[Finding]:
    if not ctx.det.scene_loads:
        return []
    hitches = [h for h in ctx.det.hitches
               if any(sl.t <= h.peak_t <= sl.settle_end for sl in ctx.det.scene_loads)]
    if not hitches:
        return []
    worst = max(hitches, key=lambda h: h.peak_ms)
    load = next((sl for sl in ctx.det.scene_loads if sl.t <= worst.peak_t <= sl.settle_end), None)
    return [Finding(
        rule="scene_load_hitch", category="loading", title="场景切换 / 加载期卡顿",
        severity=_clamp(30 + len(hitches) * 5.0 + (worst.peak_ms / ctx.cap.budget_ms) * 4.0),
        confidence=0.9,
        summary=f"{len(hitches)} 段卡顿落在场景加载窗口内，最重一次 {worst.peak_ms:.0f} ms"
                f"（场景 {load.name if load else '未知'}）。",
        evidence=[
            f"加载事件 t={load.t:.2f}s，场景 {load.name if load else '未知'}" if load else "",
            f"最重卡顿 t={worst.peak_t:.2f}s，{worst.peak_ms:.0f} ms，相当于 "
            f"{(worst.peak_ms / ctx.cap.budget_ms):.1f} 帧预算",
        ],
        metrics={"linked_hitches": len(hitches), "worst_ms": worst.peak_ms},
        window=(worst.start, worst.end), frames=(worst.first_frame, worst.last_frame),
        related_hitches=[_hitch_ref(h) for h in hitches][:10],
    )]


def rule_pacing(ctx: RuleContext) -> list[Finding]:
    st = ctx.det.stats
    if st.cv < 0.35 or st.avg_fps < st.target_fps * 0.9:
        return []
    ft = [f.ft for f in ctx.cap.frames]
    jitter = series.mad(ft)
    return [Finding(
        rule="frame_pacing_jitter", category="pacing", title="帧率达标但帧间隔抖动",
        severity=_clamp(15 + st.cv * 60),
        confidence=0.65,
        summary=f"平均 {st.avg_fps:.0f} FPS 接近目标 {st.target_fps:.0f}，但帧耗时变异系数 "
                f"{st.cv:.2f}（MAD {jitter:.2f} ms），画面观感顿挫。",
        evidence=[
            f"p50 {st.p50_ft:.1f} ms / p95 {st.p95_ft:.1f} ms / p99 {st.p99_ft:.1f} ms",
            "平均帧率掩盖了间隔不均，这类问题通常由可变帧率 + 垂直同步策略不一致、"
            "或每帧工作量差异过大引起",
        ],
        metrics={"cv": st.cv, "p99_ms": st.p99_ft},
    )]


def rule_memory_growth(ctx: RuleContext) -> list[Finding]:
    if not ctx.cap.has("mem"):
        return []
    values = ctx.cap.series("mem") or []
    if len(values) < 120:
        return []
    half = len(values) // 2
    first = series.median(values[:half]) or 0.0
    second = series.median(values[half:]) or 0.0
    if first <= 0 or second <= first:
        return []
    growth_mb = (second - first) / (1024 * 1024)
    minutes = max(ctx.cap.duration_s / 60.0, 1e-6)
    # 线性增长下"后半段中位 - 前半段中位"约等于总增长的一半，故乘 2 还原速率
    rate = 2.0 * growth_mb / minutes
    if rate < 3.0:
        return []
    return [Finding(
        rule="memory_growth", category="memory", title="托管内存持续增长（疑似泄漏）",
        severity=_clamp(20 + rate * 4.0),
        confidence=0.7,
        summary=f"托管堆后半段中位数比前半段高 {growth_mb:.1f} MB，"
                f"约 {rate:.1f} MB/分钟。",
        evidence=[
            f"前半段中位 {first / 1024 / 1024:.1f} MB → 后半段中位 {second / 1024 / 1024:.1f} MB",
            "持续增长最终会把 GC 从 Gen0 拖成 Full GC，表现为越玩越卡的周期性大卡顿",
        ],
        metrics={"growth_mb": growth_mb, "rate_mb_per_min": rate},
    )]


def rule_net(ctx: RuleContext) -> list[Finding]:
    anomalies = ctx.det.net_anomalies
    if not anomalies:
        return []
    out: list[Finding] = []
    for kind, rule, title in (("latency_spike", "net_latency", "网络延迟尖峰"),
                              ("jitter_spike", "net_jitter", "网络抖动异常"),
                              ("packet_loss", "net_loss", "丢包")):
        group = [a for a in anomalies if a.kind == kind]
        if not group:
            continue
        worst = max(group, key=lambda a: a.peak)
        base = worst.baseline
        if kind == "packet_loss":
            severity = _clamp(18 + worst.peak * 10)
        else:
            ratio = (worst.peak / base) if base else 1.0
            # 网络异常单独出现时不该顶到 P0：它恶化体感但不一定掉帧
            severity = _clamp(15 + min(ratio, 6) * 7 + min(len(group), 4) * 3.0)
        out.append(Finding(
            rule=rule, category="network", title=title,
            severity=severity, confidence=0.85,
            summary=f"{len(group)} 次 {kind}，峰值 {worst.peak:.0f}，"
                    f"最长一次持续 {max(a.end - a.start for a in group):.1f}s。",
            evidence=[
                f"最严重 t={worst.start:.2f}s 达 {worst.peak:.1f}"
                + (f"（基线 {base:.1f}）" if base is not None else ""),
                f"合计 {len(group)} 段异常，累计 "
                f"{math.fsum(a.end - a.start for a in group):.1f}s",
                "网络异常通常不直接掉帧，但会造成操作延迟、位置回拉与技能判定不同步",
            ],
            metrics={"events": len(group), "peak": worst.peak},
            window=(worst.start, worst.end),
        ))
    return out


def rule_unattributed(ctx: RuleContext) -> list[Finding]:
    if not ctx.det.hitches:
        return []
    metrics = [m for m in ctx.cap.counters if m not in ("ft", "t", "mem", "gc")]
    if not metrics:
        return []
    orphans: list[Hitch] = []
    for h in ctx.det.hitches:
        window = ctx.window_of_hitch(h)
        if window is None:
            continue
        ratios = [ctx.peak_ratio(m, *window) for m in metrics]
        if not any(r is not None and r >= 2.5 for r in ratios):
            orphans.append(h)
    if not orphans:
        return []
    share = len(orphans) / len(ctx.det.hitches)
    worst = max(orphans, key=lambda h: h.peak_ms)
    return [Finding(
        rule="unattributed_hitches", category="unknown",
        title="部分卡顿无法用已采集指标解释",
        severity=_clamp(10 + share * 40 + (worst.peak_ms / ctx.cap.budget_ms) * 3),
        confidence=0.5,
        summary=f"{len(orphans)}/{len(ctx.det.hitches)} 段卡顿期间所有已采集指标均无抬升。",
        evidence=[
            f"最重一段 t={worst.peak_t:.2f}s，{worst.peak_ms:.0f} ms，场景 {worst.scene or '未知'}",
            "已检查指标：" + "、".join(metrics),
            "常见盲区：同步文件 IO、Shader 首次编译（warmup）、GC 之外的 Native 分配、"
            "系统级抢占（省电策略/热降频）、Unity 内部整型化/Burst 任务等待",
        ],
        metrics={"orphans": len(orphans), "total_hitches": len(ctx.det.hitches)},
        window=(worst.start, worst.end),
        frames=(worst.first_frame, worst.last_frame),
        related_hitches=[_hitch_ref(h) for h in orphans][:10],
    )]


def rule_sustained_low_fps(ctx: RuleContext) -> list[Finding]:
    if not ctx.det.stutters:
        return []
    st = ctx.det.stats
    worst = min(ctx.det.stutters, key=lambda s: s.min_fps)
    return [Finding(
        rule="sustained_low_fps", category="summary", title="存在持续低帧区间",
        severity=_clamp(20 + st.stutter_time_s / max(st.duration_s, 1e-6) * 120),
        confidence=0.95,
        summary=f"{len(ctx.det.stutters)} 段持续低帧，累计 {st.stutter_time_s:.1f}s "
                f"（占 {st.stutter_time_s / max(st.duration_s, 1e-6) * 100:.0f}%）。",
        evidence=[
            f"最差一段 {worst.start:.1f}s–{worst.end:.1f}s，平均 {worst.avg_fps:.0f} FPS，"
            f"最低 {worst.min_fps:.0f} FPS，场景 {worst.scene or '未知'}",
            f"整体平均 {st.avg_fps:.0f} FPS / p1 {st.p1_fps:.0f} FPS",
        ],
        metrics={"intervals": len(ctx.det.stutters), "stutter_s": st.stutter_time_s},
        window=(worst.start, worst.end), frames=(worst.first_frame, worst.last_frame),
    )]


RULES = (
    rule_gc_alloc,
    rule_gc_collect,
    rule_gpu_bound,
    rule_cpu_bound,
    rule_drawcall,
    rule_setpass,
    rule_physics,
    rule_ui,
    rule_script,
    rule_scene_load,
    rule_pacing,
    rule_memory_growth,
    rule_net,
    rule_sustained_low_fps,
    rule_unattributed,
)


def evaluate(cap: Capture, det: Detections) -> tuple[list[Finding], RuleContext]:
    ctx = RuleContext(cap=cap, det=det, cfg=det.cfg)
    findings: list[Finding] = []
    for fn in RULES:
        findings.extend(fn(ctx))
    findings.sort(key=lambda f: f.severity * (0.55 + 0.45 * f.confidence), reverse=True)
    return findings, ctx
