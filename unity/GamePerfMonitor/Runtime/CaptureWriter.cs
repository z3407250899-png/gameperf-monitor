using System;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;

namespace GamePerf
{
    /// <summary>
    /// session 行需要的元数据。只在会话开始时构造一次，因此这里的托管分配不在热路径上。
    /// </summary>
    public sealed class CaptureSessionInfo
    {
        public string StartedAtUtc = "";
        public int TargetFps = 60;
        public int VSync;
        public string AppName = "";
        public string AppVersion = "";
        public string AppBuild = "";
        public string Scene = "";
        public string Platform = "";
        public string DeviceModel = "";
        public string Cpu = "";
        public string Gpu = "";
        public string Os = "";
        public int RamMb;
        public string UnityVersion = "";
        public string ScriptingBackend = "";
        public string Notes = "";
        public PerfField Counters;
    }

    /// <summary>
    /// JSONL 落盘器。
    ///
    /// 零分配设计（对应验收标准第 6 条）：
    /// 1. 行内容在复用的 <see cref="StringBuilder"/> 里拼装，数字与转义全部手写
    ///    （AppendMagnitude / AppendFixed），不调用 ToString、不用 string.Format、
    ///    不产生中间 string，也不装箱。
    /// 2. 拼好的行整行拷进预分配的字符环形缓冲（<see cref="CharRing"/>），
    ///    主线程只做一次 memcpy + 唤醒写线程。
    /// 3. UTF-8 编码 / 落盘 / fsync 全在后台线程；主线程永不阻塞在 IO 上。
    /// 4. 缓冲写满时丢帧并计数（不阻塞主线程、不扩容、不分配）。
    /// 5. 不使用 LINQ、不做闭包捕获、不遍历接口集合。
    /// </summary>
    public sealed class CaptureWriter : IDisposable
    {
        public const string SchemaId = "gameperf.capture/1";
        public const string ToolName = "unity";
        public const string ToolVersion = "1.0.0";

        const int RingCapacityChars = 1 << 19;   // 524288 chars ≈ 1 MB 工作缓冲
        const int DrainChunkChars = 32 * 1024;
        const int IdleWaitMs = 200;
        const int CloseTimeoutMs = 3000;
        const double MaxAbsNumber = 1e12;

        readonly CharRing _ring = new CharRing(RingCapacityChars);
        readonly StringBuilder _line = new StringBuilder(1024);
        readonly char[] _chunk = new char[DrainChunkChars];
        readonly char[] _digits = new char[24];
        readonly AutoResetEvent _wake = new AutoResetEvent(false);
        readonly ManualResetEventSlim _finished = new ManualResetEventSlim(false);
        readonly Thread _thread;
        readonly string _path;

        FileStream _stream;
        StreamWriter _text;
        bool _dirty;
        bool _disposed;
        int _stopRequested;
        string _error = "";
        long _droppedLines;
        PerfField _mask;

        public string FilePath { get { return _path; } }

        public PerfField Counters { get { return _mask; } }

        public long DroppedLines { get { return Interlocked.Read(ref _droppedLines); } }

        public string LastError { get { return _error; } }

        public CaptureWriter(string directory, string filePrefix)
        {
            if (string.IsNullOrEmpty(directory))
            {
                throw new ArgumentException("directory is required", "directory");
            }

            Directory.CreateDirectory(directory);
            string prefix = SanitizePrefix(filePrefix);
            string stamp = DateTime.UtcNow.ToString("yyyyMMdd_HHmmss", CultureInfo.InvariantCulture);
            _path = Path.Combine(directory, prefix + "_" + stamp + ".jsonl");

            int suffix = 1;
            while (File.Exists(_path))
            {
                _path = Path.Combine(
                    directory,
                    prefix + "_" + stamp + "_" + suffix.ToString(CultureInfo.InvariantCulture) + ".jsonl");
                suffix++;
            }

            _stream = new FileStream(_path, FileMode.Create, FileAccess.Write, FileShare.Read, 4096, false);
            _text = new StreamWriter(_stream, new UTF8Encoding(false), 64 * 1024);
            _text.AutoFlush = false;

            _thread = new Thread(PumpLoop);
            _thread.IsBackground = true;
            _thread.Name = "GamePerfCaptureWriter";
            _thread.Start();
        }

