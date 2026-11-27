using System;

namespace GamePerf
{
    /// <summary>
    /// 帧指标位掩码。会话开始时由 <see cref="ProfilerCounterSet"/> 探测一次并冻结，
    /// 同一个掩码同时决定 session.counters 数组和 frame 行写哪些字段——
    /// 不可用的指标既不进 counters，也不出现在 frame 行（缺测=省略，绝不填 0）。
    /// </summary>
    [Flags]
    public enum PerfField
    {
        None = 0,
        FrameTime = 1 << 0,
        CpuMain = 1 << 1,
        Gpu = 1 << 2,
        GcBytes = 1 << 3,
        GcMs = 1 << 4,
        DrawCalls = 1 << 5,
        Triangles = 1 << 6,
        SetPass = 1 << 7,
        PhysMs = 1 << 8,
        UiMs = 1 << 9,
        ScriptMs = 1 << 10,
        AnimMs = 1 << 11,
        MemBytes = 1 << 12
    }

    /// <summary>event 行的 kind 取值（docs/CAPTURE_FORMAT.md 第 4 节）。</summary>
    public static class EventKinds
    {
        public const string SceneLoad = "scene_load";
        public const string Marker = "marker";
        public const string MarkerEnd = "marker_end";
        public const string AppPause = "app_pause";
        public const string AppResume = "app_resume";
        public const string QualityChange = "quality_change";
        public const string Note = "note";
    }

    /// <summary>
    /// 一帧的采样结果。纯结构体、无引用计数、无字符串拼接：
    /// 作为字段被复用（<c>_sample</c>），每帧只做值写入，因此不产生托管分配。
    /// </summary>
    public struct PerfSample
    {
        /// <summary>帧序号，从 0 单调递增。</summary>
        public int Index;
        /// <summary>秒。Time.realtimeSinceStartupAsDouble 的绝对值（会话内单调）。</summary>
        public double Time;
        /// <summary>ms。帧耗时：相邻 t 增量，首帧用 unscaledDeltaTime。</summary>
        public float FrameMs;
        public float CpuMainMs;
        public float GpuMs;
        public long GcBytes;
        public float GcMs;
        public int DrawCalls;
        public int Triangles;
        public int SetPassCalls;
        public float PhysMs;
        public float UiMs;
        public float ScriptMs;
        public float AnimMs;
        public long MemBytes;
        /// <summary>true 时本帧写 scene 字段（仅场景名变化后的第一帧）。</summary>
        public bool HasScene;
        /// <summary>当前场景名缓存；只在 sceneLoaded 时更新，避免每帧访问 Scene.name。</summary>
        public string SceneName;
    }

    /// <summary>编辑器窗口用的会话均值快照。</summary>
    public struct PerfStatsSnapshot
    {
        public long Frames;
        public double SessionSeconds;
        public double AverageFrameMs;
        public double MaxFrameMs;
        public double AverageCpuMainMs;
        public double AverageGpuMs;
        public double AverageGcBytes;
    }
}
