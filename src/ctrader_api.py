"""
ctrader_api.py — thin, correct wrapper over the cTrader Open API protobuf messages.

Everything that touches protobuf field names, enums or price/money scaling lives here, so the
trading logic in pairs_ctrader.py stays readable and the fiddly bits are testable in one place.

Verified against ctrader-open-api 0.9.2 / protobuf 3.20.x message definitions:
  * ProtoOAGetTrendbarsReq.period is an ENUM (ProtoOATrendbarPeriod.M5 == 5), not the string "M5".
  * ProtoOAGetTrendbarsRes carries `trendbar` (repeated), not `bar`.
  * ProtoOASymbolByIdReq.symbolId is REPEATED -> use .append()/.extend().
  * Trendbar prices are int64 scaled by 1e5: close = (low + deltaClose) / 1e5.
  * Money fields (grossProfit, commission, swap, unrealized PnL) are scaled by moneyDigits.
  * Order/position volume is in 1/100 of the base asset unit ("centi-units").
  * ProtoOAPosition has no symbolName/label/tradeSide — those live on position.tradeData.
"""
from __future__ import annotations

from ctrader_open_api import Client, Protobuf, TcpProtocol, EndPoints
from ctrader_open_api.messages import OpenApiMessages_pb2 as MSG
from ctrader_open_api.messages import OpenApiModelMessages_pb2 as MODEL  # re-exported for callers

PRICE_SCALE = 100000.0          # trendbar int prices are price * 1e5
VOLUME_SCALE = 100              # order volume is in 1/100 of a base-asset unit

M5 = MODEL.ProtoOATrendbarPeriod.Value("M5")
BUY = MODEL.ProtoOATradeSide.Value("BUY")
SELL = MODEL.ProtoOATradeSide.Value("SELL")
MARKET = MODEL.ProtoOAOrderType.Value("MARKET")
TRADING_ENABLED = MODEL.ProtoOATradingMode.Value("ENABLED")
POSITION_OPEN = MODEL.ProtoOAPositionStatus.Value("POSITION_STATUS_OPEN")
ORDER_FILLED = MODEL.ProtoOAExecutionType.Value("ORDER_FILLED")
ORDER_REJECTED = MODEL.ProtoOAExecutionType.Value("ORDER_REJECTED")


class ApiError(RuntimeError):
    """A ProtoOAErrorRes came back where a normal response was expected."""

    def __init__(self, code, description=""):
        self.code = str(code)
        self.description = description or ""
        super().__init__(f"{self.code}: {self.description}".strip())

    @property
    def is_token_problem(self) -> bool:
        c = self.code.upper()
        return "TOKEN" in c or "AUTH" in c or "NOT_AUTHORIZED" in c


def build_client(host_env: str) -> Client:
    """Return a Client pointed at the demo or live protobuf endpoint.

    Switching between paper and funded trading is purely a config change (CT_HOST). The account
    identity is separately cross-checked against the token in pairs_ctrader.verify_account().
    """
    host_env = (host_env or "demo").strip().lower()
    if host_env not in ("demo", "live"):
        raise SystemExit(f"CT_HOST must be 'demo' or 'live' (got {host_env!r})")
    host = EndPoints.PROTOBUF_LIVE_HOST if host_env == "live" else EndPoints.PROTOBUF_DEMO_HOST
    return Client(host, EndPoints.PROTOBUF_PORT, TcpProtocol)


def extract(message):
    """Unwrap a ProtoMessage envelope into its concrete message, or raise ApiError."""
    p = Protobuf.extract(message)
    if type(p).__name__ == "ProtoOAErrorRes":
        raise ApiError(getattr(p, "errorCode", "?"), getattr(p, "description", ""))
    return p


def name_of(p) -> str:
    return type(p).__name__


# --------------------------------------------------------------------------- requests
def app_auth_req(client_id, client_secret):
    r = MSG.ProtoOAApplicationAuthReq()
    r.clientId = client_id
    r.clientSecret = client_secret
    return r


