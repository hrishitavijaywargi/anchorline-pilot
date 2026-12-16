"""Static settings, the paper-only guard, and default/bounded trading rules.

Everything secret comes from environment variables. Nothing here is a secret.
"""
from __future__ import annotations

import os
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")

PAPER_HOST = "https://paper-api.alpaca.markets"
DATA_HOST = "https://data.alpaca.markets"

AUTHORIZED_SENDER = "squad_1@pg27.mesaschool.co"
REPORT_TO = AUTHORIZED_SENDER
DISCLAIMER = "Learning exercise using a paper account. Not investment advice."

START_EQUITY = 100_000.0
TARGET_TRADES = 20

# Pilot window (config, not hard-coded logic). Defaults follow the brief.
PILOT_START = os.getenv("PILOT_START", "2026-12-14")
PILOT_END = os.getenv("PILOT_END", "2026-12-18")

# ---- Rules: defaults and the bounds an emailed change may move them within ----
DEFAULT_RULES = {
    "max_position_pct": 0.10,     # hard cap per stock, share of equity
    "entry_target_pct": 0.06,     # normal entry size (kept well below the cap)
    "min_cash_pct": 0.10,         # cash reserve that must remain after any buy
    "max_hold_days": 3,           # entry day = day 1; flat by close of day N
    "max_new_per_day": 6,
    "min_price": 5.0,
    "min_adv_usd": 20_000_000,    # average daily dollar volume
    "news_max_age_hours": 24,
    "max_gap_pct": 0.03,          # skip if already gapped this much vs prior close
    "sector_max_pct": 0.30,
    "min_score": 0.62,            # quality bar. NEVER lowered to hit the 20-trade count
    "stop_loss_pct": 0.05,
    "take_profit_pct": 0.08,
    "avoid_sectors": [],
    "avoid_tickers": [],
    "new_entries_enabled": True,  # kill switch (also env KILL_SWITCH=1)
}
BOUNDS = {
    "max_position_pct": (0.01, 0.25),
    "entry_target_pct": (0.005, 0.20),
    "min_cash_pct": (0.05, 0.90),
    "max_hold_days": (1, 3),     # the brief says 3 trading days: an emailed change can shorten, never extend
    "max_new_per_day": (0, 10),
    "min_price": (1.0, 1000.0),
    "min_adv_usd": (1_000_000, 1_000_000_000),
    "news_max_age_hours": (1, 72),
    "max_gap_pct": (0.005, 0.2),
    "sector_max_pct": (0.05, 1.0),
    "min_score": (0.55, 0.95),    # floor 0.55: quality can only be raised below that
    "stop_loss_pct": (0.01, 0.30),
    "take_profit_pct": (0.01, 0.50),
}
LIST_KEYS = {"avoid_sectors", "avoid_tickers"}
BOOL_KEYS = {"new_entries_enabled"}

# Trust model
TRUST_PRIOR = (2.0, 2.0)  # Beta(2,2) per source and per source x event type

# Equal split of the pilot across 14 families (assumption, stated on dashboard).
FAMILIES = {f"F{i:02d}": {"name": f"Family {i:02d}", "share": 1 / 14} for i in range(1, 15)}
REPRESENTATIVE_FAMILY = "F07"


def env(name: str, default: str | None = None) -> str | None:
    v = os.getenv(name)
    return v if v not in (None, "") else default


def kill_switch() -> bool:
    return (env("KILL_SWITCH", "0") or "0").lower() in ("1", "true", "yes")


def assert_paper() -> tuple[str, str, str]:
    """Hard-fail unless the base URL and keys are Alpaca PAPER. Returns (base, key, secret)."""
    base = (env("ALPACA_BASE_URL", PAPER_HOST) or PAPER_HOST).rstrip("/")
    if base != PAPER_HOST:
        raise SystemExit(f"REFUSING TO START: ALPACA_BASE_URL must be {PAPER_HOST}, got {base!r}")
    key, secret = env("ALPACA_API_KEY"), env("ALPACA_SECRET_KEY")
    if not key or not secret:
        raise SystemExit("REFUSING TO START: ALPACA_API_KEY / ALPACA_SECRET_KEY not set")
    if not key.startswith("PK"):
        raise SystemExit("REFUSING TO START: key is not an Alpaca PAPER key (paper keys start with 'PK')")
    return base, key, secret
