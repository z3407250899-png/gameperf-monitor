# 架构与算法

## 数据流

```
capture.jsonl
   │  capture.load_capture()        容错摄取：丢坏行、补 ft、排时序、汇总告警
   ▼
Capture(frames[], events[], net[], counters[], target_fps)
   │  detect.detect_all()
   ▼
Detections(stats, hitches[], stutters[], gc_spikes[], net_anomalies[], scene_loads[],
           baseline_ft[], threshold_ft[])
   │  rules.evaluate()
   ▼
Finding[]（severity / confidence / evidence / window / 关联卡顿）
   │  advice.for_finding()          规则 → 建议库
   │  report.build_report()
   ▼
report.json ──┬─→ report.write_markdown()   → report.md
              └─→ report.render_dashboard() → dashboard.html（模板注入，单文件）
```

## 模块职责

| 模块 | 职责 | 关键约束 |
|---|---|---|
| `capture.py` | JSONL → 类型化记录 | 永不抛异常；所有畸形输入进 `warnings` |
| `series.py` | 统计原语：分位数/中位数/MAD/滑动中位数/降采样 | 纯 stdlib，对空序列安全 |
| `detect.py` | 阈值计算 + 五类检测 + 评分 | 阈值必须自适应，不写死 FPS 线 |
| `rules.py` | 15 条归因规则 + 上下文查询 | 每条结论必须带帧级证据 |
| `advice.py` | 规则 → 可执行建议（含 C# 片段） | 建议要能被真机开发者直接照做 |
| `report.py` | 三种产物的组装与渲染 | report.json 是稳定契约 |
| `synth.py` | 植入已知缺陷的合成采集 | 真值必须与检测口径同源 |
| `cli.py` | analyze / watch / demo / advice | 退出码：0 正常、2 文件不存在 |

## 检测算法

### 1. 卡顿尖峰（Hitch）

对每帧 i：

```
base(i)      = 居中滑动中位数(ft, 窗口 61 帧)
threshold(i) = max(1.5 × 帧预算, 1.6 × base(i), 帧预算 + 3ms)
命中         = ft(i) > threshold(i)
卡顿段       = 连续命中，允许 ≤0.12s 的空隙（同一次卡顿内部偶发的好帧要被合并）
```

- **为什么用局部中位数**：场景切换后帧率基线会变（60→30FPS），固定阈值会把正常的 33ms
  判成卡顿，或者把 30FPS 基线下的 55ms 漏掉。中位数对尖峰本身不敏感（尖峰不会污染基线），
  比均值稳。
- **为什么合并空隙**：不合并的话一次 200ms 的加载卡顿会碎成十几个条目，报告失去可读性。
- 每段记录：起止时刻、峰值、对应帧号、超额毫秒数、所在场景。

### 2. 持续低帧（Stutter）

低帧门限 `budget / 0.85`（60FPS 目标即 >19.6ms）。30 帧滑窗内超门限帧占比 ≥50% 即标记，
合并后要求持续 ≥0.4s。输出区间内平均/最低 FPS。

意义与尖峰不同：尖峰是"瞬时不顺"，持续低帧是"这段时间一直在掉"，优化手段完全不同。

### 3. GC 分配与停顿

- 分配尖峰：`gc(i) > max(3 × 局部中位数, 256KB)`
- 停顿尖峰：`gc_ms(i) > max(3 × 局部中位数, 1ms)`

**关键在相关性而非数量**：报告里给出"多少比例的分配尖峰落在卡顿段内"。比例高才是
"GC 导致卡顿"；比例低说明两个现象独立，不能归因。

### 4. 网络异常

RTT：`rtt > median + max(3×MAD, 20ms)`；抖动：`jitter > median + max(3×MAD, 10ms)`；
丢包：`loss_pct > 1`。相邻异常采样（间隔 <0.35s）合并成区间，按 `t` 与帧时间轴对齐，
不做插值（采样率与帧率不同频，插值会伪造出数据里没有的尖峰）。

### 5. 评分

```
fps_score    = clamp(100 × 平均FPS / 目标FPS)
smooth_score = clamp(100 − 卡顿次数/分钟 × 4)
tail_score   = clamp(100 − (p99帧耗时/帧预算 − 1) × 50)
stutter_score= clamp(100 − 持续低帧秒数占比 × 5)
score        = 0.35·fps + 0.30·smooth + 0.20·tail + 0.15·stutter
```

