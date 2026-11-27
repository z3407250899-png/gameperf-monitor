using System;
using System.Text;
using Unity.Profiling;
using UnityEngine.Profiling;

namespace GamePerf
{
    /// <summary>
    /// ProfilerRecorder 封装 + 可用性探测。
    ///
    /// 探测策略：会话开始时对每个指标尝试 StartNew，用 <c>recorder.Valid</c> 判定可用性；
    /// 不可用的指标不置掩码位，于是既不写进 session.counters 也不写进 frame 行。
    /// 采样阶段只读 <c>LastValue</c>（从 native 采样缓冲读 long，不产生托管分配），
    /// 每帧不调用 Valid / 不做名称查找。
    ///
    /// 注意：ProfilerRecorder 在非开发构建上可能整体不可用，此时 counters 只剩 ft——
    /// 这是设计行为（宁缺勿假），README 里写明了抓包请用 Development Build。
    /// </summary>
    public sealed class ProfilerCounterSet : IDisposable
    {
        const double NsToMs = 1e-6;

        struct CounterProbe
        {
            public readonly ProfilerCategory Category;
            public readonly string Name;

            public CounterProbe(ProfilerCategory category, string name)
            {
                Category = category;
                Name = name;
            }
        }

        // gpu：规格允许二选一，这里按顺序探测第一个可用的。
        static readonly CounterProbe[] GpuProbes =
        {
            new CounterProbe(ProfilerCategory.Internal, "Gfx.PresentFrame"),
            new CounterProbe(ProfilerCategory.Render, "GPU Frame Time"),
            new CounterProbe(ProfilerCategory.Internal, "Gfx.WaitForPresent")
        };

        // script：规格要求“BehaviourUpdate 等合计”，所以两个探测器都可能同时生效。
        static readonly CounterProbe[] ScriptProbes =
        {
            new CounterProbe(ProfilerCategory.Scripts, "BehaviourUpdate"),
            new CounterProbe(ProfilerCategory.Scripts, "Update.ScriptRunBehaviourUpdate")
        };

        static readonly CounterProbe ScriptLateProbe =
            new CounterProbe(ProfilerCategory.Scripts, "LateUpdate.ScriptRunBehaviourLateUpdate");

        ProfilerRecorder _cpuMain;
        ProfilerRecorder _gpu;
        ProfilerRecorder _gcBytes;
        ProfilerRecorder _gcMs;
        ProfilerRecorder _drawCalls;
        ProfilerRecorder _triangles;
        ProfilerRecorder _setPass;
        ProfilerRecorder _physics;
        ProfilerRecorder _ui;
        ProfilerRecorder _script;
        ProfilerRecorder _scriptLate;
        ProfilerRecorder _animation;

        bool _hasScript;
        bool _hasScriptLate;

        /// <summary>本次会话实际可采集的帧字段（FrameTime 恒定存在）。</summary>
        public PerfField Available { get; private set; }

        /// <summary>人类可读的可用指标清单，仅给编辑器窗口用。</summary>
        public string Summary { get; private set; }

        public static ProfilerCounterSet Create()
        {
            ProfilerCounterSet set = new ProfilerCounterSet();

            if (TryStart(new CounterProbe(ProfilerCategory.Internal, "Main Thread"), ref set._cpuMain))
            {
                set.Available |= PerfField.CpuMain;
            }

            if (TryStartAny(GpuProbes, ref set._gpu))
            {
                set.Available |= PerfField.Gpu;
            }

            if (TryStart(new CounterProbe(ProfilerCategory.Internal, "GC Allocated In Frame"), ref set._gcBytes))
            {
                set.Available |= PerfField.GcBytes;
            }

            if (TryStart(new CounterProbe(ProfilerCategory.Internal, "GC.Collect"), ref set._gcMs))
            {
                set.Available |= PerfField.GcMs;
            }

            if (TryStart(new CounterProbe(ProfilerCategory.Render, "Draw Calls Count"), ref set._drawCalls))
            {
                set.Available |= PerfField.DrawCalls;
            }

            if (TryStart(new CounterProbe(ProfilerCategory.Render, "Triangles Count"), ref set._triangles))
            {
                set.Available |= PerfField.Triangles;
            }

            if (TryStart(new CounterProbe(ProfilerCategory.Render, "SetPass Calls Count"), ref set._setPass))
            {
                set.Available |= PerfField.SetPass;
            }

            if (TryStart(new CounterProbe(ProfilerCategory.Physics, "Physics.Processing"), ref set._physics))
            {
                set.Available |= PerfField.PhysMs;
            }

            if (TryStart(new CounterProbe(ProfilerCategory.UI, "UI.Render"), ref set._ui))
            {
                set.Available |= PerfField.UiMs;
            }

            set._hasScript = TryStartAny(ScriptProbes, ref set._script);
            set._hasScriptLate = TryStart(ScriptLateProbe, ref set._scriptLate);
            if (set._hasScript || set._hasScriptLate)
            {
                set.Available |= PerfField.ScriptMs;
            }

            if (TryStart(new CounterProbe(ProfilerCategory.Animation, "Animation.Update"), ref set._animation))
            {
                set.Available |= PerfField.AnimMs;
            }

            // mem 走 Profiler.GetTotalAllocatedMemoryLong（规格第 3 节指定来源）。
            // 非开发构建里该值可能恒为 0，用 0 做可用性判据后省略，避免报出一个假的 0 字节堆。
            if (Profiler.GetTotalAllocatedMemoryLong() > 0L)
            {
                set.Available |= PerfField.MemBytes;
            }

            set.Available |= PerfField.FrameTime;
            set.Summary = BuildSummary(set.Available);
            return set;
        }

