"""调试建议库（Playbook）。

规则只回答"哪里有问题"，这个模块回答"该怎么改"。每条建议都要求可执行：
具体的 Unity API / 工程做法 / 可粘贴的代码骨架，而不是"优化一下渲染"。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Advice:
    key: str
    title: str
    why: str
    actions: list[str] = field(default_factory=list)
    code: str | None = None
    effort: str = "中"   # 低 / 中 / 高
    impact: str = "高"   # 高 / 中 / 低

    def to_dict(self) -> dict:
        return {"key": self.key, "title": self.title, "why": self.why,
                "actions": self.actions, "code": self.code,
                "effort": self.effort, "impact": self.impact}


def _a(key, title, why, actions, code=None, effort="中", impact="高") -> Advice:
    return Advice(key=key, title=title, why=why, actions=actions, code=code,
                  effort=effort, impact=impact)


GC_ALLOC_CODE = """// 错误：每帧产生托管垃圾
void Update() {
    var sb = new System.Text.StringBuilder();
    sb.Append("HP:").Append(hp).Append('/').Append(maxHp);
    label.text = sb.ToString();                  // 2 次分配 + 字符串驻留
    var hits = Physics.OverlapSphere(pos, 3f);   // 每次分配数组
}

// 正确：复用缓冲 + 免分配 API
readonly Collider[] _hits = new Collider[16];
readonly System.Text.StringBuilder _sb = new System.Text.StringBuilder(32);

void Update() {
    _sb.Clear().Append("HP:").Append(hp).Append('/').Append(maxHp);
    label.SetText(_sb);                          // TMP 直接消费 StringBuilder
    int n = Physics.OverlapSphereNonAlloc(pos, 3f, _hits);
}"""

POOL_CODE = """// 用 Unity 2021.3+ 内置对象池，避免 Instantiate/Destroy 抖动
using UnityEngine.Pool;

ObjectPool<Bullet> _pool;

void Awake() => _pool = new ObjectPool<Bullet>(
    createFunc: () => Instantiate(bulletPrefab),
    actionOnGet: b => b.gameObject.SetActive(true),
    actionOnRelease: b => b.gameObject.SetActive(false),
    actionOnDestroy: b => Destroy(b.gameObject),
    collectionCheck: false,
    defaultCapacity: 64,
    maxSize: 256);

Bullet Spawn() => _pool.Get();
void Despawn(Bullet b) => _pool.Release(b);"""

BATCH_CODE = """// 1) 静态物体：勾 Static + 同一材质图集，让动态合批/静态合批生效
// 2) 大量相同网格：开 GPU Instancing（材质勾 Enable GPU Instancing）
Graphics.DrawMeshInstanced(mesh, 0, material, matrices, count);  // 一次 DrawCall

// 3) SRP Batcher（URP）：让材质共用同一个 Shader 变体

// 4) 排查批次被谁打断：Frame Debugger 里按 DrawCall 顺序看
//    Window > Analysis > Frame Debugger，注意 "Why this draw call can't be batched"
// 5) 用 ProfilerMarker 把可疑段单独标出来
static readonly Unity.Profiling.ProfilerMarker k_EnemyTick =
    new Unity.Profiling.ProfilerMarker("AI.EnemyTick");"""

ASYNC_LOAD_CODE = """// 用 Addressables 异步加载 + 预算切片，避免一帧内完成全部实例化
async System.Threading.Tasks.Task LoadLevelAsync(string key) {
    var handle = Addressables.LoadAssetAsync<GameObject>(key);
    await handle.Task;
    await SpawnInSlicesAsync(handle.Result, budgetMs: 4f);
}

async System.Threading.Tasks.Task SpawnInSlicesAsync(GameObject prefab, float budgetMs) {
    var sw = System.Diagnostics.Stopwatch.StartNew();
    for (int i = 0; i < 200; i++) {
        Instantiate(prefab);
        if (sw.Elapsed.TotalMilliseconds > budgetMs) {
            sw.Restart();
            await System.Threading.Tasks.Task.Yield();   // 让出一帧
        }
    }
}"""

UI_CODE = """// 把一个大 Canvas 拆成"会动的"和"基本不动的"两层
// CanvasGroup / 独立 Canvas：任一元素变脏不会导致整个 Canvas 重建网格
// 规则：频繁变化的元素（血条、跳字）单独挂一个 Canvas，静止的 UI 共享另一个

