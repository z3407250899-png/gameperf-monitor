import unittest

from gameperf import series


class PercentileTest(unittest.TestCase):
    def test_interpolates_between_samples(self):
        self.assertAlmostEqual(series.percentile([1, 2, 3, 4], 50.0), 2.5)
        self.assertAlmostEqual(series.percentile([1, 2, 3, 4], 100.0), 4.0)
        self.assertAlmostEqual(series.percentile([1, 2, 3, 4], 0.0), 1.0)

    def test_single_value_and_empty(self):
        self.assertEqual(series.percentile([7.0], 99.0), 7.0)
        self.assertIsNone(series.percentile([], 50.0))
        self.assertIsNone(series.mean([]))

    def test_median_of_odd_length(self):
        self.assertEqual(series.median([3, 1, 2]), 2)


class MadTest(unittest.TestCase):
    def test_robust_spread_ignores_outlier(self):
        values = [1, 2, 3, 4, 100]
        self.assertEqual(series.mad(values), 1.0)

    def test_robust_upper_above_center(self):
        values = [10.0] * 20
        self.assertEqual(series.robust_upper(values, 4.0), 10.0)


class RollingMedianTest(unittest.TestCase):
    def test_constant_series_stays_constant(self):
        out = series.rolling_median([5.0] * 40, 5)
        self.assertEqual(set(out), {5.0})

    def test_single_spike_does_not_poison_the_baseline(self):
        values = [1.0] * 30
        values[15] = 100.0
        out = series.rolling_median(values, 5)
        self.assertEqual(out[15], 1.0)
        self.assertEqual(max(out), 1.0)

    def test_window_larger_than_series(self):
        out = series.rolling_median([1.0, 3.0], 9)
        self.assertEqual(out, [2.0, 2.0])

    def test_matches_naive_median(self):
        values = [5.0, 1.0, 9.0, 3.0, 7.0, 2.0, 8.0, 4.0, 6.0, 0.0]
        window = 3
        out = series.rolling_median(values, window)
        half = window // 2
        for i in range(len(values)):
            lo, hi = max(0, i - half), min(len(values), i + half + 1)
            self.assertAlmostEqual(out[i], series.median(values[lo:hi]), msg=f"i={i}")


class DecimateTest(unittest.TestCase):
    def test_short_series_is_untouched(self):
        self.assertIsNone(series.decimate_indices([1.0] * 100, 4000))

    def test_keeps_spike_index(self):
        values = [float(i) for i in range(10_000)]
        values[7777] = 99_999.0
        keep = series.decimate_indices(values, 4000)
        self.assertIsNotNone(keep)
        self.assertIn(7777, keep)
        self.assertLessEqual(len(keep), 4400)
        self.assertEqual(keep, sorted(keep))

    def test_take_is_identity_without_indices(self):
        self.assertEqual(series.take([1.0, 2.0], None), [1.0, 2.0])
        self.assertIsNone(series.take(None, [0]))


if __name__ == "__main__":
    unittest.main()
