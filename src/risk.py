"""
risk.py — the refusals. Every order in this repository passes through this module.

It refuses. It does not warn, it does not clamp, it does not "adjust and continue".
A refusal returns a missed trade. A warning returns a wrong trade. We prefer the
missed trade, every time.

Deliberately has NO MetaTrader5 import. It is pure arithmetic over plain dataclasses
so the refusal tests run anywhere — including a Linux box with no terminal installed.
The broker adapter (mt5_session.py) converts MT5 structures into these dataclasses.

The six refusals:
  1. NO_STOP           an entry without a stop price in the same request
  2. SHORT_FORBIDDEN   any sell-to-open on the traded symbol
  3. WOULD_ADD         any order while a position of ours is already open
  4. SIZE_BELOW_MIN    a stop-derived size that rounds below the broker minimum
  5. STOP_TOO_CLOSE    a stop inside the broker's minimum stop distance
  6. DAILY_LOSS_CAP    a new entry after the day's loss cap has been hit

plus two continuous checks that run while a position is open:
     hard_loss_breached()   dollar loss beyond the per-position ceiling
     ratchet()              a stop modification that would move the stop away from price
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Sequence


# --------------------------------------------------------------- data classes

@dataclass(frozen=True)
class SymbolMeta:
    """Everything about the instrument that affects size or stop placement.

    Every field comes from the broker at runtime (mt5.symbol_info). Nothing in
    this repository may hardcode a contract size. The pairs bot shipped a table
    saying gold was 100 oz and silver 5,000; the broker reported 10 and 500.
    """
    name: str
    contract_size: float        # units of the underlying per 1.00 lot
    volume_step: float
    volume_min: float
    volume_max: float
    digits: int
    point: float
    stops_level_points: int = 0   # minimum SL distance from price, in points
    freeze_level_points: int = 0


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: str                  # "BUY" or "SELL"
    price: float               # the price we expect to deal at
    stop: float                # MUST be populated. There is no valid None here.
    reason: str = ""


@dataclass(frozen=True)
class OpenPosition:
    ticket: int
    symbol: str
    side: str                  # "BUY" or "SELL"
    volume: float
    open_price: float
    open_time: int             # epoch seconds
    stop: float
    profit: float              # floating P&L in account currency


class RiskRefusal(Exception):
    """Raised instead of sending. `code` is stable and gets logged verbatim."""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


# --------------------------------------------------------------- the gate

class RiskGate:
    def __init__(
        self,
        *,
        symbol: str,
        risk_frac: float,
        max_daily_loss: float,
        max_position_loss: float,
        allow_short: bool = False,
        max_notional_mult: float = 10.0,
    ):
        if risk_frac <= 0 or risk_frac > 0.05:
            # 5% is not a recommendation, it is a structural ceiling. The configured
            # value is Leon's and lives in config.env; this only stops a typo
            # (0.2 for 0.02) from reaching the broker.
            raise ValueError(f"risk_frac {risk_frac} outside the hard band (0, 0.05]")
        if max_daily_loss <= 0 or max_position_loss <= 0:
            raise ValueError("loss caps must be positive dollar amounts")
        self.symbol = symbol
        self.risk_frac = risk_frac
        self.max_daily_loss = max_daily_loss
        self.max_position_loss = max_position_loss
        self.allow_short = allow_short
        self.max_notional_mult = max_notional_mult

    # ---------------------------------------------------------- coherence

    def validate_against_equity(self, equity: float) -> None:
        """Refuse to start on a combination of settings that cannot work.

        Found by the offline loop test, which is exactly what it is for. The
        per-position dollar backstop is meant to catch a stop that gapped, was
        rejected, or was removed. If it is SMALLER than the risk the stop itself
        represents, it fires on every ordinary losing trade and silently replaces
        the strategy's exit with a tighter one. The backtest then describes a
        system that is not the one running.

        The same arithmetic applies to the daily cap: a cap below one full
        stop-out means the bot stops trading after its first normal loss.
        """
        intended = equity * self.risk_frac
        if self.max_position_loss < intended * 1.2:
            raise ValueError(
                f"XPT_MAX_POSITION_LOSS ({self.max_position_loss:.0f}) is below "
                f"1.2x the risk one trade already takes "
                f"({self.risk_frac:.2%} of {equity:,.0f} = {intended:,.0f}). "
                "The backstop would pre-empt the strategy's own stop on every "
                f"trade. Set it to at least {intended * 1.5:,.0f}, or lower "
                "XPT_RISK_FRAC.")
        if self.max_daily_loss < intended * 1.2:
            raise ValueError(
                f"XPT_MAX_DAILY_LOSS ({self.max_daily_loss:.0f}) is below "
                f"1.2x one stop-out ({intended:,.0f}). The bot would halt after "
                f"its first normal loss. Set it to at least {intended * 2:,.0f}, "
                "or lower XPT_RISK_FRAC.")

    # ---------------------------------------------------------- entry

    def check_entry(
        self,
        intent: OrderIntent,
        meta: SymbolMeta,
        equity: float,
        open_positions: Sequence[OpenPosition],
        daily_pnl: float,
    ) -> float:
        """Returns the volume to send, or raises RiskRefusal. Never returns 0.0."""

        if intent.symbol != self.symbol:
            raise RiskRefusal(
                "SYMBOL_NOT_ALLOWED",
                f"this gate is bound to {self.symbol}, got {intent.symbol}")

        # 2. LONG ONLY
        if intent.side != "BUY":
            if not self.allow_short:
                raise RiskRefusal(
                    "SHORT_FORBIDDEN",
                    f"sell-to-open on {intent.symbol} is prohibited; "
                    "three independent tests found no edge on the short side")

        # 3. NEVER ADD
        ours = [p for p in open_positions if p.symbol == self.symbol]
        if ours:
            raise RiskRefusal(
                "WOULD_ADD",
                f"position {ours[0].ticket} is already open "
                f"({ours[0].volume} lots, floating {ours[0].profit:+.2f}); "
                "one entry, one exit")

        # 6. DAILY LOSS CAP  (checked before sizing so the log reads in order)
        if daily_pnl <= -self.max_daily_loss:
            raise RiskRefusal(
                "DAILY_LOSS_CAP",
                f"today's strategy P&L {daily_pnl:+.2f} is at or beyond "
                f"-{self.max_daily_loss:.2f}; exits still run, entries do not")

        # 1. NO STOP, NO ORDER
        if intent.stop is None or not math.isfinite(intent.stop) or intent.stop <= 0:
            raise RiskRefusal("NO_STOP", "entry has no stop price")
        if intent.side == "BUY" and intent.stop >= intent.price:
            raise RiskRefusal(
                "NO_STOP",
                f"stop {intent.stop} is not below the buy price {intent.price}")
        if intent.side == "SELL" and intent.stop <= intent.price:
            raise RiskRefusal(
                "NO_STOP",
                f"stop {intent.stop} is not above the sell price {intent.price}")

        distance = abs(intent.price - intent.stop)

        # 5. BROKER MINIMUM STOP DISTANCE
        # If the broker will not accept the stop we computed, we do NOT widen it.
        # Widening the stop silently increases the loss on the trade. We refuse.
        min_dist = meta.stops_level_points * meta.point
        if min_dist > 0 and distance < min_dist:
            raise RiskRefusal(
                "STOP_TOO_CLOSE",
                f"stop distance {distance:.2f} is inside the broker minimum "
                f"{min_dist:.2f} ({meta.stops_level_points} points); "
                "refusing rather than widening the stop")

        # 4. SIZE FROM THE STOP
        volume = size_lots(
            equity=equity,
            risk_frac=self.risk_frac,
            distance=distance,
            contract_size=meta.contract_size,
            volume_step=meta.volume_step,
            volume_min=meta.volume_min,
            volume_max=meta.volume_max,
        )
        if volume <= 0:
            per_lot = distance * meta.contract_size
            raise RiskRefusal(
                "SIZE_BELOW_MIN",
                f"{self.risk_frac:.2%} of {equity:.2f} is {equity * self.risk_frac:.2f}, "
                f"one lot risks {per_lot:.2f}, so the stop-derived size rounds below "
                f"the broker minimum {meta.volume_min}")

        # Belt and braces: recompute the dollar risk of what we are actually about
        # to send and refuse if rounding pushed it over the intended fraction.
        actual_risk = distance * meta.contract_size * volume
        ceiling = equity * self.risk_frac
        if actual_risk > ceiling * 1.0001:
            raise RiskRefusal(
                "RISK_FRAC_EXCEEDED",
                f"rounded size {volume} risks {actual_risk:.2f} against a "
                f"ceiling of {ceiling:.2f}")

        # 7. LEVERAGE SANITY.
        #
        # Read what this does and does not catch, because the first version of
        # it was sold as a unit-scale guard and a test proved it is not one.
        #
        # It CANNOT catch a wrong `contract_size`. Sizing divides by
        # contract_size and this multiplies by it, so a scale error cancels and
        # the notional comes out looking perfectly reasonable. The only thing
        # that catches a unit error is asking the BROKER what margin it wants
        # for the volume we are about to send — see verify_volume_scale() in the
        # adapters, which is an independent measurement rather than the same
        # arithmetic run twice.
        #
        # What it DOES catch is a position that is genuinely too large in the
        # units we believe in: a fat-fingered risk fraction, an unusually tight
        # stop, or an equity figure read from the wrong account. A stop-sized
        # position is inherently levered — about 2x equity at 2% risk on
        # platinum — so ten times equity never binds in normal operation.
        notional = intent.price * meta.contract_size * volume
        if notional > equity * self.max_notional_mult:
            raise RiskRefusal(
                "NOTIONAL_ABSURD",
                f"{volume} x {meta.contract_size:g} at {intent.price:.2f} is a "
                f"{notional:,.0f} position on {equity:,.0f} of equity "
                f"({notional / equity:.0f}x, cap {self.max_notional_mult:g}x). "
                "Suspect the risk fraction, the stop distance, or the equity "
                "figure — in that order.")

        return volume

    # ---------------------------------------------------------- while open

    def hard_loss_breached(self, position: OpenPosition) -> bool:
        """The backstop for a stop that was gapped, rejected or removed.

        Independent of the stop order itself. Checked on every pass, not only on
        bar close. The one position in this account that never got a stop is
        currently -$70,550; this is the control that would have prevented it.
        """
        return position.profit <= -self.max_position_loss

    @staticmethod
    def ratchet(current_stop: float, proposed_stop: float, side: str = "BUY") -> float:
        """A stop modification may only move toward price. Never away from it.

        Returns the stop to apply. If the proposal would loosen the stop it is
        discarded silently — this is not an error condition, it is the normal
        result on a bar that went against us.
        """
        if side == "BUY":
            return max(current_stop, proposed_stop)
        return min(current_stop, proposed_stop)


# --------------------------------------------------------------- sizing

def size_lots(
    *,
    equity: float,
    risk_frac: float,
    distance: float,
    contract_size: float,
    volume_step: float,
    volume_min: float,
    volume_max: float,
) -> float:
    """Lots such that a stop-out costs `risk_frac` of equity. Floored to the step.

    Returns 0.0 when the stop-derived size does not reach the broker minimum.
    That is a refusal, not a suggestion to round up: rounding up to volume_min
    would take a position larger than the risk budget allows.
    """
    if distance <= 0 or contract_size <= 0 or volume_step <= 0:
        return 0.0
    per_lot_risk = distance * contract_size
    raw = (equity * risk_frac) / per_lot_risk
    steps = math.floor(raw / volume_step + 1e-9)
    volume = round(steps * volume_step, 8)
    if volume < volume_min:
        return 0.0
    return min(volume, volume_max)
