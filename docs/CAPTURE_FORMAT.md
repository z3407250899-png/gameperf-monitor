# GamePerf Capture Format (gameperf.capture/1)

采集端与分析的唯一契约。行分隔 JSON（JSONL）：一个文件 = 一次采集会话。
每行一个对象，`type` 决定语义。写入端必须：UTF-8 无 BOM、`\n` 换行、
浮点用 InvariantCulture、禁止在行内换行（写端需转义字符串）。

字段命名一律短名，单位写在字段注释里（毫秒/字节/百分比）。缺测字段必须
**省略**而不是填 0 —— 分析器用“字段是否存在”区分“没采到”和“值为零”。

---

## 1. 行类型

| type | 何时写 | 必需 |
|---|---|---|
| `session` | 每个文件的第一行，且仅一次 | 是 |
| `frame` | 每帧一次 | 是 |
| `event` | 场景切换、事件标记、断点 | 否 |
| `net` | 网络采样（可低频，如每 250ms） | 否 |

---

## 2. `session`（首行，一次）

```json
{"type":"session","schema":"gameperf.capture/1","tool":"unity","tool_version":"1.0.0",
 "started_at":"2026-02-11T10:22:31.512Z","target_fps":60,"vsync":1,
 "app":{"name":"DshRaid","version":"0.9.3","build":"dev-20260211"},
 "scene":"Level01",
 "device":{"platform":"Android","model":"Pixel 7","cpu":"Tensor G2","gpu":"Mali-G710","ram_mb":8000,"os":"Android 14"},
 "unity":{"version":"2022.3.10f1","scripting_backend":"IL2CPP"},
 "counters":["ft","cpu_main","gpu","gc","gc_ms","dc","tris","setpass","phys","ui","script","anim","mem"],
 "notes":"cold start disabled, 5min run"}
```

- `target_fps`：期望帧率。分析器据此算帧预算 `budget_ms = 1000/target_fps`。
  缺省按 60。
- `counters`：本次实际可采集到的帧字段列表。设备/后端不支持的指标不写进
  本数组，也就在 `frame` 行里省略。**分析器只对该数组内字段下结论**，
  否则会把“没采到”误报成“没有问题”。
- `device`/`app`/`unity` 为任意对象，原样进入报告用于归因与复现。

## 3. `frame`（每帧一行）

```json
{"type":"frame","i":1024,"t":17.061,"ft":16.8,"cpu_main":9.2,"gpu":14.1,
 "gc":131072,"gc_ms":0.31,"dc":412,"tris":884210,"setpass":58,
 "phys":0.9,"ui":1.2,"script":4.4,"anim":1.1,"mem":483172352,"scene":"Level01"}
```

| 字段 | 单位 | 含义 | Unity 来源（2021.3+） |
|---|---|---|---|
| `i` | 帧序号 | 从 0 单调递增 | 采集器自增 |
| `t` | 秒 | 相对会话起点的时刻（`Time.realtimeSinceStartup`） | — |
| `ft` | ms | 帧耗时（相邻帧 `t` 增量；首帧用 `unscaledDeltaTime`） | 实测 |
| `cpu_main` | ms | 主线程耗时 | `ProfilerRecorder(Internal,"Main Thread")` |
| `gpu` | ms | GPU 帧耗时 | `Internal,"Gfx.PresentFrame"` 或 `Render,"GPU Frame Time"`（可用性探测） |
| `gc` | 字节 | 本帧托管堆分配量 | `Internal,"GC Allocated In Frame"` |
| `gc_ms` | ms | 本帧 GC 时间 | `Internal,"GC.Collect"`（无则省略） |
| `dc` | 次 | DrawCall 数 | `Render,"Draw Calls Count"` |
| `tris` | 个 | 三角形数 | `Render,"Triangles Count"` |
| `setpass` | 次 | SetPass Calls | `Render,"SetPass Calls Count"` |
| `phys` | ms | 物理耗时 | `Physics,"Physics.Processing"` |
| `ui` | ms | UI/Canvas 重建耗时 | `UI,"UI.Render"`（无则埋点自测） |
| `script` | ms | 脚本耗时 | `Scripts,"BehaviourUpdate"` 等合计 |
| `anim` | ms | 动画耗时 | `Animation,"Animation.Update"` |
| `mem` | 字节 | 托管堆总量 | `Profiler.GetTotalAllocatedMemoryLong` |
| `scene` | 字符串 | 当前场景名（变化时写，未变可省略，分析器沿用上一帧） | — |

**`ft` 是唯一必需的性能字段。**其余全部可选。

## 4. `event`

```json
{"type":"event","t":42.117,"kind":"scene_load","name":"Level02","duration_ms":380.4}
{"type":"event","t":61.900,"kind":"marker","name":"CombatStart"}
{"type":"event","t":63.220,"kind":"marker_end","name":"CombatStart"}
```

`kind` 取值：`scene_load`｜`marker`｜`marker_end`｜`app_pause`｜`app_resume`｜`quality_change`｜`note`。
- `marker`/`marker_end` 成对出现时定义区间，用于把卡顿归到具体玩法阶段。
- `scene_load` 天然解释其周围的尖峰（加载帧不算帧率问题，但仍进入“加载卡顿”统计）。

## 5. `net`

```json
{"type":"net","t":17.4,"rtt":48.2,"jitter":3.1,"loss_pct":0.0,"down_kbps":64.0,"up_kbps":12.0}
```

| 字段 | 单位 | 含义 |
|---|---|---|
| `rtt` | ms | 往返延迟 |
| `jitter` | ms | 延迟抖动（相邻 RTT 差绝对值均值） |
| `loss_pct` | % | 丢包率 |
| `down_kbps`/`up_kbps` | kbps | 吞吐（可选） |

采样频率可低于帧率；分析器按 `t` 做时间对齐，不做插值假设。

---

## 6. 分析器必须容忍的输入异常

1. 行首尾空白、空行、`\r\n`。
2. 未知 `type` —— 忽略并计数，进报告 `ingest.warnings`。
3. 未知字段 —— 忽略。
4. 缺 `session` 行 —— 用默认值（target_fps=60）并告警。
5. `i` 乱序或跳号 —— 按出现顺序接受，用 `t` 做时间基准，告警。
6. 文件截断（最后一行不完整 JSON）—— 丢弃该行并告警（实时跟踪模式下这是常态）。
7. `ft <= 0` 或 `ft > 5000` —— 视为无效帧，丢弃并计数。

## 7. 兼容其它引擎

格式不绑定 Unity。任何引擎只要能写 `session` + `frame` 两行即可接入；
`counters` 决定分析深度。`tool` 字段填引擎名（`unreal`/`godot`/`custom`）。
