"""Unit tests for the client's OffsetFilter (decision D1, task C1).

Synthetic (rtt_us, offset_us) samples only: no sockets, no clocks.
Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import unittest

from cddap.client import OffsetFilter, SYNC_WINDOW, BEST_SAMPLES


class TestOffsetFilterAvg(unittest.TestCase):
    def test_defaults_match_d1(self):
        self.assertEqual(SYNC_WINDOW, 16)
        self.assertEqual(BEST_SAMPLES, 4)
        f = OffsetFilter()
        self.assertEqual(f.mode, "avg")
        self.assertEqual(f.samples.maxlen, 16)

    def test_empty_filter_has_no_offset(self):
        self.assertIsNone(OffsetFilter().offset())

    def test_mean_of_four_lowest_rtt_samples(self):
        f = OffsetFilter()
        # the four lowest RTTs (100..400) carry offsets 10, 20, 30, 40 -> mean 25
        for rtt, off in [(900, 999), (100, 10), (800, -999), (200, 20),
                         (300, 30), (700, 500), (400, 40), (600, -500)]:
            f.add(rtt, off)
        self.assertEqual(f.offset(), 25)

    def test_fewer_than_four_samples_averages_what_it_has(self):
        f = OffsetFilter()
        f.add(100, 10)
        self.assertEqual(f.offset(), 10)
        f.add(200, 20)
        self.assertEqual(f.offset(), 15)

    def test_high_rtt_outlier_does_not_move_result(self):
        f = OffsetFilter()
        for rtt, off in [(100, 10), (110, 12), (120, 14), (130, 16)]:
            f.add(rtt, off)
        before = f.offset()
        f.add(50_000, 25_000)       # a 50 ms RTT sample with a wildly wrong offset
        self.assertEqual(f.offset(), before)

    def test_result_is_integer_microseconds(self):
        f = OffsetFilter()
        for rtt, off in [(100, 1), (200, 2), (300, 2), (400, 2)]:
            f.add(rtt, off)
        self.assertIsInstance(f.offset(), int)

    def test_window_rolls_oldest_out(self):
        f = OffsetFilter(size=4, best_n=1)
        f.add(10, 999)                   # best sample, but oldest
        for rtt in (100, 200, 300, 400):
            f.add(rtt, rtt)
        self.assertEqual(len(f.samples), 4)
        self.assertEqual(f.offset(), 100)  # the 10-us sample has rolled out

    def test_full_and_spread(self):
        f = OffsetFilter(size=3)
        f.add(100, 0)
        f.add(400, 0)
        self.assertFalse(f.full())
        f.add(250, 0)
        self.assertTrue(f.full())
        self.assertEqual(f.rtt_spread_us(), 300)


class TestOffsetFilterMin(unittest.TestCase):
    def test_min_mode_picks_single_lowest_rtt(self):
        f = OffsetFilter(mode="min")
        for rtt, off in [(300, 30), (100, 10), (200, 20), (400, 40)]:
            f.add(rtt, off)
        self.assertEqual(f.offset(), 10)

    def test_best_returns_lowest_rtt_sample(self):
        f = OffsetFilter()
        for rtt, off in [(300, 30), (100, 10), (200, 20)]:
            f.add(rtt, off)
        self.assertEqual(f.best(), (100, 10))

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):
            OffsetFilter(mode="median")


if __name__ == "__main__":
    unittest.main()
