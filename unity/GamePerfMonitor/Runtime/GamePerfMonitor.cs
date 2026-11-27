using System;
using System.Globalization;
using System.IO;
using UnityEngine;
using UnityEngine.Events;
using UnityEngine.SceneManagement;

namespace GamePerf
{
    /// <summary>
    /// 采集器入口。编辑器与真机共用这一份 Runtime 代码，唯一差异是默认输出目录
    /// （编辑器：工程根 captures/；真机：Application.persistentDataPath/captures）。
    ///
    /// 每帧零托管分配的手段（对应验收标准第 6 条）：
    /// 1. Update 里不做任何字符串格式化：行内容由 CaptureWriter 用复用的 StringBuilder +
    ///    手写数字格式化拼装，数字不经过 ToString/string.Format（那会分配 string 并可能装箱）。
    /// 2. 场景名只在 SceneManager.sceneLoaded 时取一次并缓存成字段，
    ///    Update 里不调用 Scene.name（避免每帧 native→string 绑定分配）。
    /// 3. 行整行拷进预分配字符环形缓冲，主线程只入队；UTF-8 编码/落盘在后台线程。
    /// 4. 场景事件委托缓存在字段里（不在热路径上 new 委托/闭包）；不使用 LINQ、不使用 foreach over 接口。
    /// 5. 统计量累加进 double 字段；采样结构体 _sample 复用。
    /// 6. 网络探针默认关闭——UnityWebRequest 每周期会分配，这类分配由 gc 计数器如实反映。
    /// </summary>
    [DisallowMultipleComponent]
    [AddComponentMenu("GamePerf/Game Perf Monitor")]
    public sealed class GamePerfMonitor : MonoBehaviour
    {
        public static GamePerfMonitor Instance { get; private set; }

        [Header("采集")]
        [Tooltip("Start() 里自动开始采集")]
        public bool captureOnStart = true;

        [Tooltip("在编辑器 Play 模式下也采集")]
        public bool captureInEditor = true;

        [Tooltip("跨场景保留采集器")]
        public bool dontDestroyOnLoad = true;

        [Tooltip("0 = 用 Application.targetFrameRate，仍为 -1/0 时按 60")]
        public int targetFps = 0;

        [Tooltip("空 = 默认目录（编辑器：工程根 captures/；真机：persistentDataPath/captures）")]
        public string outputDirectory = "";

        [Tooltip("写进 session 行的 notes")]
        public string notes = "";

        [Tooltip("失焦时结束会话（并 flush+关闭文件）")]
        public bool stopOnFocusLost = true;

        [Tooltip("切后台/失焦结束后，回到前台自动开新会话")]
        public bool restartAfterPause = true;

        [Header("网络")]
        [Tooltip("默认关闭：UnityWebRequest 探针每周期都会分配托管内存")]
        public bool enableNetworkProbe = false;

        public string networkProbeUrl = "https://www.gstatic.com/generate_204";
        public float networkProbeIntervalSeconds = 0.25f;

        CaptureWriter _writer;
        ProfilerCounterSet _counters;
        PerfSample _sample;
        INetworkProbe _probe;
        NetSample _netSample;
        UnityAction<Scene, LoadSceneMode> _onSceneLoaded;
        UnityAction<Scene> _onSceneUnloaded;

        string _currentScene = "";
        string _lastPath = "";
        bool _sceneDirty;
        bool _running;
        bool _started;
        bool _explicitlyStopped;
        bool _resumeAfterPause;
        int _frameIndex;
        bool _hasLastTime;
        double _lastTime;
        double _sessionStartTime;
        double _sceneLoadStart = -1.0;

        long _statsFrames;
        long _statsCpuFrames;
        long _statsGpuFrames;
        long _statsGcFrames;
        double _statsSumFrameMs;
        double _statsMaxFrameMs;
        double _statsSumCpuMs;
        double _statsSumGpuMs;
        double _statsSumGcBytes;
        PerfStatsSnapshot _lastStats;

        public bool IsCapturing { get { return _running; } }

        public string CurrentCapturePath { get { return _writer != null ? _writer.FilePath : _lastPath; } }

        public PerfField CapturedFields { get { return _counters != null ? _counters.Available : PerfField.None; } }

        public INetworkProbe NetworkProbe { get { return _probe; } }

        /// <summary>没有实例时创建一个常驻对象（drop-in 用）。</summary>
        public static GamePerfMonitor EnsureInstance()
        {
            if (Instance != null)
            {
                return Instance;
            }

            GameObject host = new GameObject("GamePerfMonitor");
            return host.AddComponent<GamePerfMonitor>();
        }

