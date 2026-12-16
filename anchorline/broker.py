"""Alpaca REST wrapper (PAPER only). Retries with backoff; idempotent order submission by client_order_id."""
from __future__ import annotations

import datetime as dt
import time

import requests

from . import config as C
from .db import log


class BrokerError(Exception):
    pass


class Alpaca:
    def __init__(self):
        self.base, key, secret = C.assert_paper()
        self.s = requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        self._cal: list[dt.date] | None = None

    # -- core --
    def _req(self, method, url, retries=4, **kw):
        if url.startswith(self.base) is False and not url.startswith(C.DATA_HOST):
            raise BrokerError(f"blocked non-Alpaca url {url}")
        delay = 1.0
        for i in range(retries):
            try:
                r = self.s.request(method, url, timeout=20, **kw)
            except requests.RequestException as e:
                if i == retries - 1:
                    raise BrokerError(str(e))
                time.sleep(delay); delay *= 2
                continue
            if r.status_code in (429, 500, 502, 503, 504) and i < retries - 1:
                time.sleep(delay); delay *= 2
                continue
            return r
        raise BrokerError("unreachable")

    def _json(self, r):
        if r.status_code >= 400:
            raise BrokerError(f"{r.status_code} {r.text[:300]}")
        return r.json() if r.text else {}

    def get(self, path, **params):
        return self._json(self._req("GET", self.base + path, params=params))

    def dget(self, path, **params):
        return self._json(self._req("GET", C.DATA_HOST + path, params=params))

    # -- account / clock --
    def account(self):
        return self.get("/v2/account")

    def lock_down_account(self):
        """No margin, no shorting. Verified and logged."""
        try:
            r = self._req("PATCH", self.base + "/v2/account/configurations",
                          json={"no_shorting": True, "max_margin_multiplier": "1"})
            log("account_lockdown", status=r.status_code, body=r.text[:200])
        except Exception as e:  # noqa: BLE001
            log("account_lockdown_failed", level="warn", error=str(e))
        cfg = self.get("/v2/account/configurations")
        log("account_config", config=cfg)
        return cfg

    def clock(self):
        return self.get("/v2/clock")

    def calendar_days(self, start: dt.date, end: dt.date) -> list[dt.date]:
        rows = self.get("/v2/calendar", start=start.isoformat(), end=end.isoformat())
        return [dt.date.fromisoformat(x["date"]) for x in rows]

    def calendar_rows(self, start, end):
        return self.get("/v2/calendar", start=start.isoformat(), end=end.isoformat())

    # -- positions / orders --
    def positions(self):
        return self.get("/v2/positions")

    def list_orders(self, status="all", limit=500, after: str | None = None):
        p = dict(status=status, limit=limit, nested="true", direction="desc")
        if after:
            p["after"] = after
        return self.get("/v2/orders", **p)

    def order_by_client_id(self, cid):
        r = self._req("GET", self.base + "/v2/orders:by_client_order_id", params={"client_order_id": cid})
        if r.status_code == 404:
            return None
        return self._json(r)

    def submit(self, **order):
        """Idempotent: if the client_order_id already exists, return the existing order instead of failing."""
        cid = order["client_order_id"]
        if C.env("DRY_RUN"):
            log("DRY_RUN_order_not_sent", order=order)
            return {"id": "dry-" + cid, "client_order_id": cid, "status": "accepted", "side": order["side"],
                    "symbol": order["symbol"], "qty": order.get("qty"), "filled_qty": "0", "legs": []}
        existing = self.order_by_client_id(cid)
        if existing:
            log("order_already_exists", client_order_id=cid)
            return existing
        r = self._req("POST", self.base + "/v2/orders", json=order, retries=3)
        if r.status_code == 422 and "client_order_id" in r.text:
            return self.order_by_client_id(cid)
        o = self._json(r)
        log("order_submitted", client_order_id=cid, symbol=order["symbol"], side=order["side"], qty=order.get("qty"))
        return o

    def cancel_order(self, oid):
        r = self._req("DELETE", self.base + f"/v2/orders/{oid}")
        return r.status_code in (200, 204, 404, 422)

    # -- market data --
    def snapshots(self, symbols: list[str]) -> dict:
        if not symbols:
            return {}
        out = {}
        for i in range(0, len(symbols), 100):
            chunk = symbols[i:i + 100]
            out.update(self.dget("/v2/stocks/snapshots", symbols=",".join(chunk), feed="iex"))
        return out

    def latest_price(self, symbol) -> float | None:
        try:
            s = self.snapshots([symbol]).get(symbol, {})
            t = (s.get("latestTrade") or {}).get("p")
            return float(t) if t else None
        except BrokerError:
            return None

    def adv_usd(self, symbol, days=20) -> float | None:
        """Average daily dollar volume. Tries SIP daily bars (consolidated volume); falls back to IEX x30."""
        end = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).date()
        start = end - dt.timedelta(days=40)
        for feed, mult in (("sip", 1.0), ("iex", 30.0)):
            try:
                d = self.dget("/v2/stocks/bars", symbols=symbol, timeframe="1Day", start=start.isoformat(),
                              end=end.isoformat(), feed=feed, limit=days + 10, adjustment="raw")
                bars = (d.get("bars") or {}).get(symbol) or []
                if bars:
                    bars = bars[-days:]
                    return sum(b["c"] * b["v"] for b in bars) / len(bars) * mult
            except BrokerError:
                continue
        return None

    def asset(self, symbol):
        r = self._req("GET", self.base + f"/v2/assets/{symbol}")
        return r.json() if r.status_code == 200 else None

    def news(self, start_iso: str, limit=50, page_token=None):
        p = dict(start=start_iso, limit=limit, sort="desc", include_content="false")
        if page_token:
            p["page_token"] = page_token
        return self.dget("/v1beta1/news", **p)