// 禁止每帧无条件赋值（即使值没变也会触发 Rebuild）
if (Mathf.Abs(_bar.fillAmount - ratio) > 0.005f) _bar.fillAmount = ratio;

// TextMeshPro 用 SetText 系列，避免 string 分配与多次布局失效
_label.SetText("{0}/{1}", cur, max);

// 别在 LayoutGroup 里做逐帧增删；改子物体时先 SetActive(false) 再批量操作，
// 或用 Canvas.ForceUpdateCanvases() 只在一帧末尾统一刷新。"""

PHYSICS_CODE = """// 1) 固定时间步：Project Settings > Time > Fixed Timestep
//    30Hz 起步。物理耗时与 FixedUpdate 频率成正比。
Time.fixedDeltaTime = 1f / 30f;

// 2) 关掉每帧的变换强制同步（默认关闭，确认别被别处打开）
Physics.autoSyncTransforms = false;

// 3) 用 Layer Collision Matrix 砍掉无关碰撞对

// 4) 大量静态碰撞体勾 Static，避免每次移动都重建 broadphase

// 5) 射线/重叠查询用 NonAlloc + 精确 LayerMask，别用无限距离
int n = Physics.RaycastNonAlloc(origin, dir, _results, 30f, mask, QueryTriggerInteraction.Ignore);

// 6) 移动刚体在 FixedUpdate 里用 MovePosition，不要直接改 transform"""

SCRIPT_CODE = """// 每帧都在跑的 Update 是 CPU 成本的主要来源。三件事：
// 1) 把空 Update 删掉（Unity 每次调用仍有托管↔原生跨界成本）
// 2) 用统一 TickManager 驱动，只让"需要每帧更新"的对象注册
public interface ITickable { void Tick(float dt); }

public class TickManager : MonoBehaviour {
    readonly List<ITickable> _fast = new(64);
    readonly List<ITickable> _slow = new(64);
    public void Register(ITickable t, bool everyFrame = true) {
        (everyFrame ? _fast : _slow).Add(t);
    }
    void Update() {
        float dt = Time.deltaTime;
        for (int i = 0; i < _fast.Count; i++) _fast[i].Tick(dt);
        if (Time.frameCount % 5 == 0)                    // 10Hz 逻辑
            for (int i = 0; i < _slow.Count; i++) _slow[i].Tick(dt * 5f);
    }
}

// 3) 缓存引用：GetComponent 一次，别在 Update 里调；用 TryGetComponent 免装箱
// 4) 热路径用 struct + 数组（SoA）而不是 class + List<T>"""

PACING_CODE = """// 帧率达标但顿挫：多帧不均衡 —— 把每帧工作量摊平
// 1) 用 Application.targetFrameRate + QualitySettings.vSyncCount 明确策略
QualitySettings.vSyncCount = 0;              // 移动端关 VSync
Application.targetFrameRate = 60;            // 显式目标，避免系统随意调度

// 2) 找"周期性重活"：每 30 帧做一次的 AI/寻路/存档，改成按预算切片
//    这类问题在帧耗时图上表现为规则的锯齿
// 3) 需要绝对平稳的镜头改用 Time.unscaledDeltaTime 驱动 UI 动画
// 4) 若使用 FixedUpdate 驱动的角色，注意物理与渲染帧率不一致带来的抖动"""

NET_CODE = """// 网络侧优化：把"延迟尖峰"和"丢包"当一等公民处理，而不是等玩家投诉
// 1) 客户端预测 + 服务器回滚，短抖动（<100ms）对操作手感的影响可被掩盖
// 2) 对 RTT 做 EWMA 平滑，用它驱动插值缓冲长度（而不是固定 100ms）
// 3) 关键操作（开火/技能）走可靠通道，其余状态走不可靠通道并容忍丢包
// 4) 把 net 采样与 PerfMarkers 对齐，报告里才能看出卡顿是否伴随网络异常"""

