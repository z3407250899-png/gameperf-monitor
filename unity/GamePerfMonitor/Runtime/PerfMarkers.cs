namespace GamePerf
{
    /// <summary>
    /// 玩法埋点 API。全部落在 event 行：
    /// <c>{"type":"event","t":61.900,"kind":"marker","name":"CombatStart"}</c>
    ///
    /// 热路径说明：这里只把调用方给的 string 转义后追加进复用缓冲，不拼字符串、不分配。
    /// </summary>
    public static class PerfMarkers
    {
        /// <summary>区间开始。名称请自行保证成对出现。</summary>
        public static void Marker(string name)
        {
            GamePerfMonitor.WriteEventStatic(EventKinds.Marker, name, double.NaN);
        }

        /// <summary>区间结束。</summary>
        public static void MarkerEnd(string name)
        {
            GamePerfMonitor.WriteEventStatic(EventKinds.MarkerEnd, name, double.NaN);
        }

        /// <summary>手工上报一次场景加载耗时（不用 SceneManager 的加载流程时使用）。</summary>
        public static void SceneLoad(string name, double durationMs)
        {
            GamePerfMonitor.WriteEventStatic(EventKinds.SceneLoad, name, durationMs);
        }

        /// <summary>画质档位变化，用于按档位分组看帧率。</summary>
        public static void QualityChange(string levelName)
        {
            GamePerfMonitor.WriteEventStatic(EventKinds.QualityChange, levelName, double.NaN);
        }

        /// <summary>自由文本备注（loading 完成、切后台前的状态等）。</summary>
        public static void Note(string message)
        {
            GamePerfMonitor.WriteEventStatic(EventKinds.Note, message, double.NaN);
        }
    }
}
