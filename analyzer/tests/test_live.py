import contextlib
import io
import json
import unittest

from gameperf import cli, report as report_mod
from gameperf.capture import CaptureTail, load_capture
from tests import support
from tests.support import session


def frame_line(i: int, t: float, ft: float = 16.67, **extra) -> str:
    rec = {"type": "frame", "i": i, "t": round(t, 4), "ft": ft,
           "cpu_main": 8.0, "gpu": 11.0, "dc": 380, "gc": 8192}
    rec.update(extra)
    return json.dumps(rec, ensure_ascii=False)


def session_line(**over) -> str:
    return json.dumps(session(**over), ensure_ascii=False)


class IncrementalIngestTest(unittest.TestCase):
    """实时模式只解析新增字节 —— 结果必须与一次读完完全一致。"""

    def setUp(self):
        self._tmp = support.TempDir("live")
        self.tmp = self._tmp.path
        self.path = self.tmp / "live.jsonl"
        self.path.write_text("", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _append(self, *lines: str) -> None:
        with self.path.open("a", encoding="utf-8", newline="\n") as fh:
            for line in lines:
                fh.write(line + "\n")

    def _append_raw(self, text: str) -> None:
        with self.path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(text)

    def test_incremental_matches_full_read(self):
        tail = CaptureTail(str(self.path))
        self._append(session_line())
        tail.poll()
        self.assertEqual(tail.poll(), 0)
        self._append(*[frame_line(i, i * 0.0167) for i in range(50)])
        self.assertEqual(tail.poll(), 50)
        self._append('{"type":"event","t":1.0,"kind":"marker","name":"Combat"}',
                     '{"type":"net","t":1.1,"rtt":42.0,"jitter":3.0,"loss_pct":0.0}')
        tail.poll()
        live = tail.finish()

        full = load_capture(str(self.path))
        self.assertEqual(len(live.frames), len(full.frames))
        self.assertEqual([f.ft for f in live.frames], [f.ft for f in full.frames])
        self.assertEqual(live.counters, full.counters)
        self.assertEqual(live.target_fps, full.target_fps)
        self.assertEqual([e.name for e in live.events], [e.name for e in full.events])
        self.assertEqual(len(live.net), len(full.net))
        self.assertEqual(live.warnings, full.warnings)

    def test_half_written_line_waits_instead_of_erroring(self):
        tail = CaptureTail(str(self.path))
        self._append(session_line())
        tail.poll()
        line = frame_line(0, 0.0)
        self._append_raw(line[:20])               # 采集端正写到一半，还没有换行
        self.assertEqual(tail.poll(), 0)
        self.assertEqual(tail.capture.frames, [])
        self._append_raw(line[20:] + "\n")        # 补齐并换行
        self.assertEqual(tail.poll(), 1)
        self.assertIsNone(tail.capture.warnings.get("unparseable_line"),
                          "半行不应该被当成坏行计数")

    def test_series_cache_invalidated_on_append(self):
        tail = CaptureTail(str(self.path))
        self._append(session_line(), *[frame_line(i, i * 0.0167) for i in range(10)])
        tail.poll()
        cap = tail.finish()
        self.assertEqual(len(cap.series("ft") or []), 10)
        self._append(*[frame_line(10 + i, (10 + i) * 0.0167) for i in range(5)])
        tail.poll()
        cap = tail.finish()
        self.assertEqual(len(cap.series("ft") or []), 15, "追加后派生序列必须重算")

    def test_truncated_file_restarts_cleanly(self):
        tail = CaptureTail(str(self.path))
        self._append(session_line(), *[frame_line(i, i * 0.0167) for i in range(20)])
        tail.poll()
        self.path.write_text(session_line() + "\n" + frame_line(0, 0.0) + "\n",
                             encoding="utf-8")
        tail.poll()
        self.assertEqual(tail.restarts, 1)
        self.assertGreaterEqual(len(tail.finish().frames), 1)


class RenderCadenceTest(unittest.TestCase):
    """两档节奏的判据：没新数据不重算，未到间隔也不重算。"""

    def test_no_new_data_never_renders(self):
        self.assertFalse(cli._should_render(0, now=100.0, last_render=None, render_every=10))

    def test_first_batch_renders_immediately(self):
        self.assertTrue(cli._should_render(5, now=100.0, last_render=None, render_every=10))

    def test_throttled_within_interval(self):
        self.assertFalse(cli._should_render(5, now=104.9, last_render=100.0, render_every=10))

    def test_renders_once_interval_elapsed(self):
        self.assertTrue(cli._should_render(5, now=110.0, last_render=100.0, render_every=10))


class WriteDisciplineTest(unittest.TestCase):
    """内容没变就不落盘 —— 实时模式挂机时不该反复重写 700KB 面板。"""

    def setUp(self):
        self._tmp = support.TempDir("disc")
        self.tmp = self._tmp.path

    def tearDown(self):
        self._tmp.cleanup()

    def test_identical_analysis_does_not_rewrite_files(self):
        lines = [session_line()] + [frame_line(i, i * 0.0167) for i in range(200)]
        path = self.tmp / "cap.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        out = self.tmp / "out"

        cli.analyze_capture(load_capture(str(path)), str(out), quiet=True)
        before = (out / "report.md").stat().st_mtime_ns
        cli.analyze_capture(load_capture(str(path)), str(out), quiet=True)
        # 只看 report.md：report.json 里带 generated_at，跨秒重算本就应当变化
        self.assertEqual((out / "report.md").stat().st_mtime_ns, before)

    def test_write_if_changed_reports_change(self):
        target = self.tmp / "x.txt"
        self.assertTrue(report_mod._write_if_changed(target, "abc"))
        self.assertFalse(report_mod._write_if_changed(target, "abc"))
        self.assertTrue(report_mod._write_if_changed(target, "abcd"))


class WatchLoopTest(unittest.TestCase):
    def setUp(self):
        self._tmp = support.TempDir("watch")
        self.tmp = self._tmp.path
        self.path = self.tmp / "live.jsonl"
        self.out = self.tmp / "out"
        lines = [session_line()] + [frame_line(i, i * 0.0167) for i in range(120)]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_idle_ticks_report_waiting_and_render_once(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["watch", str(self.path), "-o", str(self.out),
                             "--iterations", "4", "--interval", "0.01"])
        self.assertEqual(code, 0)
        text = buf.getvalue()
        self.assertEqual(text.count("评分"), 1, "只应出一次报告")
        self.assertGreaterEqual(text.count("暂无新数据"), 1)
        self.assertTrue((self.out / "report.json").exists())


if __name__ == "__main__":
    unittest.main()
