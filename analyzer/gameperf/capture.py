"""采集文件摄取：JSONL -> 类型化记录。

对 docs/CAPTURE_FORMAT.md 第 6 节列出的所有畸形输入保持容错：宁可告警丢数据，
也不抛异常中断分析（实时跟踪模式下文件永远处于"写到一半"的状态）。

两种读法共用同一套解析器：
* load_capture(path) —— 一次读完，离线分析用；
* CaptureTail(path)  —— 只解析新增字节，实时跟踪用（避免每轮全量重读）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator

CAPTURE_SCHEMA = "gameperf.capture/1"
DEFAULT_TARGET_FPS = 60.0

# 帧行里除 i/t/ft/scene 之外的所有可选指标（顺序即报告里的展示顺序）
FRAME_METRICS: tuple[str, ...] = (
    "cpu_main", "gpu", "gc", "gc_ms", "dc", "tris", "setpass",
    "phys", "ui", "script", "anim", "mem",
)

MAX_PLAUSIBLE_FT_MS = 5000.0

EVENT_KINDS = frozenset({
    "scene_load", "marker", "marker_end", "app_pause",
    "app_resume", "quality_change", "note",
})


@dataclass(slots=True)
class Frame:
    """一帧的采样。metrics 只包含真实采到的字段（缺测=缺键）。"""

    index: int
    t: float
    ft: float
    scene: str | None = None
    metrics: dict[str, float] = field(default_factory=dict)

    def get(self, name: str) -> float | None:
        return self.metrics.get(name)


@dataclass(slots=True)
class Event:
    t: float
    kind: str
    name: str | None = None
    duration_ms: float | None = None


@dataclass(slots=True)
class NetSample:
    t: float
    rtt: float | None = None
    jitter: float | None = None
    loss_pct: float | None = None
    down_kbps: float | None = None
    up_kbps: float | None = None


@dataclass
class Capture:
    path: str
    header: dict[str, Any] = field(default_factory=dict)
    frames: list[Frame] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    net: list[NetSample] = field(default_factory=list)
    warnings: dict[str, int] = field(default_factory=dict)
    counters: tuple[str, ...] = ()
    target_fps: float = DEFAULT_TARGET_FPS
    line_count: int = 0
    _series_cache: dict[str, list[float] | None] = field(default_factory=dict, repr=False)

    @property
    def budget_ms(self) -> float:
        fps = self.target_fps if self.target_fps and self.target_fps > 0 else DEFAULT_TARGET_FPS
        return 1000.0 / fps

    @property
    def duration_s(self) -> float:
        if len(self.frames) < 2:
            return 0.0
        return max(0.0, self.frames[-1].t - self.frames[0].t)

    @property
    def t0(self) -> float:
        return self.frames[0].t if self.frames else 0.0

    def has(self, metric: str) -> bool:
        return metric in self.counters

    def invalidate(self) -> None:
        """帧集合变化后清空派生序列缓存。"""
        self._series_cache.clear()

    def series(self, metric: str) -> list[float] | None:
        """取某指标的整段序列；任一帧缺该指标则返回 None（不做插值假设）。

        结果缓存：规则引擎会反复取同一指标，35k 帧时每次重建都是几十毫秒。
        调用方只读，不要原地修改返回的列表。
        """
        if metric in self._series_cache:
            return self._series_cache[metric]
        value = self._build_series(metric)
        self._series_cache[metric] = value
        return value

    def _build_series(self, metric: str) -> list[float] | None:
        if metric == "ft":
            return [f.ft for f in self.frames]
        if metric == "t":
            return [f.t for f in self.frames]
        if not self.has(metric):
            return None
        out: list[float] = []
        for f in self.frames:
            v = f.metrics.get(metric)
            if v is None:
                return None
            out.append(v)
        return out

    def session_meta(self) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        for key in ("tool", "tool_version", "started_at", "scene", "notes"):
            if key in self.header:
                meta[key] = self.header[key]
        for key in ("app", "device", "unity"):
            if isinstance(self.header.get(key), dict):
                meta[key] = self.header[key]
        return meta

    def warnings_list(self) -> list[str]:
        return [f"{msg} x{n}" if n > 1 else msg for msg, n in sorted(self.warnings.items())]


def _num(value: Any) -> float | None:
    """只接受有限数值；bool 不算数值。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return v


