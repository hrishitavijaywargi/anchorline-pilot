"""Offline end-to-end: fake broker + stubbed LLM. One full trade lifecycle, reconcile, learning, report, export."""
import datetime as dt
import json

from anchorline import analyst, config as C, export, learning, llm, report, trader
from anchorline.db import connect, current_rules, ex, q, q1, now_iso


class FakeBroker:
    def __init__(self):
        self.orders, self.pos, self.cash, self.px = {}, {}, 100_000.0, {"AAA": 50.0, "SPY": 600.0}
        self.n = 0
    def account(self):
        eq = self.cash + sum(float(p["qty"]) * self.px[s] for s, p in self.pos.items())
        return {"equity": str(eq), "cash": str(self.cash), "buying_power": str(eq * 4)}
    def positions(self):
        return [{"symbol": s, "qty": str(p["qty"]), "market_value": str(float(p["qty"]) * self.px[s]),
                 "current_price": str(self.px[s]), "unrealized_pl": "0"} for s, p in self.pos.items()]
    def snapshots(self, syms):
        return {s: {"latestTrade": {"p": self.px[s]}, "prevDailyBar": {"c": self.px[s] * 0.995}, "latestQuote": {"ap": self.px[s]}} for s in syms if s in self.px}
    def latest_price(self, s): return self.px.get(s)
    def adv_usd(self, s): return 90e6
    def asset(self, s): return {"tradable": True, "status": "active"}
    def list_orders(self, status="all", **k):
        return [o for o in self.orders.values() if status == "all" or (status == "open" and o["status"] in ("new", "accepted"))]
    def order_by_client_id(self, cid): return next((o for o in self.orders.values() if o["client_order_id"] == cid), None)
    def get(self, path, **k): return self.orders[path.split("/")[-1]]
    def cancel_order(self, oid):
        if oid in self.orders: self.orders[oid]["status"] = "canceled"
        return True
    def submit(self, **o):
        ex_ = self.order_by_client_id(o["client_order_id"])
        if ex_: return ex_
        self.n += 1
        oid = f"o{self.n}"
        legs = []
        if o.get("order_class") == "bracket":
            for t in ("limit", "stop"):
                self.n += 1
                legs.append({"id": f"o{self.n}", "client_order_id": f"leg{self.n}", "side": "sell", "symbol": o["symbol"], "qty": o["qty"],
                             "filled_qty": "0", "status": "held", "type": t, "submitted_at": now_iso()})
                self.orders[f"o{self.n}"] = legs[-1]
        rec = {"id": oid, "client_order_id": o["client_order_id"], "side": o["side"], "symbol": o["symbol"], "qty": o["qty"],
               "filled_qty": "0", "status": "new", "type": o["type"], "submitted_at": now_iso(), "legs": legs}
        self.orders[oid] = rec
        return rec
    def fill(self, oid, price):
        o = self.orders[oid]; q_ = float(o["qty"])
        o.update(status="filled", filled_qty=str(q_), filled_avg_price=str(price), filled_at=now_iso())
        sign = 1 if o["side"] == "buy" else -1
        self.cash -= sign * q_ * price
        p = self.pos.setdefault(o["symbol"], {"qty": 0}); p["qty"] += sign * q_
        if p["qty"] == 0: del self.pos[o["symbol"]]


def test_full_lifecycle(monkeypatch):
    connect(":memory:")
    monkeypatch.delenv("KILL_SWITCH", raising=False)
    b = FakeBroker()
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    ex("INSERT INTO news_items(id,source,kind,headline,summary,url,published_at,fetched_at,tickers) VALUES('n1','alpaca/benzinga','stock','AAA wins $2B contract','..','https://example.com/n1',?,?,?)",
       (now, now, json.dumps(["AAA"])))
    monkeypatch.setattr(llm, "call_json", lambda *a, **k: {"candidates": [
        {"news_id": "n1", "ticker": "AAA", "event_type": "contract", "direction": "long", "expected_impact": "+5%", "confidence": 0.85,
         "sector": "industrials", "rationale": "Large contract.", "planned_hold_days": 2, "stop_loss_pct": 0.04, "take_profit_pct": 0.08},
        {"news_id": "n1", "ticker": "ZZZ", "event_type": "other", "direction": "long", "confidence": 0.99}]})  # ticker not in item => dropped
    day = dt.datetime.now(C.ET).date().isoformat()
    cfg = current_rules()
    s = analyst.analyze(b, day, cfg)
    assert s["approved"] == 1 and s["proposed"] == 1
    assert trader.enter_approved(b, day, cfg) == 1
    tid = q1("SELECT id FROM trades")["id"]
    assert tid.startswith("AL-") and tid.endswith("AAA-01")
    assert q1("SELECT news_url FROM rationales WHERE client_order_id=?", (tid,))["news_url"] == "https://example.com/n1"
    assert trader.enter_approved(b, day, cfg) == 0  # idempotent: nothing left approved
    t = q1("SELECT * FROM trades"); assert t["qty_planned"] * 50 <= 0.08 * 100_000
    b.fill(next(o["id"] for o in b.orders.values() if o["client_order_id"] == tid), 50.1)
    trader.reconcile(b, 600.0)
    t = q1("SELECT * FROM trades"); assert t["status"] == "open" and abs(t["entry_price"] - 50.1) < 1e-9
    # exit due at 15:15 ET on planned day 2 (calendar of two days)
    d = dt.date.fromisoformat(day); cal = [d, d + dt.timedelta(days=1)]
    et = lambda dd, h, m: dt.datetime(dd.year, dd.month, dd.day, h, m, tzinfo=C.ET)
    assert trader.manage_exits(b, cfg, cal, et(d, 15, 20), d + dt.timedelta(days=5)) == 0   # day 1: keep
    assert trader.manage_exits(b, cfg, cal, et(cal[1], 15, 20), d + dt.timedelta(days=5)) == 1  # day 2: planned exit
    b.px["AAA"] = 52.0; b.px["SPY"] = 600.0
    xo = next(o for o in b.orders.values() if o["client_order_id"] == tid + "-X")
    b.fill(xo["id"], 52.0)
    trader.reconcile(b, 603.0)
    t = q1("SELECT * FROM trades"); assert t["status"] == "closed" and t["pnl"] > 0 and t["exit_reason"] == "planned_time_exit"
    learning.record_outcome(t)  # ret ~ +3.8% vs SPY +0.5% => success
    assert learning.trust("alpaca/benzinga") > 0.5
    assert q1("SELECT count(*) n FROM trust_history")["n"] == 2
    ex("INSERT INTO equity_points(ts,equity,spy) VALUES(?,?,?)", (now_iso(), 100_100.0, 600.0))
    out = export.build(b, path=":memory:.json" if False else "state_test_dashboard.json")
    assert out["trades"][0]["reason"] and out["trades"][0]["news_url"] and out["completed"] == 1
    sub, html, text = report.build_daily(day, cal)
    assert "1 of 20" in text and "https://example.com/n1" in text and C.TARGET_TRADES == 20


def test_kill_switch_blocks_entries(monkeypatch):
    connect(":memory:"); monkeypatch.setenv("KILL_SWITCH", "1")
    assert trader.enter_approved(FakeBroker(), "2026-12-16", current_rules()) == 0


def test_first_report_no_earlier_trades():
    connect(":memory:")
    _, _, text = report.build_daily("2026-12-16", [dt.date(2026, 12, 16)])
    assert "first report" in text and "No trades planned today" in text and "0 of 20" in text
