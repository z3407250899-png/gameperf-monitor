# GamePerf Monitor · 游戏性能监测与卡顿定位工具

采集帧率/帧耗时/GC/渲染/DrawCall/物理/UI/网络 → 自动定位卡顿区间 → 规则引擎归因 →
输出可执行的调试建议与复现路径。**纯标准库实现，零依赖，离线可跑。**

```
Unity 采集(JSONL)  ─┐
合成采集(用于验证) ─┼→  摄取/校验 → 波动检测 → 规则归因 → 建议 + 复现 → report.json / report.md / dashboard.html
其它引擎采集      ─┘
```

---

![可视化面板](docs/screenshot.png)

> ⚠️ **使用须知**：本项目是游戏性能调试工具，请仅对自己拥有或已获授权调试的游戏使用。
> 若被用于外挂、绕过反作弊、越权访问等违法用途，**全部后果由实施者自负，作者与贡献者不承担任何责任**。
> 软件按"现状"提供、不附带任何担保。完整说明见 [NOTICE.md](NOTICE.md)。

## 下载即用（Windows，免安装）

到 [Releases](../../releases/latest) 下载 `GamePerfMonitor-<版本>-win64.zip`，
解压后双击里面的 `GamePerfMonitor.exe` 就能用（**不需要装 Python、不需要联网**）：

```
dist/GamePerfMonitor-1.1.0-win64.zip     9 MB
└── GamePerfMonitor/
    ├── GamePerfMonitor.exe              双击即用
    ├── _internal/                       运行库，不要删
    ├── 使用说明.txt                      面向使用者的中文说明
    └── samples/
        ├── demo_capture.jsonl           一份可直接分析的采集样本
        └── dashboard_sample.html        已渲染好的报告样本（双击就能看效果）
```

三种用法，都不用命令行：

| 做法 | 结果 |
|---|---|
| 双击 `GamePerfMonitor.exe` | 附近没有采集文件时自动生成演示数据，跑完直接在浏览器打开可视化面板 |
| 把 `.jsonl` 拖到 `GamePerfMonitor.exe` 上 | 分析这份采集并打开面板 |
| 把 Unity 的 `captures/` 目录放在 exe 旁边再双击 | 自动挑最新的采集分析 |

