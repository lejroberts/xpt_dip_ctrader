"""
The rule is frozen. These tests exist to prove it has not been edited.

The headline assertion is the fixture count: 30 signals over 651 bars of
data/pl_hourly.csv. If that number changes, either xpt_dip.py or the fixture was
altered. Do not update the expected number to match — find out what changed.

Run:  python -m unittest discover -s tests -v
"""
import csv
import datetime as dt
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import xpt_dip                                                     # noqa: E402
from xpt_dip import (Bar, WARMUP, evaluate, range_position, atr,   # noqa: E402
                     should_exit, trail)

FIXTURE = os.path.join(ROOT, "data", "pl_hourly.csv")

EXPECTED_SIGNALS = 30
EXPECTED_BARS = 651


def load_fixture():
    bars = []
    with open(FIXTURE, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            t = dt.datetime.strptime(r["utc"], "%Y-%m-%d %H:%M")
            bars.append(Bar(int(t.replace(tzinfo=dt.timezone.utc).timestamp()),
                            float(r["open"]), float(r["high"]),
                            float(r["low"]), float(r["close"])))
    return bars


class TestParametersAreFrozen(unittest.TestCase):
    """Each of these was chosen for a reason written down in the kickoff doc.
    A failure here means someone tuned the strategy."""

    def test_parameters(self):
        self.assertEqual(xpt_dip.TREND_HOURS, 72)
        self.assertEqual(xpt_dip.TREND_SLOPE_H, 24)
        self.assertEqual(xpt_dip.DIP_HOURS, 24)
        self.assertEqual(xpt_dip.DIP_DEPTH, 0.40)
        self.assertEqual(xpt_dip.ATR_HOURS, 24)
        self.assertEqual(xpt_dip.STOP_ATR_MULT, 1.45)
        self.assertEqual(xpt_dip.MAX_HOLD_H, 72)
        self.assertEqual(xpt_dip.WARMUP, 106)


class TestFixture(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.bars = load_fixture()

    def test_signal_count_is_unchanged(self):
        tested = len(self.bars) - WARMUP
        fires = sum(1 for i in range(WARMUP, len(self.bars))
                    if evaluate(self.bars, i).action == "BUY")
        self.assertEqual(tested, EXPECTED_BARS,
                         "the fixture changed — do not update this number")
        self.assertEqual(fires, EXPECTED_SIGNALS,
                         "the rule or the fixture changed — investigate, "
                         "do not update this number")

    def test_signal_rate_is_in_the_expected_band(self):
        fires = sum(1 for i in range(WARMUP, len(self.bars))
                    if evaluate(self.bars, i).action == "BUY")
        rate = fires / (len(self.bars) - WARMUP)
        # The two-year backtest fired on 4.6% of hours. Several a day is a bug.
        self.assertTrue(0.02 <= rate <= 0.09, f"signal rate {rate:.1%}")

    def test_every_buy_carries_a_stop_below_the_price(self):
        for i in range(WARMUP, len(self.bars)):
            s = evaluate(self.bars, i)
            if s.action == "BUY":
                self.assertGreater(s.stop, 0.0)
                self.assertLess(s.stop, s.price)
                self.assertAlmostEqual(s.price - s.stop, 1.45 * s.atr, places=6)

    def test_it_never_returns_anything_but_buy_or_flat(self):
        actions = {evaluate(self.bars, i).action
                   for i in range(WARMUP, len(self.bars))}
        self.assertTrue(actions <= {"BUY", "FLAT"}, actions)

    def test_warmup_bars_are_flat(self):
        for i in range(0, WARMUP):
            self.assertEqual(evaluate(self.bars, i).action, "FLAT")


class TestPureFunctions(unittest.TestCase):

    @staticmethod
    def ramp(n, start=1000.0, step=1.0, width=2.0):
        return [Bar(i * 3600, start + i * step, start + i * step + width,
                    start + i * step - width, start + i * step) for i in range(n)]

    def test_range_position_at_the_extremes(self):
        bars = self.ramp(30)
        # A pure uptrend closes at the top of its own range.
        self.assertGreater(range_position(bars, 29), 0.9)
        down = list(reversed([Bar(i * 3600, b.o, b.h, b.l, b.c)
                              for i, b in enumerate(self.ramp(30))]))
        down = [Bar(i * 3600, b.o, b.h, b.l, b.c) for i, b in enumerate(down)]
        self.assertLess(range_position(down, 29), 0.1)

    def test_no_signal_in_a_pure_uptrend(self):
        # Price is above a rising average, but there is no dip. Both conditions
        # are required; this is an interaction, not a main effect.
        bars = self.ramp(200)
        self.assertEqual(evaluate(bars, 199).action, "FLAT")

    def test_no_signal_in_a_downtrend_however_deep_the_dip(self):
        bars = self.ramp(200, start=2000.0, step=-1.0)
        self.assertEqual(evaluate(bars, 199).action, "FLAT")

    def test_trail_only_ever_ratchets_up(self):
        bars = self.ramp(120)
        stop = 1000.0
        prev = stop
        for i in range(30, 120):
            stop = trail(stop, bars, 30, i)
            self.assertGreaterEqual(stop, prev)
            prev = stop

    def test_trail_does_not_loosen_when_price_falls_back(self):
        up = self.ramp(60)
        down = [Bar((60 + i) * 3600, 1060 - i, 1062 - i, 1058 - i, 1060 - i)
                for i in range(40)]
        bars = up + down
        stop = trail(0.0, bars, 10, 59)
        peak_stop = stop
        for i in range(60, 100):
            stop = trail(stop, bars, 10, i)
        self.assertGreaterEqual(stop, peak_stop)

    def test_should_exit_on_the_stop(self):
        bars = self.ramp(120)
        hit, why = should_exit(bars, 10, 50, bars[50].l + 0.5)
        self.assertTrue(hit)
        self.assertEqual(why, "stop")

    def test_should_exit_on_max_hold(self):
        bars = self.ramp(200)
        hit, why = should_exit(bars, 10, 10 + xpt_dip.MAX_HOLD_H, 0.0)
        self.assertTrue(hit)
        self.assertEqual(why, "max hold")
        hit, _ = should_exit(bars, 10, 10 + xpt_dip.MAX_HOLD_H - 1, 0.0)
        self.assertFalse(hit)

    def test_atr_is_positive_on_real_bars(self):
        bars = load_fixture()
        self.assertGreater(atr(bars, 200), 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
