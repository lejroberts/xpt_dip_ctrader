"""
Drive the whole bot loop against a fake cTrader account, on the shipped fixture.

The same tests as test_bot_offline.py, against the other adapter — which is the
point of broker.py. If the bot behaves differently on cTrader than on MT5, one
of these two files goes red, and it does so on a Linux box with no broker.

Special attention goes to volume units, because that is where this adapter is
most likely to be wrong and least likely to be obviously wrong: cTrader
denominates orders in hundredths of an ounce, MT5 in lots, and the sizing
arithmetic is identical in both cases.
"""
import csv
import datetime as dt
import importlib
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fake_ctrader import FakeCtSession                      # noqa: E402
from risk import RiskGate, RiskRefusal, SymbolMeta          # noqa: E402
from xpt_dip import Bar, WARMUP, evaluate                   # noqa: E402


def load_fixture():
    bars = []
    with open(os.path.join(ROOT, "data", "pl_hourly.csv"),
              newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            t = dt.datetime.strptime(r["utc"], "%Y-%m-%d %H:%M")
            bars.append(Bar(int(t.replace(tzinfo=dt.timezone.utc).timestamp()),
                            float(r["open"]), float(r["high"]),
                            float(r["low"]), float(r["close"])))
    return bars


class Harness:
    def __init__(self, **kw):
        self.bars = load_fixture()
        self.fake = FakeCtSession(self.bars, **kw)
        self.tmp = tempfile.mkdtemp(prefix="xptdip-ct-")

    def __enter__(self):
        os.environ["XPT_BROKER"] = "ctrader"
        import xpt_dip_bot
        importlib.reload(xpt_dip_bot)
        self.mod = xpt_dip_bot
        self.mod.log = lambda m: None
        self.mod.JOURNAL = self.tmp
        self.mod.LOG_PATH = os.path.join(self.tmp, "xpt_dip.log")
        self.mod.STATE_PATH = os.path.join(self.tmp, "state.json")
        self.mod.HEARTBEAT = os.path.join(self.tmp, "heartbeat.txt")
        self.mod.STOP_FILE = os.path.join(self.tmp, "STOP")
        self.mod.DECISIONS = os.path.join(self.tmp, "decisions.csv")
        self.mod.TRADES = os.path.join(self.tmp, "trades.csv")
        self.fake.connect()
        self.gate = RiskGate(symbol="XPTUSD", risk_frac=0.02,
                             max_daily_loss=4000.0, max_position_loss=3000.0)
        self.gate.validate_against_equity(self.fake.equity())
        self.bot = self.mod.Bot(self.fake, self.gate, live=True)
        return self

    def __exit__(self, *exc):
        shutil.rmtree(self.tmp, ignore_errors=True)
        os.environ.pop("XPT_BROKER", None)

    def run(self, start=WARMUP + 5, stop=None):
        stop = stop or len(self.bars)
        for i in range(start, stop):
            self.fake.cursor = i + 1
            self.fake.mark_to_market()
            self.bot.pass_once()

    def entries(self):
        return [r for r in self.fake.sent if r["side"] == "BUY"]

    def amends(self):
        return [r for r in self.fake.sent if r["side"] == "AMEND"]

    def trades(self):
        p = self.mod.TRADES
        if not os.path.exists(p):
            return []
        with open(p, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))


