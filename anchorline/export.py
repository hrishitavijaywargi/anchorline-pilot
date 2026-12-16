"""Builds state/dashboard.json: everything the dashboard shows, straight from the DB (reconciled with Alpaca)."""
from __future__ import annotations

import json
import os

from . import config as C, learning
from .db import current_rules, now_iso, q, q1

ASSUMPTIONS = [
    "Holding days: entry day = day 1. A position is closed by 15:15 ET on its planned exit day and never later than the close of trading day 3 (counted on Alpaca's market calendar).",
    "Long-only: no shorting, no margin, no leverage. Cash (not Alpaca buying power) must cover every buy and a 10% cash reserve must remain.",
    "Position size: ~6% of equity at entry (scaled 0.5x-1.5x by source trust, never above 80% of the cap); an intraday check trims anything above the 10% cap.",
    "Everything is flat by the close of the last pilot day.",
    "Family split: the brief gives no family shares, so each of the 14 families is assumed to own an equal 1/14 of the portfolio (configurable table in config.py).",
    "Learning success metric: a closed trade is a success if its return beat SPY over the same holding period (entry fill to exit fill), otherwise a failure. Trust is a Beta(2,2) prior updated per source and per source x event type.",
    "Quality bar: entries need score = 0.65*confidence + 0.35*source trust above min_score (0.62). The bar is never lowered to reach 20 trades; quiet days can be empty.",
    "Cost: LLM token cost is logged per call at list price (free-tier usage is shown as a shadow cost); GitHub Actions and Vercel are free, so hosting is $0.",
    "Emails: only squad_1@pg27.mesaschool.co with aligned SPF/DKIM pass can change the rules; ambiguous changes get the most conservative reading.",
]


def build(broker=None, path="state/dashboard.json"):
    rules = current_rules()
    snaps = q("SELECT * FROM daily_snapshots ORDER BY day")
    pts = q("SELECT * FROM equity_points ORDER BY ts")
    if len(pts) > 600:
        pts = pts[:: max(1, len(pts) // 600)] + pts[-1:]
    last = pts[-1] if pts else {}
    first = pts[0] if pts else {}
    trades = q("SELECT t.*, r.reason, r.news_source, r.news_headline, r.news_published_at, r.news_url, r.planned_exit, "
               "r.confidence, r.trust, r.score FROM trades t LEFT JOIN rationales r ON r.trade_id=t.id ORDER BY t.created_at DESC")
    for t in trades:
        t["orders"] = q("SELECT client_order_id,kind,side,qty,filled_qty,filled_avg_price,status,filled_at FROM orders WHERE trade_id=?", (t["id"],))
    pos = []
    try:
        if broker:
            eq = float(broker.account()["equity"])
            for p in broker.positions():
                pos.append({"symbol": p["symbol"], "qty": float(p["qty"]), "value": float(p["market_value"]),
                            "pct": float(p["market_value"]) / eq, "unrealized": float(p["unrealized_pl"])})
    except Exception:  # noqa: BLE001
        pass
    closed = [t for t in trades if t["status"] == "closed"]
    day_costs = q("SELECT day, round(sum(usd),4) usd, sum(tokens_in) tin, sum(tokens_out) tout, count(*) calls FROM costs GROUP BY day ORDER BY day")
    out = {
        "generated_at": now_iso(),
        "disclaimer": C.DISCLAIMER,
        "window": {"start": C.PILOT_START, "end": C.PILOT_END},
        "start_equity": C.START_EQUITY, "target_trades": C.TARGET_TRADES,
        "equity": last.get("equity", C.START_EQUITY), "spy_now": last.get("spy"), "spy_start": first.get("spy"),
        "cash": (q1("SELECT cash FROM daily_snapshots ORDER BY day DESC LIMIT 1") or {}).get("cash"),
        "curve": pts, "snapshots": snaps,
        "trades": trades, "positions": pos, "completed": len(closed),
        "wins": sum(1 for t in closed if (t["pnl"] or 0) > 0),
        "rules": rules,
        "trust": learning.all_trust(), "trust_history": q("SELECT * FROM trust_history ORDER BY id"),
        "config_versions": q("SELECT version,effective_at,diff,source,interpretation FROM config_versions ORDER BY version"),
        "emails": q("SELECT ts,direction,sender,recipient,subject,classification,authenticated,action,note FROM emails ORDER BY id DESC LIMIT 100"),
        "costs_by_day": day_costs, "costs_total": sum(d["usd"] or 0 for d in day_costs),
        "recent_costs": q("SELECT ts,category,model,purpose,tokens_in,tokens_out,usd FROM costs ORDER BY id DESC LIMIT 60"),
        "candidates": q("SELECT day,ticker,event_type,score,status,reasons,rationale FROM candidates ORDER BY id DESC LIMIT 80"),
        "news_count": q1("SELECT count(*) n FROM news_items")["n"],
        "last_tick": (q1("SELECT ts FROM logs WHERE event='tick' ORDER BY id DESC LIMIT 1") or {}).get("ts"),
        "recent_logs": q("SELECT ts,level,event,data FROM logs WHERE level!='debug' ORDER BY id DESC LIMIT 60"),
        "families": C.FAMILIES, "representative_family": C.REPRESENTATIVE_FAMILY,
        "assumptions": ASSUMPTIONS,
    }
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, default=str)
    return out
