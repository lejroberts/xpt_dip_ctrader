"""
ct_accounts.py — list the cTrader accounts this access token covers.

    python src/ct_accounts.py

Run it once after creating the second account. It answers the only question you
need before setting CT_ACCOUNT_ID: does the pairs bot's existing token already
reach the new account, or does the new account need its own authorisation?

It sends no orders and reads no prices. It authenticates the application and
asks for the account list, nothing else.
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from ct_transport import CtError, CtPipe, load_config, resolve_host   # noqa: E402


def main() -> int:
    load_config()
    client_id = os.environ.get("CT_CLIENT_ID")
    client_secret = os.environ.get("CT_CLIENT_SECRET")
    token = os.environ.get("CT_ACCESS_TOKEN")
    if not (client_id and client_secret and token):
        print("CT_CLIENT_ID, CT_CLIENT_SECRET and CT_ACCESS_TOKEN must be set "
              "in config.env — copy them from the pairs bot's own config.env.")
        return 1

    from ctrader_open_api.messages.OpenApiMessages_pb2 import (
        ProtoOAApplicationAuthReq, ProtoOAGetAccountListByAccessTokenReq,
    )

    pipe = CtPipe(resolve_host(), log=lambda m: None).open()
    try:
        pipe.send(ProtoOAApplicationAuthReq(clientId=client_id,
                                            clientSecret=client_secret),
                  expect="application auth")
        res = pipe.send(
            ProtoOAGetAccountListByAccessTokenReq(accessToken=token),
            expect="account list")
    except CtError as e:
        print(f"failed: {e}")
        return 1
    finally:
        pipe.close()

    accounts = list(res.ctidTraderAccount)
    if not accounts:
        print("this token covers no trading accounts at all.")
        return 1

    pairs = os.environ.get("CT_PAIRS_ACCOUNT_ID", "").strip()
    current = os.environ.get("CT_ACCOUNT_ID", "").strip()

    print(f"{len(accounts)} account(s) covered by this access token:\n")
    print(f"  {'ctidTraderAccountId':<22} {'login':<12} {'type':<6}  note")
    print(f"  {'-' * 22} {'-' * 12} {'-' * 6}  {'-' * 30}")
    for a in accounts:
        notes = []
        if pairs and str(a.ctidTraderAccountId) == pairs:
            notes.append("the PAIRS BOT's account — do not use")
        if current and str(a.ctidTraderAccountId) == current:
            notes.append("currently set as CT_ACCOUNT_ID")
        if a.isLive:
            notes.append("LIVE — this bot refuses to trade it")
        print(f"  {a.ctidTraderAccountId:<22} {a.traderLogin:<12} "
              f"{'LIVE' if a.isLive else 'demo':<6}  {'; '.join(notes)}")

    demo = [a for a in accounts if not a.isLive]
    candidates = [a for a in demo if str(a.ctidTraderAccountId) != pairs]
    print()
    if not demo:
        print("Every account this token covers is LIVE. There is nothing here "
              "this bot will trade.")
        return 1
    if not candidates:
        print("The only demo account this token covers is the pairs bot's. The "
              "new account is either under a different cTrader ID, or the token "
              "predates it — see docs/CTRADER_SETUP.md, 'if the new account is "
              "not in the list'.")
        return 1
    print("Set this in config.env:")
    print(f"    CT_ACCOUNT_ID={candidates[0].ctidTraderAccountId}")
    if len(candidates) > 1:
        print(f"    (…or one of {', '.join(str(a.ctidTraderAccountId) for a in candidates[1:])})")
    if pairs:
        print(f"    CT_PAIRS_ACCOUNT_ID={pairs}   # already set — keeps the two apart")
    else:
        print("    CT_PAIRS_ACCOUNT_ID=<the pairs bot's id>   # set this too; the")
        print("    # bot refuses to start if the two ever match")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
