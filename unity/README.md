# GamePerf Monitor（Unity 采集包）

把运行时性能按 `docs/CAPTURE_FORMAT.md`（`gameperf.capture/1`）写成 JSONL，供离线分析器与可视化面板消费。
一份文件 = 一次采集会话，第一行是 `session`，之后每帧一行 `frame`，另有 `event` / `net` 行。

- 目标版本：Unity 2021.3 LTS 及以上 / Unity 6
- 语言级别：C# 8/9（不用 file-scoped namespace、不用 record、不用 C# 10+ 特性）
- 依赖：只用 Unity 内置 API 与 .NET Standard 2.1，无第三方包
- 热路径：每帧零托管分配（详见下文“零分配是怎么保证的”）

---

## 1. 安装

把 `unity/GamePerfMonitor/` 整个目录放进工程的任何一个 packages 位置：

```
<Project>/
  Packages/
    com.gameperf.monitor/        <- 就是本仓库的 unity/GamePerfMonitor/
      package.json
      Runtime/...
      Editor/...
```

- 本地包：直接把目录拷到 `Packages/com.gameperf.monitor/`（推荐，支持 `.asmdef` 编译域隔离）。
- 或 UPM：`Packages/manifest.json` 里加
  `"com.gameperf.monitor": "file:../vendor/com.gameperf.monitor"`。
- 或最简单：把 `unity/GamePerfMonitor/Runtime` 与 `unity/GamePerfMonitor/Editor` 两个目录直接拖进 `Assets/`。

程序集划分：`GamePerfMonitor`（Runtime，全平台）、`GamePerfMonitor.Editor`（仅编辑器）。
编辑器与真机共用同一份 Runtime 代码，**唯一差异是默认输出目录**：

| 运行环境 | 默认输出目录 |
|---|---|
| 编辑器 Play 模式 | `<工程根>/captures/` |
| 真机（Android / iOS / 桌面 Player） | `Application.persistentDataPath` + `/captures/` |

文件名：`<ProductName>_yyyyMMdd_HHmmss.jsonl`。

## 2. 初始化

```csharp
using GamePerf;
using UnityEngine;

// 方式 A：场景里挂一个空 GameObject + GamePerfMonitor 组件（勾选 captureOnStart）
// 方式 B：代码里一行（会自动 DontDestroyOnLoad）
GamePerfMonitor.EnsureInstance().StartCapture();

// 需要自定义参数时：
GamePerfMonitor monitor = GamePerfMonitor.EnsureInstance();
monitor.targetFps = 60;                 // 写进 session.target_fps，分析器据此算帧预算
monitor.notes = "cold start, 5 min run";
monitor.captureInEditor = false;        // 只在真机采集时关掉编辑器采集
monitor.outputDirectory = "";           // 空 = 默认目录
monitor.StartCapture();

// 停止（命令行/按钮/切后台都走同一条幂等结束路径）
GamePerfMonitor.Instance.StopCapture();
```

生命周期是安全的：`OnApplicationPause(true)`、`OnApplicationFocus(false)`、`OnApplicationQuit`、
`OnDestroy`、`OnDisable` 都会 flush + fsync 并关闭文件，重复调用无副作用；回到前台会按需自动开新会话
（`restartAfterPause`，默认开）。

## 3. 埋点

```csharp
PerfMarkers.Marker("CombatStart");          // event: kind=marker
PerfMarkers.MarkerEnd("CombatStart");       // event: kind=marker_end
PerfMarkers.QualityChange("High");          // event: kind=quality_change
PerfMarkers.Note("loading done");           // event: kind=note
PerfMarkers.SceneLoad("Level02", 380.4);    // event: kind=scene_load（手工上报耗时）
```

`SceneManager.sceneLoaded` 会自动产生一条 `kind:"scene_load"` 事件（`name` = 场景名，
`duration_ms` = 从上一个场景卸载到新场景加载完成的时间），不需要手工调用。

## 4. 编辑器抓取

1. 菜单 `Tools > GamePerf Monitor` 打开窗口。
2. 进入 Play 模式 → 点“开始采集”；窗口实时显示 帧数 / ft 均值与峰值 / cpu_main 均值 / gpu 均值 / gc 均值。
3. 点“停止采集”结束（会 flush 并关闭文件），窗口显示采集文件路径，可“复制路径”或“打开所在目录”。
4. 文件在 `<工程根>/captures/`。

## 5. 真机抓取

生成 Development Build（`File > Build Settings` 勾选 `Development Build` 与 `Autoconnect Profiler` 可选）。
**非开发构建里 ProfilerRecorder 大多不可用**，此时 `session.counters` 只剩 `ft`——这是设计行为，
宁缺勿假；要采 `cpu_main/gpu/gc/...` 请用 Development Build。

采集完成后把文件取回：

```bash
# Android（应用未开启 scoped storage 时的 classic 路径）
adb shell run-as <your.package.name> ls files/captures || \
  adb shell ls /storage/emulated/0/Android/data/<your.package.name>/files/captures
adb pull /storage/emulated/0/Android/data/<your.package.name>/files/captures ./captures

# iOS（Xcode > Window > Devices and Simulators > 应用 > Download Container）
# 文件在 Library/Application Support/captures/
```

## 6. 导出到分析器

```bash
python -m gameperf analyze <file> -o out
```

例如：

```bash
python -m gameperf analyze ./captures/DshRaid_20260211_102231.jsonl -o out
```