KNOWN = {
    "gc_alloc_spike": [
        _a("no-per-frame-alloc", "消除每帧托管分配",
           "每帧几十 KB 的分配在 60FPS 下每分钟产生数 MB 垃圾，Gen0 回收会周期性打断主线程。",
           ["Profile 里定位分配来源：Profiler > GC Alloc 列排序，或 Memory Profiler 看快照差分",
            "字符串拼接改用 StringBuilder 复用或 TMP 的 SetText(format, args)",
            "集合查询换 NonAlloc 版本（OverlapSphereNonAlloc / RaycastNonAlloc）",
            "避免 LINQ、闭包捕获、foreach 装箱、params 数组、boxing 到 object",
            "结构体数组代替 class 列表，减少 GC 扫描对象图"],
           GC_ALLOC_CODE, effort="中", impact="高"),
        _a("object-pool", "用对象池替代 Instantiate/Destroy",
           "实例化与销毁会产生托管分配、触发 Awake/OnEnable、并造成帧内工作量突刺。",
           ["用 UnityEngine.Pool.ObjectPool<T>（2021.3+）或自研池",
            "子弹/特效/飘字/UI 列表项全部池化",
            "预热：在加载界面一次性 Get/Release 到目标容量，避免运行期扩容"],
           POOL_CODE, effort="中", impact="高"),
    ],
    "gc_collect_stall": [
        _a("reduce-gen2", "减少晋升到 Gen2 的对象",
           "Full GC 停顿与存活对象数量成正比；长寿大对象会把停顿从 1ms 拉到 10ms 以上。",
           ["大数组/大字典改为复用缓冲区，懒加载时一次性分配",
            "避免在 Update 里 new 大数组（超过 85KB 直接进 LOH）",
            "用 Resources.UnloadUnusedAssets 分帧调用，别在战斗中途调用",
            "打开 incremental GC（Project Settings > Player > Use Incremental GC）把长停顿切成多帧"],
           effort="中", impact="高"),
    ],
    "gpu_bound": [
        _a("reduce-fillrate", "降低像素与顶点成本",
           "GPU 耗时占满帧预算时，降低主线程逻辑不会有任何收益。",
           ["降低分辨率/开动态分辨率（URP: Dynamic Resolution）",
            "关掉不必要的后处理（Bloom/DOF/MSAA），移动端优先 MSAA 而非后处理抗锯齿",
            "检查 overdraw：Scene View > Overdraw 模式，UI 与粒子最常超标",
            "纹理压缩（ASTC/ETC2）、mipmap 开启、关闭 Read/Write"],
           effort="中", impact="高"),
        _a("lod-cull", "LOD + 视锥/遮挡剔除",
           "远处物体的顶点与阴影成本几乎不可见却全额支付。",
           ["配 LOD Group，远距离砍到低模或直接剔除",
            "开 Occlusion Culling 烘焙（静态场景收益明显）",
            "阴影：降低 Shadow Distance / 关掉远处物体的 Cast Shadow",
            "Skinned Mesh 用 GPU Skinning，减少 CPU 提交"],
           effort="中", impact="高"),
    ],
    "cpu_bound": [
        _a("profile-main-thread", "用 ProfilerMarker 切分主线程",
           "主线程满说明是逻辑/提交/等待，需要先定位到具体系统再动手。",
           ["在可疑系统首尾加 ProfilerMarker.Begin/End，Hierarchy 视图里就能看到占比",
            "看 Gfx.WaitForPresent / WaitForRenderThread：说明在等 GPU，实际是 GPU 瓶颈",
            "把每帧 >2ms 的模块列出来，按收益排序逐个改"],
           BATCH_CODE, effort="低", impact="高"),
    ],
    "drawcall_pressure": [
        _a("batching", "合批：静态/动态/GPU Instancing/SRP Batcher",
           "DrawCall 峰值通常来自批次被打断（材质不同、使用不同 Shader 变体、渲染顺序交错）。",
           ["相同材质的重复物体开 GPU Instancing，或 DrawMeshInstanced 一次提交",
            "静态场景勾 Static 让静态合批生效；注意合批后的顶点数上限",
            "图集化 UI 与场景小物件，减少材质切换",
            "Frame Debugger 里看 'Why this draw call can't be batched'，按提示消除打断原因"],
           BATCH_CODE, effort="中", impact="高"),
        _a("culling-budget", "按预算剔减可见对象",
           "把不可见/不重要的东西画出来是最便宜的优化。",
           ["远处小物件用 Impostor 或直接关掉",
            "UI 界面整屏隐藏时 SetActive(false)，不要靠 alpha=0（仍会绘制）",
            "粒子系统关掉 PlayOnAwake 与不可见的发射器"],
           effort="低", impact="中"),
    ],
    "setpass_churn": [
        _a("material-atlas", "减少材质/Shader 变体切换",
           "SetPass 次数直接决定提交开销；每次切换都要重设整条渲染状态。",
           ["合并材质、用图集 + 顶点色代替多材质",
            "开启 SRP Batcher（URP）并确保材质来自同一 Shader 变体",
            "透明物体按 Renderer.sortingOrder 集中排序，减少穿插",
            "避免运行时逐物体修改 material（会产生材质实例，破坏合批）"],
           effort="中", impact="高"),
    ],
    "physics_spike": [
        _a("physics-budget", "收敛物理开销",
           "物理尖峰通常来自瞬时大量刚体/查询，或 FixedUpdate 频率过高。",
           ["降低 Fixed Timestep 到 1/30，或改为手动 Simulate 按需推进",
            "关闭 autoSyncTransforms，用 Layer Collision Matrix 砍碰撞对",
            "射线/重叠查询限定 LayerMask 与最大距离，使用 NonAlloc 版本",
            "碰撞体用原始形状（Box/Sphere/Capsule）替代 MeshCollider"],
           PHYSICS_CODE, effort="中", impact="中"),
    ],
    "ui_rebuild_spike": [
        _a("canvas-split", "拆分 Canvas，隔离重建",
           "一个 Canvas 内任一元素变脏都会触发整块网格重建，成本与 Canvas 内元素数成正比。",
           ["频繁变化的元素（血条、跳字、准星）单独一个 Canvas",
            "静止 UI 与动态 UI 分层，避免互相牵连",
            "避免 LayoutGroup / ContentSizeFitter 在每帧变化的内容上",
            "值没变就别赋值，用阈值判断后再写"],
           UI_CODE, effort="低", impact="高"),
    ],
    "script_hotspot": [
        _a("tick-budget", "削减每帧脚本开销",
           "MonoBehaviour 的 Update 调用本身就有跨界成本，数量一多会显著抬升主线程。",
           ["删掉空 Update/Start；用统一 TickManager 驱动注册制",
            "缓存 GetComponent/Find 结果，用 TryGetComponent 避免装箱",
            "把 10Hz 就够的逻辑降到每 5 帧执行一次",
            "热路径数据结构改 SoA（结构体数组）减少缓存未命中"],
           SCRIPT_CODE, effort="中", impact="高"),
    ],
    "scene_load_hitch": [
        _a("async-load", "异步加载 + 分帧实例化",
           "加载期的尖峰来自同步 IO、Shader 编译与一帧内完成全部 Instantiate。",
           ["用 Addressables/AssetBundle 异步加载，加载界面吃掉等待时间",
            "对象生成按时间预算切片（每帧 ≤4ms）",
            "加载前预热 Shader（ShaderVariantCollection.WarmUp 或预编译管线）",
            "加载中屏蔽战斗输入，避免加载与玩法耦合"],
           ASYNC_LOAD_CODE, effort="高", impact="高"),
    ],
    "frame_pacing_jitter": [
        _a("frame-pacing", "统一帧率策略，摊平每帧工作量",
           "平均帧率达标但间隔不均是典型'体感差于数据'的情况。",
           ["明确 vSyncCount 与 targetFrameRate 的组合（移动端通常 vSync=0 + 显式 targetFrameRate）",
            "把周期性重活（AI 重算、寻路、存档序列化）切片或挪到加载期",
            "避免在单帧内处理大量事件回调，用队列摊到多帧"],
           PACING_CODE, effort="低", impact="中"),
    ],
    "memory_growth": [
        _a("find-leak", "定位持续增长的分配源",
           "托管内存单调增长最终会以 Full GC 的形式变成周期性大卡顿。",
           ["Memory Profiler 抓两次快照做 diff，按类型看增长最多的对象",
            "检查事件订阅未反注册（委托持有引用）、静态集合只增不减、缓存无上限",
            "用 WeakReference 或显式 Dispose 管理生命周期",
            "打开 Incremental GC，把不可避免的回收切成小步"],
           effort="高", impact="高"),
    ],
    "net_latency": [
        _a("net-buffer", "自适应插值缓冲 + 客户端预测",
           "延迟尖峰无法消除，只能让玩家感知不到。",
           ["缓冲区长度按 EWMA 的 RTT 动态调整，而不是写死 100ms",
            "关键操作客户端先行预测，服务器确认后回滚校正",
            "把网络采样与卡顿时间轴对齐，区分'真掉帧'与'网络导致的卡顿感'"],
           NET_CODE, effort="高", impact="中"),
    ],
    "net_jitter": [
        _a("net-jitter", "对抖动做平滑与限速",
           "抖动比高延迟更伤手感：同样的平均 RTT，抖动大的体验明显更差。",
           ["对位置同步做插值平滑，避免瞬移",
            "限制单帧处理的消息数量，超额延后到下一帧",
            "对大包做分片与压缩，减少突发流量"],
           NET_CODE, effort="中", impact="中"),
    ],
    "net_loss": [
        _a("net-loss", "丢包重传与状态重建",
           "丢包会造成状态不一致与重复请求，表现为'打了没反应'。",
           ["关键消息走可靠有序通道，状态类消息可容忍丢弃并以全量快照纠正",
            "给重传设置指数退避，避免丢包时的请求风暴",
            "断线重连后强制一次全量状态同步"],
           NET_CODE, effort="中", impact="中"),
    ],
    "sustained_low_fps": [
        _a("locate-dominant", "先定主因再动手",
           "持续低帧说明某个系统长期吃满预算，盲目优化收益很低。",
           ["看报告里的归因饼图：GPU / CPU / 逻辑 谁的占比最高",
            "对该时段用 Unity Profiler 抓 10 秒深度采样（注意真机要连 Profiler）",
            "优先降分辨率或降画质验证是否 GPU 瓶颈（30 秒即可证伪）"],
           effort="低", impact="高"),
    ],
    "unattributed_hitches": [
        _a("deep-capture", "补齐采样盲区",
           "已采集的指标无法解释这些卡顿，继续猜没有意义，需要更细的观测手段。",
           ["真机连 Unity Profiler（Development Build + Autoconnect Profiler）抓该时间点的深度采样",
            "加 ProfilerMarker 覆盖可疑系统，用 marker 定位到函数级",
            "检查 Shader 首次使用时的编译停顿（Warmup 变体集合）",
            "检查设备是否热降频（对比采集前后 30 秒的平均帧耗时）",
            "排查同步文件 IO / 日志刷盘 / 第三方 SDK 回调"],
           effort="中", impact="高"),
    ],
}

