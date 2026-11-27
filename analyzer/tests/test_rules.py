import unittest

from gameperf import advice as advice_mod
from gameperf import synth
from gameperf.capture import load_capture
from tests import support


def overlaps(a, b, slack=0.05):
    return a[1] >= b[0] - slack and a[0] <= b[1] + slack


class PlantedDefectTest(unittest.TestCase):
    """核心测试：合成采集里每个埋进去的缺陷都必须被抓到，没埋的不许报。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = support.TempDir("planted")
        cls.tmp = cls._tmp.path
        cls.records, cls.truth = synth.generate(duration_s=60.0, seed=11)
        cls.path = synth.write_capture(cls.tmp / "planted.jsonl", cls.records)
        cls.cap = load_capture(cls.path)
        from gameperf.detect import detect_all
        from gameperf.rules import evaluate
        cls.det = detect_all(cls.cap)
        cls.findings, cls.ctx = evaluate(cls.cap, cls.det)
        cls.rules = {f.rule for f in cls.findings}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_expected_rules_all_fire(self):
        missing = [r for r in self.truth["expect_rules"] if r not in self.rules]
        self.assertEqual(missing, [], f"漏报: {missing}")

    def test_forbidden_rules_do_not_fire(self):
        extra = [r for r in self.truth["forbid_rules"] if r in self.rules]
        self.assertEqual(extra, [], f"误报: {extra}")

    def test_every_planted_hitch_is_located(self):
        spans = [(h.start, h.end) for h in self.det.hitches]
        for window in self.truth["hitch_windows"]:
            self.assertTrue(any(overlaps(window, span) for span in spans),
                            f"卡顿未被定位: {window}，实测 {spans}")

    def test_sustained_low_fps_located(self):
        spans = [(s.start, s.end) for s in self.det.stutters]
        for window in self.truth["stutter_windows"]:
            self.assertTrue(any(overlaps(window, span) for span in spans),
                            f"持续低帧未定位: {window}")

    def test_network_anomaly_located(self):
        spans = [(a.start, a.end) for a in self.det.net_anomalies]
        for window in self.truth["net_windows"]:
            self.assertTrue(any(overlaps(window, span) for span in spans),
                            f"网络异常未定位: {window}")

    def test_findings_are_sane_and_ordered(self):
        self.assertGreater(len(self.findings), 5)
        weighted = [f.severity * (0.55 + 0.45 * f.confidence) for f in self.findings]
        self.assertEqual(weighted, sorted(weighted, reverse=True))
        for f in self.findings:
            self.assertGreaterEqual(f.severity, 0)
            self.assertLessEqual(f.severity, 100)
            self.assertGreater(f.confidence, 0)
            self.assertLessEqual(f.confidence, 1)
            self.assertIn(f.priority, {"P0", "P1", "P2", "P3"})
            self.assertTrue(f.evidence, f"{f.rule} 没有证据")

    def test_every_rule_has_actionable_advice(self):
        for f in self.findings:
            items = advice_mod.for_finding(f.rule, f.category)
            self.assertTrue(items, f"{f.rule} 没有建议")
            for item in items:
                self.assertTrue(item["actions"], f"{f.rule} 的建议没有具体动作")

    def test_gc_finding_points_at_real_frames(self):
        gc_findings = [f for f in self.findings if f.rule == "gc_alloc_spike"]
        self.assertTrue(gc_findings)
        finding = gc_findings[0]
        self.assertEqual(len(finding.related_hitches) > 0 or finding.frames is not None, True)

    def test_limitations_reported_when_metrics_missing(self):
        header = support.session(counters=["ft", "cpu_main"])
        records = [header] + [support.frame(i, i * 0.0167, 16.67, cpu_main=8.0)
                              for i in range(300)]
        cap, det, findings, ctx = support.analyze(records, self.tmp, name="sparse.jsonl")
        text = " ".join(ctx.limitations())
        self.assertIn("gpu", text)
        self.assertIn("网络", text)


class MemoryLeakTest(unittest.TestCase):
    def test_growth_is_flagged_only_when_present(self):
        tmp = support.TempDir("leak")
        try:
            clean, _ = synth.generate(duration_s=40.0, seed=3)
            _, _, findings, _ = support.analyze(list(clean), tmp.path, name="c.jsonl")
            self.assertNotIn("memory_growth", {f.rule for f in findings})

            leaky, _ = synth.generate(duration_s=40.0, seed=3, leak=True)
            _, _, findings, _ = support.analyze(list(leaky), tmp.path, name="l.jsonl")
            self.assertIn("memory_growth", {f.rule for f in findings})
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