编辑器窗口里每个文件后面的“复制命令”按钮会按当前路径生成上面这条命令。

## 7. 字段速查（以 `docs/CAPTURE_FORMAT.md` 为准）

```json
{"type":"frame","i":1024,"t":17.061,"ft":16.8,"cpu_main":9.2,"gpu":14.1,"gc":131072,"gc_ms":0.31,
 "dc":412,"tris":884210,"setpass":58,"phys":0.9,"ui":1.2,"script":4.4,"anim":1.1,"mem":483172352,"scene":"Level01"}
```

| 字段 | 单位 | Unity 来源 | 探测不到时 |
|---|---|---|---|
| `i` | 帧序号 | 采集器自增 | 恒有 |
| `t` | 秒 | `Time.realtimeSinceStartupAsDouble` | 恒有 |
| `ft` | ms | 相邻 `t` 增量；首帧 `unscaledDeltaTime` | 恒有 |
| `cpu_main` | ms | `Internal / "Main Thread"` | 省略 |
| `gpu` | ms | `Internal/"Gfx.PresentFrame"` → `Render/"GPU Frame Time"` → `Internal/"Gfx.WaitForPresent"` 依次探测 | 省略 |
| `gc` | 字节 | `Internal / "GC Allocated In Frame"` | 省略 |
| `gc_ms` | ms | `Internal / "GC.Collect"` | 省略 |
| `dc` | 次 | `Render / "Draw Calls Count"` | 省略 |
| `tris` | 个 | `Render / "Triangles Count"` | 省略 |
| `setpass` | 次 | `Render / "SetPass Calls Count"` | 省略 |
| `phys` | ms | `Physics / "Physics.Processing"` | 省略 |
| `ui` | ms | `UI / "UI.Render"` | 省略 |
| `script` | ms | `Scripts/"BehaviourUpdate"` + `Scripts/"LateUpdate.ScriptRunBehaviourLateUpdate"` 合计 | 省略 |
| `anim` | ms | `Animation / "Animation.Update"` | 省略 |
| `mem` | 字节 | `Profiler.GetTotalAllocatedMemoryLong` | 省略 |
| `scene` | 字符串 | 场景名，仅在变化后的第一帧写 | 省略（分析器沿用上一帧） |

**缺测 = 省略，不填 0。** `session.counters` 数组与 `frame` 行实际写出的字段严格一致，
分析器只对数组内字段下结论。

## 8. 网络采样（可选）

默认关闭。开启后每 `networkProbeIntervalSeconds`（默认 0.25s）写一行 `net`：

```csharp
monitor.enableNetworkProbe = true;                 // 用默认 HttpLatencyProbe
// 或换成自己的实现（原生插件、SDK 自带的网络统计……）
monitor.SetNetworkProbe(new MyNativeNetworkProbe());  // 必须实现 INetworkProbe
```

```csharp
public interface INetworkProbe
{
    void Attach(MonoBehaviour host);
    void Detach();
    bool TryConsume(out NetSample sample);   // 每帧主线程调用，只做字段拷贝
}
```

默认实现用 `UnityWebRequest` 打一个 204 URL：`rtt` = 实测往返耗时，`jitter` = 相邻 rtt 差绝对值均值，
`loss_pct` = 失败次数/总次数，`down_kbps` 由下载字节/耗时估算（`up_kbps` 不给就不写）。
它每个采样周期会分配少量托管内存（UnityWebRequest + 协程），所以默认关闭；
这些分配会如实出现在当帧的 `gc` 计数里——要绝对干净的 `gc` 曲线就用原生插件实现同样的接口。

## 9. 零分配是怎么保证的

1. `Update` 里没有任何字符串格式化：行内容在复用的 `StringBuilder` 里拼，
   数字走手写的 `AppendMagnitude` / `AppendFixed`（整数除法 + 预分配 `char[]`），
   不调用 `ToString` / `string.Format`，因此既不产生 string 也不装箱。
2. 拼好的整行 `CopyTo` 进预分配字符环形缓冲（512K chars），主线程只入队；
   UTF-8 编码、写盘、`fsync` 全在后台线程（`GamePerfCaptureWriter`）。
3. 缓冲写满时丢行并计数（结束时写成一条 `note` 事件），绝不阻塞主线程、不扩容。
4. 场景名只在 `sceneLoaded` 时取一次并缓存；`Update` 不碰 `Scene.name`。
5. 场景事件委托缓存在字段里，热路径上没有 `new` 委托、没有闭包捕获、没有 LINQ、没有 foreach over 接口集合。
6. 采样结构体 `PerfSample` 是字段复用；`ProfilerRecorder.LastValue` 直接读 native 缓冲，不分配。
7. 网络探针默认关闭（见第 8 节）。

## 10. 排错

| 现象 | 原因 / 处理 |
|---|---|
| `session.counters` 只有 `ft` | 非 Development Build，或该平台不支持这些 marker；改用开发构建 |
| 编辑器里没有文件 | `captureInEditor` 被关，或没点“开始采集”；看窗口里的“提示” |
| 文件末尾没有残行 | 正常：写入端只写完整行，结束路径会排空 + `fsync` |
| iOS 后台被杀丢数据 | 结束路径已 `fsync`；若要更短窗口，缩短会话或提高 flush 频率 |
| 单个文件丢了若干帧 | 落盘跟不上，`note` 事件里会写明丢了多少行；可降低帧率或换成更快的存储 |