        /// <summary>写首行 session。必须在任何 frame 行之前调用且只调用一次。</summary>
        public void WriteSession(CaptureSessionInfo info)
        {
            if (info == null)
            {
                throw new ArgumentNullException("info");
            }

            // ft 恒可采；其余位来自可用性探测结果。
            _mask = info.Counters | PerfField.FrameTime;

            StringBuilder sb = _line;
            sb.Length = 0;
            sb.Append("{\"type\":\"session\",\"schema\":\"");
            sb.Append(SchemaId);
            sb.Append("\",\"tool\":\"");
            sb.Append(ToolName);
            sb.Append("\",\"tool_version\":\"");
            sb.Append(ToolVersion);
            sb.Append('"');

            sb.Append(",\"started_at\":");
            AppendString(sb, info.StartedAtUtc);
            sb.Append(",\"target_fps\":");
            AppendInteger(sb, info.TargetFps > 0 ? info.TargetFps : 60);
            sb.Append(",\"vsync\":");
            AppendInteger(sb, info.VSync);

            sb.Append(",\"app\":{");
            bool first = true;
            AppendStringMember(sb, ref first, "name", info.AppName);
            AppendStringMember(sb, ref first, "version", info.AppVersion);
            AppendStringMember(sb, ref first, "build", info.AppBuild);
            sb.Append('}');

            if (!string.IsNullOrEmpty(info.Scene))
            {
                sb.Append(",\"scene\":");
                AppendString(sb, info.Scene);
            }

            sb.Append(",\"device\":{");
            first = true;
            AppendStringMember(sb, ref first, "platform", info.Platform);
            AppendStringMember(sb, ref first, "model", info.DeviceModel);
            AppendStringMember(sb, ref first, "cpu", info.Cpu);
            AppendStringMember(sb, ref first, "gpu", info.Gpu);
            if (info.RamMb > 0)
            {
                AppendName(sb, ref first, "ram_mb");
                AppendInteger(sb, info.RamMb);
            }

            AppendStringMember(sb, ref first, "os", info.Os);
            sb.Append('}');

            sb.Append(",\"unity\":{");
            first = true;
            AppendStringMember(sb, ref first, "version", info.UnityVersion);
            AppendStringMember(sb, ref first, "scripting_backend", info.ScriptingBackend);
            sb.Append('}');

            // counters：顺序与 docs/CAPTURE_FORMAT.md 第 2 节示例一致，且与 frame 行写出的字段一一对应。
            sb.Append(",\"counters\":[\"ft\"");
            if ((_mask & PerfField.CpuMain) != 0) sb.Append(",\"cpu_main\"");
            if ((_mask & PerfField.Gpu) != 0) sb.Append(",\"gpu\"");
            if ((_mask & PerfField.GcBytes) != 0) sb.Append(",\"gc\"");
            if ((_mask & PerfField.GcMs) != 0) sb.Append(",\"gc_ms\"");
            if ((_mask & PerfField.DrawCalls) != 0) sb.Append(",\"dc\"");
            if ((_mask & PerfField.Triangles) != 0) sb.Append(",\"tris\"");
            if ((_mask & PerfField.SetPass) != 0) sb.Append(",\"setpass\"");
            if ((_mask & PerfField.PhysMs) != 0) sb.Append(",\"phys\"");
            if ((_mask & PerfField.UiMs) != 0) sb.Append(",\"ui\"");
            if ((_mask & PerfField.ScriptMs) != 0) sb.Append(",\"script\"");
            if ((_mask & PerfField.AnimMs) != 0) sb.Append(",\"anim\"");
            if ((_mask & PerfField.MemBytes) != 0) sb.Append(",\"mem\"");
            sb.Append(']');

            if (!string.IsNullOrEmpty(info.Notes))
            {
                sb.Append(",\"notes\":");
                AppendString(sb, info.Notes);
            }

            sb.Append('}');
            EnqueueLine();
        }

