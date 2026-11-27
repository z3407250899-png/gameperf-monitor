using System;
using System.Globalization;
using System.IO;
using UnityEditor;
using UnityEngine;

namespace GamePerf
{
    /// <summary>
    /// 编辑器抓取窗口：开始/停止、当前均值概览、采集文件路径、打开所在目录。
    /// 只读 Runtime 的公开 API，不参与采集逻辑，因此不会影响真机路径。
    /// </summary>
    public sealed class GamePerfMonitorWindow : EditorWindow
    {
        Vector2 _scroll;
        string _status = "";

        [MenuItem("Tools/GamePerf Monitor")]
        public static void Open()
        {
            GamePerfMonitorWindow window = GetWindow<GamePerfMonitorWindow>(false, "GamePerf", true);
            window.minSize = new Vector2(380f, 420f);
            window.Show();
        }

        void OnEnable()
        {
            EditorApplication.update += OnEditorUpdate;
        }

        void OnDisable()
        {
            EditorApplication.update -= OnEditorUpdate;
        }

        void OnEditorUpdate()
        {
            if (EditorApplication.isPlaying)
            {
                Repaint();
            }
        }

        void OnGUI()
        {
            _scroll = EditorGUILayout.BeginScrollView(_scroll);

            EditorGUILayout.LabelField("GamePerf Monitor", EditorStyles.boldLabel);
            EditorGUILayout.LabelField("Schema: " + CaptureWriter.SchemaId + "  Tool: " + CaptureWriter.ToolName + " " + CaptureWriter.ToolVersion);

            if (!EditorApplication.isPlaying)
            {
                EditorGUILayout.HelpBox("进入 Play 模式后即可开始采集。编辑器输出目录：工程根 captures/", MessageType.Info);
            }

            GamePerfMonitor monitor = GamePerfMonitor.Instance;
            if (monitor == null)
            {
                EditorGUILayout.HelpBox("当前场景没有 GamePerfMonitor 组件。", MessageType.Warning);
                if (GUILayout.Button("创建采集对象（DontDestroyOnLoad）"))
                {
                    monitor = GamePerfMonitor.EnsureInstance();
                    _status = "已创建 GamePerfMonitor";
                }
            }

            if (monitor != null)
            {
                DrawControls(monitor);
                DrawStats(monitor);
                DrawFiles(monitor);
            }

            EditorGUILayout.EndScrollView();
        }

        void DrawControls(GamePerfMonitor monitor)
        {
            EditorGUILayout.Space();
            EditorGUILayout.LabelField("控制", EditorStyles.boldLabel);

            EditorGUILayout.BeginHorizontal();
            GUI.enabled = !monitor.IsCapturing;
            if (GUILayout.Button("开始采集", GUILayout.Height(28f)))
            {
                monitor.StartCapture();
                _status = monitor.IsCapturing ? "采集已开始" : "未能开始（检查 captureInEditor）";
            }

            GUI.enabled = monitor.IsCapturing;
            if (GUILayout.Button("停止采集", GUILayout.Height(28f)))
            {
                monitor.StopCapture();
                _status = "采集已停止（已 flush 并关闭文件）";
            }

            GUI.enabled = true;
            EditorGUILayout.EndHorizontal();

            monitor.targetFps = EditorGUILayout.IntField("target_fps（0=自动）", monitor.targetFps);
            monitor.notes = EditorGUILayout.TextField("notes", monitor.notes);
            monitor.enableNetworkProbe = EditorGUILayout.Toggle("网络探针（net 行）", monitor.enableNetworkProbe);

            EditorGUILayout.LabelField("状态", monitor.IsCapturing ? "采集中" : "空闲");
            if (!string.IsNullOrEmpty(_status))
            {
                EditorGUILayout.LabelField("提示", _status);
            }
        }

