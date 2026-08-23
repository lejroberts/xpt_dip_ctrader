"""
pairs_state.py — durable state for the live trader.

The broker is the source of truth for *what positions exist*. This file stores the things the
broker cannot tell us after a restart: why we opened a trade (entry z), and the running daily
realised PnL used by the daily-loss stop. Written atomically so a crash mid-write can't corrupt it.
"""
from __future__ import annotations
import datetime as dt
import json
import os
import tempfile

DEFAULT = {"open_trades": {}, "realised": {}, "last_update": None}


class State:
    def __init__(self, path):
        self.path = path
        self.data = dict(DEFAULT)
        self.load()

    # ---- persistence -------------------------------------------------------
    def load(self):
        try:
            with open(self.path) as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self.data = {**DEFAULT, **loaded}
        except (FileNotFoundError, ValueError):
            self.data = dict(DEFAULT)
        return self.data

    def save(self):
        self.data["last_update"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        d = os.path.dirname(self.path) or "."
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(self.data, f, indent=1)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # ---- open trades -------------------------------------------------------
    def set_open(self, pair, **fields):
        self.data["open_trades"][pair] = fields
        self.save()

    def get_open(self, pair):
        return self.data["open_trades"].get(pair)

    def clear_open(self, pair):
        self.data["open_trades"].pop(pair, None)
        self.save()

    # ---- daily realised PnL ------------------------------------------------
    @staticmethod
    def today():
        return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    def add_realised(self, amount):
        k = self.today()
        self.data["realised"][k] = round(self.data["realised"].get(k, 0.0) + float(amount), 4)
        # keep the ledger small
        for old in sorted(self.data["realised"])[:-30]:
            self.data["realised"].pop(old, None)
        self.save()
        return self.data["realised"][k]

    def realised_today(self):
        return float(self.data["realised"].get(self.today(), 0.0))
