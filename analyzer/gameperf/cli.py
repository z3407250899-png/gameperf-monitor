"""命令行入口。

  python -m gameperf analyze <capture.jsonl> [-o out] [--top N]
  python -m gameperf watch   <capture.jsonl> [-o out] [--interval 1] [--render-every 10]
  python -m gameperf demo    [-o out] [--duration 60] [--seed 11]
  python -m gameperf advice  [rule_id]

实时模式（watch）的两档节奏
---------------------------
* 廉价轮询（每 --interval 秒）：只 stat 文件 + 解析新增字节，算一行瞬时读数，不写任何产物；
* 重算与出图（每 --render-every 秒，且在确有新数据时）：跑完整检测/归因并刷新三份产物，
  内容没变则一个字节都不落盘。
这样长时间挂机时，CPU 占用与采集文件的增长速度解耦，不再随文件变大而线性上升。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import webbrowser
from pathlib import Path

from . import __version__, report as report_mod, synth
from .capture import Capture, CaptureTail, load_capture
from .detect import DetectConfig, detect_all
from .rules import evaluate

DEFAULT_OUT = "out"
LIVE_GAUGE_FRAMES = 180


def analyze_capture(cap: Capture, out_dir: str, *, top: int | None = None,
                    cfg: DetectConfig | None = None, want_json: bool = True,
                    want_md: bool = True, want_html: bool = True,
                    template_dir: str | None = None, quiet: bool = False,
                    refresh_s: int = 0) -> dict:
    """对已摄取的 Capture 做检测 + 归因 + 出产物（不再读文件）。"""
    det = detect_all(cap, cfg)
    findings, ctx = evaluate(cap, det)
    rep = report_mod.build_report(cap, det, findings, ctx, top=top)

    out = Path(out_dir)
    if want_json:
        report_mod.write_json(rep, out / "report.json")
    if want_md:
        report_mod.write_markdown(rep, out / "report.md")
    if want_html:
        tpl = Path(template_dir) if template_dir else None
        report_mod.render_dashboard(rep, out / "dashboard.html", tpl, refresh_s)
    if not quiet:
        print(_console_summary(rep))
    return rep


def analyze_file(capture_path: str, out_dir: str, **kwargs) -> dict:
    return analyze_capture(load_capture(capture_path), out_dir, **kwargs)


def _console_summary(rep: dict) -> str:
    s = rep["summary"]
    lines = [
        "",
        "═" * 62,
        f"  {rep['source']['file']}  ·  {s['frames']} 帧 / {s['duration_s']}s",
        f"  评分 {s['score']}/100【{s['verdict_label']}】 {s['verdict_note']}",
        f"  平均 {s['avg_fps']} FPS · p1 {s['p1_fps']} FPS · "
        f"p95 {s['p95_frame_ms']} ms · p99 {s['p99_frame_ms']} ms",
        f"  卡顿 {s['hitch_count']} 次（{s['hitch_rate_per_min']}/分钟） · "
        f"持续低帧 {s['stutter_count']} 段 / {s['stutter_time_s']}s",
        "─" * 62,
    ]
    prio = rep["priorities"]
    lines.append(f"  优先级：P0 {prio.get('P0', 0)} · P1 {prio.get('P1', 0)} · "
                 f"P2 {prio.get('P2', 0)} · P3 {prio.get('P3', 0)}")
    for f in rep["findings"][:6]:
        lines.append(f"  [{f['priority']}] {f['title']}")
        lines.append(f"        {f['summary']}")
    if rep["limitations"]:
        lines.append("─" * 62)
        for item in rep["limitations"]:
            lines.append(f"  ! {item}")
    lines.append("═" * 62)
    return "\n".join(lines)


def _cfg_from_args(args) -> DetectConfig:
    cfg = DetectConfig()
    if getattr(args, "hitch_factor", None):
        cfg.hitch_budget_factor = args.hitch_factor
    if getattr(args, "window", None):
        cfg.baseline_window = args.window
    return cfg


def _should_render(added: int, now: float, last_render: float | None,
                  render_every: float) -> bool:
    """是否该跑一次完整重算 + 出图。

    只有拿到新数据才值得算；且距上次出图不足 render_every 时一律跳过 ——
    这是"廉价轮询 + 低频重算"两档节奏的判据。
    """
    if added <= 0:
        return False
    return last_render is None or (now - last_render) >= render_every


def _live_gauge(cap: Capture) -> str:
    """一行瞬时读数：只碰最后几百帧，不做全量统计。"""
    n = len(cap.frames)
    if n == 0:
        return "等待采集数据…"
    tail = cap.frames[-min(n, LIVE_GAUGE_FRAMES):]
    span = tail[-1].t - tail[0].t
    fps = (len(tail) - 1) / span if span > 0 else 0.0
    return (f"{n} 帧 · 已采 {cap.duration_s:.0f}s · "
            f"近 {span:.1f}s 平均 {fps:.0f} FPS")


def _cmd_analyze(args) -> int:
    if not Path(args.capture).exists():
        print(f"找不到采集文件：{args.capture}", file=sys.stderr)
        return 2
    analyze_file(args.capture, args.out, top=args.top, cfg=_cfg_from_args(args),
                 template_dir=args.template)
    print(f"  报告已写入 {Path(args.out).resolve()}"
          f"（report.json / report.md / dashboard.html）")
    return 0


def _run_watch(path: str, out_dir: str, *, interval: float, render_every: float,
               template_dir: str | None, cfg: DetectConfig, refresh_s: int,
               iterations: int, on_first_render=None) -> int:
    """两档节奏的实时跟踪主循环，watch 与 app 两个入口共用。"""
    interval = max(0.05, interval)
    render_every = max(interval, render_every)
    tail = CaptureTail(path)

    def render(label: str) -> None:
        rep = analyze_capture(tail.finish(), out_dir, cfg=cfg, template_dir=template_dir,
                              quiet=True, refresh_s=refresh_s)
        s = rep["summary"]
        print(f"[{label}] {s['frames']} 帧 · 评分 {s['score']} · 卡顿 {s['hitch_count']} · "
              f"平均 {s['avg_fps']} FPS → {out_dir}/dashboard.html")
        if on_first_render is not None:
            on_first_render(Path(out_dir) / "dashboard.html")

    print(f"实时跟踪 {Path(path).name}：轮询 {interval:g}s，出图 {render_every:g}s（有变化才写盘）")
    last_render: float | None = None
    rounds = 0
    announced_idle = False
    try:
        while True:
            added = tail.poll()
            now = time.monotonic()
            if added:
                announced_idle = False
                if _should_render(added, now, last_render, render_every):
                    render(time.strftime("%H:%M:%S"))
                    last_render = now
                else:
                    print(f"[{time.strftime('%H:%M:%S')}] {_live_gauge(tail.capture)}")
            elif not announced_idle:
                print(f"[{time.strftime('%H:%M:%S')}] 暂无新数据，等待采集端写入…")
                announced_idle = True
            rounds += 1
            if iterations and rounds >= iterations:
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        if last_render is not None:
            print("\n正在写入最后一版报告…")
            render(time.strftime("%H:%M:%S"))
        print("已停止实时跟踪")
        return 0


def _cmd_watch(args) -> int:
    path = Path(args.capture)
    if not path.exists():
        print(f"找不到采集文件：{args.capture}", file=sys.stderr)
        return 2
    return _run_watch(str(path), args.out, interval=args.interval,
                      render_every=args.render_every, template_dir=args.template,
                      cfg=_cfg_from_args(args), refresh_s=args.refresh,
                      iterations=args.iterations)


APP_REPORT_DIR = "reports"
APP_KNOWN_COMMANDS = ("app", "analyze", "watch", "demo", "advice")


def _app_base() -> Path:
    """程序所在目录：冻结成 exe 时是 exe 旁边，源码运行时是当前目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def _ensure_writable(directory: Path) -> Path | None:
    """确保输出目录可写；exe 放在 Program Files 之类的只读位置时退回用户目录。"""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return directory
    except OSError:
        fallback = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GamePerfMonitor" / "reports"
        try:
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback
        except OSError:
            return None