        void DrawStats(GamePerfMonitor monitor)
        {
            EditorGUILayout.Space();
            EditorGUILayout.LabelField("当前均值概览", EditorStyles.boldLabel);

            PerfStatsSnapshot stats = monitor.GetStats();
            EditorGUILayout.LabelField("帧数", stats.Frames.ToString(CultureInfo.InvariantCulture));
            EditorGUILayout.LabelField("时长", stats.SessionSeconds.ToString("F1", CultureInfo.InvariantCulture) + " s");
            EditorGUILayout.LabelField("ft 均值 / 峰值", Fmt(stats.AverageFrameMs) + " / " + Fmt(stats.MaxFrameMs) + " ms");
            EditorGUILayout.LabelField("cpu_main 均值", Fmt(stats.AverageCpuMainMs) + " ms");
            EditorGUILayout.LabelField("gpu 均值", Fmt(stats.AverageGpuMs) + " ms");
            EditorGUILayout.LabelField("gc 均值", stats.AverageGcBytes.ToString("F0", CultureInfo.InvariantCulture) + " B");

            PerfField fields = monitor.CapturedFields;
            EditorGUILayout.LabelField("可用字段", DescribeFields(fields));

            string path = monitor.CurrentCapturePath;
            EditorGUILayout.LabelField("采集文件", EditorStyles.boldLabel);
            EditorGUILayout.LabelField(string.IsNullOrEmpty(path) ? "（尚未开始）" : path, EditorStyles.wordWrappedLabel);

            EditorGUILayout.BeginHorizontal();
            GUI.enabled = !string.IsNullOrEmpty(path);
            if (GUILayout.Button("复制路径"))
            {
                EditorGUIUtility.systemCopyBuffer = path;
            }

            if (GUILayout.Button("打开所在目录"))
            {
                RevealDirectory(string.IsNullOrEmpty(path) ? GamePerfMonitor.DefaultOutputDirectory() : Path.GetDirectoryName(path));
            }

            GUI.enabled = true;
            EditorGUILayout.EndHorizontal();
        }

        void DrawFiles(GamePerfMonitor monitor)
        {
            EditorGUILayout.Space();
            EditorGUILayout.LabelField("最近采集文件", EditorStyles.boldLabel);

            string directory = GamePerfMonitor.DefaultOutputDirectory();
            EditorGUILayout.LabelField("目录", EditorStyles.boldLabel);
            EditorGUILayout.LabelField(directory, EditorStyles.wordWrappedLabel);

            if (!Directory.Exists(directory))
            {
                EditorGUILayout.LabelField("（目录尚不存在）");
                return;
            }

            string[] files;
            try
            {
                files = Directory.GetFiles(directory, "*.jsonl");
            }
            catch (Exception e)
            {
                EditorGUILayout.HelpBox(e.Message, MessageType.Error);
                return;
            }

            Array.Sort(files, StringComparer.Ordinal);
            int shown = 0;
            for (int i = files.Length - 1; i >= 0 && shown < 5; i--, shown++)
            {
                string file = files[i];
                EditorGUILayout.BeginHorizontal();
                EditorGUILayout.LabelField(Path.GetFileName(file), EditorStyles.miniLabel);
                if (GUILayout.Button("复制命令", EditorStyles.miniButton, GUILayout.Width(72f)))
                {
                    EditorGUIUtility.systemCopyBuffer = AnalyzeCommand(file);
                }

                EditorGUILayout.EndHorizontal();
            }
        }

        static string AnalyzeCommand(string file)
        {
            return "python -m gameperf analyze \"" + file + "\" -o out";
        }

        static string Fmt(double value)
        {
            return value.ToString("F2", CultureInfo.InvariantCulture);
        }

        static string DescribeFields(PerfField fields)
        {
            if (fields == PerfField.None)
            {
                return "（未采集）";
            }

            string text = "ft";
            if ((fields & PerfField.CpuMain) != 0) text += " cpu_main";
            if ((fields & PerfField.Gpu) != 0) text += " gpu";
            if ((fields & PerfField.GcBytes) != 0) text += " gc";
            if ((fields & PerfField.GcMs) != 0) text += " gc_ms";
            if ((fields & PerfField.DrawCalls) != 0) text += " dc";
            if ((fields & PerfField.Triangles) != 0) text += " tris";
            if ((fields & PerfField.SetPass) != 0) text += " setpass";
            if ((fields & PerfField.PhysMs) != 0) text += " phys";
            if ((fields & PerfField.UiMs) != 0) text += " ui";
            if ((fields & PerfField.ScriptMs) != 0) text += " script";
            if ((fields & PerfField.AnimMs) != 0) text += " anim";
            if ((fields & PerfField.MemBytes) != 0) text += " mem";
            return text;
        }

        static void RevealDirectory(string directory)
        {
            if (string.IsNullOrEmpty(directory))
            {
                return;
            }

            if (!Directory.Exists(directory))
            {
                Directory.CreateDirectory(directory);
            }

            EditorUtility.RevealInFinder(directory);
        }
    }
}
