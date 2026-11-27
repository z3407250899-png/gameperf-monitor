import unittest

from tests import support
from tests.support import session

STEADY = 16.67


def net_rows(count: int, **over):
    rows = []
    for i in range(count):
        row = {"type": "net", "t": round(i * 0.25, 3), "rtt": 45.0,
               "jitter": 3.0, "loss_pct": 0.0}
        row.update(over)
        rows.append(row)
    return rows


class DetectHitchTest(unittest.TestCase):
    def setUp(self):
        self._tmp = support.TempDir("detect")
        self.tmp = self._tmp.path

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, ft_fn, n=400, nets=None, cfg=None):
        records = [session()] + support.build_series(n, ft_fn) + (nets or [])
        return support.analyze(records, self.tmp, cfg)

    def test_flat_capture_has_no_hitch(self):
        cap, det, findings, ctx = self._run(lambda i: STEADY, n=600)
        self.assertEqual(det.hitches, [])
        self.assertEqual(det.stutters, [])
        self.assertGreaterEqual(det.stats.score, 95)
        self.assertEqual(det.stats.verdict, "good")

    def test_single_spike_detected(self):
        cap, det, *_ = self._run(lambda i: 80.0 if i == 200 else STEADY, n=400)
        self.assertEqual(len(det.hitches), 1)
        self.assertAlmostEqual(det.hitches[0].peak_ms, 80.0, places=1)

    def test_spikes_within_merge_gap_collapse(self):
        cap, det, *_ = self._run(
            lambda i: 80.0 if i in (200, 203) else STEADY, n=400)
        self.assertEqual(len(det.hitches), 1)

    def test_far_apart_spikes_stay_separate(self):
        cap, det, *_ = self._run(
            lambda i: 80.0 if i in (100, 200) else STEADY, n=400)
        self.assertEqual(len(det.hitches), 2)

    def test_lower_budget_raises_threshold_sensitivity(self):
        # 30FPS 的机器上 25ms 是常态，不该报卡顿
        cap, det, *_ = self._run(lambda i: 33.0, n=300)
        self.assertEqual(det.hitches, [])

    def test_adaptive_threshold_keeps_scene_local_pace(self):
        # 先 60FPS，再切到稳定的 30FPS：只有切换瞬间可能算卡顿，稳定后不算
        def ft_fn(i):
            return STEADY if i < 120 else 33.0
        cap, det, *_ = self._run(ft_fn, n=400)
        self.assertLessEqual(len(det.hitches), 1)


class DetectStutterTest(unittest.TestCase):
    def setUp(self):
        self._tmp = support.TempDir("detect")
        self.tmp = self._tmp.path

    def tearDown(self):
        self._tmp.cleanup()

    def test_sustained_low_fps_interval(self):
        def ft_fn(i):
            return 33.0 if 120 <= i < 180 else STEADY
        records = [session()] + support.build_series(360, ft_fn)
        cap, det, *_ = support.analyze(records, self.tmp)
        self.assertGreaterEqual(len(det.stutters), 1)
        self.assertTrue(any(s.start < 2.3 and s.end > 3.5 for s in det.stutters))
        self.assertLess(det.stats.score, 95)


class DetectGcNetTest(unittest.TestCase):
    def setUp(self):
        self._tmp = support.TempDir("detect")
        self.tmp = self._tmp.path

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, records):
        return support.analyze(records, self.tmp)

    def test_gc_allocation_spike(self):
        def metric(i, t):
            return {"gc": 3_000_000, "gc_ms": 6.0} if i == 150 else {}
        records = [session()] + support.build_series(300, lambda i: STEADY, metric)
        cap, det, *_ = self._run(records)
        self.assertGreaterEqual(len(det.gc_spikes), 1)
        self.assertAlmostEqual(det.gc_spikes[0].alloc_bytes, 3_000_000, delta=1)

    def test_no_gc_metric_means_no_spikes(self):
        header = session(counters=["ft", "cpu_main"])
        records = [header] + support.build_series(300, lambda i: STEADY)
        cap, det, *_ = self._run(records)
        self.assertEqual(det.gc_spikes, [])

    def test_network_latency_spike(self):
        nets = net_rows(60)
        for row in nets[20:26]:
            row["rtt"] = 400.0
        records = [session()] + support.build_series(300, lambda i: STEADY) + nets
        cap, det, *_ = self._run(records)
        kinds = {a.kind for a in det.net_anomalies}
        self.assertIn("latency_spike", kinds)

    def test_network_loss_and_jitter(self):
        nets = net_rows(60)
        for row in nets[10:13]:
            row["jitter"] = 120.0
            row["loss_pct"] = 4.0
        records = [session()] + support.build_series(300, lambda i: STEADY) + nets
        cap, det, *_ = self._run(records)
        kinds = {a.kind for a in det.net_anomalies}
        self.assertIn("jitter_spike", kinds)
        self.assertIn("packet_loss", kinds)

    def test_clean_network_reports_nothing(self):
        records = ([session()] + support.build_series(300, lambda i: STEADY)
                   + net_rows(60))
        cap, det, *_ = self._run(records)
        self.assertEqual(det.net_anomalies, [])


if __name__ == "__main__":
    unittest.main()
