"""报告生成：结构化 JSON + 人类可读 Markdown + 自包含可视化面板。

report.json 是面板与外部集成的稳定契约（gameperf.report/1）。
report.md 面向"贴到群里 / 写进周报"。
dashboard.html 由 dashboard/template.html 注入数据生成，单文件零依赖，
双击即可打开（避免 file:// 下 fetch 被 CORS 拦掉的问题）。
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import advice as advice_mod
from . import series
from .capture import Capture
from .detect import Detections
from .rules import Finding, RuleContext

REPORT_SCHEMA = "gameperf.report/1"
MAX_CHART_POINTS = 4000

CATEGORY_LABEL = {
    "rendering": "渲染", "cpu": "CPU/逻辑", "memory": "内存/GC", "ui": "UI",
    "loading": "加载", "pacing": "帧节奏", "network": "网络",
    "summary": "总览", "unknown": "未归因", "other": "其它",
}
VERDICT_LABEL = {"good": "良好", "fair": "可接受", "poor": "偏差", "bad": "差",
                 "no_data": "无数据"}


def _r(v: float | None, digits: int = 2) -> float | None:
    return None if v is None else round(v, digits)


def _timeline(cap: Capture, det: Detections) -> dict:
    frames = cap.frames
    ft = [f.ft for f in frames]
    fps = [1000.0 / v if v > 0 else 0.0 for v in ft]
    idx = series.decimate_indices(ft, MAX_CHART_POINTS)

    def keep(xs: list[float] | None) -> list[float] | None:
        return series.take(xs, idx)

    metrics: dict[str, list[float]] = {}
    for name in cap.counters:
        if name in ("ft", "t"):
            continue
        values = cap.series(name)
        if values is not None:
            metrics[name] = keep(values)  # type: ignore[assignment]

    scenes: list[dict] = []
    prev: object = object()
    for f in frames:
        if f.scene != prev:
            scenes.append({"t": round(f.t, 3), "name": f.scene})
            prev = f.scene

    return {
        "points": len(keep(ft) or []),
        "decimated_from": len(ft),
        "t": keep([f.t for f in frames]),
        "ft": keep(ft),
        "fps": keep(fps),
        "baseline_ft": keep(det.baseline_ft),
        "threshold_ft": keep(det.threshold_ft),
        "budget_ms": round(cap.budget_ms, 3),
        "target_fps": cap.target_fps,
        "metrics": metrics,
        "metric_units": {"gc": "B", "mem": "B", "dc": "次", "tris": "个",
                         "setpass": "次", "cpu_main": "ms", "gpu": "ms", "gc_ms": "ms",
                         "phys": "ms", "ui": "ms", "script": "ms", "anim": "ms"},
        "scenes": scenes,
        "marks": [{"t": round(e.t, 3), "name": e.name, "kind": e.kind}
                  for e in cap.events if e.kind in ("marker", "marker_end", "note")],
        "hitch_spans": [[round(h.start, 3), round(h.end, 3)] for h in det.hitches],
        "stutter_spans": [[round(s.start, 3), round(s.end, 3)] for s in det.stutters],
        "net": {
            "t": [round(s.t, 3) for s in cap.net],
            "rtt": [_r(s.rtt) for s in cap.net],
            "jitter": [_r(s.jitter) for s in cap.net],
            "loss_pct": [_r(s.loss_pct) for s in cap.net],
        },
    }


def _verdict_note(verdict: str) -> str:
    return {
        "good": "整体平稳，未见影响操作的卡顿。",
        "fair": "基本可用，但存在可感知的卡顿尖峰，建议处理 P0/P1 项。",
        "poor": "存在明显掉帧与卡顿区间，玩家体感明显，建议优先处理。",
        "bad": "性能严重不达标，帧率与流畅度都影响可玩性，需立即处理。",
    }.get(verdict, "数据不足，无法给出结论。")


def _repro(cap: Capture, findings: list[Finding]) -> dict:
    meta = cap.session_meta()
    device = meta.get("device") or {}
    app = meta.get("app") or {}
    unity = meta.get("unity") or {}

    build_bits = []
    if app.get("name"):
        build_bits.append(f"应用 {app['name']} {app.get('version', '')}".strip())
    if app.get("build"):
        build_bits.append(f"build {app['build']}")
    if unity.get("version"):
        build_bits.append(f"Unity {unity['version']}")
    steps = [("使用同一构建复现：" + "，".join(build_bits)) if build_bits
             else "使用同一构建复现（采集文件未记录 app/unity 信息）"]

    dev_bits = [str(b) for b in (device.get("model"), device.get("cpu"), device.get("gpu")) if b]
    if device.get("ram_mb"):
        dev_bits.append(f"{device['ram_mb']} MB RAM")
    if dev_bits:
        steps.append("使用同档设备：" + "，".join(dev_bits))

    worst = max((f for f in findings if f.window), key=lambda f: f.severity, default=None)
    if worst and worst.window:
        t0, t1 = worst.window
        step = f"在 {t0:.1f}s–{t1:.1f}s 附近重放相同操作（对应问题：{worst.title}"
        if worst.related_hitches:
            scene = worst.related_hitches[0].get("scene")
            if scene:
                step += f"，场景 {scene}"
        steps.append(step + "）")
    else:
        steps.append("在报告中评分最低的时间段重放相同操作")

    steps.append("重新采集并分析：python -m gameperf analyze <新采集文件> -o out")
    steps.append("判定复现成功：同一 P0/P1 规则再次命中，且 hitch_count 与本次相差 <20%")

    marks = [e.name for e in cap.events if e.kind == "marker" and e.name]
    if marks:
        steps.append("同时观察埋点阶段：" + "、".join(marks[:6]))
    return {"steps": steps, "capture_file": Path(cap.path).name}


def build_report(cap: Capture, det: Detections, findings: list[Finding],
                 ctx: RuleContext, top: int | None = None) -> dict:
    st = det.stats
    shown = findings if top is None else findings[:top]
    for f in shown:
        if not f.advice:
            f.advice = advice_mod.for_finding(f.rule, f.category)

    priorities: dict[str, int] = {"P0": 0, "P1": 0, "P2": 0, "P3": 0}
    for f in findings:
        priorities[f.priority] = priorities.get(f.priority, 0) + 1

    weights: dict[str, float] = {}
    for f in findings:
        if f.category in ("summary", "unknown"):
            continue
        weights[f.category] = weights.get(f.category, 0.0) + f.severity * (0.55 + 0.45 * f.confidence)
    total_w = math.fsum(weights.values()) or 1.0
    attribution = sorted(
        ({"category": k, "label": CATEGORY_LABEL.get(k, k),
          "share_pct": round(v / total_w * 100, 1)} for k, v in weights.items()),
        key=lambda d: d["share_pct"], reverse=True)

    gc_vals = cap.series("gc")
    drawcall_p95 = None
    if cap.has("dc"):
        dc_vals = cap.series("dc") or []
        drawcall_p95 = _r(series.p95(dc_vals), 0)

    net_summary = None
    if cap.net:
        rtts = [s.rtt for s in cap.net if s.rtt is not None]
        jit = [s.jitter for s in cap.net if s.jitter is not None]
        losses = [s.loss_pct for s in cap.net if s.loss_pct is not None]
        net_summary = {
            "samples": len(cap.net),
            "avg_rtt": _r(series.mean(rtts)), "p95_rtt": _r(series.p95(rtts)),
            "avg_jitter": _r(series.mean(jit)),
            "loss_pct": _r(series.mean(losses)),
            "anomalies": len(det.net_anomalies),
        }

    return {
        "schema": REPORT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": {
            "file": Path(cap.path).name, "path": str(cap.path),
            "lines": cap.line_count, "warnings": cap.warnings_list(),
        },
        "session": cap.session_meta(),
        "counters": list(cap.counters),
        "summary": {
            "verdict": st.verdict,
            "verdict_label": VERDICT_LABEL.get(st.verdict, st.verdict),
            "verdict_note": _verdict_note(st.verdict),
            "score": st.score,
            "frames": st.frames,
            "duration_s": _r(st.duration_s),
            "target_fps": st.target_fps,
            "budget_ms": _r(st.budget_ms),
            "avg_fps": _r(st.avg_fps, 1),
            "p1_fps": _r(st.p1_fps, 1),
            "p5_fps": _r(st.p5_fps, 1),
            "avg_frame_ms": _r(st.avg_ft),
            "p50_frame_ms": _r(st.p50_ft),
            "p95_frame_ms": _r(st.p95_ft),
            "p99_frame_ms": _r(st.p99_ft),
            "max_frame_ms": _r(st.max_ft),
            "frame_ms_cv": _r(st.cv, 3),
            "over_budget_pct": _r(st.over_budget_pct),
            "hitch_count": st.hitch_count,
            "hitch_rate_per_min": _r(st.hitch_rate_per_min),
            "hitch_time_s": _r(st.hitch_time_s),
            "stutter_count": st.stutter_count,
            "stutter_time_s": _r(st.stutter_time_s),
            "gc_alloc_mb": _r(math.fsum(gc_vals) / (1024 * 1024)) if gc_vals else None,
            "gc_spikes": len(det.gc_spikes),
            "drawcall_p95": drawcall_p95,
            "net": net_summary,
        },
        "priorities": priorities,
        "attribution": attribution,
        "timeline": _timeline(cap, det),
        "detections": det.to_dict(),
        "findings": [f.to_dict() for f in shown],
        "limitations": ctx.limitations(),
        "repro": _repro(cap, findings),
    }


def _write_if_changed(path: Path, text: str) -> bool:
    """只有内容真的变了才落盘。返回是否写入。

    实时模式下报告往往连续多轮完全相同，无脑重写会把磁盘和页缓存都搅一遍。
    """
    data = text.encode("utf-8")
    try:
        if path.exists() and path.stat().st_size == len(data) and path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return True


def write_json(report: dict, path: Path) -> bool:
    return _write_if_changed(path, json.dumps(report, ensure_ascii=False, indent=2))


def _md_metrics(report: dict) -> str:
    s = report["summary"]
    rows = [
        ("综合评分", f"{s['score']} / 100（{s['verdict_label']}）"),
        ("采集时长", f"{s['duration_s']}s / {s['frames']} 帧"),
        ("平均帧率", f"{s['avg_fps']} FPS（目标 {s['target_fps']:.0f}）"),
        ("低帧分位", f"p1 {s['p1_fps']} FPS / p5 {s['p5_fps']} FPS"),
        ("帧耗时", f"p50 {s['p50_frame_ms']} / p95 {s['p95_frame_ms']} / "
                   f"p99 {s['p99_frame_ms']} / max {s['max_frame_ms']} ms"),
        ("超预算帧占比", f"{s['over_budget_pct']}%（预算 {s['budget_ms']} ms，含 10% 容差）"),
        ("卡顿次数", f"{s['hitch_count']} 次，{s['hitch_rate_per_min']} 次/分钟"),
        ("持续低帧", f"{s['stutter_count']} 段，累计 {s['stutter_time_s']}s"),
    ]
    if s.get("gc_alloc_mb") is not None:
        rows.append(("GC 分配总量", f"{s['gc_alloc_mb']} MB，尖峰 {s['gc_spikes']} 次"))
    if s.get("drawcall_p95") is not None:
        rows.append(("DrawCall p95", str(s["drawcall_p95"])))
    net = s.get("net")
    if net:
        rows.append(("网络", f"平均 RTT {net['avg_rtt']} ms / p95 {net['p95_rtt']} ms / "
                             f"抖动 {net['avg_jitter']} ms / 丢包 {net['loss_pct']}%"))
    return "| 指标 | 值 |\n|---|---|\n" + "\n".join(f"| {k} | {v} |" for k, v in rows)


def write_markdown(report: dict, path: Path) -> bool:
    s = report["summary"]
    lines: list[str] = []
    add = lines.append
    add(f"# 性能分析报告 · {report['source']['file']}")
    add("")
    meta = report.get("session") or {}
    chips = []
    if (meta.get("app") or {}).get("name"):
        chips.append("应用 " + str(meta["app"].get("name")) + " " + str(meta["app"].get("version", "")))
    if (meta.get("device") or {}).get("model"):
        chips.append("设备 " + str(meta["device"]["model"]))
    if (meta.get("unity") or {}).get("version"):
        chips.append("Unity " + str(meta["unity"]["version"]))
    if meta.get("started_at"):
        chips.append("采集于 " + str(meta["started_at"]))
    if chips:
        add(" · ".join(chips))
        add("")
    add(f"> **结论**：{s['verdict_label']}（{s['score']}/100）—— {s['verdict_note']}")
    add("")
    add("## 关键指标")
    add("")
    add(_md_metrics(report))
    add("")
    prio = report["priorities"]
    add("## 问题优先级（P0 "
        + str(prio.get("P0", 0)) + " · P1 " + str(prio.get("P1", 0))
        + " · P2 " + str(prio.get("P2", 0)) + " · P3 " + str(prio.get("P3", 0)) + "）")
    add("")
    if not report["findings"]:
        add("未检出可归因的问题。")
        add("")
    for f in report["findings"]:
        add(f"### [{f['priority']}] {f['title']}")
        add("")
        add(f"- 规则 **{f['rule']}** · 类别 {CATEGORY_LABEL.get(f['category'], f['category'])} "
            f"· 严重度 {f['severity']} · 置信度 {f['confidence']}")
        add(f"- 摘要：{f['summary']}")
        if f.get("window"):
            add(f"- 时间窗：{f['window'][0]}s – {f['window'][1]}s")
        add("")
        add("**证据**")
        add("")
        for ev in f["evidence"]:
            if ev:
                add(f"- {ev}")
        add("")
        if f["advice"]:
            add("**调试建议**")
            add("")
            for a in f["advice"]:
                add(f"- **{a['title']}**（收益 {a['impact']} / 成本 {a['effort']}）：{a['why']}")
                for act in a["actions"]:
                    add(f"  - {act}")
                if a.get("code"):
                    add("")
                    add("```csharp")
                    add(a["code"])
                    add("```")
                add("")
    if report.get("attribution"):
        add("## 归因分布")
        add("")
        for row in report["attribution"]:
            add(f"- {row['label']}：{row['share_pct']}%")
        add("")
    if report.get("limitations"):
        add("## 数据局限")
        add("")
        for item in report["limitations"]:
            add(f"- {item}")
        add("")
    add("## 复现路径")
    add("")
    for i, step in enumerate(report["repro"]["steps"], 1):
        add(f"{i}. {step}")
    add("")
    if report["source"]["warnings"]:
        add("## 输入告警")
        add("")
        for w in report["source"]["warnings"]:
            add(f"- {w}")
        add("")
    return _write_if_changed(path, "\n".join(lines))


FALLBACK_TEMPLATE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>gameperf report</title><style>
body{font:14px/1.7 system-ui;margin:2rem;background:#0f1115;color:#e8e8e8}
h1{font-size:1.3rem}table{border-collapse:collapse;margin-top:1rem}
td,th{border-bottom:1px solid #333;padding:.35rem .9rem;text-align:left}
</style></head><body>
<h1>gameperf 报告（未找到面板模板，降级为纯表格）</h1><div id="app"></div>
<script>
var R=__GP_REPORT_JSON__;var s=R.summary;
var rows=R.findings.map(function(f){
  return '<tr><td>'+f.priority+'</td><td>'+f.title+'</td><td>'+f.summary+'</td></tr>';}).join('');
document.getElementById('app').innerHTML=
 '<p>评分 '+s.score+'/100 · '+s.verdict_label+' · '+s.frames+' 帧 / '+s.duration_s+'s</p>'+
 '<table><tr><th>优先级</th><th>问题</th><th>摘要</th></tr>'+rows+'</table>';
</script></body></html>"""