def account_list_req(access_token):
    r = MSG.ProtoOAGetAccountListByAccessTokenReq()
    r.accessToken = access_token
    return r


def account_auth_req(account_id, access_token):
    r = MSG.ProtoOAAccountAuthReq()
    r.ctidTraderAccountId = account_id
    r.accessToken = access_token
    return r


def refresh_token_req(refresh_token):
    r = MSG.ProtoOARefreshTokenReq()
    r.refreshToken = refresh_token
    return r


def symbols_list_req(account_id):
    r = MSG.ProtoOASymbolsListReq()
    r.ctidTraderAccountId = account_id
    return r


def symbol_by_id_req(account_id, symbol_ids):
    r = MSG.ProtoOASymbolByIdReq()
    r.ctidTraderAccountId = account_id
    r.symbolId.extend(list(symbol_ids))      # REPEATED field — assignment raises AttributeError
    return r


def trendbars_req(account_id, symbol_id, count, now_ms, lookback_days=10):
    r = MSG.ProtoOAGetTrendbarsReq()
    r.ctidTraderAccountId = account_id
    r.symbolId = symbol_id
    r.period = M5                                     # enum, not "M5"
    r.count = int(count)
    r.toTimestamp = int(now_ms)
    r.fromTimestamp = int(now_ms - lookback_days * 86400 * 1000)
    return r


def subscribe_spots_req(account_id, symbol_ids):
    """Subscribe to real-time quotes for the given symbols.
    
    Arg: symbol_ids — list of symbol IDs (from symbol metadata, e.g. 41 for XAUUSD).
    Returns: ProtoOASubscribeSpotsReq ready to send.
    """
    req = MSG.ProtoOASubscribeSpotsReq()
    req.ctidTraderAccountId = account_id
    req.symbolId.extend(symbol_ids)      # REPEATED field — .extend(), never assign
    return req


def decode_spot_event(event):
    """ProtoOASpotEvent -> (symbol_id, bid, ask, timestamp_ms).
    
    Both bid and ask are optional fields. When one is missing, return None for that side;
    the caller should carry forward the last known value. Prices are 1e5-scaled like
    trendbar closes.
    """
    bid = None
    ask = None
    
    if event.HasField("bid"):
        bid = float(event.bid) / PRICE_SCALE
    if event.HasField("ask"):
        ask = float(event.ask) / PRICE_SCALE
    
    # ProtoOASpotEvent doesn't have utcTimestamp field; use current system time
    import time
    ts_ms = int(time.time() * 1000)
    return event.symbolId, bid, ask, ts_ms


def reconcile_req(account_id):
    r = MSG.ProtoOAReconcileReq()
    r.ctidTraderAccountId = account_id
    return r


def unrealized_pnl_req(account_id):
    r = MSG.ProtoOAGetPositionUnrealizedPnLReq()
    r.ctidTraderAccountId = account_id
    return r


def expected_margin_req(account_id, symbol_id, volumes):
    """Ask the broker what margin it would actually require for these volumes.

    volume is REPEATED — one entry per volume you want quoted. The response gives buy and sell
    margin separately, because they can differ.
    """
    r = MSG.ProtoOAExpectedMarginReq()
    r.ctidTraderAccountId = account_id
    r.symbolId = symbol_id
    r.volume.extend([int(v) for v in volumes])
    return r


def decode_expected_margin(res):
    """ProtoOAExpectedMarginRes -> {volume: worst-case margin in account currency}."""
    digits = res.moneyDigits or 2
    return {m.volume: max(money(m.buyMargin, digits), money(m.sellMargin, digits))
            for m in res.margin}


def trader_req(account_id):
    r = MSG.ProtoOATraderReq()
    r.ctidTraderAccountId = account_id
    return r


