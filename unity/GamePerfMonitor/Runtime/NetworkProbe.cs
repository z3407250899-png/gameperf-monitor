using System;
using System.Collections;
using UnityEngine;
using UnityEngine.Networking;

namespace GamePerf
{
    /// <summary>net 行字段掩码：只写探针真正给出的字段。</summary>
    [Flags]
    public enum NetField
    {
        None = 0,
        Rtt = 1 << 0,
        Jitter = 1 << 1,
        LossPct = 1 << 2,
        DownKbps = 1 << 3,
        UpKbps = 1 << 4
    }

    /// <summary>一次网络采样。结构体，可在主线程按值传递。</summary>
    public struct NetSample
    {
        public float RttMs;
        public float JitterMs;
        public float LossPct;
        public float DownKbps;
        public float UpKbps;
        public NetField Fields;
    }

    /// <summary>
    /// 可插拔的探针接口。外部实现（原生插件 / SDK 自带网络统计）替换默认实现即可：
    /// <c>GamePerfMonitor.Instance.SetNetworkProbe(myProbe);</c>
    /// 未启用（enableNetworkProbe=false）时不写任何 net 行。
    /// </summary>
    public interface INetworkProbe
    {
        /// <summary>开始采样；host 用于起协程。</summary>
        void Attach(MonoBehaviour host);

        /// <summary>停止采样，必须可重复调用。</summary>
        void Detach();

        /// <summary>
        /// 主线程每帧调用；有新样本时返回 true 并填充 <paramref name="sample"/>。
        /// 实现必须只做字段拷贝（不分配）——它在 Update 里被调用。
        /// </summary>
        bool TryConsume(out NetSample sample);
    }

    /// <summary>
    /// 默认实现：对固定 URL 轮流做一次 HEAD/GET，用真实往返时间算 rtt，
    /// 用“相邻 rtt 差绝对值均值”算 jitter（规格第 5 节定义），
    /// 用 失败次数/总次数 算 loss_pct，用 下载字节/耗时 估 down_kbps。
    ///
    /// 关于分配：UnityWebRequest 与协程本身每个采样周期都会产生托管分配，
    /// 这些分配只会出现在探针运行的那几帧的 gc 计数器上，所以默认关闭
    /// （GamePerfMonitor.enableNetworkProbe = false）。需要严格零分配的工程
    /// 请用原生插件实现 INetworkProbe 替换本类。
    /// </summary>
    public sealed class HttpLatencyProbe : INetworkProbe
    {
        readonly string _url;
        readonly float _intervalSeconds;

        MonoBehaviour _host;
        Coroutine _routine;
        bool _running;
        bool _hasPending;
        NetSample _pending;

        long _samples;
        long _failures;
        float _lastRtt;
        double _jitterSum;
        long _jitterCount;

        public HttpLatencyProbe(string url, float intervalSeconds)
        {
            _url = string.IsNullOrEmpty(url) ? "https://www.gstatic.com/generate_204" : url;
            _intervalSeconds = intervalSeconds < 0.05f ? 0.05f : intervalSeconds;
        }

        public void Attach(MonoBehaviour host)
        {
            if (_running || host == null)
            {
                return;
            }

            _host = host;
            _running = true;
            _routine = host.StartCoroutine(Run());
        }

        public void Detach()
        {
            _running = false;
            if (_host != null && _routine != null)
            {
                _host.StopCoroutine(_routine);
            }

            _routine = null;
            _host = null;
            _hasPending = false;
        }

        public bool TryConsume(out NetSample sample)
        {
            if (_hasPending)
            {
                _hasPending = false;
                sample = _pending;
                return true;
            }

            sample = default(NetSample);
            return false;
        }

        IEnumerator Run()
        {
            while (_running)
            {
                double startMs = Time.realtimeSinceStartupAsDouble * 1000.0;
                long bytes = 0L;
                bool ok = false;

                using (UnityWebRequest request = UnityWebRequest.Get(_url))
                {
                    request.timeout = 5;
                    yield return request.SendWebRequest();
                    ok = request.result == UnityWebRequest.Result.Success;
                    if (ok)
                    {
                        bytes = (long)request.downloadedBytes;
                    }
                }

                double elapsedMs = (Time.realtimeSinceStartupAsDouble * 1000.0) - startMs;
                _samples++;

                if (ok && elapsedMs > 0.0)
                {
                    float rtt = (float)elapsedMs;
                    if (_samples > 1)
                    {
                        float diff = Mathf.Abs(rtt - _lastRtt);
                        _jitterSum += diff;
                        _jitterCount++;
                    }

                    _lastRtt = rtt;

                    NetField fields = NetField.Rtt | NetField.LossPct;
                    _pending.RttMs = rtt;
                    _pending.JitterMs = _jitterCount > 0 ? (float)(_jitterSum / _jitterCount) : 0f;
                    _pending.LossPct = _samples > 0 ? (float)(_failures * 100.0 / _samples) : 0f;
                    if (_jitterCount > 0)
                    {
                        fields |= NetField.Jitter;
                    }

                    if (bytes > 0L)
                    {
                        _pending.DownKbps = (float)(bytes * 8.0 / elapsedMs);
                        fields |= NetField.DownKbps;
                    }

                    _pending.Fields = fields;
                    _hasPending = true;
                }
                else
                {
                    _failures++;
                }

                // 采样频率可低于帧率（规格第 5 节）。
                float wait = _intervalSeconds;
                while (wait > 0f && _running)
                {
                    wait -= Time.unscaledDeltaTime;
                    yield return null;
                }
            }
        }
    }
}