def _template_candidates(hint: Path | None) -> list[Path]:
    here = Path(__file__).resolve()
    out: list[Path] = []
    if hint:
        out.append(hint)
    # PyInstaller 单文件模式：资源解包在 sys._MEIPASS
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled:
        out.append(Path(bundled) / "dashboard")
    out.extend([here.parents[2] / "dashboard", here.parents[1] / "dashboard"])
    return out


_TEMPLATE_CACHE: dict[str, tuple[float, str, str, str]] = {}


def _load_template(directory: Path) -> tuple[str, str, str] | None:
    tpl = directory / "template.html"
    if not tpl.exists():
        return None
    key = str(directory)
    stamp = tpl.stat().st_mtime
    cached = _TEMPLATE_CACHE.get(key)
    if cached and cached[0] == stamp:
        return cached[1], cached[2], cached[3]
    css_file, js_file = directory / "styles.css", directory / "app.js"
    bundle = (tpl.read_text(encoding="utf-8"),
              css_file.read_text(encoding="utf-8") if css_file.exists() else "",
              js_file.read_text(encoding="utf-8") if js_file.exists() else "")
    _TEMPLATE_CACHE[key] = (stamp, *bundle)
    return bundle


def render_dashboard(report: dict, out_path: Path,
                     template_dir: Path | None = None, refresh_s: int = 0) -> str:
    """把 report 注入面板模板，产出单文件 HTML。返回实际使用的模板路径或 'fallback'。"""
    html_tpl: str | None = None
    css = js = ""
    used = "fallback"
    for directory in _template_candidates(template_dir):
        bundle = _load_template(directory)
        if bundle is None:
            continue
        html_tpl, css, js = bundle
        used = str(directory / "template.html")
        break

    if html_tpl is None:
        html_tpl = FALLBACK_TEMPLATE

    payload = json.dumps(report, ensure_ascii=False).replace("</", "<\\/")
    html = (html_tpl
            .replace("__GP_STYLES__", css)
            .replace("__GP_APP_JS__", js)
            .replace("__GP_REPORT_JSON__", payload))
    if refresh_s > 0:
        # 实时模式下让已打开的面板自己刷新，省得用户手动 F5
        html = html.replace("<head>",
                            f'<head><meta http-equiv="refresh" content="{refresh_s}">', 1)
    _write_if_changed(out_path, html)
    return used