def _find_latest_capture(base: Path) -> Path | None:
    candidates: list[Path] = []
    seen: set[Path] = set()
    for root in (base, base / "captures", base.parent / "captures", Path.cwd() / "captures"):
        if not root.is_dir() or root in seen:
            continue
        seen.add(root)
        candidates.extend(root.glob("*.jsonl"))
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def _open_dashboard(path: Path) -> None:
    try:
        if hasattr(os, "startfile"):
            os.startfile(str(path))  # noqa: S606 —— 用系统默认浏览器打开报告
            return
    except OSError:
        pass
    try:
        webbrowser.open(path.as_uri())
    except Exception:  # 打开失败不该影响分析结果
        print(f"请手动打开：{path}")


def _pause_if_interactive(args) -> None:
    """双击运行时别让窗口一闪而过。"""
    if not getattr(sys, "frozen", False) or getattr(args, "no_pause", False):
        return
    try:
        if sys.stdin and sys.stdin.isatty():
            input("\n按回车键退出…")
    except (EOFError, OSError):
        pass


def _cmd_app(args) -> int:
    """傻瓜入口：双击 exe / 把采集文件拖到 exe 上，就出报告并打开面板。"""
    base = _app_base()
    capture = Path(args.capture) if args.capture else None
    if capture is not None and not capture.exists():
        print(f"找不到采集文件：{capture}")
        _pause_if_interactive(args)
        return 2

    if capture is None:
        found = _find_latest_capture(base)
        if found is not None:
            capture = found
            print(f"自动找到最新采集：{capture.name}")
        else:
            print("没有找到采集文件，先生成一份内置演示数据（可以直接看到完整报告长什么样）")
            print("接上 Unity 采集后，把 captures 目录里的 .jsonl 拖到本程序上即可。")

    out_dir = Path(args.out) if args.out else (base / APP_REPORT_DIR)
    if not args.out:
        out_dir = _ensure_writable(out_dir) or out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    if capture is None:
        records, truth = synth.generate(duration_s=args.duration, seed=11)
        capture = synth.write_capture(out_dir / "demo_capture.jsonl", records)
        synth.write_ground_truth(out_dir / "demo_ground_truth.json", truth)

    if args.watch:
        return _run_watch(str(capture), str(out_dir), interval=args.interval,
                          render_every=args.render_every, template_dir=None,
                          cfg=DetectConfig(), refresh_s=args.refresh, iterations=0,
                          on_first_render=None if args.no_open else _open_dashboard)

    rep = analyze_capture(load_capture(str(capture)), str(out_dir), quiet=True)
    s = rep["summary"]
    prio = rep["priorities"]
    print()
    print("═" * 58)
    print(f"  采集文件  {capture}")
    print(f"  结论      {s['score']}/100【{s['verdict_label']}】{s['verdict_note']}")
    print(f"  帧率      平均 {s['avg_fps']} FPS · p1 {s['p1_fps']} FPS · "
          f"p95 {s['p95_frame_ms']} ms")
    print(f"  卡顿      {s['hitch_count']} 次 · 持续低帧 {s['stutter_count']} 段 / "
          f"{s['stutter_time_s']}s")
    print(f"  问题      P0 {prio.get('P0', 0)} · P1 {prio.get('P1', 0)} · "
          f"P2 {prio.get('P2', 0)} · P3 {prio.get('P3', 0)}")
    print(f"  报告目录  {out_dir}")
    print(f"  可视化    {out_dir / 'dashboard.html'}")
    print("═" * 58)
    if not args.no_open:
        _open_dashboard(out_dir / "dashboard.html")
    _pause_if_interactive(args)
    return 0


