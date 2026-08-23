"""
Drive the whole bot loop against a fake terminal, on the shipped fixture.

This is the test that would have caught the defects this project is trying not to
repeat: an order sent without a stop, a stop that loosens, a position added to, a
trade sized off a hardcoded contract size. None of it needs Windows.

Run:  python -m unittest discover -s tests -v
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

from fake_mt5 import FakeMT5                                   # noqa: E402
from xpt_dip import Bar, WARMUP, evaluate                      # noqa: E402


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


class BotHarness:
    """Installs the fake terminal, redirects the journal to a temp dir, and
    reloads the bot module so its module-level paths point there."""

    def __init__(self, **fake_kw):
        self.bars = load_fixture()
        self.fake = FakeMT5(self.bars, **fake_kw)
        self.tmp = tempfile.mkdtemp(prefix="xptdip-test-")

    def __enter__(self):
        sys.modules["MetaTrader5"] = self.fake
        os.environ["XPT_BROKER"] = "mt5"
        import mt5_session
        import xpt_dip_bot
        importlib.reload(mt5_session)
        importlib.reload(xpt_dip_bot)
        self.mod = xpt_dip_bot
        self.mod.log = lambda m: None          # keep the test output readable
        # Point every journal artefact at the temp dir.
        self.mod.JOURNAL = self.tmp
        self.mod.LOG_PATH = os.path.join(self.tmp, "xpt_dip.log")
        self.mod.STATE_PATH = os.path.join(self.tmp, "state.json")
        self.mod.HEARTBEAT = os.path.join(self.tmp, "heartbeat.txt")
        self.mod.STOP_FILE = os.path.join(self.tmp, "STOP")
        self.mod.DECISIONS = os.path.join(self.tmp, "decisions.csv")
        self.mod.TRADES = os.path.join(self.tmp, "trades.csv")

        from risk import RiskGate
        self.session = mt5_session.Mt5Session("XPTUSD", dry_run=False,
                                              log=lambda m: None)
        self.session.connect()
        self.gate = RiskGate(symbol="XPTUSD", risk_frac=0.02,
                             max_daily_loss=4000.0, max_position_loss=3000.0)
        self.gate.validate_against_equity(self.session.equity())
        self.bot = self.mod.Bot(self.session, self.gate, live=True)
        return self

    def __exit__(self, *exc):
        sys.modules.pop("MetaTrader5", None)
        os.environ.pop("XPT_BROKER", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run(self, start=WARMUP + 5, stop=None):
        """Replay the fixture one hour at a time through the real bot loop."""
        stop = stop or len(self.bars)
        for i in range(start, stop):
            self.fake.cursor = i + 1        # bar i is the newest CLOSED bar
            self.fake.mark_to_market()
            self.bot.pass_once()

    def entries(self):
        return [r for r in self.fake.sent
                if r.get("action") == self.fake.TRADE_ACTION_DEAL
                and r.get("position") is None]

    def stop_moves(self):
        return [r for r in self.fake.sent
                if r.get("action") == self.fake.TRADE_ACTION_SLTP]

    def trades(self):
        p = self.mod.TRADES
        if not os.path.exists(p):
            return []
        with open(p, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))


class TestBotLoop(unittest.TestCase):

    def test_it_trades_and_every_entry_carries_its_stop(self):
        with BotHarness() as h:
            h.run()
            entries = h.entries()
            self.assertGreater(len(entries), 0, "the bot took no trades at all")
            for r in entries:
                self.assertIn("sl", r, "an entry request had no sl key")
                self.assertTrue(r["sl"], "an entry request had an empty sl")
                self.assertLess(r["sl"], r["price"],
                                "stop was not below the buy price")
                self.assertEqual(r["type"], h.fake.ORDER_TYPE_BUY)

    def test_the_journal_records_a_stop_on_every_trade(self):
        with BotHarness() as h:
            h.run()
            rows = h.trades()
            self.assertGreater(len(rows), 0)
            for r in rows:
                self.assertEqual(r["stop_attached_at_entry"], "yes")
                self.assertTrue(float(r["initial_stop"]) > 0)

    def test_it_never_holds_two_positions(self):
        with BotHarness() as h:
            seen = []
            original = h.bot.pass_once

            def spy():
                original()
                seen.append(len(h.fake.positions))
            h.bot.pass_once = spy
            h.run()
            self.assertLessEqual(max(seen), 1, "more than one position was open")

    def test_it_never_sends_a_sell_to_open(self):
        # fake_mt5 raises on a sell-to-open, so reaching the end is the assertion.
        with BotHarness() as h:
            h.run()
            for r in h.entries():
                self.assertNotEqual(r["type"], h.fake.ORDER_TYPE_SELL)

    def test_stops_only_ever_ratchet_up(self):
        with BotHarness() as h:
            h.run()
            moves = h.stop_moves()
            self.assertGreater(len(moves), 0, "the trail never moved a stop")
            by_ticket = {}
            for m in moves:
                prev = by_ticket.get(m["position"])
                if prev is not None:
                    self.assertGreater(m["sl"], prev,
                                       "a stop modification loosened the stop")
                by_ticket[m["position"]] = m["sl"]

    def test_size_comes_from_the_broker_contract_size(self):
        # Same fixture, same rule, contract size 10 instead of 100. If anything
        # in the path used a hardcoded 100, these would come out identical.
        with BotHarness(contract_size=100.0) as h:
            h.run(stop=WARMUP + 260)
            a = [r["volume"] for r in h.entries()]
        with BotHarness(contract_size=10.0) as h:
            h.run(stop=WARMUP + 260)
            b = [r["volume"] for r in h.entries()]
        self.assertTrue(a and b and len(a) == len(b))
        for x, y in zip(a, b):
            self.assertAlmostEqual(y / x, 10.0, places=1)

    def test_risk_per_trade_never_exceeds_the_budget(self):
        with BotHarness() as h:
            h.run()
            for r in h.entries():
                risk = (r["price"] - r["sl"]) * r["volume"] * 100.0
                # equity moves as trades close, so bound against the start value
                self.assertLess(risk, 100_000.0 * 0.02 * 1.5)

    def test_every_exit_is_the_stop_or_max_hold(self):
        """With coherent caps, the dollar backstop must never be the exit.

        It fired on every trade the first time this test ran, because the
        default per-position cap ($400) was smaller than the risk 2% of a
        $100k account already takes ($2,000). That defect is now refused at
        startup by RiskGate.validate_against_equity; this test is the guard.
        """
        with BotHarness() as h:
            h.run()
            reasons = {r["exit_reason"] for r in h.trades()}
            self.assertTrue(reasons, "no trades closed")
            for r in reasons:
                self.assertNotIn("hard-loss", r,
                                 "the dollar backstop replaced the strategy's stop")
                self.assertTrue("sl" in r or "hold" in r or "stop" in r, r)

    def test_incoherent_caps_are_refused_at_startup(self):
        from risk import RiskGate
        g = RiskGate(symbol="XPTUSD", risk_frac=0.02,
                     max_daily_loss=300.0, max_position_loss=400.0)
        with self.assertRaises(ValueError):
            g.validate_against_equity(100_000.0)
        # and the same caps are fine on an account small enough for them
        RiskGate(symbol="XPTUSD", risk_frac=0.02, max_daily_loss=300.0,
                 max_position_loss=400.0).validate_against_equity(10_000.0)

    def test_kill_switch_closes_and_halts(self):
        with BotHarness() as h:
            h.run(stop=WARMUP + 300)
            # force a position if the fixture happened not to leave one open
            if not h.fake.positions:
                h.bot.look_for_entry(h.session.closed_h1_bars(260), 258)
            open(h.mod.STOP_FILE, "w").close()
            self.mod = h.mod
            h.mod.kill_switch(h.session, True)
            self.assertEqual(h.fake.positions, [],
                             "the kill switch left a position open")

    def test_daily_loss_cap_stops_new_entries(self):
        with BotHarness() as h:
            h.session.daily_pnl = lambda: -5000.0    # past the -4,000 cap
            h.run()
            self.assertEqual(h.entries(), [],
                             "entries were taken past the daily loss cap")

    def test_it_refuses_a_non_demo_account(self):
        from mt5_session import Mt5Error, Mt5Session
        bars = load_fixture()
        sys.modules["MetaTrader5"] = FakeMT5(bars, trade_mode=2)   # REAL
        try:
            with self.assertRaises(Mt5Error) as ctx:
                Mt5Session("XPTUSD", dry_run=True, log=lambda m: None).connect()
            self.assertIn("REFUSING", str(ctx.exception))
        finally:
            sys.modules.pop("MetaTrader5", None)

    def test_dry_run_sends_nothing(self):
        with BotHarness() as h:
            h.session.dry_run = True
            h.bot.live = False
            h.run()
            self.assertEqual(h.fake.sent, [],
                             "DRY-RUN reached order_send")

    def test_signal_count_through_the_bot_matches_the_rule(self):
        """The bot must not filter, add to, or reorder the rule's signals."""
        bars = load_fixture()
        direct = sum(1 for i in range(WARMUP + 5, len(bars))
                     if evaluate(bars, i).action == "BUY")
        with BotHarness() as h:
            h.run()
            rows = []
            with open(h.mod.DECISIONS, newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
        through_bot = sum(1 for r in rows if r["action"] in ("BUY", "REFUSED"))
        # The bot skips evaluation while a position is open, so it sees fewer or
        # equal signals — never more. More would mean it invented one.
        self.assertLessEqual(through_bot, direct)
        self.assertGreater(through_bot, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