        /// <summary>默认输出目录：编辑器 = 工程根 captures/，真机 = persistentDataPath/captures。</summary>
        public static string DefaultOutputDirectory()
        {
#if UNITY_EDITOR
            string projectRoot = Path.GetDirectoryName(Application.dataPath);
            return Path.Combine(projectRoot, "captures");
#else
            return Path.Combine(Application.persistentDataPath, "captures");
#endif
        }

        void Awake()
        {
            if (Instance != null && Instance != this)
            {
                Destroy(this);
                return;
            }

            Instance = this;
            if (dontDestroyOnLoad && transform.parent == null)
            {
                DontDestroyOnLoad(gameObject);
            }
        }

        void Start()
        {
            _started = true;
            if (captureOnStart)
            {
                StartCapture();
            }
        }

        void OnEnable()
        {
            // 首次 OnEnable 早于 Start，_started 为 false，因此不会重复开会话。
            if (_started && captureOnStart && !_explicitlyStopped && !_running)
            {
                StartCapture();
            }
        }

        void OnDisable()
        {
            StopCaptureInternal();
        }

        void OnDestroy()
        {
            StopCaptureInternal();
            if (Instance == this)
            {
                Instance = null;
            }
        }

        void OnApplicationQuit()
        {
            StopCaptureInternal();
        }

        void OnApplicationPause(bool pauseStatus)
        {
            if (pauseStatus)
            {
                // 真机上 OnApplicationFocus(false) 往往先于 OnApplicationPause(true) 到达，
                // 此时会话已被关掉（_running 为 false）；不要用这里的结果覆盖已置起的恢复标记。
                if (!_resumeAfterPause)
                {
                    _resumeAfterPause = _running && restartAfterPause && !_explicitlyStopped;
                }

                WriteRuntimeEvent(EventKinds.AppPause, null, double.NaN, Now());
                StopCaptureInternal();
                return;
            }

            if (_resumeAfterPause && !_explicitlyStopped)
            {
                _resumeAfterPause = false;
                StartCapture();
                WriteRuntimeEvent(EventKinds.AppResume, null, double.NaN, Now());
            }
        }

        void OnApplicationFocus(bool hasFocus)
        {
            if (hasFocus)
            {
                if (_resumeAfterPause && !_explicitlyStopped)
                {
                    _resumeAfterPause = false;
                    StartCapture();
                }

                return;
            }

            if (!_running || !stopOnFocusLost)
            {
                return;
            }

            _resumeAfterPause = restartAfterPause && !_explicitlyStopped;
            // 失焦同样造成一段帧间隔，按 app_pause 记录，分析器可以按“暂停空档”处理。
            WriteRuntimeEvent(EventKinds.AppPause, null, double.NaN, Now());
            StopCaptureInternal();
        }

        public void StartCapture()
        {
            if (_running)
            {
                return;
            }

#if UNITY_EDITOR
            if (!captureInEditor)
            {
                return;
            }
#endif

            ProfilerCounterSet counters;
            try
            {
                counters = ProfilerCounterSet.Create();
            }
            catch (Exception e)
            {
                Debug.LogError("[GamePerf] ProfilerRecorder 初始化失败: " + e);
                return;
            }

            CaptureWriter writer;
            try
            {
                writer = new CaptureWriter(ResolveOutputDirectory(), Application.productName);
                _lastPath = writer.FilePath;
            }
            catch (Exception e)
            {
                counters.Dispose();
                Debug.LogError("[GamePerf] 无法创建采集文件: " + e);
                return;
            }

            _currentScene = SafeActiveSceneName();
            _counters = counters;
            _writer = writer;

            writer.WriteSession(BuildSessionInfo(counters.Available));

            _frameIndex = 0;
            _hasLastTime = false;
            _lastTime = Now();
            _sessionStartTime = _lastTime;
            _sceneDirty = true;
            _sceneLoadStart = -1.0;
            _netSample = default(NetSample);
            _explicitlyStopped = false;
            _resumeAfterPause = false;
            ResetStats();

            SubscribeSceneEvents();
            _running = true;
            AttachProbe();
        }

        public void StopCapture()
        {
            _explicitlyStopped = true;
            _resumeAfterPause = false;
            StopCaptureInternal();
        }

        /// <summary>替换网络探针（传 null 关闭 net 行）。会话进行中替换会重新 Attach。</summary>
        public void SetNetworkProbe(INetworkProbe probe)
        {
            if (_running)
            {
                DetachProbe();
            }

            _probe = probe;
            enableNetworkProbe = probe != null;

            if (_running && _probe != null)
            {
                _probe.Attach(this);
            }
        }

        public PerfStatsSnapshot GetStats()
        {
            return _running ? BuildStats() : _lastStats;
        }

        // ------------------------------------------------------------------
        // 采样循环
        // ------------------------------------------------------------------