def _cmd_demo(args) -> int:
    out = Path(args.out)
    records, truth = synth.generate(duration_s=args.duration, seed=args.seed, leak=args.leak)
    capture = synth.write_capture(out / "demo_capture.jsonl", records)
    synth.write_ground_truth(out / "demo_ground_truth.json", truth)
    print(f"已生成合成采集 {capture}（{len(records)} 行）与真值 demo_ground_truth.json")
    print(f"植入缺陷 {len(truth['defects'])} 个：" +
          "、".join(sorted({d['kind'] for d in truth['defects']})))
    analyze_file(str(capture), str(out), template_dir=args.template)
    print(f"  报告已写入 {out.resolve()}（report.json / report.md / dashboard.html）")
    return 0


def _cmd_advice(args) -> int:
    from . import advice as advice_mod
    catalog = advice_mod.catalog()
    keys = [args.rule] if args.rule else list(catalog)
    for rule in keys:
        items = catalog.get(rule)
        if not items:
            print(f"{rule}: 无专门条目（按类别走通用建议）")
            continue
        print(f"\n## {rule}")
        for a in items:
            print(f"- {a['title']}（收益 {a['impact']} / 成本 {a['effort']}）")
            print(f"  为什么：{a['why']}")
            for act in a["actions"]:
                print(f"  · {act}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser("gameperf", description="游戏性能监测与卡顿定位分析器")
    p.add_argument("--version", action="version", version=f"gameperf {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    ap0 = sub.add_parser("app", help="傻瓜入口：双击/拖入采集文件即可出报告并打开面板")
    ap0.add_argument("capture", nargs="?", default=None,
                     help="采集文件（JSONL）；省略则自动查找最新的一个")
    ap0.add_argument("-o", "--out", default=None, help="报告输出目录（默认程序目录下 reports）")
    ap0.add_argument("--watch", action="store_true", help="实时模式：持续跟踪该文件")
    ap0.add_argument("--interval", type=float, default=1.0)
    ap0.add_argument("--render-every", type=float, default=10.0)
    ap0.add_argument("--refresh", type=int, default=10,
                     help="实时模式下已打开面板的自动刷新秒数")
    ap0.add_argument("--duration", type=float, default=60.0,
                     help="找不到采集文件时生成演示数据的时长（秒）")
    ap0.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    ap0.add_argument("--no-pause", action="store_true", help="结束后不等回车")
    ap0.set_defaults(func=_cmd_app)

    for name, help_text in (("analyze", "分析一次采集文件并生成报告"),
                            ("watch", "实时跟踪采集文件并自动刷新报告")):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("capture", help="采集文件（JSONL）")
        sp.add_argument("-o", "--out", default=DEFAULT_OUT, help="输出目录")
        sp.add_argument("--template", default=None,
                        help="面板模板目录（含 template.html/app.js/styles.css）")
        sp.add_argument("--hitch-factor", type=float, default=None,
                        help="卡顿阈值相对帧预算的倍数（默认 1.5）")
        sp.add_argument("--window", type=int, default=None,
                        help="局部基线窗口（帧，默认 61）")
        if name == "analyze":
            sp.add_argument("--top", type=int, default=None, help="报告里最多列出多少条问题")
            sp.set_defaults(func=_cmd_analyze)
        else:
            sp.add_argument("--interval", type=float, default=1.0,
                            help="廉价轮询间隔（秒，默认 1）")
            sp.add_argument("--render-every", type=float, default=10.0,
                            help="完整重算与出图的最小间隔（秒，默认 10）")
            sp.add_argument("--refresh", type=int, default=0,
                            help="面板自动刷新秒数（0 表示不自动刷新）")
            sp.add_argument("--iterations", type=int, default=0,
                            help="最多轮询多少次，0 表示一直跟随")
            sp.set_defaults(func=_cmd_watch)

    dp = sub.add_parser("demo", help="生成带已知缺陷的合成采集并跑完整条链路")
    dp.add_argument("-o", "--out", default=DEFAULT_OUT)
    dp.add_argument("--duration", type=float, default=60.0)
    dp.add_argument("--seed", type=int, default=11)
    dp.add_argument("--leak", action="store_true", help="额外植入内存持续增长")
    dp.add_argument("--template", default=None)
    dp.set_defaults(func=_cmd_demo)

    ap = sub.add_parser("advice", help="打印调试建议库")
    ap.add_argument("rule", nargs="?", default=None)
    ap.set_defaults(func=_cmd_advice)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        # Windows 控制台默认 GBK，中文报告会乱码
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    # 双击 exe（无参数）或把 .jsonl 拖到 exe 上（只有文件路径）都走 app 入口
    if getattr(sys, "frozen", False) and (not argv or argv[0] not in APP_KNOWN_COMMANDS):
        argv = ["app"] + argv
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