        /// <summary>
        /// 每帧采样。只读掩码位 + 读 LastValue，全程无托管分配、无装箱。
        /// </summary>
        public void Sample(ref PerfSample sample)
        {
            PerfField available = Available;

            if ((available & PerfField.CpuMain) != 0)
            {
                sample.CpuMainMs = (float)(_cpuMain.LastValue * NsToMs);
            }

            if ((available & PerfField.Gpu) != 0)
            {
                sample.GpuMs = (float)(_gpu.LastValue * NsToMs);
            }

            if ((available & PerfField.GcBytes) != 0)
            {
                sample.GcBytes = _gcBytes.LastValue;
            }

            if ((available & PerfField.GcMs) != 0)
            {
                sample.GcMs = (float)(_gcMs.LastValue * NsToMs);
            }

            if ((available & PerfField.DrawCalls) != 0)
            {
                sample.DrawCalls = (int)_drawCalls.LastValue;
            }

            if ((available & PerfField.Triangles) != 0)
            {
                sample.Triangles = (int)_triangles.LastValue;
            }

            if ((available & PerfField.SetPass) != 0)
            {
                sample.SetPassCalls = (int)_setPass.LastValue;
            }

            if ((available & PerfField.PhysMs) != 0)
            {
                sample.PhysMs = (float)(_physics.LastValue * NsToMs);
            }

            if ((available & PerfField.UiMs) != 0)
            {
                sample.UiMs = (float)(_ui.LastValue * NsToMs);
            }

            if ((available & PerfField.ScriptMs) != 0)
            {
                long ns = 0L;
                if (_hasScript)
                {
                    ns += _script.LastValue;
                }

                if (_hasScriptLate)
                {
                    ns += _scriptLate.LastValue;
                }

                sample.ScriptMs = (float)(ns * NsToMs);
            }

            if ((available & PerfField.AnimMs) != 0)
            {
                sample.AnimMs = (float)(_animation.LastValue * NsToMs);
            }

            if ((available & PerfField.MemBytes) != 0)
            {
                sample.MemBytes = Profiler.GetTotalAllocatedMemoryLong();
            }
        }

        static bool TryStartAny(CounterProbe[] probes, ref ProfilerRecorder recorder)
        {
            for (int i = 0; i < probes.Length; i++)
            {
                if (TryStart(probes[i], ref recorder))
                {
                    return true;
                }
            }

            return false;
        }

        static bool TryStart(CounterProbe probe, ref ProfilerRecorder recorder)
        {
            try
            {
                recorder = ProfilerRecorder.StartNew(probe.Category, probe.Name, 1);
                return recorder.Valid;
            }
            catch (Exception)
            {
                // 平台不支持该 category / marker 时 StartNew 可能抛异常，按“不可用”处理。
                recorder = default(ProfilerRecorder);
                return false;
            }
        }

        static string BuildSummary(PerfField fields)
        {
            StringBuilder sb = new StringBuilder(96);
            if ((fields & PerfField.CpuMain) != 0) sb.Append("cpu_main ");
            if ((fields & PerfField.Gpu) != 0) sb.Append("gpu ");
            if ((fields & PerfField.GcBytes) != 0) sb.Append("gc ");
            if ((fields & PerfField.GcMs) != 0) sb.Append("gc_ms ");
            if ((fields & PerfField.DrawCalls) != 0) sb.Append("dc ");
            if ((fields & PerfField.Triangles) != 0) sb.Append("tris ");
            if ((fields & PerfField.SetPass) != 0) sb.Append("setpass ");
            if ((fields & PerfField.PhysMs) != 0) sb.Append("phys ");
            if ((fields & PerfField.UiMs) != 0) sb.Append("ui ");
            if ((fields & PerfField.ScriptMs) != 0) sb.Append("script ");
            if ((fields & PerfField.AnimMs) != 0) sb.Append("anim ");
            if ((fields & PerfField.MemBytes) != 0) sb.Append("mem ");
            return sb.ToString().Trim();
        }

        public void Dispose()
        {
            DisposeRecorder(ref _cpuMain);
            DisposeRecorder(ref _gpu);
            DisposeRecorder(ref _gcBytes);
            DisposeRecorder(ref _gcMs);
            DisposeRecorder(ref _drawCalls);
            DisposeRecorder(ref _triangles);
            DisposeRecorder(ref _setPass);
            DisposeRecorder(ref _physics);
            DisposeRecorder(ref _ui);
            DisposeRecorder(ref _script);
            DisposeRecorder(ref _scriptLate);
            DisposeRecorder(ref _animation);
            Available = PerfField.None;
        }

        static void DisposeRecorder(ref ProfilerRecorder recorder)
        {
            if (recorder.Valid)
            {
                recorder.Dispose();
            }

            recorder = default(ProfilerRecorder);
        }
    }
}