报告输出到程序目录下的 `reports/`（`report.json` / `report.md` / `dashboard.html`）；
程序放在没有写权限的位置时会自动改写到 `%LOCALAPPDATA%\GamePerfMonitor\reports\` 并打印实际路径。

需要命令行功能（实时跟踪、自定义参数）时：`GamePerfMonitor.exe --help`，
或直接 `GamePerfMonitor.exe --watch D:\captures\live.jsonl`（面板每 10 秒自动刷新）。

## 从源码跑（开发用）

```bash
git clone https://github.com/<你的用户名>/gameperf-monitor.git
cd gameperf-monitor
```


```bash
cd gameperf/analyzer
python -m gameperf demo -o out      # 生成一份植入 13 个已知缺陷的合成采集并跑完整链路
start out/dashboard.html            # 或者直接双击
```

产出：

| 文件 | 说明 |
|---|---|
| `out/demo_capture.jsonl` | 合成采集（格式与真机采集完全一致） |
| `out/demo_ground_truth.json` | 真值：每个缺陷的类型与时间窗，用于自检 |
| `out/report.json` | 结构化报告（面板与外部集成的契约） |
| `out/report.md` | 可直接贴进周报的结论 + 证据 + 建议 |
| `out/dashboard.html` | 单文件可视化面板（内嵌数据，双击即开） |

从仓库根目录跑也行：`python perf.py demo -o out`

## 接入真实采集

1. 把 `unity/GamePerfMonitor` 拷进 Unity 工程的 `Packages/` 或 `Assets/`（详见 `unity/README.md`）。
2. 开发构建下运行，采集文件落在 `captures/*.jsonl`（真机在 `persistentDataPath/captures`）。
3. 分析：

```bash
python -m gameperf analyze captures/DshRaid_20260211_102231.jsonl -o out
python -m gameperf watch   captures/live.jsonl -o out     # 边跑边看（低开销挂机）
```

## 实时监测的低开销设计

边跑边看最容易踩的坑是"每轮全量重算"：采集文件越长，单轮越贵，挂机时把一个核吃满。
这一版按"两档节奏"重做，10 分钟采集（35k 帧）实测：

| 项目 | 改造前 | 改造后 |
|---|---|---|
| 空轮询一轮（无新数据） | 1944 ms | **0.004 ms** |
| 增量摄取 60 帧（≈采集 1 秒） | 368 ms（全量重读） | **6 ms**（≈0.1 ms/帧，与文件长度无关） |
| 完整重算 + 三产物写入 | 1944 ms | **224 ms**（内容没变则不落盘） |
| 单核 CPU 占空比 | ≈ **97 %** | ≈ **2.8 %** |

机制（`docs/ARCHITECTURE.md` 有细节）：

1. **只读新增字节**：`CaptureTail` 按字节偏移跟随文件，半行留在缓冲区等下一轮，
   不重复解析已读部分，文件被截断/换名会自动重启。
2. **两档节奏**：`--interval`（默认 1s）只做 stat + 增量解析 + 一行瞬时读数；
   `--render-every`（默认 10s，且有新数据时）才跑完整检测/归因并刷新产物。
3. **内容没变就不落盘**：三份产物写前比对，挂机时磁盘与页缓存不被反复搅动。
4. **缓存与懒计算**：派生序列按指标缓存；规则只对它真正需要逐帧比较的指标
   （GC 停顿、DrawCall）构建全量基线 —— 原来给 12 个指标都算一遍占了单轮的一半。

要更省：`--render-every 30` 可把占空比压到约 1%；`--interval 5` 进一步减少空转。
采集端那边默认已关闭会分配托管内存的网络探针，挂机压测时不要打开。

非 Unity 引擎只需按 `docs/CAPTURE_FORMAT.md` 写 `session` + `frame` 两种行即可接入。

---

## 它回答什么

| 问题 | 输出 |
|---|---|
| 这局到底卡不卡？ | 0–100 评分 + 结论（良好/可接受/偏差/差）、p1/p5 低帧分位、p95/p99 帧耗时 |
| 卡在哪个瞬间？ | 卡顿区间列表：起止时刻、峰值帧耗时、对应帧号、所在场景、累计超额毫秒 |
| 是持续掉帧还是偶发尖峰？ | 卡顿尖峰 vs 持续低帧区间分开统计（自适应窗口） |
| 为什么卡？ | 15 条规则的归因结果，每条都带"哪个指标抬升了多少倍、落在哪几帧"的证据与置信度 |
| 该改哪里？ | 建议库：具体 Unity API / 工程做法 / 可粘贴的 C# 代码骨架，标注收益与成本 |
| 怎么复现？ | 设备、构建、时间窗、埋点阶段、判定复现成功的数据判据 |
| 网络有没有事？ | RTT / 抖动 / 丢包 的异常区间与峰值（与帧卡顿分开归因） |

## 设计上刻意坚持的几件事

1. **自适应阈值，不是固定 FPS 线。** 卡顿阈值取"帧预算的 1.5 倍"与"当地滑动中位数的 1.6 倍"的较大者。
   30FPS 场景不会被误判成持续卡顿，而 60FPS 场景里一次 40ms 的尖峰一定会被抓到。
2. **归因必须有证据。** 每条结论都能追到具体帧号、时刻与"相对自身基线的抬升倍数"，
   报告里逐条可复核；没有证据的猜测不写。
3. **缺测不等于正常。** 采集端声明了哪些指标（`counters`），分析就只对这些指标下结论；
   缺 GPU 耗时会在 `limitations` 里明确写出"渲染归因置信度下降"。
4. **归因不了就说归因不了。** 所有已采集指标都正常的卡顿会单独归类为"未归因"，
   并给出下一步采样建议（异步 IO / Shader 编译 / 热降频），而不是硬套一个原因。
5. **用已知答案验证自己。** 合成采集生成器能植入 13 个带标注的缺陷，
   测试断言"该抓的全抓到、没埋的不许报"——这是分析链路唯一可信的证明方式。

## 指标覆盖

采集端可提供：`ft`（帧耗时，必需）、`cpu_main`、`gpu`、`gc`（分配字节）、`gc_ms`、
`dc`（DrawCall）、`tris`、`setpass`、`phys`、`ui`、`script`、`anim`、`mem`，
外加 `event`（场景/埋点）与 `net`（RTT/抖动/丢包）。字段定义与容错规则见
`docs/CAPTURE_FORMAT.md`。缺任何一项都能跑，只是对应规则不参与判定。

## 目录结构

```
gameperf/
├── perf.py                     # 仓库根目录启动器
├── README.md
├── LICENSE  NOTICE.md  CHANGELOG.md
├── .github/workflows/ci.yml    # 每次 push 跑 74 个测试 + 端到端冒烟
├── docs/
│   ├── screenshot.png          # 面板截图
│   ├── CAPTURE_FORMAT.md       # 采集格式契约（引擎无关）
│   ├── ARCHITECTURE.md         # 模块与算法说明
│   ├── RULES.md                # 15 条规则的触发条件与证据口径
│   ├── REPORT_SCHEMA.md        # report.json 契约
│   └── PLAYBOOK.md             # 建议库（由代码生成，单一事实源）
├── analyzer/
│   ├── gameperf/               # 分析器（纯标准库）
│   │   ├── capture.py  series.py  detect.py  rules.py  advice.py
│   │   ├── report.py   synth.py   cli.py
│   └── tests/                  # 74 个测试（真值回归 / 增量摄取 / 落盘纪律 / 傻瓜入口 / 文档漂移）
├── dashboard/                  # 单文件面板模板（template/app.js/styles.css）
├── packaging/                  # 打包入口与面向使用者的《使用说明.txt》
├── tools/                      # build_exe.py（打包）/ bench_watch.py（开源开销基准）/ export_playbook.py
├── dist/                       # 打包产物（免安装 ZIP）
└── unity/GamePerfMonitor/      # Unity 采集包（Runtime + Editor）
```

## 自检

```bash
cd gameperf/analyzer
python -m unittest discover -s tests -t .     # 期望: Ran 74 tests ... OK
python tools/bench_watch.py 600              # 复核实时模式的后台开销
```

## 重新打包发布

```bash
python -m pip install pyinstaller      # 仅打包机需要
python tools/build_exe.py              # 产出 dist/GamePerfMonitor-<版本>-win64.zip
python tools/build_exe.py --onefile    # 可选：打成单个 exe（启动时需解压到 TEMP，更慢）
```

默认打 **onedir**：启动时不需要把自身解压到临时目录，启动更快，对目标机器权限也更宽容。
打包脚本会自动带上 `dashboard/` 模板，并在 `samples/` 里放一份采集样本与一份已渲染报告，
保证别人拿到手"不跑程序也能先看到效果"。

测试分四层：序列统计（滑动中位数/分位数/降采样）、摄取容错（截断行、乱序、缺字段）、
检测器（尖峰/持续低帧/GC/网络）、端到端（真值召回 + 误报 + 报告契约 + 面板自包含）。

## 已知限制（诚实清单）

- **Unity C# 采集包未经编译。** 开发机没有 Unity 与 .NET SDK，代码经人工复查但未构建、
  未在编辑器/真机上运行。接入后请先用一次短采集确认 `counters` 非空。
- 分析器单线程、内存内处理：约 3600 帧/秒的采集处理时间在百毫秒量级；
  十分钟以上的超长采集建议用 `-o` 分批。
- 网络维度只有采样级指标（RTT/抖动/丢包），不做包级时序与会话重建。
- 不含 GPU 计数器、温度、功耗；热降频只能通过"帧耗时随时间整体抬升"间接体现，
  目前归类在"未归因"的证据提示里。
- `watch` 模式是轮询文件大小/修改时间后整体重算，不做真正的事件流增量（十万帧以上建议离线跑）。

## 许可证

代码采用 [MIT](LICENSE) 许可证（含"按现状提供、不承担任何责任"的免责条款）。

[NOTICE.md](NOTICE.md) 说明了本项目的预期用途与使用者的责任边界：仅限合法的游戏性能调试，
禁止外挂/绕过反作弊/越权访问等用途。该文件是对预期用途的声明，不构成 MIT 之外的额外许可条件。
