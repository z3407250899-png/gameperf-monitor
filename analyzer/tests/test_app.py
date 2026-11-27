import json
import os
import unittest

from gameperf import cli
from tests import support
from tests.support import session


def write_capture(dirpath, frames=200, name="cap.jsonl"):
    lines = [json.dumps(session(), ensure_ascii=False)]
    for i in range(frames):
        lines.append(json.dumps({"type": "frame", "i": i, "t": round(i * 0.0167, 4),
                                 "ft": 16.67, "cpu_main": 8.0, "gpu": 11.0,
                                 "dc": 300, "gc": 4096}, ensure_ascii=False))
    path = dirpath / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class AppEntryTest(unittest.TestCase):
    """exe 的傻瓜入口：双击 / 拖入文件都应产出完整报告。"""

    def setUp(self):
        self._tmp = support.TempDir("app")
        self.tmp = self._tmp.path

    def tearDown(self):
        self._tmp.cleanup()

    def test_app_mode_writes_full_report_and_panel(self):
        capture = write_capture(self.tmp)
        out = self.tmp / "reports"
        code = cli.main(["app", str(capture), "-o", str(out), "--no-open", "--no-pause"])
        self.assertEqual(code, 0)
        for name in ("report.json", "report.md", "dashboard.html"):
            self.assertTrue((out / name).exists(), f"缺少 {name}")
        # 面板必须用上真正的模板：模板自带 CSS+JS 约 55KB，降级视图只有 1~2KB
        size = (out / "dashboard.html").stat().st_size
        self.assertGreater(size, 40_000, f"面板疑似降级为 fallback（{size} 字节）")

    def test_app_mode_without_capture_generates_demo(self):
        out = self.tmp / "reports"
        code = cli.main(["app", "-o", str(out), "--no-open", "--no-pause",
                         "--duration", "20"])
        self.assertEqual(code, 0)
        self.assertTrue((out / "demo_capture.jsonl").exists())
        self.assertTrue((out / "dashboard.html").exists())

    def test_missing_capture_returns_error(self):
        code = cli.main(["app", str(self.tmp / "nope.jsonl"), "-o", str(self.tmp / "o"),
                         "--no-open", "--no-pause"])
        self.assertEqual(code, 2)

    def test_find_latest_capture_prefers_newest(self):
        captures = self.tmp / "captures"
        captures.mkdir()
        older = write_capture(captures, name="older.jsonl")
        newer = write_capture(captures, name="newer.jsonl")
        # 显式拉开 mtime：同一毫秒内写两个文件时"最新"无法判定，会让测试随机红
        os.utime(older, (1_600_000_000, 1_600_000_000))
        os.utime(newer, (1_700_000_000, 1_700_000_000))
        found = cli._find_latest_capture(self.tmp)
        self.assertIsNotNone(found)
        self.assertEqual(found.name, newer.name)

    def test_find_latest_capture_returns_none_when_empty(self):
        self.assertIsNone(cli._find_latest_capture(self.tmp))

    def test_ensure_writable_returns_directory(self):
        target = self.tmp / "deep" / "reports"
        self.assertEqual(cli._ensure_writable(target), target)
        self.assertTrue(target.is_dir())


class PanelRefreshTest(unittest.TestCase):
    def setUp(self):
        self._tmp = support.TempDir("refresh")
        self.tmp = self._tmp.path

    def tearDown(self):
        self._tmp.cleanup()

    def test_watch_injects_meta_refresh_for_live_panel(self):
        capture = write_capture(self.tmp)
        out = self.tmp / "reports"
        code = cli.main(["watch", str(capture), "-o", str(out),
                         "--iterations", "1", "--interval", "0.01", "--refresh", "7"])
        self.assertEqual(code, 0)
        html = (out / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn('http-equiv="refresh" content="7"', html)

    def test_no_refresh_by_default(self):
        capture = write_capture(self.tmp)
        out = self.tmp / "reports"
        cli.main(["analyze", str(capture), "-o", str(out)])
        html = (out / "dashboard.html").read_text(encoding="utf-8")
        self.assertNotIn('http-equiv="refresh"', html)


if __name__ == "__main__":
    unittest.main()
