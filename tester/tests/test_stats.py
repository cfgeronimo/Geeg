"""Statistics: the paired bootstrap (2,000 resamples, 95 percent, seeded) on data with a known answer."""

from __future__ import annotations

import random
import unittest

from geeg_tester.stats import CONFIDENCE, RESAMPLES, includes_zero, paired_bootstrap


class Bootstrap(unittest.TestCase):
    def test_the_defaults_are_two_thousand_resamples_at_95_percent(self) -> None:
        interval = paired_bootstrap([0.0, 1.0], [0.0, 1.0])
        self.assertEqual((interval.resamples, interval.confidence), (RESAMPLES, CONFIDENCE))
        self.assertEqual((RESAMPLES, CONFIDENCE), (2000, 0.95))

    def test_a_constant_shift_gives_an_interval_of_exactly_that_shift(self) -> None:
        baseline = [0.5, 0.25, 0.75, 1.0, 0.0] * 4
        interval = paired_bootstrap(baseline, [value + 0.2 for value in baseline])
        self.assertAlmostEqual(interval.effect, 0.2)
        self.assertAlmostEqual(interval.low, 0.2)
        self.assertAlmostEqual(interval.high, 0.2)
        self.assertFalse(includes_zero(interval))

    def test_no_effect_gives_an_interval_that_contains_zero(self) -> None:
        baseline = [0.5] * 20
        candidate = [0.6, 0.4] * 10
        interval = paired_bootstrap(baseline, candidate)
        self.assertAlmostEqual(interval.effect, 0.0)
        self.assertLess(interval.low, 0.0)
        self.assertGreater(interval.high, 0.0)
        self.assertTrue(includes_zero(interval))

    def test_identical_runs_give_zero_wide_at_zero_and_count_as_including_zero(self) -> None:
        interval = paired_bootstrap([0.9] * 10, [0.9] * 10)
        self.assertEqual((interval.effect, interval.low, interval.high), (0.0, 0.0, 0.0))
        self.assertTrue(includes_zero(interval))

    def test_a_noisy_real_effect_is_found_and_bracketed(self) -> None:
        rng = random.Random(7)
        baseline = [rng.random() for _ in range(100)]
        candidate = [value + 0.3 + rng.gauss(0, 0.05) for value in baseline]
        interval = paired_bootstrap(baseline, candidate, seed=3)
        self.assertFalse(includes_zero(interval))
        self.assertLess(interval.low, 0.3)
        self.assertGreater(interval.high, 0.29)
        self.assertLess(interval.high - interval.low, 0.05)

    def test_a_worse_candidate_has_an_interval_below_zero(self) -> None:
        interval = paired_bootstrap([1.0, 0.9, 1.0, 0.8] * 5, [0.5, 0.4, 0.6, 0.3] * 5)
        self.assertLess(interval.high, 0.0)

    def test_the_same_data_and_seed_give_the_same_interval(self) -> None:
        baseline = [0.1, 0.5, 0.9, 0.4, 0.7]
        candidate = [0.2, 0.4, 1.0, 0.6, 0.7]
        self.assertEqual(paired_bootstrap(baseline, candidate, seed=11), paired_bootstrap(baseline, candidate, seed=11))

    def test_unpaired_or_empty_data_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            paired_bootstrap([1.0], [1.0, 2.0])
        with self.assertRaises(ValueError):
            paired_bootstrap([], [])


if __name__ == "__main__":
    unittest.main()
