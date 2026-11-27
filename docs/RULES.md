# 规则口径（15 条）

判定阈值都能在 `DetectConfig` 里调；CLI 暴露了最常用的两个
（`--hitch-factor`、`--window`）。下文 `ft` = 帧耗时，`预算` = 1000/目标帧率。

## 检测阈值

| 项 | 默认 | 含义 |
|---|---|---|
| 基线窗口 | 61 帧 | 滑动中位数窗口，约 1s@60fps |
| 卡顿倍数 | 1.5 | 相对帧预算 |
| 卡顿相对倍数 | 1.6 | 相对局部中位数 |
| 最小超额 | 3 ms | 压制测量噪声 |
| 合并空隙 | 0.12 s | 同一次卡顿内部的允许空隙 |
| 持续低帧窗口 | 30 帧 | 滑窗长度 |
| 低帧门限 | 预算/0.85 | 60FPS 即 >19.6ms |
| 低帧占比 | 50% | 窗口内超门限帧占比 |
| 最短持续 | 0.4 s | 低于此不报持续低帧 |
| GC 分配倍数 / 下限 | 3× / 256 KB | 分配尖峰 |
| GC 停顿门限 | 1 ms（且 3× 基线） | 停顿尖峰 |
| 网络 RTT / 抖动 | +max(3×MAD, 20ms) / +max(3×MAD, 10ms) | 异常判定 |
| 丢包 | >1% | — |

## 优先级

```
加权分 = severity(0..100) × (0.55 + 0.45 × confidence)
P0 ≥ 60    P1 ≥ 42    P2 ≥ 24    否则 P3
```

## 规则表

| 规则 | 类别 | 触发条件 | 证据口径 |
|---|---|---|---|
| `gc_alloc_spike` | memory | `gc` 存在；单帧分配 > max(3×基线, 256KB)；统计与卡顿段的重合率 | 尖峰数、重合数、峰值/基线倍数、最严重帧的时刻与 KB |
| `gc_collect_stall` | memory | `gc_ms` > max(3×基线, 1ms) | 命中帧数、累计停顿 ms、最长一帧 |
| `gpu_bound` | rendering | 每段持续低帧内 mean(gpu)/mean(ft) ≥ 0.6 | GPU/主线程/帧耗时均值与占比、区间、最低 FPS、场景 |
| `cpu_bound` | cpu | 每段持续低帧内 mean(cpu_main)/mean(ft) ≥ 0.7 | 主线程占比与均值 |
| `drawcall_pressure` | rendering | dc p95 ≥ 500，或 dc 抬升帧落在卡顿段内 | p95/峰值/时刻、关联卡顿段数 |
| `setpass_churn` | rendering | mean(setpass/dc) ≥ 0.2 且 mean(setpass) ≥ 60 | 两均值与比值、每批平均物体数 |
| `physics_spike` | cpu | 卡顿段内 `phys` 峰值 ≥ 3× 该段基线 | 关联段数、最高抬升倍数、最重时刻 |
| `ui_rebuild_spike` | ui | 同上，`ui` | 同上 |
| `script_hotspot` | cpu | 同上，`script` | 同上 |
| `scene_load_hitch` | loading | 卡顿落在 `scene_load` 事件的 `[t, t+max(duration,0.5s)]` 内 | 场景名、最重卡顿毫秒数 = 几个帧预算 |
| `frame_pacing_jitter` | pacing | 帧耗时变异系数 ≥ 0.35 且平均 FPS ≥ 0.9×目标 | p50/p95/p99、MAD |
| `memory_growth` | memory | 2×(后半段中位 − 前半段中位)/分钟 ≥ 3 MB/min | 前后中位、增长速率 |
| `net_latency` | network | RTT 异常采样（见上表） | 次数、峰值与基线、最长持续 |
| `net_jitter` | network | 抖动异常采样 | 同上 |
| `net_loss` | network | 丢包 > 1% | 次数、峰值百分比 |
| `sustained_low_fps` | summary | 存在持续低帧区间 | 段数、累计时长与占比、最差一段 |
| `unattributed_hitches` | unknown | 卡顿段内**所有**已采集指标（除 ft/t/mem/gc）抬升均 < 2.5× | 未归因段数/总数、已检查指标清单、盲区提示 |

## 为什么不把"平均 FPS 低"当成一条规则

平均帧率是结果不是原因。低平均帧率必然体现在持续低帧区间与卡顿段里，归因交给上面那些
带指标的规则；单列一条"帧率低"只会和生产结论重复，且无法指导修改。

## 置信度怎么来的

- 0.9–0.95：指标直接命中且与卡顿强相关（GC 重合率、场景加载窗口）
- 0.75–0.85：指标存在且幅度大（GPU 占比、DrawCall p95）
- 0.5–0.7：间接推断或样本不足（脚本热点、帧节奏、未归因）
- 指标缺失的规则**不产 Finding**，只进 `limitations`
