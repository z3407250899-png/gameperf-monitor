import unittest

from gameperf.capture import load_capture
from tests import support
from tests.support import frame, session


class CaptureIngestTest(unittest.TestCase):
    def setUp(self):
        self._tmp = support.TempDir("capture")
        self.tmp = self._tmp.path

    def tearDown(self):
        self._tmp.cleanup()

    def test_clean_file_has_no_warnings(self):
        records = [session()] + [support.steady(i, i * 0.0167) for i in range(10)]
        cap = load_capture(support.write_capture(self.tmp, records))
        self.assertEqual(len(cap.frames), 10)
        self.assertEqual(cap.warnings, {})
        self.assertEqual(cap.target_fps, 60.0)
        self.assertAlmostEqual(cap.budget_ms, 16.667, places=2)

    def test_missing_header_falls_back_to_defaults(self):
        cap = load_capture(support.write_capture(
            self.tmp, [support.steady(i, i * 0.0167) for i in range(5)]))
        self.assertEqual(cap.target_fps, 60.0)
        self.assertIn("missing_session_header", cap.warnings)
        self.assertIn("ft", cap.counters)

    def test_truncated_last_line_is_dropped_with_warning(self):
        text = "\n".join([
            '{"type":"session","schema":"gameperf.capture/1","target_fps":60}',
            '{"type":"frame","i":0,"t":0.0,"ft":16.6}',
            '{"type":"frame","i":1,"t":0.0166,"ft":16.6',
        ])
        cap = load_capture(support.write_raw(self.tmp, text))
        self.assertEqual(len(cap.frames), 1)
        self.assertIn("unparseable_line", cap.warnings)

    def test_unknown_type_and_bad_frame_time(self):
        records = [session(),
                   support.steady(0, 0.0),
                   {"type": "bogus", "t": 0.02},
                   frame(2, 0.05, 99999.0)]
        cap = load_capture(support.write_capture(self.tmp, records))
        self.assertEqual(len(cap.frames), 1)
        self.assertIn("unknown_record_type", cap.warnings)
        self.assertIn("frame_ft_out_of_range", cap.warnings)

    def test_scene_is_carried_forward(self):
        records = [session(),
                   support.steady(0, 0.0, scene="A"),
                   support.steady(1, 0.0167),
                   support.steady(2, 0.0334)]
        cap = load_capture(support.write_capture(self.tmp, records))
        self.assertEqual([f.scene for f in cap.frames], ["A", "A", "A"])

    def test_out_of_order_frames_are_sorted(self):
        records = [session(),
                   support.steady(0, 0.05),
                   support.steady(1, 0.0167),
                   support.steady(2, 0.0334)]
        cap = load_capture(support.write_capture(self.tmp, records))
        times = [f.t for f in cap.frames]
        self.assertEqual(times, sorted(times))
        self.assertTrue({"frame_time_out_of_order", "frames_sorted_by_t"} & set(cap.warnings))

    def test_duplicate_session_line_warns(self):
        cap = load_capture(support.write_capture(
            self.tmp, [session(), session(), support.steady(0, 0.0)]))
        self.assertIn("duplicate_session_line", cap.warnings)

    def test_frame_time_derived_from_timestamp(self):
        records = [session(),
                   support.steady(0, 0.0),
                   {"type": "frame", "i": 1, "t": 0.0334}]
        cap = load_capture(support.write_capture(self.tmp, records))
        self.assertEqual(len(cap.frames), 2)
        self.assertAlmostEqual(cap.frames[1].ft, 33.4, places=1)
        self.assertIn("frame_ft_derived_from_t", cap.warnings)

    def test_metric_absent_from_frames_yields_no_series(self):
        # 声明了却没采到：counters 里保留声明（采集端确实想采），但序列为 None，
        # 相关规则因此不下结论
        cap = load_capture(support.write_capture(
            self.tmp, [session(), support.steady(0, 0.0, gpu=None)]))
        self.assertIn("gpu", cap.counters)
        self.assertIsNone(cap.series("gpu"))

    def test_undeclared_metric_is_added_from_data(self):
        header = session(counters=["ft", "cpu_main"])
        cap = load_capture(support.write_capture(self.tmp, [header, support.steady(0, 0.0)]))
        self.assertIn("gpu", cap.counters)
        self.assertIn("frame_metric_undeclared", cap.warnings)

    def test_events_and_net_parsed(self):
        records = [session(), support.steady(0, 0.0),
                   {"type": "event", "t": 1.0, "kind": "scene_load", "name": "L2",
                    "duration_ms": 300},
                   {"type": "net", "t": 1.1, "rtt": 48.0, "jitter": 3.0, "loss_pct": 0.0}]
        cap = load_capture(support.write_capture(self.tmp, records))
        self.assertEqual(cap.events[0].name, "L2")
        self.assertEqual(cap.net[0].rtt, 48.0)

    def test_missing_file_does_not_raise(self):
        cap = load_capture(str(self.tmp / "nope.jsonl"))
        self.assertEqual(cap.frames, [])
        self.assertTrue(any("open_failed" in w for w in cap.warnings))


if __name__ == "__main__":
    unittest.main()
