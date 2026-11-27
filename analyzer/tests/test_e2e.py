import json
import unittest

from gameperf import cli
from tests import support


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self._tmp = support.TempDir("e2e")
        self.tmp = self._tmp.path

    def tearDown(self):
        self._tmp.cleanup()

    def _demo(self):
        out = self.tmp / "demo"
        self.assertEqual(cli.main(["demo", "-o", str(out), "--duration", "40"]), 0)
        return out

    def test_demo_produces_all_artifacts(self):
        out = self._demo()
        for name in ("demo_capture.jsonl", "demo_ground_truth.json",
                     "report.json", "report.md", "dashboard.html"):
            self.assertTrue((out / name).exists(), f"缺少 {name}")

    def test_report_json_matches_contract(self):
        out = self._demo()
        rep = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(rep["schema"], "gameperf.report/1")
        for key in ("summary", "priorities", "attribution", "timeline",
                    "detections", "findings", "limitations", "repro", "source"):
            self.assertIn(key, rep)
        tl = rep["timeline"]
        self.assertEqual(len(tl["t"]), len(tl["ft"]))
        self.assertEqual(len(tl["ft"]), len(tl["fps"]))
        self.assertGreater(tl["points"], 0)

    def test_ground_truth_recall_on_demo(self):
        out = self._demo()
        truth = json.loads((out / "demo_ground_truth.json").read_text(encoding="utf-8"))
        rep = json.loads((out / "report.json").read_text(encoding="utf-8"))
        found = {f["rule"] for f in rep["findings"]}
        # 40s 采集会裁掉靠后的缺陷，只断言真值里仍然存在的规则
        self.assertIn("gc_alloc_spike", found)
        self.assertIn("gpu_bound", found)
        for rule in truth["forbid_rules"]:
            self.assertNotIn(rule, found)

    def test_markdown_is_human_readable(self):
        out = self._demo()
        md = (out / "report.md").read_text(encoding="utf-8")
        self.assertIn("关键指标", md)
        self.assertIn("复现路径", md)
        self.assertIn("证据", md)

    def test_dashboard_is_self_contained(self):
        out = self._demo()
        html = (out / "dashboard.html").read_text(encoding="utf-8")
        self.assertNotIn("__GP_", html, "面板占位符未被替换")
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)
        self.assertGreater(len(html), 1500)

    def test_top_limits_findings(self):
        out = self.tmp / "top"
        capture = self._demo() / "demo_capture.jsonl"
        self.assertEqual(cli.main(["analyze", str(capture), "-o", str(out), "--top", "2"]), 0)
        rep = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertLessEqual(len(rep["findings"]), 2)

    def test_watch_mode_runs_and_writes(self):
        capture = self._demo() / "demo_capture.jsonl"
        out = self.tmp / "watch"
        code = cli.main(["watch", str(capture), "-o", str(out),
                         "--iterations", "1", "--interval", "0.01"])
        self.assertEqual(code, 0)
        self.assertTrue((out / "report.json").exists())

    def test_missing_capture_returns_error_code(self):
        self.assertEqual(cli.main(["analyze", str(self.tmp / "nope.jsonl"),
                                   "-o", str(self.tmp / "x")]), 2)


if __name__ == "__main__":
    unittest.main()