def market_order_req(account_id, symbol_id, side_is_buy, volume, label, comment=""):
    r = MSG.ProtoOANewOrderReq()
    r.ctidTraderAccountId = account_id
    r.symbolId = symbol_id
    r.orderType = MARKET
    r.tradeSide = BUY if side_is_buy else SELL
    r.volume = int(volume)
    r.label = label[:100]
    if comment:
        r.comment = comment[:100]
    return r


def close_position_req(account_id, position_id, volume):
    r = MSG.ProtoOAClosePositionReq()
    r.ctidTraderAccountId = account_id
    r.positionId = int(position_id)
    r.volume = int(volume)
    return r


# --------------------------------------------------------------------------- decoding
def decode_trendbars(res):
    """ProtoOAGetTrendbarsRes -> [{'time': epoch_seconds, 'close': float}], oldest first."""
    out = []
    for bar in res.trendbar:
        close = (bar.low + bar.deltaClose) / PRICE_SCALE
        out.append({"time": int(bar.utcTimestampInMinutes) * 60, "close": close})
    out.sort(key=lambda b: b["time"])
    return out


def money(raw, money_digits=2):
    """cTrader money integers are scaled by moneyDigits (default 2)."""
    return float(raw) / (10 ** int(money_digits or 2))


def position_view(pos):
    """Flatten a ProtoOAPosition into the handful of fields the strategy cares about."""
    td = pos.tradeData
    return {
        "positionId": pos.positionId,
        "symbolId": td.symbolId,
        "volume": td.volume,
        "side_is_buy": td.tradeSide == BUY,
        "label": td.label or "",
        "openTimestamp": int(td.openTimestamp or 0),      # ms
        "price": float(pos.price or 0.0),
        "status": pos.positionStatus,
        "swap": money(pos.swap, pos.moneyDigits),
        "commission": money(pos.commission, pos.moneyDigits),
    }


def volume_for_notional(notional_usd, price, min_volume, step_volume, max_volume):
    """Convert a $ notional into a broker-legal order volume.

    Base-asset units = notional / price (metals quote USD per ounce, so units are ounces).
    Order volume is those units * 100, then snapped to the symbol's step and clamped.
    Returns (volume, achieved_notional_usd). volume == 0 means "cannot size this leg".
    """
    if price <= 0:
        return 0, 0.0
    units = notional_usd / float(price)
    raw = units * VOLUME_SCALE
    step = int(step_volume or 1)
    vol = int(round(raw / step)) * step
    if vol < int(min_volume or 0):
        vol = int(min_volume or 0)
    if max_volume and vol > int(max_volume):
        vol = int(max_volume)
    if vol <= 0:
        return 0, 0.0
    achieved = (vol / VOLUME_SCALE) * float(price)
    return vol, achieved


def min_notional_for_tolerance(price_a, spec_a, price_b, spec_b, tolerance_pct):
    """Smallest per-leg $ notional at which two legs can be balanced within tolerance.

    Each leg rounds to its own volume step, so the worst-case dollar error is half a step on each
    side. Requiring (stepA$ + stepB$) / 2 <= tolerance * N gives the minimum N. Metals have coarse
    steps relative to small notionals (one 0.01-lot step of gold is a whole ounce), which is why a
    small per-leg notional cannot be traded dollar-neutrally at all.
    """
    step_a = (spec_a["stepVolume"] or spec_a["minVolume"] or 1) / VOLUME_SCALE * price_a
    step_b = (spec_b["stepVolume"] or spec_b["minVolume"] or 1) / VOLUME_SCALE * price_b
    floor_a = (spec_a["minVolume"] or 1) / VOLUME_SCALE * price_a
    floor_b = (spec_b["minVolume"] or 1) / VOLUME_SCALE * price_b
    by_step = (step_a + step_b) / 2.0 / max(tolerance_pct / 100.0, 1e-9)
    return max(by_step, floor_a, floor_b)