        /// <summary>写一行 frame。字段顺序与规格第 3 节示例完全一致。</summary>
        public void WriteFrame(in PerfSample s)
        {
            StringBuilder sb = _line;
            sb.Length = 0;
            sb.Append("{\"type\":\"frame\",\"i\":");
            AppendInteger(sb, s.Index);
            sb.Append(",\"t\":");
            AppendFixed(sb, s.Time, 3);
            sb.Append(",\"ft\":");
            AppendFixed(sb, s.FrameMs, 2);

            if ((_mask & PerfField.CpuMain) != 0) AppendFixedField(sb, "cpu_main", s.CpuMainMs, 2);
            if ((_mask & PerfField.Gpu) != 0) AppendFixedField(sb, "gpu", s.GpuMs, 2);
            if ((_mask & PerfField.GcBytes) != 0) AppendIntField(sb, "gc", s.GcBytes);
            if ((_mask & PerfField.GcMs) != 0) AppendFixedField(sb, "gc_ms", s.GcMs, 2);
            if ((_mask & PerfField.DrawCalls) != 0) AppendIntField(sb, "dc", s.DrawCalls);
            if ((_mask & PerfField.Triangles) != 0) AppendIntField(sb, "tris", s.Triangles);
            if ((_mask & PerfField.SetPass) != 0) AppendIntField(sb, "setpass", s.SetPassCalls);
            if ((_mask & PerfField.PhysMs) != 0) AppendFixedField(sb, "phys", s.PhysMs, 2);
            if ((_mask & PerfField.UiMs) != 0) AppendFixedField(sb, "ui", s.UiMs, 2);
            if ((_mask & PerfField.ScriptMs) != 0) AppendFixedField(sb, "script", s.ScriptMs, 2);
            if ((_mask & PerfField.AnimMs) != 0) AppendFixedField(sb, "anim", s.AnimMs, 2);
            if ((_mask & PerfField.MemBytes) != 0) AppendIntField(sb, "mem", s.MemBytes);

            if (s.HasScene && !string.IsNullOrEmpty(s.SceneName))
            {
                sb.Append(",\"scene\":");
                AppendString(sb, s.SceneName);
            }

            sb.Append('}');
            EnqueueLine();
        }

        /// <summary>写一行 event。<paramref name="durationMs"/> 传 double.NaN 表示省略该字段。</summary>
        public void WriteEvent(string kind, string name, double time, double durationMs)
        {
            StringBuilder sb = _line;
            sb.Length = 0;
            sb.Append("{\"type\":\"event\",\"t\":");
            AppendFixed(sb, time, 3);
            sb.Append(",\"kind\":");
            AppendString(sb, kind);

            if (!string.IsNullOrEmpty(name))
            {
                sb.Append(",\"name\":");
                AppendString(sb, name);
            }

            if (!double.IsNaN(durationMs) && !double.IsInfinity(durationMs))
            {
                sb.Append(",\"duration_ms\":");
                AppendFixed(sb, durationMs, 1);
            }

            sb.Append('}');
            EnqueueLine();
        }

        /// <summary>写一行 net，只写探针实际给出的字段。</summary>
        public void WriteNet(in NetSample s, double time)
        {
            StringBuilder sb = _line;
            sb.Length = 0;
            sb.Append("{\"type\":\"net\",\"t\":");
            AppendFixed(sb, time, 3);

            if ((s.Fields & NetField.Rtt) != 0) AppendFixedField(sb, "rtt", s.RttMs, 2);
            if ((s.Fields & NetField.Jitter) != 0) AppendFixedField(sb, "jitter", s.JitterMs, 2);
            if ((s.Fields & NetField.LossPct) != 0) AppendFixedField(sb, "loss_pct", s.LossPct, 1);
            if ((s.Fields & NetField.DownKbps) != 0) AppendFixedField(sb, "down_kbps", s.DownKbps, 1);
            if ((s.Fields & NetField.UpKbps) != 0) AppendFixedField(sb, "up_kbps", s.UpKbps, 1);

            sb.Append('}');
            EnqueueLine();
        }

        // ------------------------------------------------------------------
        // 主线程 → 环形缓冲
        // ------------------------------------------------------------------

        void EnqueueLine()
        {
            if (_disposed)
            {
                return;
            }

            if (!_ring.TryWrite(_line))
            {
                // 缓冲满：丢这一行并计数，绝不扩容、绝不阻塞主线程。
                Interlocked.Increment(ref _droppedLines);
                return;
            }

            _line.Length = 0;
            _wake.Set();
        }

        // ------------------------------------------------------------------
        // 后台写线程
        // ------------------------------------------------------------------

