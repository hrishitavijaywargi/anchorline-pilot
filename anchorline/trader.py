"""Execution: entries, exits, 10% cap trim, reconciliation with Alpaca. Idempotent via client_order_id."""
from __future__ import annotations

import datetime as dt
import json

from . import config as C, rules
from .db import ex, log, q, q1, now_iso


def trade_id_for(day: str, ticker: str) -> str:
    n = q1("SELECT count(*) n FROM trades WHERE entry_day=? AND ticker=?", (day, ticker))["n"] + 1
    return f"AL-{day.replace('-', '')}-{ticker}-{n:02d}"


def _reserved_cash(broker) -> float:
    tot = 0.0
    for o in broker.list_orders(status="open"):
        if o["side"] == "buy" and o.get("qty"):
            px = float(o.get("limit_price") or 0) or (broker.latest_price(o["symbol"]) or 0)
            tot += (float(o["qty"]) - float(o.get("filled_qty") or 0)) * px
    return tot


def enter_approved(broker, day: str, cfg: dict) -> int:
    """Place entries for today's approved candidates. Marketable-limit bracket orders; skip gap chasers."""
    placed = 0
    if C.kill_switch() or not cfg["new_entries_enabled"]:
        log("entries_blocked_kill_switch")
        return 0
    cands = q("SELECT c.*, n.source nsource, n.headline, n.url, n.published_at npub FROM candidates c "
              "JOIN news_items n ON n.id=c.news_id WHERE c.day=? AND c.status='approved' ORDER BY c.score DESC", (day,))
    for c in cands:
        acct = broker.account()
        equity, cash = float(acct["equity"]), float(acct["cash"])
        tk = c["ticker"]
        snap = broker.snapshots([tk]).get(tk, {})
        last = ((snap.get("latestTrade") or {}).get("p"))
        prev = ((snap.get("prevDailyBar") or {}).get("c"))
        qt = snap.get("latestQuote") or {}
        bid, ask = qt.get("bp") or 0, qt.get("ap") or 0
        # IEX "last trade" can be stale on thin names: prefer the live quote midpoint when it is sane
        if bid > 0 and ask > 0 and (ask - bid) / ask < 0.02:
            last = round((bid + ask) / 2, 2)
        ask = ask or last
        if not last or not prev:
            ex("UPDATE candidates SET status='skipped', reasons=? WHERE id=?", (json.dumps(["no_live_price"]), c["id"]))
            continue
        gap = (last - prev) / prev
        if gap > cfg["max_gap_pct"]:
            ex("UPDATE candidates SET status='skipped', reasons=? WHERE id=?",
               (json.dumps([f"gapped_up_{gap:.1%}_already_priced_in"]), c["id"]))
            log("entry_skipped_gap", ticker=tk, gap=gap); continue
        positions = {p["symbol"]: float(p["market_value"]) for p in broker.positions()}
        qty, why = rules.entry_qty(equity, cash, _reserved_cash(broker), last, positions.get(tk, 0.0), cfg, c["trust"])
        if qty < 1:
            ex("UPDATE candidates SET status='skipped', reasons=? WHERE id=?", (json.dumps([why]), c["id"]))
            log("entry_skipped", ticker=tk, reason=why); continue
        limit = round(max(ask, last) * 1.003, 2)  # marketable limit: no chasing
        notional = qty * limit
        if not rules.check_cash_for_order(cash, _reserved_cash(broker), notional, equity, cfg):
            ex("UPDATE candidates SET status='skipped', reasons=? WHERE id=?", (json.dumps(["cash_check_failed"]), c["id"]))
            continue
        stop = round(last * (1 - c["stop_loss_pct"]), 2)
        target = round(max(last * (1 + c["take_profit_pct"]), limit * 1.01 + 0.02), 2)  # Alpaca: target must clear the base price
        tid = trade_id_for(day, tk)
        # record intent BEFORE sending so a crash/retry can never double-order
        ex("INSERT OR IGNORE INTO trades(id,candidate_id,ticker,status,entry_day,qty_planned,planned_hold_days,stop_price,"
           "target_price,source,event_type,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
           (tid, c["id"], tk, "pending_entry", day, qty, c["planned_hold_days"], stop, target, c["nsource"], c["event_type"], now_iso()))
        ex("UPDATE candidates SET status='ordered' WHERE id=?", (c["id"],))
        exit_plan = (f"Time exit by close of trading day {c['planned_hold_days']} (hard limit {cfg['max_hold_days']}); "
                     f"stop-loss {stop} (-{c['stop_loss_pct']:.0%}), take-profit {target} (+{c['take_profit_pct']:.0%}).")
        ex("INSERT OR REPLACE INTO rationales(client_order_id,trade_id,ticker,reason,event_type,confidence,trust,score,news_source,"
           "news_headline,news_published_at,news_url,extra_sources,planned_exit,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (tid, tid, tk, f"{c['rationale']} Expected impact: {c['expected_impact']}", c["event_type"], c["confidence"],
            c["trust"], c["score"], c["nsource"], c["headline"], c["npub"], c["url"], "[]", exit_plan, now_iso()))
        try:
            o = broker.submit(symbol=tk, qty=str(qty), side="buy", type="limit", limit_price=str(limit),
                              time_in_force="gtc", client_order_id=tid, order_class="bracket",
                              take_profit={"limit_price": str(target)}, stop_loss={"stop_price": str(stop)})
            _store_order(o, tid, "entry")
            placed += 1
        except Exception as e:  # noqa: BLE001
            ex("UPDATE trades SET status='failed', exit_reason=? WHERE id=?", (f"order_rejected: {str(e)[:200]}", tid))
            log("entry_failed", level="error", ticker=tk, error=str(e)[:300])
    return placed