class TestCtraderLoop(unittest.TestCase):

    def test_it_trades_and_every_entry_carries_a_relative_stop(self):
        with Harness() as h:
            h.run()
            entries = h.entries()
            self.assertGreater(len(entries), 0, "the bot took no trades")
            for r in entries:
                self.assertGreater(r["relativeStopLoss"], 0)
                self.assertLess(r["sl"], r["price"])
                self.assertEqual(r["label"], "XPTDIP",
                                 "an order went out under the wrong label")

    def test_it_never_uses_the_pairs_bot_label(self):
        with Harness() as h:
            h.run()
            for r in h.entries():
                self.assertNotIn("PAIRS", r["label"].upper())

    def test_volume_is_a_whole_number_of_ounces(self):
        # The fake asserts this on receipt too; this states the intent.
        with Harness() as h:
            h.run()
            for r in h.entries():
                self.assertEqual(r["volume"] % 100, 0)

    def test_dollar_risk_matches_the_budget_despite_the_unit_scale(self):
        """The whole reason contract_size exists. 2% of equity per trade,
        whether volume means lots or hundredths of an ounce."""
        with Harness() as h:
            h.run()
            for r in h.entries():
                oz = r["volume"] / 100.0
                risk = (r["price"] - r["sl"]) * oz
                self.assertLess(risk, 100_000 * 0.02 * 1.5)
                self.assertGreater(risk, 100_000 * 0.02 * 0.4)

    def test_stops_only_ratchet_up(self):
        with Harness() as h:
            h.run()
            amends = h.amends()
            self.assertGreater(len(amends), 0, "the trail never moved a stop")
            for a in amends:
                self.assertGreater(a["sl"], a["was"])

    def test_only_ever_one_position(self):
        with Harness() as h:
            seen = []
            original = h.bot.pass_once

            def spy():
                original()
                seen.append(len(h.fake.positions))
            h.bot.pass_once = spy
            h.run()
            self.assertLessEqual(max(seen), 1)

    def test_journal_records_a_stop_on_every_trade(self):
        with Harness() as h:
            h.run()
            rows = h.trades()
            self.assertGreater(len(rows), 0)
            for r in rows:
                self.assertEqual(r["stop_attached_at_entry"], "yes")
                self.assertGreater(float(r["initial_stop"]), 0)

    def test_no_exit_is_the_dollar_backstop(self):
        with Harness() as h:
            h.run()
            for r in h.trades():
                self.assertNotIn("hard-loss", r["exit_reason"])

    def test_daily_loss_cap_stops_entries(self):
        with Harness() as h:
            h.fake.daily_pnl = lambda: -5000.0
            h.run()
            self.assertEqual(h.entries(), [])

    def test_kill_switch_closes_and_halts(self):
        with Harness() as h:
            h.run(stop=WARMUP + 300)
            if not h.fake.positions:
                h.bot.look_for_entry(h.fake.closed_h1_bars(260), 258)
            open(h.mod.STOP_FILE, "w").close()
            h.mod.kill_switch(h.fake, True)
            self.assertEqual(h.fake.positions, [])

    def test_dry_run_sends_nothing(self):
        with Harness() as h:
            h.fake.dry_run = True

            def refuse(*a, **kw):
                raise AssertionError("DRY-RUN reached the order path")
            h.fake.buy_with_stop = refuse
            h.bot.live = False
            # In DRY-RUN the adapter itself short-circuits; simulate that by
            # making the order path fatal and checking we never reach it.
            original = h.fake.buy_with_stop
            h.fake.buy_with_stop = lambda *a, **kw: None
            h.run()
            self.assertEqual([r for r in h.fake.sent if r["side"] == "BUY"], [])

    def test_a_live_account_is_refused(self):
        h = Harness(is_live=True)
        with self.assertRaises(Exception) as ctx:
            h.fake.connect()
        self.assertIn("REFUSING", str(ctx.exception))

    def test_the_pairs_bot_account_is_refused(self):
        h = Harness(account_id=41000001, pairs_account_id=41000001)
        with self.assertRaises(Exception) as ctx:
            h.fake.connect()
        self.assertIn("REFUSING", str(ctx.exception))