≥85 良好，≥70 可接受，≥50 偏差，否则差。四个维度缺一不可：只看平均帧率会把"60FPS 但每 3 秒
顿一下"判成满分。

### 6. 归因（规则引擎）

规则不是"打分表"，而是**证据链**。以 `physics_spike` 为例：

1. 从所有卡顿段里挑出"区间内 `phys` 峰值 ≥ 3 × 区间局部基线"的部分；
2. 抬升幅度决定 severity，命中段数决定 confidence；
3. 输出时带上最严重那一段的时刻、帧耗时峰值、场景与抬升倍数。

指标缺失时规则直接不参与（不是给 0 分），并在 `limitations` 里声明。

## 面板与产物

- `report.json`：契约见 `docs/REPORT_SCHEMA.md`。时间轴数组按下标对齐，
  超过 4000 点按桶保留 min/max 极值降采样（尖峰不会在图上消失）。
- `dashboard.html`：`render_dashboard` 把 `template.html` 的三个占位符替换成
  CSS/JS/JSON 后写成单文件。不依赖本地服务器（`file://` 下 `fetch` 会被 CORS 拦掉）。
- 模板缺失时降级为内置最小表格视图，分析器本身不依赖面板存在。

## 扩展点

**加一条规则**：在 `rules.py` 写 `rule_xxx(ctx) -> list[Finding]`，加进 `RULES` 元组，
再在 `advice.KNOWN` 里给它一组建议（没有也能跑，会走类别兜底）。
建议同步给 `synth.py` 植入一个对应缺陷，并在 `expect_rules` 里登记——否则新规则没有回归保护。

**加一个指标**：在 `capture.FRAME_METRICS` 加字段名，采集端写该字段并在 `counters` 声明；
检测/规则里用 `ctx.cap.has("名字")` 保护即可。

**接别的引擎**：按 `docs/CAPTURE_FORMAT.md` 写 `session` + `frame`，`tool` 填引擎名。
分析器不认识 `tool` 的取值，只依赖字段。


## 实时模式（watch）的两档节奏

实时监测的敌人是"每轮全量重算"：文件越长单轮越贵，挂机等于用一个核在烧。

```
每 --interval 秒（默认 1s）：
    poll()       只解析新增字节（CaptureTail 按字节偏移，半行留缓冲）
    一行瞬时读数  只碰最后 180 帧，O(1)
每 --render-every 秒（默认 10s，且有新数据）：
    finish() 结算 → detect_all → evaluate → build_report → 三产物
    写盘前比对内容，相同则跳过
```

10 分钟采集（35k 帧）实测：空轮询 0.004ms、增量摄取 0.1ms/帧、完整重算 224ms，
单核占空比约 2.8%（原实现 97%）。`tools/bench_watch.py` 可复核。

### 支撑这个数字的三处实现

1. **CaptureTail**（`capture.py`）：与 `load_capture` 共用同一个 `_Parser`，
   只是喂入的粒度不同；`finish()` 是纯函数式的重新结算，可重复调用。
   `Capture.invalidate()` 在追加后清空派生序列缓存。
2. **派生序列缓存**（`Capture.series`）：规则引擎会反复取同一指标，
   35k 帧时每次重建都是几十毫秒。调用方只读，不得原地修改返回的列表。
3. **懒基线 + 窗口参考值**（`RuleContext`）：逐帧中位数只对需要逐帧比较阈值的
   指标构建（GC 停顿、DrawCall）；卡顿段的"平常值"改用区间两侧半个窗口的中位数
   ——中位数对窗口内那几帧尖峰不敏感，等价于居中滑动中位数在该处的取值，
   但只需 O(窗口) 而不是 O(全序列)。

### 顺带修掉的 O(n) 浪费

- 帧顺序检查：只在真的见过乱序时才排序，不再每轮扫一遍 35k 帧。
- 分位数：一条序列取多个分位只排序一次（`series.percentile_sorted`）。
- 面板模板：按 mtime 缓存，不再每轮重读 55KB 模板。
