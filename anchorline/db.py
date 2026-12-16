"""SQLite store (single writer; the file lives on the `data` branch). Same relational schema as the brief.

Swap to Postgres by replacing connect(); SQL is deliberately plain.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys

from . import config as C

SCHEMA = """
CREATE TABLE IF NOT EXISTS news_items(
  id TEXT PRIMARY KEY, source TEXT, kind TEXT, headline TEXT, summary TEXT, url TEXT,
  published_at TEXT, fetched_at TEXT, tickers TEXT, meta TEXT, status TEXT DEFAULT 'new');
CREATE TABLE IF NOT EXISTS candidates(
  id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, news_id TEXT, ticker TEXT, event_type TEXT,
  direction TEXT, expected_impact TEXT, confidence REAL, trust REAL, score REAL, sector TEXT,
  rationale TEXT, planned_hold_days INTEGER, stop_loss_pct REAL, take_profit_pct REAL,
  source_names TEXT, status TEXT, reasons TEXT, llm_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS trades(
  id TEXT PRIMARY KEY, candidate_id INTEGER, ticker TEXT, status TEXT, entry_day TEXT,
  qty_planned INTEGER, qty REAL, entry_price REAL, entry_at TEXT, exit_price REAL, exit_at TEXT,
  exit_reason TEXT, pnl REAL, ret REAL, spy_entry REAL, spy_exit REAL, spy_ret REAL, beat_spy INTEGER,
  planned_hold_days INTEGER, stop_price REAL, target_price REAL, source TEXT, event_type TEXT,
  learned INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, client_order_id TEXT, trade_id TEXT, kind TEXT, side TEXT, symbol TEXT,
  qty REAL, filled_qty REAL, filled_avg_price REAL, status TEXT, submitted_at TEXT, filled_at TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS rationales(
  client_order_id TEXT PRIMARY KEY, trade_id TEXT, ticker TEXT, reason TEXT, event_type TEXT,
  confidence REAL, trust REAL, score REAL, news_source TEXT, news_headline TEXT, news_published_at TEXT,
  news_url TEXT, extra_sources TEXT, planned_exit TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS sources(key TEXT PRIMARY KEY, name TEXT, event_type TEXT, a REAL, b REAL, updated_at TEXT);
CREATE TABLE IF NOT EXISTS trust_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, key TEXT, trade_id TEXT, outcome TEXT,
  trade_ret REAL, spy_ret REAL, before REAL, after REAL, a REAL, b REAL);
CREATE TABLE IF NOT EXISTS config_versions(
  version INTEGER PRIMARY KEY AUTOINCREMENT, effective_at TEXT, rules TEXT, diff TEXT, source TEXT,
  interpretation TEXT, email_id TEXT);
CREATE TABLE IF NOT EXISTS emails(
  id INTEGER PRIMARY KEY AUTOINCREMENT, direction TEXT, ts TEXT, message_id TEXT, sender TEXT,
  recipient TEXT, subject TEXT, body TEXT, classification TEXT, authenticated INTEGER, action TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS costs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, day TEXT, category TEXT, model TEXT, purpose TEXT,
  tokens_in INTEGER, tokens_out INTEGER, usd REAL, note TEXT);
CREATE TABLE IF NOT EXISTS daily_snapshots(
  day TEXT PRIMARY KEY, ts TEXT, equity REAL, cash REAL, positions_value REAL, spy REAL,
  completed_trades INTEGER, open_positions INTEGER, day_pnl REAL, cost_usd REAL);
CREATE TABLE IF NOT EXISTS equity_points(ts TEXT PRIMARY KEY, equity REAL, spy REAL);
CREATE TABLE IF NOT EXISTS job_runs(job TEXT, day TEXT, ts TEXT, result TEXT, PRIMARY KEY(job, day));
CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, level TEXT, event TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS ix_news_pub ON news_items(published_at);
CREATE INDEX IF NOT EXISTS ix_orders_trade ON orders(trade_id);
"""

_conn: sqlite3.Connection | None = None


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def connect(path: str | None = None) -> sqlite3.Connection:
    global _conn
    path = path or C.env("DB_PATH", "state/anchorline.db")
    if path != ":memory:":
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    _conn = sqlite3.connect(path, timeout=30)
    _conn.row_factory = sqlite3.Row
    _conn.executescript(SCHEMA)
    _conn.commit()
    return _conn


def db() -> sqlite3.Connection:
    return _conn or connect()


def q(sql, args=()):
    return [dict(r) for r in db().execute(sql, args).fetchall()]


def q1(sql, args=()):
    r = db().execute(sql, args).fetchone()
    return dict(r) if r else None


def ex(sql, args=()):
    cur = db().execute(sql, args)
    db().commit()
    return cur


def log(event: str, level: str = "info", **data):
    """Structured log: stdout (JSON line) + logs table."""
    d = json.dumps(data, default=str)
    try:
        ex("INSERT INTO logs(ts,level,event,data) VALUES(?,?,?,?)", (now_iso(), level, event, d))
    except Exception:
        pass
    print(json.dumps({"ts": now_iso(), "level": level, "event": event, **data}, default=str), file=sys.stdout, flush=True)


# ---- job idempotency ----
def job_done(job: str, day: str) -> bool:
    return q1("SELECT 1 x FROM job_runs WHERE job=? AND day=?", (job, day)) is not None


def mark_job(job: str, day: str, result: str = "ok"):
    ex("INSERT OR REPLACE INTO job_runs(job,day,ts,result) VALUES(?,?,?,?)", (job, day, now_iso(), result))


# ---- versioned config ----
def current_rules(at: dt.datetime | None = None) -> dict:
    at_iso = (at or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds")
    row = q1("SELECT rules FROM config_versions WHERE effective_at<=? ORDER BY version DESC LIMIT 1", (at_iso,))
    if not row:
        add_config_version(C.DEFAULT_RULES, {}, "system", "initial defaults", None, effective="1970-01-01T00:00:00+00:00")
        return dict(C.DEFAULT_RULES)
    return {**C.DEFAULT_RULES, **json.loads(row["rules"])}


def add_config_version(rules: dict, diff: dict, source: str, interpretation: str, email_id, effective: str | None = None) -> int:
    cur = ex(
        "INSERT INTO config_versions(effective_at,rules,diff,source,interpretation,email_id) VALUES(?,?,?,?,?,?)",
        (effective or now_iso(), json.dumps(rules), json.dumps(diff), source, interpretation, email_id),
    )
    return cur.lastrowid


# ---- costs ----
def add_cost(category, model, purpose, tin=0, tout=0, usd=0.0, note=""):
    ex("INSERT INTO costs(ts,day,category,model,purpose,tokens_in,tokens_out,usd,note) VALUES(?,?,?,?,?,?,?,?,?)",
       (now_iso(), dt.datetime.now(C.ET).date().isoformat(), category, model, purpose, tin, tout, usd, note))