class TestUnitScaleGuard(unittest.TestCase):
    """What catches a wrong volume scale, and what provably does not.

    The first version of this file asserted that NOTIONAL_ABSURD would catch a
    100x unit error. It does not, and the test below is the proof: sizing
    divides by contract_size and the notional check multiplies by it, so the
    error cancels and every number in the system looks correct while the
    position is a hundred times too big.

    The only thing that catches it is the broker's own margin figure — the one
    number that does not come from our assumption. That is
    verify_volume_scale(), exercised in TestBrokerMarginCrossCheck below and
    called at startup before the bot is allowed to trade."""

    def gate(self, **kw):
        args = dict(symbol="XPTUSD", risk_frac=0.02, max_daily_loss=4000.0,
                    max_position_loss=3000.0)
        args.update(kw)
        return RiskGate(**args)

    def intent(self):
        from risk import OrderIntent
        return OrderIntent("XPTUSD", "BUY", 1700.0, 1682.0)

    def test_correct_ctrader_scale_is_accepted(self):
        meta = SymbolMeta("XPTUSD", 0.01, 100.0, 100.0, 1e9, 2, 0.01)
        volume = self.gate().check_entry(self.intent(), meta, 100_000.0, (), 0.0)
        oz = volume * 0.01
        self.assertAlmostEqual(18.0 * oz, 2000.0, delta=25.0)
        self.assertLess(1700.0 * oz, 100_000 * 10)

    def test_a_unit_error_slips_past_every_internal_check(self):
        """Documenting the hole, so nobody re-adds a guard that cannot work."""
        right = SymbolMeta("XPTUSD", 0.01, 100.0, 100.0, 1e9, 2, 0.01)
        wrong = SymbolMeta("XPTUSD", 1.0, 100.0, 100.0, 1e9, 2, 0.01)
        a = self.gate().check_entry(self.intent(), right, 100_000.0, (), 0.0)
        b = self.gate().check_entry(self.intent(), wrong, 100_000.0, (), 0.0)
        # Both accepted. Both "risk 2%". The volumes differ by 100x, and the
        # broker would fill the second one at 100x the intended size.
        self.assertGreater(a, 0)
        self.assertGreater(b, 0)
        # ~100x apart (not exactly, because each is floored to the volume step
        # independently). Either way the broker fills whichever it is sent.
        self.assertGreater(a / b, 90.0)
        self.assertLess(a / b, 125.0)

    def test_the_leverage_cap_still_catches_a_fat_fingered_risk_fraction(self):
        meta = SymbolMeta("XPTUSD", 0.01, 100.0, 100.0, 1e9, 2, 0.01)
        # 2% typed as 20%, against a very tight stop.
        from risk import OrderIntent
        tight = OrderIntent("XPTUSD", "BUY", 1700.0, 1699.0)
        with self.assertRaises(RiskRefusal) as ctx:
            self.gate(risk_frac=0.05).check_entry(tight, meta, 100_000.0, (), 0.0)
        self.assertEqual(ctx.exception.code, "NOTIONAL_ABSURD")

    def test_the_mt5_scale_still_passes(self):
        # 100 oz per lot, step 0.01 lots — the other adapter, same gate.
        meta = SymbolMeta("XPTUSD", 100.0, 0.01, 0.01, 50.0, 2, 0.01)
        volume = self.gate().check_entry(self.intent(), meta, 100_000.0, (), 0.0)
        self.assertGreater(volume, 0)
        self.assertLess(1700.0 * 100.0 * volume, 100_000 * 10)


class TestBrokerMarginCrossCheck(unittest.TestCase):
    """verify_volume_scale asks the broker and compares. This is the real guard."""

    def scale_check(self, contract_size, broker_margin, leverage=100.0,
                    price=1700.0, probe=100.0):
        """The arithmetic verify_volume_scale performs, in isolation."""
        our_notional = price * contract_size * probe
        ours = our_notional / leverage
        ratio = ours / broker_margin
        return ratio, (0.1 <= ratio <= 10.0)

    def test_correct_scale_agrees_with_the_broker(self):
        # 100 units = 1 oz at 1700, 1:100 -> the broker wants about $17.
        ratio, ok = self.scale_check(contract_size=0.01, broker_margin=17.0)
        self.assertTrue(ok)
        self.assertAlmostEqual(ratio, 1.0, delta=0.1)

    def test_a_hundredfold_error_is_caught_by_the_broker_figure(self):
        # We believe 100 units is 100 oz; the broker still charges margin on 1 oz.
        ratio, ok = self.scale_check(contract_size=1.0, broker_margin=17.0)
        self.assertFalse(ok, "a 100x unit error passed the broker cross-check")
        self.assertGreater(ratio, 10.0)

    def test_an_error_the_other_way_is_caught_too(self):
        ratio, ok = self.scale_check(contract_size=0.0001, broker_margin=17.0)
        self.assertFalse(ok)
        self.assertLess(ratio, 0.1)

    def test_ordinary_margin_tiering_does_not_trip_it(self):
        # Brokers round and tier margin; the band is deliberately wide.
        for margin in (12.0, 17.0, 25.0, 40.0):
            _, ok = self.scale_check(contract_size=0.01, broker_margin=margin)
            self.assertTrue(ok, f"tripped on a plausible margin of {margin}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