        void Update()
        {
            CaptureWriter writer = _writer;
            if (!_running || writer == null)
            {
                return;
            }

            double now = Now();
            float frameMs;
            if (!_hasLastTime)
            {
                // 首帧没有前一帧 t，用 unscaledDeltaTime（规格第 3 节）。
                frameMs = Time.unscaledDeltaTime * 1000f;
                _hasLastTime = true;
            }
            else
            {
                frameMs = (float)((now - _lastTime) * 1000.0);
            }

            _lastTime = now;

            if (!(frameMs > 0f) || frameMs > 5000f)
            {
                // 规格第 6.7 节：分析器会丢弃 ft<=0 或 >5000 的帧，这里直接不写，
                // 保持 counters 与 frame 行字段一致，也避免写出一条注定被丢的记录。
                return;
            }

            _sample.Index = _frameIndex;
            _sample.Time = now;
            _sample.FrameMs = frameMs;

            ProfilerCounterSet counters = _counters;
            if (counters != null)
            {
                counters.Sample(ref _sample);
            }

            _sample.HasScene = _sceneDirty;
            _sample.SceneName = _currentScene;
            _sceneDirty = false;

            writer.WriteFrame(_sample);

            _frameIndex++;
            AccumulateStats(frameMs);

            INetworkProbe probe = _probe;
            if (probe != null && probe.TryConsume(out _netSample))
            {
                writer.WriteNet(_netSample, now);
            }
        }

        void AccumulateStats(float frameMs)
        {
            _statsFrames++;
            _statsSumFrameMs += frameMs;
            if (frameMs > _statsMaxFrameMs)
            {
                _statsMaxFrameMs = frameMs;
            }

            ProfilerCounterSet counters = _counters;
            PerfField fields = counters != null ? counters.Available : PerfField.None;
            if ((fields & PerfField.CpuMain) != 0)
            {
                _statsSumCpuMs += _sample.CpuMainMs;
                _statsCpuFrames++;
            }

            if ((fields & PerfField.Gpu) != 0)
            {
                _statsSumGpuMs += _sample.GpuMs;
                _statsGpuFrames++;
            }

            if ((fields & PerfField.GcBytes) != 0)
            {
                _statsSumGcBytes += _sample.GcBytes;
                _statsGcFrames++;
            }
        }

        void ResetStats()
        {
            _statsFrames = 0;
            _statsCpuFrames = 0;
            _statsGpuFrames = 0;
            _statsGcFrames = 0;
            _statsSumFrameMs = 0.0;
            _statsMaxFrameMs = 0.0;
            _statsSumCpuMs = 0.0;
            _statsSumGpuMs = 0.0;
            _statsSumGcBytes = 0.0;
        }

        PerfStatsSnapshot BuildStats()
        {
            PerfStatsSnapshot snapshot = new PerfStatsSnapshot();
            snapshot.Frames = _statsFrames;
            snapshot.SessionSeconds = Now() - _sessionStartTime;
            if (_statsFrames > 0)
            {
                snapshot.AverageFrameMs = _statsSumFrameMs / _statsFrames;
                snapshot.MaxFrameMs = _statsMaxFrameMs;
            }

            if (_statsCpuFrames > 0)
            {
                snapshot.AverageCpuMainMs = _statsSumCpuMs / _statsCpuFrames;
            }

            if (_statsGpuFrames > 0)
            {
                snapshot.AverageGpuMs = _statsSumGpuMs / _statsGpuFrames;
            }

            if (_statsGcFrames > 0)
            {
                snapshot.AverageGcBytes = _statsSumGcBytes / _statsGcFrames;
            }

            return snapshot;
        }

        /// <summary>
        /// 唯一的结束路径：写尾巴事件（调用方负责）→ 排空缓冲 → flush+fsync → 关文件 → 释放 recorder。
        /// 幂等：任意生命周期回调重复调用都安全。
        /// </summary>
        void StopCaptureInternal()
        {
            if (!_running && _writer == null && _counters == null)
            {
                return;
            }

            UnsubscribeSceneEvents();
            DetachProbe();

            CaptureWriter writer = _writer;
            _writer = null;
            if (writer != null)
            {
                long dropped = writer.DroppedLines;
                if (dropped > 0)
                {
                    writer.WriteEvent(
                        EventKinds.Note,
                        "writer dropped " + dropped.ToString(CultureInfo.InvariantCulture) + " line(s): ring buffer full",
                        Now(),
                        double.NaN);
                }

                _lastPath = writer.FilePath;
                writer.Close();
                if (!string.IsNullOrEmpty(writer.LastError))
                {
                    Debug.LogError("[GamePerf] 写盘错误: " + writer.LastError);
                }
            }

            ProfilerCounterSet counters = _counters;
            _counters = null;
            if (counters != null)
            {
                counters.Dispose();
            }

            _lastStats = BuildStats();
            _running = false;
        }