        void PumpLoop()
        {
            try
            {
                while (true)
                {
                    int drained = _ring.Read(_chunk, _chunk.Length);
                    if (drained > 0)
                    {
                        _text.Write(_chunk, 0, drained);
                        _dirty = true;
                        continue;
                    }

                    if (_dirty)
                    {
                        _text.Flush();
                        _stream.Flush();
                        _dirty = false;
                    }

                    if (Volatile.Read(ref _stopRequested) != 0 && _ring.IsEmpty)
                    {
                        break;
                    }

                    _wake.WaitOne(IdleWaitMs);
                }
            }
            catch (Exception e)
            {
                _error = e.ToString();
            }
            finally
            {
                try
                {
                    int drained;
                    while ((drained = _ring.Read(_chunk, _chunk.Length)) > 0)
                    {
                        _text.Write(_chunk, 0, drained);
                    }

                    _text.Flush();
                    // fsync：真机被系统杀掉时不丢已写行。
                    _stream.Flush(true);
                    _text.Dispose();
                    _text = null;
                    _stream = null;
                }
                catch (Exception e)
                {
                    _error = e.ToString();
                }
                finally
                {
                    _finished.Set();
                }
            }
        }

        /// <summary>
        /// 停止写线程、排空缓冲、flush + fsync、关闭文件。幂等，可从任意生命周期回调重复调用。
        /// </summary>
        public void Close()
        {
            if (_disposed)
            {
                return;
            }

            _disposed = true;
            Volatile.Write(ref _stopRequested, 1);
            _wake.Set();

            bool finished;
            try
            {
                finished = _finished.Wait(CloseTimeoutMs);
            }
            catch (ObjectDisposedException)
            {
                finished = true;
            }

            if (!finished)
            {
                _error = "close timed out after " + CloseTimeoutMs.ToString(CultureInfo.InvariantCulture) + " ms";
                return;
            }

            try
            {
                _wake.Dispose();
            }
            catch (Exception)
            {
                // 进程退出阶段释放句柄可能已失效，忽略。
            }

            try
            {
                _finished.Dispose();
            }
            catch (Exception)
            {
            }
        }

        public void Dispose()
        {
            Close();
        }

        // ------------------------------------------------------------------
        // 手写 JSON / 数字格式化：零 string 分配、不装箱
        // ------------------------------------------------------------------

        static string SanitizePrefix(string prefix)
        {
            if (string.IsNullOrEmpty(prefix))
            {
                return "gameperf";
            }

            char[] invalid = Path.GetInvalidFileNameChars();
            char[] buffer = prefix.ToCharArray();
            for (int i = 0; i < buffer.Length; i++)
            {
                char c = buffer[i];
                if (c == ' ' || Array.IndexOf(invalid, c) >= 0)
                {
                    buffer[i] = '_';
                }
            }

            string result = new string(buffer).Trim('_');
            return result.Length == 0 ? "gameperf" : result;
        }

        void AppendName(StringBuilder sb, ref bool first, string key)
        {
            if (!first)
            {
                sb.Append(',');
            }

            first = false;
            sb.Append('"');
            sb.Append(key);
            sb.Append("\":");
        }

        void AppendStringMember(StringBuilder sb, ref bool first, string key, string value)
        {
            if (string.IsNullOrEmpty(value))
            {
                return;
            }

            AppendName(sb, ref first, key);
            AppendString(sb, value);
        }

        void AppendIntField(StringBuilder sb, string key, long value)
        {
            sb.Append(',');
            sb.Append('"');
            sb.Append(key);
            sb.Append("\":");
            AppendInteger(sb, value);
        }

        void AppendFixedField(StringBuilder sb, string key, double value, int decimals)
        {
            if (double.IsNaN(value) || double.IsInfinity(value))
            {
                // NaN/Infinity 不是合法 JSON；按“缺测”处理并省略该字段。
                return;
            }

            sb.Append(',');
            sb.Append('"');
            sb.Append(key);
            sb.Append("\":");
            AppendFixed(sb, value, decimals);
        }

        void AppendString(StringBuilder sb, string value)
        {
            sb.Append('"');
            if (value != null)
            {
                for (int i = 0; i < value.Length; i++)
                {
                    char c = value[i];
                    switch (c)
                    {
                        case '"':
                            sb.Append("\\\"");
                            break;
                        case '\\':
                            sb.Append("\\\\");
                            break;
                        case '\n':
                            sb.Append("\\n");
                            break;
                        case '\r':
                            sb.Append("\\r");
                            break;
                        case '\t':
                            sb.Append("\\t");
                            break;
                        case '\b':
                            sb.Append("\\b");
                            break;
                        case '\f':
                            sb.Append("\\f");
                            break;
                        default:
                            if (c < ' ')
                            {
                                AppendUnicodeEscape(sb, c);
                            }
                            else
                            {
                                sb.Append(c);
                            }

                            break;
                    }
                }
            }

            sb.Append('"');
        }