class _Warn:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def __call__(self, msg: str) -> None:
        self.counts[msg] = self.counts.get(msg, 0) + 1


class _Parser:
    """把记录行灌进 Capture。状态跨轮保留，供增量读取复用。"""

    def __init__(self, cap: Capture) -> None:
        self.cap = cap
        self.warn = _Warn()
        self.header: dict[str, Any] | None = None
        self.current_scene: str | None = None
        self.prev_t: float | None = None
        self.next_index = 0
        self.seen_metrics: list[str] = []
        self.derived_ft = 0
        self.out_of_order = False

    def feed(self, lines: Iterable[str]) -> int:
        """喂入若干完整文本行，返回新增帧数。"""
        added = 0
        for raw in lines:
            self.cap.line_count += 1
            line = raw.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                self.warn("unparseable_line")
                continue
            if not isinstance(rec, dict):
                self.warn("non_object_record")
                continue
            kind = rec.get("type")
            if kind == "session":
                if self.header is None:
                    self.header = rec
                else:
                    self.warn("duplicate_session_line")
            elif kind == "frame":
                if self._feed_frame(rec):
                    added += 1
            elif kind == "event":
                self._feed_event(rec)
            elif kind == "net":
                self._feed_net(rec)
            elif kind is None:
                self.warn("record_missing_type")
            else:
                self.warn("unknown_record_type")
        return added

    def _feed_frame(self, rec: dict[str, Any]) -> bool:
        t = _num(rec.get("t"))
        ft = _num(rec.get("ft"))
        if ft is None and t is not None and self.prev_t is not None:
            ft = (t - self.prev_t) * 1000.0
            self.derived_ft += 1
        if ft is None:
            self.warn("frame_missing_ft")
            return False
        if not (0.0 < ft <= MAX_PLAUSIBLE_FT_MS):
            self.warn("frame_ft_out_of_range")
            return False
        if t is None:
            t = (self.prev_t or 0.0) + ft / 1000.0
            self.warn("frame_missing_t")
        if self.prev_t is not None and t < self.prev_t - 1e-6:
            self.warn("frame_time_out_of_order")
            self.out_of_order = True
        if self.prev_t is not None and (t - self.prev_t) * 1000.0 > MAX_PLAUSIBLE_FT_MS:
            self.warn("frame_gap_suspected_teardown")

        scene_rec = rec.get("scene")
        if isinstance(scene_rec, str) and scene_rec:
            self.current_scene = scene_rec

        metrics: dict[str, float] = {}
        for name in FRAME_METRICS:
            v = _num(rec.get(name))
            if v is not None:
                metrics[name] = v
                if name not in self.seen_metrics:
                    self.seen_metrics.append(name)

        idx = rec.get("i")
        idx = int(idx) if isinstance(idx, int) and not isinstance(idx, bool) else self.next_index
        self.cap.frames.append(Frame(index=idx, t=t, ft=ft,
                                     scene=self.current_scene, metrics=metrics))
        self.next_index = idx + 1
        self.prev_t = t
        return True

    def _feed_event(self, rec: dict[str, Any]) -> None:
        t = _num(rec.get("t"))
        if t is None:
            self.warn("event_missing_t")
            return
        ekind = rec.get("kind")
        if not isinstance(ekind, str):
            ekind = "note"
        if ekind not in EVENT_KINDS:
            self.warn("event_unknown_kind")
        name = rec.get("name") if isinstance(rec.get("name"), str) else None
        self.cap.events.append(Event(t=t, kind=ekind, name=name,
                                     duration_ms=_num(rec.get("duration_ms"))))
        if ekind == "scene_load" and name:
            self.current_scene = name

    def _feed_net(self, rec: dict[str, Any]) -> None:
        t = _num(rec.get("t"))
        if t is None:
            self.warn("net_missing_t")
            return
        self.cap.net.append(NetSample(
            t=t, rtt=_num(rec.get("rtt")), jitter=_num(rec.get("jitter")),
            loss_pct=_num(rec.get("loss_pct")),
            down_kbps=_num(rec.get("down_kbps")), up_kbps=_num(rec.get("up_kbps")),
        ))

    def finish(self) -> Capture:
        """结算派生字段。可重复调用（每次都是纯函数式的重新计算）。"""
        cap = self.cap
        if self.header is None:
            self.warn("missing_session_header")
        if self.derived_ft:
            self.warn("frame_ft_derived_from_t")
        # 只有真的见过乱序才排序：实时模式每轮都扫一遍 35k 帧是纯浪费
        if self.out_of_order and cap.frames:
            cap.frames.sort(key=lambda f: f.t)
            self.warn("frames_sorted_by_t")
        cap.events.sort(key=lambda e: e.t)
        cap.net.sort(key=lambda n: n.t)

        cap.header = self.header or {}
        cap.warnings = self.warn.counts
        cap.invalidate()

        declared = self.header.get("counters") if self.header else None
        if isinstance(declared, list):
            counters = [c for c in declared if isinstance(c, str)]
            for extra in self.seen_metrics:
                if extra not in counters:
                    self.warn("frame_metric_undeclared")
                    counters.append(extra)
        else:
            counters = list(self.seen_metrics)
            if self.header is not None:
                self.warn("session_missing_counters")
        if cap.frames:
            counters = ["ft"] + [c for c in counters if c != "ft"]
        cap.counters = tuple(counters)

        fps_v = _num(self.header.get("target_fps")) if self.header else None
        if fps_v is not None and 1.0 <= fps_v <= 1000.0:
            cap.target_fps = fps_v
        elif self.header is not None:
            self.warn("session_invalid_target_fps")
        return cap