def _store_order(o: dict, trade_id: str, kind: str):
    ex("INSERT OR REPLACE INTO orders(id,client_order_id,trade_id,kind,side,symbol,qty,filled_qty,filled_avg_price,status,"
       "submitted_at,filled_at,raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
       (o["id"], o.get("client_order_id"), trade_id, kind, o["side"], o["symbol"], float(o.get("qty") or 0),
        float(o.get("filled_qty") or 0), float(o["filled_avg_price"]) if o.get("filled_avg_price") else None,
        o["status"], o.get("submitted_at"), o.get("filled_at"), json.dumps(o)[:3000]))
    for leg in o.get("legs") or []:
        k = "target" if leg.get("type") == "limit" else "stop"
        _store_order(leg, trade_id, k)


def reconcile(broker, spy_price: float | None) -> dict:
    """Pull order state from Alpaca for every non-final trade; close out trade records."""
    closed = 0
    for t in q("SELECT * FROM trades WHERE status IN ('pending_entry','open')"):
        o = broker.order_by_client_id(t["id"])
        if o:
            _store_order(o, t["id"], "entry")
        for x in q("SELECT * FROM orders WHERE trade_id=? AND status NOT IN ('filled','canceled','expired','rejected','replaced')", (t["id"],)):
            try:
                fresh = broker.get(f"/v2/orders/{x['id']}", nested="true")
                _store_order(fresh, t["id"], x["kind"])
            except Exception as e:  # noqa: BLE001
                log("order_refresh_failed", level="warn", order=x["id"], error=str(e)[:200])
        buys = q("SELECT * FROM orders WHERE trade_id=? AND side='buy' AND kind='entry'", (t["id"],))
        sells = q("SELECT * FROM orders WHERE trade_id=? AND side='sell' AND filled_qty>0", (t["id"],))
        bq = sum(b["filled_qty"] for b in buys)
        if t["status"] == "pending_entry":
            if bq > 0:
                avg = sum(b["filled_qty"] * b["filled_avg_price"] for b in buys) / bq
                at = max((b["filled_at"] for b in buys if b["filled_at"]), default=now_iso())
                ex("UPDATE trades SET status='open', qty=?, entry_price=?, entry_at=?, spy_entry=COALESCE(spy_entry,?) WHERE id=?",
                   (bq, avg, at, spy_price, t["id"]))
                t = q1("SELECT * FROM trades WHERE id=?", (t["id"],))
            elif buys and all(b["status"] in ("canceled", "expired", "rejected") for b in buys):
                ex("UPDATE trades SET status='failed', exit_reason='entry_not_filled' WHERE id=?", (t["id"],))
                log("entry_not_filled", trade=t["id"]); continue
            else:
                continue
        if t["status"] == "open" and bq > 0:
            sq = sum(s["filled_qty"] for s in sells)
            if sq >= bq - 1e-9:
                xp = sum(s["filled_qty"] * s["filled_avg_price"] for s in sells) / sq
                xat = max(s["filled_at"] for s in sells if s["filled_at"])
                kind = max(sells, key=lambda s: s["filled_at"] or "")["kind"]
                reason = {"stop": "stop_loss_hit", "target": "take_profit_hit"}.get(kind) or (t["exit_reason"] or "exit")
                pnl = xp * sq - t["entry_price"] * bq
                ret = xp / t["entry_price"] - 1
                spy_ret = (spy_price / t["spy_entry"] - 1) if (spy_price and t["spy_entry"]) else None
                ex("UPDATE trades SET status='closed', exit_price=?, exit_at=?, exit_reason=?, pnl=?, ret=?, spy_exit=?, spy_ret=? WHERE id=?",
                   (xp, xat, reason, pnl, ret, spy_price, spy_ret, t["id"]))
                closed += 1
                log("trade_closed", trade=t["id"], pnl=round(pnl, 2), ret=round(ret, 4), reason=reason)
    return {"closed": closed}