        void AppendUnicodeEscape(StringBuilder sb, char c)
        {
            sb.Append("\\u");
            sb.Append(HexDigit((c >> 12) & 0xF));
            sb.Append(HexDigit((c >> 8) & 0xF));
            sb.Append(HexDigit((c >> 4) & 0xF));
            sb.Append(HexDigit(c & 0xF));
        }

        static char HexDigit(int value)
        {
            return (char)(value < 10 ? '0' + value : 'a' + (value - 10));
        }

        void AppendInteger(StringBuilder sb, long value)
        {
            if (value < 0)
            {
                sb.Append('-');
                AppendMagnitude(sb, (ulong)(-(value + 1)) + 1UL);
            }
            else
            {
                AppendMagnitude(sb, (ulong)value);
            }
        }

        void AppendMagnitude(StringBuilder sb, ulong value)
        {
            int index = _digits.Length;
            do
            {
                _digits[--index] = (char)('0' + (int)(value % 10UL));
                value /= 10UL;
            }
            while (value != 0UL);

            sb.Append(_digits, index, _digits.Length - index);
        }

        /// <summary>定点小数输出，InvariantCulture 等价（不依赖文化，也不产生 string）。</summary>
        void AppendFixed(StringBuilder sb, double value, int decimals)
        {
            if (double.IsNaN(value) || double.IsInfinity(value))
            {
                sb.Append('0');
                return;
            }

            bool negative = value < 0.0;
            if (negative)
            {
                value = -value;
            }

            if (value > MaxAbsNumber)
            {
                value = MaxAbsNumber;
            }

            long scale = 1L;
            for (int i = 0; i < decimals; i++)
            {
                scale *= 10L;
            }

            long scaled = (long)Math.Round(value * scale, MidpointRounding.AwayFromZero);
            long integer = scaled / scale;
            long fraction = scaled - (integer * scale);

            if (negative && scaled != 0L)
            {
                sb.Append('-');
            }

            AppendMagnitude(sb, (ulong)integer);

            if (decimals > 0)
            {
                sb.Append('.');
                int start = _digits.Length - decimals;
                for (int i = _digits.Length - 1; i >= start; i--)
                {
                    _digits[i] = (char)('0' + (int)(fraction % 10L));
                    fraction /= 10L;
                }

                sb.Append(_digits, start, decimals);
            }
        }
    }

    /// <summary>
    /// 单生产者/单消费者的字符环形缓冲。生产者是主线程（整行写入），消费者是写线程。
    /// 空间不足时 TryWrite 返回 false（丢帧），永不阻塞、永不扩容。
    /// </summary>
    internal sealed class CharRing
    {
        readonly char[] _buffer;
        long _writePos;
        long _readPos;

        public CharRing(int capacity)
        {
            _buffer = new char[capacity];
        }

        public int Capacity { get { return _buffer.Length; } }

        public bool IsEmpty
        {
            get { return Volatile.Read(ref _writePos) == Volatile.Read(ref _readPos); }
        }

        public bool TryWrite(StringBuilder source)
        {
            int length = source.Length;
            if (length == 0)
            {
                return true;
            }

            if (length > _buffer.Length)
            {
                return false;
            }

            long readPos = Volatile.Read(ref _readPos);
            long used = _writePos - readPos;
            if (used < 0 || _buffer.Length - used < length)
            {
                return false;
            }

            int start = (int)(_writePos % _buffer.Length);
            int head = _buffer.Length - start;
            int firstPart = length < head ? length : head;
            source.CopyTo(0, _buffer, start, firstPart);
            if (length > firstPart)
            {
                source.CopyTo(firstPart, _buffer, 0, length - firstPart);
            }

            Volatile.Write(ref _writePos, _writePos + length);
            return true;
        }

        public int Read(char[] destination, int max)
        {
            long writePos = Volatile.Read(ref _writePos);
            long available = writePos - Volatile.Read(ref _readPos);
            if (available <= 0)
            {
                return 0;
            }

            int count = available < max ? (int)available : max;
            int start = (int)(_readPos % _buffer.Length);
            int head = _buffer.Length - start;
            int firstPart = count < head ? count : head;
            Array.Copy(_buffer, start, destination, 0, firstPart);
            if (count > firstPart)
            {
                Array.Copy(_buffer, 0, destination, firstPart, count - firstPart);
            }

            Volatile.Write(ref _readPos, _readPos + count);
            return count;
        }
    }
}
