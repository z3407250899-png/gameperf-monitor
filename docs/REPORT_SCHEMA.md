# report.json 契约（gameperf.report/1）

面板与外部集成都吃这份 JSON。字段只增不改；新增字段必须有默认值语义。

```jsonc
{
  "schema": "gameperf.report/1",
  "generated_at": "ISO8601",

  "source":  { "file", "path", "lines", "warnings": ["unparseable_line x2", ...] },
  "session": { "tool", "tool_version", "started_at", "scene", "notes",
                "app": {"name","version","build"}, "device": {...}, "unity": {...} },
  "counters": ["ft", "gpu", ...],           // 本次实际下结论的指标

  "summary": {
    "verdict": "good|fair|poor|bad|no_data",
    "verdict_label": "良好|可接受|偏差|差",
    "verdict_note": "一句话结论",
    "score": 0,                              // 0..100
    "frames", "duration_s", "target_fps", "budget_ms",
    "avg_fps", "p1_fps", "p5_fps",
    "avg_frame_ms", "p50_frame_ms", "p95_frame_ms", "p99_frame_ms", "max_frame_ms",
    "frame_ms_cv",
    "over_budget_pct",                       // 帧耗时 > 预算×1.1 的帧占比（10% 容差过滤量化噪声）
    "hitch_count", "hitch_rate_per_min", "hitch_time_s",
    "stutter_count", "stutter_time_s",
    "gc_alloc_mb",                           // null 表示未采集 gc
    "gc_spikes",
    "drawcall_p95",                           // null 表示未采集 dc
    "net": { "samples","avg_rtt","p95_rtt","avg_jitter","loss_pct","anomalies" } // null 表示无网络采样
  },

  "priorities": { "P0": 0, "P1": 0, "P2": 0, "P3": 0 },

  "attribution": [ { "category", "label", "share_pct" } ],   // 按加权严重度聚合，不含 summary/unknown

  "timeline": {
    "points", "decimated_from",             // 降采样说明
    "t": [], "ft": [], "fps": [],           // 长度一致，按下标对齐
    "baseline_ft": [], "threshold_ft": [],  // 局部中位数与生效阈值，用于画参考线
    "budget_ms", "target_fps",
    "metrics": { "gpu": [], "gc": [], ... },// 只含本次采到的指标
    "metric_units": { "gc": "B", "gpu": "ms", ... },
    "scenes": [ { "t", "name" } ],           // 场景变化点
    "marks":  [ { "t", "name", "kind" } ],   // 埋点阶段
    "hitch_spans":   [ [起, 止] ],
    "stutter_spans": [ [起, 止] ],
    "net": { "t": [], "rtt": [], "jitter": [], "loss_pct": [] }
  },

  "detections": {
    "config":   { ...实际生效的检测参数... },
    "stats":    { ...与 summary 同源的原始统计... },
    "hitches":  [ { "start","end","duration_ms","frames":[首,末],"over_frames",
                    "peak_ms","peak_t","excess_ms","scene" } ],
    "stutter_intervals": [ { "start","end","duration_s","frames",
                             "avg_fps","min_fps","avg_frame_ms","scene" } ],
    "gc_spikes": [ { "t","frame","alloc_kb","gc_ms","baseline_kb" } ],
    "net_anomalies": [ { "start","end","duration_s","kind","peak","baseline","samples" } ],
    "scene_loads": [ { "t","name","duration_ms" } ]
  },

  "findings": [ {
    "rule", "title", "category",
    "priority": "P0|P1|P2|P3", "severity": 0, "confidence": 0.0,
    "summary",
    "evidence": ["...", "..."],
    "metrics": { "峰值/基线倍数": 12.3 },
    "window": [起, 止] | null,
    "frames": [首, 末] | null,
    "related_hitches": [ { "t","peak_ms","frames","scene" } ],
    "advice": [ { "key","title","why","actions":[],"code":null|string,"effort","impact" } ]
  } ],

  "limitations": ["未采集指标: gpu —— ..."],
  "repro": { "capture_file", "steps": ["..."] }
}
```

## 兼容性约定

- 消费端必须容忍 `null`：`summary.gc_alloc_mb`, `summary.drawcall_p95`, `summary.net`、
  `findings[].window/frames`、`advice[].code`、`timeline.net.*` 里的 null 元素。
- `timeline` 里的数组等长，但 `net` 独立按自己的采样时刻取长度。
- `findings` 已按"严重度 × 置信度"降序排列；`--top N` 之后 `priorities` 仍统计全量。