def load_capture(path: str) -> Capture:
    """读取并校验一次采集会话（一次读完）。永不抛异常。"""
    cap = Capture(path=path)
    parser = _Parser(cap)
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
            parser.feed(fh)
    except OSError as exc:  # 文件不存在/无权限
        parser.warn("open_failed: " + exc.__class__.__name__)
    return parser.finish()


class CaptureTail:
    """跟随一个持续写入的采集文件：每轮只解析新增字节。

    实时模式的关键收益：进度按"行边界"提交，所以写入端刚写了一半的行会留在
    缓冲区等下一轮，不会被当成坏行反复告警；已解析的部分也不再重复读取。
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self.capture = Capture(path=path)
        self._parser = _Parser(self.capture)
        self._pos = 0
        self._buf = b""
        self._restarted = 0

    def poll(self) -> int:
        """解析自上次调用以来新增的完整行，返回新增帧数。"""
        try:
            size = self._size()
        except OSError:
            return 0
        if size < self._pos:  # 文件被截断或换了一份（重新开采集）
            self._pos = 0
            self._buf = b""
            self._restarted += 1
        if size == self._pos:
            return 0
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self._pos)
                chunk = fh.read(size - self._pos)
        except OSError:
            return 0
        self._pos += len(chunk)
        data = self._buf + chunk
        cut = data.rfind(b"\n")
        if cut < 0:
            self._buf = data
            return 0
        self._buf = data[cut + 1:]
        text = data[:cut].decode("utf-8", errors="replace")
        lines = text.split("\n")
        if self.capture.line_count == 0 and lines and lines[0].startswith("\ufeff"):
            lines[0] = lines[0].lstrip("\ufeff")
        return self._parser.feed(lines)

    def finish(self) -> Capture:
        return self._parser.finish()

    def _size(self) -> int:
        import os
        return os.path.getsize(self.path)

    @property
    def restarts(self) -> int:
        return self._restarted
