"""Deterministic rules engine. Pure functions, no network. The LLM proposes; this decides.

Every hard rule from the brief lives here and is unit-tested in tests/test_rules.py.
"""
from __future__ import annotations

import datetime as dt
import math

from . import config as C


# ---------------- holding period ----------------
def trading_day_number(entry_date: dt.date, today: dt.date, calendar: list[dt.date]) -> int:
    """Entry day = day 1. Counts trading days in `calendar` from entry_date..today inclusive."""
    if today < entry_date:
        return 0
    return sum(1 for d in calendar if entry_date <= d <= today)


def planned_exit_days(llm_days, cfg) -> int:
    """Planned hold is never longer than the (possibly emailed) max hold."""
    try:
        d = int(llm_days)
    except (TypeError, ValueError):
        d = cfg["max_hold_days"]
    return max(1, min(d, int(cfg["max_hold_days"])))


def exit_due(entry_date, today, calendar, planned_days, cfg, pilot_end: dt.date) -> tuple[str | None, bool]:
    """Return (reason, urgent). Reason None = keep holding.

    * day_number >= max_hold_days  -> forced exit (rule 2)
    * today >= pilot_end           -> everything flat (rule 2, last day)
    * day_number >= planned_days   -> planned time exit
    urgent = overdue (past its limit): sell as soon as the market is open, not just at 15:15 ET.
    """
    n = trading_day_number(entry_date, today, calendar)
    maxd = int(cfg["max_hold_days"])
    if n > maxd:
        return "overdue_hold_limit", True
    if today > pilot_end:
        return "overdue_pilot_end", True
    if n >= maxd:
        return "hold_limit_reached", False
    if today >= pilot_end:
        return "pilot_end_flat", False
    if n >= planned_days:
        return "planned_time_exit", False
    return None, False


# ---------------- sizing, cash, cap ----------------
def trust_size_multiplier(trust: float) -> float:
    return 0.5 + max(0.0, min(1.0, trust))  # 0.5x..1.5x, prior 1.0x


def entry_qty(equity, cash, reserved_cash, price, existing_value, cfg, trust=0.5) -> tuple[int, str]:
    """Shares to buy, or (0, reason). Enforces: size target, 10% cap, cash (not buying power) + reserve.

    `cash` is Alpaca CASH. `reserved_cash` is notional of already-open unfilled buys.
    """
    if equity <= 0 or price <= 0:
        return 0, "bad_equity_or_price"
    cap_value = cfg["max_position_pct"] * equity
    # Size well below the cap: never more than 80% of it at entry.
    target_pct = min(cfg["entry_target_pct"] * trust_size_multiplier(trust), 0.8 * cfg["max_position_pct"])
    want_value = target_pct * equity
    room_cap = cap_value * 0.95 - existing_value          # 5% slack for price drift on fill
    room_cash = (cash - reserved_cash) - cfg["min_cash_pct"] * equity
    value = min(want_value, room_cap, room_cash)
    qty = math.floor(value / price)
    if qty < 1:
        if room_cash < price:
            return 0, "insufficient_cash_after_reserve"
        if room_cap < price:
            return 0, "position_cap_reached"
        return 0, "size_below_one_share"
    return qty, "ok"


def check_cash_for_order(cash, reserved_cash, notional, equity, cfg) -> bool:
    return (cash - reserved_cash - notional) >= cfg["min_cash_pct"] * equity and notional <= (cash - reserved_cash)


def trim_qty(position_value, price, equity, cfg) -> int:
    """If a holding drifted above the cap, shares to sell to return to ~80% of the cap."""
    cap = cfg["max_position_pct"] * equity
    if position_value <= cap:
        return 0
    target = 0.8 * cap
    return max(1, math.ceil((position_value - target) / price))


# ---------------- quality threshold ----------------
def score(confidence: float, trust: float) -> float:
    return round(0.65 * float(confidence) + 0.35 * float(trust), 4)