        // ------------------------------------------------------------------
        // 场景
        // ------------------------------------------------------------------

        void SubscribeSceneEvents()
        {
            if (_onSceneLoaded == null)
            {
                _onSceneLoaded = OnSceneLoaded;
            }

            if (_onSceneUnloaded == null)
            {
                _onSceneUnloaded = OnSceneUnloaded;
            }

            SceneManager.sceneLoaded -= _onSceneLoaded;
            SceneManager.sceneLoaded += _onSceneLoaded;
            SceneManager.sceneUnloaded -= _onSceneUnloaded;
            SceneManager.sceneUnloaded += _onSceneUnloaded;
        }

        void UnsubscribeSceneEvents()
        {
            if (_onSceneLoaded != null)
            {
                SceneManager.sceneLoaded -= _onSceneLoaded;
            }

            if (_onSceneUnloaded != null)
            {
                SceneManager.sceneUnloaded -= _onSceneUnloaded;
            }
        }

        void OnSceneUnloaded(Scene scene)
        {
            // 起点：旧场景卸载（加载耗时的计时起点，取不到就省略 duration_ms）。
            _sceneLoadStart = Now();
        }

        void OnSceneLoaded(Scene scene, LoadSceneMode mode)
        {
            double now = Now();
            double durationMs = double.NaN;
            if (_sceneLoadStart >= 0.0)
            {
                durationMs = (now - _sceneLoadStart) * 1000.0;
                _sceneLoadStart = -1.0;
            }

            _currentScene = scene.name;
            _sceneDirty = true;

            // 自动 scene_load 事件：加载尖峰因此在报告里有归因，见规格第 4 节。
            WriteRuntimeEvent(EventKinds.SceneLoad, _currentScene, durationMs, now);
        }

        string SafeActiveSceneName()
        {
            Scene active = SceneManager.GetActiveScene();
            string name = active.name;
            return string.IsNullOrEmpty(name) ? "" : name;
        }

        // ------------------------------------------------------------------
        // 事件写入
        // ------------------------------------------------------------------

        internal static void WriteEventStatic(string kind, string name, double durationMs)
        {
            GamePerfMonitor monitor = Instance;
            if (monitor == null || !monitor._running || monitor._writer == null)
            {
                return;
            }

            monitor._writer.WriteEvent(kind, name, Now(), durationMs);
        }

        void WriteRuntimeEvent(string kind, string name, double durationMs, double time)
        {
            CaptureWriter writer = _writer;
            if (writer != null)
            {
                writer.WriteEvent(kind, name, time, durationMs);
            }
        }

        // ------------------------------------------------------------------
        // 会话元数据
        // ------------------------------------------------------------------

        CaptureSessionInfo BuildSessionInfo(PerfField counters)
        {
            CaptureSessionInfo info = new CaptureSessionInfo();
            info.StartedAtUtc = DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ", CultureInfo.InvariantCulture);
            info.TargetFps = ResolveTargetFps();
            info.VSync = QualitySettings.vSyncCount;
            info.AppName = Application.productName;
            info.AppVersion = Application.version;
            info.AppBuild = string.IsNullOrEmpty(Application.buildGUID) ? "dev" : Application.buildGUID;
            info.Scene = _currentScene;
            info.Platform = Application.platform.ToString();
            info.DeviceModel = SystemInfo.deviceModel;
            info.Cpu = SystemInfo.processorType;
            info.Gpu = SystemInfo.graphicsDeviceName;
            info.Os = SystemInfo.operatingSystem;
            info.RamMb = SystemInfo.systemMemorySize;
            info.UnityVersion = Application.unityVersion;
            info.ScriptingBackend = ResolveScriptingBackend();
            info.Counters = counters;
            info.Notes = notes;
            return info;
        }

        int ResolveTargetFps()
        {
            int fps = targetFps > 0 ? targetFps : Application.targetFrameRate;
            return fps > 0 ? fps : 60;
        }

        string ResolveOutputDirectory()
        {
            return string.IsNullOrEmpty(outputDirectory) ? DefaultOutputDirectory() : outputDirectory;
        }

        static string ResolveScriptingBackend()
        {
#if ENABLE_IL2CPP
            return "IL2CPP";
#else
            return "Mono";
#endif
        }

        void AttachProbe()
        {
            if (!enableNetworkProbe)
            {
                return;
            }

            if (_probe == null)
            {
                if (string.IsNullOrEmpty(networkProbeUrl))
                {
                    return;
                }

                _probe = new HttpLatencyProbe(networkProbeUrl, networkProbeIntervalSeconds);
            }

            _probe.Attach(this);
        }

        void DetachProbe()
        {
            if (_probe != null)
            {
                _probe.Detach();
            }
        }

        static double Now()
        {
            return Time.realtimeSinceStartupAsDouble;
        }
    }
}