# 类别兜底：规则没有专门条目时按类别给通用建议
CATEGORY_FALLBACK = {
    "rendering": ["rendering-generic"],
    "cpu": ["cpu-bound"],
    "memory": ["find-leak"],
    "network": ["net-buffer"],
    "loading": ["async-load"],
    "pacing": ["frame-pacing"],
    "ui": ["canvas-split"],
    "summary": ["locate-dominant"],
    "unknown": ["deep-capture"],
}

GENERIC = {
    "rendering-generic": _a(
        "rendering-generic", "渲染负载排查顺序",
        "渲染问题先用 30 秒级实验证伪，再决定投入方向。",
        ["先降分辨率看帧率是否回升：是则像素/带宽瓶颈",
         "再关后处理看是否回升：否则看 DrawCall 与顶点数",
         "打开 Frame Debugger 按 DrawCall 顺序逐个看"],
        effort="低", impact="中"),
}


def for_finding(rule: str, category: str) -> list[dict]:
    items = KNOWN.get(rule)
    if not items:
        keys = CATEGORY_FALLBACK.get(category, [])
        items = [GENERIC[k] for k in keys if k in GENERIC]
    return [a.to_dict() for a in items]


def catalog() -> dict[str, list[dict]]:
    """完整建议库，供 README / 面板的"建议清单"页使用。"""
    return {rule: [a.to_dict() for a in items] for rule, items in KNOWN.items()}