def quality_threshold(cfg, completed_trades: int | None = None) -> float:
    """The bar. Intentionally ignores completed_trades: it is NEVER lowered to hit the 20-trade count."""
    return float(cfg["min_score"])


# ---------------- candidate filters ----------------
def filter_candidate(c: dict, ctx: dict, cfg: dict) -> list[str]:
    """Return a list of rejection reasons (empty = passes). ctx supplies market/portfolio facts.

    c: ticker, direction, confidence, score, sector, news_age_hours
    ctx: tradable, price, adv_usd, held_tickers, recent_tickers, sector_exposure(dict pct),
         approved_today(int), threshold
    """
    r: list[str] = []
    t = c["ticker"]
    if not cfg.get("new_entries_enabled", True) or C.kill_switch():
        r.append("kill_switch_or_entries_disabled")
    if c.get("direction") != "long":
        r.append("not_bullish_long_only")
    if not ctx.get("tradable"):
        r.append("not_tradable_on_alpaca")
    px = ctx.get("price") or 0
    if px <= cfg["min_price"]:
        r.append(f"price_{px:.2f}_not_above_{cfg['min_price']}")
    if (ctx.get("adv_usd") or 0) < cfg["min_adv_usd"]:
        r.append("insufficient_liquidity")
    if c.get("news_age_hours", 0) > cfg["news_max_age_hours"]:
        r.append("news_stale")
    if t in ctx.get("held_tickers", set()) or t in ctx.get("recent_tickers", set()):
        r.append("duplicate_position_or_recent_trade")
    if t in [x.upper() for x in cfg.get("avoid_tickers", [])]:
        r.append("ticker_avoided_by_condition")
    sec = (c.get("sector") or "unknown").lower()
    if sec in [x.lower() for x in cfg.get("avoid_sectors", [])]:
        r.append("sector_avoided_by_condition")
    if ctx.get("sector_exposure", {}).get(sec, 0) + cfg["entry_target_pct"] > cfg["sector_max_pct"]:
        r.append("sector_concentration_limit")
    if ctx.get("approved_today", 0) >= cfg["max_new_per_day"]:
        r.append("max_new_positions_per_day")
    if c.get("score", 0) < ctx.get("threshold", cfg["min_score"]):
        r.append(f"score_{c.get('score', 0):.2f}_below_{ctx.get('threshold', cfg['min_score']):.2f}")
    return r


# ---------------- config validation (for emailed changes) ----------------
def validate_rules(changes: dict, current: dict) -> tuple[dict, list[str]]:
    """Clamp an emailed diff to the allowed keys/bounds. Returns (clean_diff, notes). Conservative."""
    clean: dict = {}
    notes: list[str] = []
    for k, v in (changes or {}).items():
        if k in C.LIST_KEYS:
            if isinstance(v, str):
                v = [v]
            if isinstance(v, list):
                clean[k] = sorted({str(x).strip().upper() if k == "avoid_tickers" else str(x).strip().lower()
                                   for x in v if str(x).strip()})
            else:
                notes.append(f"ignored {k}: not a list")
        elif k in C.BOOL_KEYS:
            clean[k] = bool(v)
        elif k in C.BOUNDS:
            lo, hi = C.BOUNDS[k]
            try:
                x = float(v)
            except (TypeError, ValueError):
                notes.append(f"ignored {k}: not a number")
                continue
            if k in ("max_hold_days", "max_new_per_day"):
                x = int(round(x))
            if x < lo or x > hi:
                notes.append(f"{k}={x} outside [{lo},{hi}], clamped")
                x = max(lo, min(hi, x))
            clean[k] = x
        else:
            notes.append(f"ignored unknown field {k}")
    merged = {**current, **clean}
    # coherence: entry size must stay well under the cap
    if merged["entry_target_pct"] > 0.8 * merged["max_position_pct"]:
        clean["entry_target_pct"] = round(0.8 * merged["max_position_pct"], 4)
        notes.append("entry_target_pct reduced to stay <=80% of the position cap")
    return clean, notes