def _cancel_symbol_orders(broker, symbol):
    for o in broker.list_orders(status="open"):
        if o["symbol"] == symbol:
            broker.cancel_order(o["id"])
        for leg in o.get("legs") or []:
            if leg["symbol"] == symbol and leg["status"] in ("new", "held", "accepted", "pending_new"):
                broker.cancel_order(leg["id"])


def close_trade(broker, t: dict, reason: str, qty: float | None = None, kind="exit"):
    """Cancel bracket legs, then market-sell. client_order_id = <trade_id>-X (readable)."""
    pos = {p["symbol"]: p for p in broker.positions()}.get(t["ticker"])
    if not pos:
        return None
    qty = float(qty or pos["qty"])
    suffix = "X" if kind == "exit" else f"T{q1('SELECT count(*) n FROM orders WHERE trade_id=? AND kind=?', (t['id'], 'trim'))['n'] + 1}"
    cid = f"{t['id']}-{suffix}"
    _cancel_symbol_orders(broker, t["ticker"])
    o = broker.submit(symbol=t["ticker"], qty=str(int(qty) if qty == int(qty) else qty), side="sell", type="market",
                      time_in_force="day", client_order_id=cid)
    _store_order(o, t["id"], kind)
    if kind == "exit":
        ex("UPDATE trades SET exit_reason=? WHERE id=?", (reason, t["id"]))
    log("exit_order", trade=t["id"], reason=reason, qty=qty, cid=cid)
    return o


def manage_exits(broker, cfg, calendar: list[dt.date], now_et: dt.datetime, pilot_end: dt.date) -> int:
    n = 0
    t_exit = now_et.time() >= dt.time(15, 15)
    for t in q("SELECT * FROM trades WHERE status='open'"):
        if q1("SELECT 1 x FROM orders WHERE trade_id=? AND kind='exit' AND status NOT IN ('canceled','rejected','expired')", (t["id"],)):
            continue
        entry_day = dt.date.fromisoformat(t["entry_day"])
        reason, urgent = rules.exit_due(entry_day, now_et.date(), calendar, t["planned_hold_days"] or cfg["max_hold_days"], cfg, pilot_end)
        if reason and (urgent or t_exit or now_et.time() >= dt.time(9, 45) and reason.startswith("overdue")):
            if close_trade(broker, t, reason):
                n += 1
    return n


def enforce_cap_and_untracked(broker, cfg) -> int:
    """Intraday check: trim any position above the cap; close positions with no news-backed trade record."""
    acct = broker.account()
    equity = float(acct["equity"])
    n = 0
    tracked = {t["ticker"]: t for t in q("SELECT * FROM trades WHERE status='open'")}
    pending = {t["ticker"] for t in q("SELECT ticker FROM trades WHERE status='pending_entry'")}
    for p in broker.positions():
        sym = p["symbol"]
        if sym in pending:
            continue
        if sym not in tracked:
            log("untracked_position_closing", level="warn", symbol=sym)
            _cancel_symbol_orders(broker, sym)
            broker.submit(symbol=sym, qty=str(p["qty"]), side="sell", type="market", time_in_force="day",
                          client_order_id=f"AL-UNTRACKED-{sym}-{dt.datetime.now(dt.timezone.utc):%Y%m%d%H%M}")
            n += 1; continue
        mv, px = float(p["market_value"]), float(p["current_price"])
        tq = rules.trim_qty(mv, px, equity, cfg)
        if tq:
            log("cap_trim", symbol=sym, value=mv, equity=equity, trim_qty=tq)
            close_trade(broker, tracked[sym], "position_cap_trim", qty=min(tq, float(p["qty"]) - 1), kind="trim") if float(p["qty"]) > 1 else None
            n += 1
    return n


def reprotect(broker, cfg) -> int:
    """After a trim (bracket legs cancelled) or a lost leg, restore broker-side stop/target on what remains (OCO)."""
    n = 0
    pos = {p["symbol"]: p for p in broker.positions()}
    for t in q("SELECT * FROM trades WHERE status='open'"):
        p = pos.get(t["ticker"])
        if not p:
            continue
        live = q1("SELECT 1 x FROM orders WHERE trade_id=? AND kind IN ('target','stop','exit','trim') AND status IN "
                  "('new','accepted','held','pending_new','partially_filled','pending_cancel')", (t["id"],))
        if live:
            continue
        k = q1("SELECT count(*) n FROM orders WHERE trade_id=? AND client_order_id LIKE '%-P%'", (t["id"],))["n"] + 1
        o = broker.submit(symbol=t["ticker"], qty=str(int(float(p["qty"]))), side="sell", type="limit",
                          limit_price=str(t["target_price"]), time_in_force="gtc", order_class="oco",
                          client_order_id=f"{t['id']}-P{k}", take_profit={"limit_price": str(t["target_price"])},
                          stop_loss={"stop_price": str(t["stop_price"])})
        _store_order(o, t["id"], "target")
        log("reprotected", trade=t["id"]); n += 1
    return n
