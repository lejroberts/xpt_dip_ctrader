"""
Demonstrate every refusal. Do not assert that the gate exists; make it refuse.

Run:  python -m unittest discover -s tests -v
No MetaTrader5 required — risk.py is deliberately pure so these run anywhere,
including CI on Linux.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))

from risk import (OpenPosition, OrderIntent, RiskGate, RiskRefusal,  # noqa: E402
                  SymbolMeta, size_lots)

# IC Markets platinum, as the broker reports it. Note this is read from
# mt5.symbol_info at runtime — the values here are a plausible fixture, not a
# table the bot is allowed to trust.
XPT = SymbolMeta(name="XPTUSD", contract_size=100.0, volume_step=0.01,
                 volume_min=0.01, volume_max=50.0, digits=2, point=0.01,
                 stops_level_points=0)

EQUITY = 100_000.0


def gate(**kw) -> RiskGate:
    args = dict(symbol="XPTUSD", risk_frac=0.02, max_daily_loss=300.0,
                max_position_loss=400.0)
    args.update(kw)
    return RiskGate(**args)


def buy(price=1600.0, stop=1582.0, symbol="XPTUSD") -> OrderIntent:
    return OrderIntent(symbol=symbol, side="BUY", price=price, stop=stop)


def position(profit=0.0, ticket=1) -> OpenPosition:
    return OpenPosition(ticket=ticket, symbol="XPTUSD", side="BUY", volume=0.1,
                        open_price=1600.0, open_time=0, stop=1582.0, profit=profit)


class TestRefusals(unittest.TestCase):

    def refuses(self, code, intent, meta=XPT, equity=EQUITY, positions=(),
                daily=0.0, g=None):
        with self.assertRaises(RiskRefusal) as ctx:
            (g or gate()).check_entry(intent, meta, equity, positions, daily)
        self.assertEqual(ctx.exception.code, code, ctx.exception.detail)
        return ctx.exception

    # 1 -----------------------------------------------------------------
    def test_no_stop_at_all(self):
        self.refuses("NO_STOP", OrderIntent("XPTUSD", "BUY", 1600.0, 0.0))

    def test_stop_on_the_wrong_side(self):
        self.refuses("NO_STOP", buy(price=1600.0, stop=1610.0))

    def test_stop_equal_to_price(self):
        self.refuses("NO_STOP", buy(price=1600.0, stop=1600.0))

    def test_nan_stop(self):
        self.refuses("NO_STOP", OrderIntent("XPTUSD", "BUY", 1600.0, float("nan")))

    # 2 -----------------------------------------------------------------
    def test_short_is_refused(self):
        self.refuses("SHORT_FORBIDDEN",
                     OrderIntent("XPTUSD", "SELL", 1600.0, 1618.0))

    def test_short_stays_refused_even_with_a_valid_stop_and_room(self):
        # There is no combination of good inputs that makes a short acceptable.
        self.refuses("SHORT_FORBIDDEN",
                     OrderIntent("XPTUSD", "SELL", 1600.0, 1610.0),
                     daily=0.0, positions=())

    # 3 -----------------------------------------------------------------
    def test_never_adds_to_a_winner(self):
        self.refuses("WOULD_ADD", buy(), positions=[position(profit=+250.0)])

    def test_never_adds_to_a_loser(self):
        # The -$70,550 position in this account was built out of six of these.
        self.refuses("WOULD_ADD", buy(), positions=[position(profit=-9000.0)])

    # 4 -----------------------------------------------------------------
    def test_size_below_broker_minimum_is_refused_not_rounded_up(self):
        # 2% of $50,000 is $1,000. An $18 stop at 100 oz a lot risks $1,800 a lot,
        # so the budget buys 0.55 lots. With a 1.00 lot minimum the honest answer
        # is "no trade", not "trade 1.00 and risk 1.8x the budget".
        big_min = SymbolMeta(name="XPTUSD", contract_size=100.0, volume_step=1.0,
                             volume_min=1.0, volume_max=50.0, digits=2, point=0.01)
        self.refuses("SIZE_BELOW_MIN", buy(), meta=big_min, equity=50_000.0)

    def test_tiny_equity_is_refused(self):
        self.refuses("SIZE_BELOW_MIN", buy(), equity=500.0)

    # 5 -----------------------------------------------------------------
    def test_stop_inside_the_broker_minimum_distance_is_refused_not_widened(self):
        tight = SymbolMeta(name="XPTUSD", contract_size=100.0, volume_step=0.01,
                           volume_min=0.01, volume_max=50.0, digits=2, point=0.01,
                           stops_level_points=5000)      # 5000 * 0.01 = $50
        self.refuses("STOP_TOO_CLOSE", buy(price=1600.0, stop=1582.0), meta=tight)

    # 6 -----------------------------------------------------------------
    def test_daily_loss_cap_blocks_entries(self):
        self.refuses("DAILY_LOSS_CAP", buy(), daily=-300.0)

    def test_daily_loss_cap_blocks_when_beyond(self):
        self.refuses("DAILY_LOSS_CAP", buy(), daily=-1200.0)

    def test_daily_loss_just_short_of_the_cap_is_allowed(self):
        v = gate().check_entry(buy(), XPT, EQUITY, (), -299.99)
        self.assertGreater(v, 0)

    # misc --------------------------------------------------------------
    def test_wrong_symbol(self):
        self.refuses("SYMBOL_NOT_ALLOWED", buy(symbol="XAUUSD"))

    def test_absurd_risk_fraction_is_rejected_at_construction(self):
        with self.assertRaises(ValueError):
            gate(risk_frac=0.20)      # a fat-fingered 0.02
        with self.assertRaises(ValueError):
            gate(risk_frac=0.0)


class TestSizing(unittest.TestCase):

    def test_size_is_derived_from_the_stop(self):
        # 2% of 100,000 = $2,000. Stop $18 wide, 100 oz a lot -> $1,800 a lot.
        # 1.11 lots -> floored to 1.11.
        v = gate().check_entry(buy(price=1600.0, stop=1582.0), XPT, EQUITY, (), 0.0)
        self.assertAlmostEqual(v, 1.11, places=2)
        self.assertLessEqual(18.0 * 100.0 * v, EQUITY * 0.02 + 1e-6)

    def test_a_wider_stop_gives_a_smaller_position(self):
        narrow = gate().check_entry(buy(1600.0, 1591.0), XPT, EQUITY, (), 0.0)
        wide = gate().check_entry(buy(1600.0, 1564.0), XPT, EQUITY, (), 0.0)
        self.assertGreater(narrow, wide)
        # Both risk the same money. That is the whole point of sizing from the stop.
        self.assertAlmostEqual(9.0 * 100 * narrow, 36.0 * 100 * wide, delta=25.0)

    def test_contract_size_changes_everything(self):
        # The pairs bot shipped a table saying gold was 100 oz; the broker said 10.
        # Same stop, different contract size, 10x the position. Hence: never a table.
        ten = SymbolMeta("XPTUSD", 10.0, 0.01, 0.01, 50.0, 2, 0.01)
        hundred = SymbolMeta("XPTUSD", 100.0, 0.01, 0.01, 50.0, 2, 0.01)
        a = gate().check_entry(buy(), ten, EQUITY, (), 0.0)
        b = gate().check_entry(buy(), hundred, EQUITY, (), 0.0)
        self.assertAlmostEqual(a / b, 10.0, places=1)

    def test_rounding_never_exceeds_the_budget(self):
        for stop_width in (3.0, 7.5, 11.3, 18.0, 26.7, 41.2):
            v = size_lots(equity=EQUITY, risk_frac=0.02, distance=stop_width,
                          contract_size=100.0, volume_step=0.01,
                          volume_min=0.01, volume_max=50.0)
            self.assertLessEqual(stop_width * 100.0 * v, EQUITY * 0.02 + 1e-6,
                                 f"stop {stop_width} oversized")

    def test_volume_max_is_respected(self):
        v = size_lots(equity=100_000_000.0, risk_frac=0.02, distance=18.0,
                      contract_size=100.0, volume_step=0.01, volume_min=0.01,
                      volume_max=50.0)
        self.assertEqual(v, 50.0)


class TestWhileOpen(unittest.TestCase):

    def test_hard_loss_backstop_fires(self):
        g = gate(max_position_loss=400.0)
        self.assertFalse(g.hard_loss_breached(position(profit=-399.0)))
        self.assertTrue(g.hard_loss_breached(position(profit=-400.0)))
        self.assertTrue(g.hard_loss_breached(position(profit=-70_550.0)))

    def test_ratchet_moves_toward_price_only(self):
        self.assertEqual(RiskGate.ratchet(1582.0, 1590.0), 1590.0)   # tighten: yes
        self.assertEqual(RiskGate.ratchet(1590.0, 1582.0), 1590.0)   # loosen: no
        self.assertEqual(RiskGate.ratchet(1590.0, 1590.0), 1590.0)

    def test_ratchet_is_monotonic_over_a_whipsaw(self):
        stop = 1500.0
        for proposal in (1510, 1505, 1520, 1499, 1521, 1400, 1521):
            stop = RiskGate.ratchet(stop, float(proposal))
        self.assertEqual(stop, 1521.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
