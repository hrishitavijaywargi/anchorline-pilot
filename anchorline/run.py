"""Orchestrator. `python -m anchorline.run tick|loop|dry`.

One tick is idempotent and time-aware (IST/ET), so it is safe to repeat, restart, or overlap:
  inbox poll -> equity point -> news ingest -> [18:30 IST/08:00 ET] analysis -> [19:30 IST/09:00 ET] daily report
  -> [20:05 IST/09:35 ET] entries -> session: reconcile, 10% cap trim, exits (15:15 ET = 01:45 IST)
  -> after close: reconcile, learning, snapshot, final report on the last pilot day.
"""
from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import time
import traceback

from . import analyst, config as C, export, learning, mail, report, trader
from .broker import Alpaca
from .db import add_cost, connect, current_rules, ex, job_done, log, mark_job, now_iso, q, q1

T_ANALYSIS, T_REPORT, T_ENTRY_START, T_ENTRY_END = dt.time(8, 0), dt.time(9, 0), dt.time(9, 35), dt.time(13, 0)
T_CLOSE_DONE = dt.time(16, 5)


def _step(name, fn, *a, **kw):
    """Run a step; on failure log, rate-limit an alert email to the builder, and keep going."""
    try:
        return fn(*a, **kw)
    except Exception as e:  # noqa: BLE001
        log("step_failed", level="error", step=name, error=str(e)[:400], tb=traceback.format_exc()[-800:])
        key = f"{name}-{dt.datetime.now(C.ET):%Y%m%d%H}"
        if not job_done("alert", key):
            mark_job("alert", key)
            mail.alert_owner(f"step '{name}' failed", f"{e}\n\n{traceback.format_exc()[-1500:]}")
        return None


def spy_price(broker):
    return broker.latest_price("SPY")


def tick(broker: Alpaca, dry=False):
    clock = broker.clock()
    now_et = dt.datetime.fromisoformat(clock["timestamp"]).astimezone(C.ET)
    day = now_et.date()
    start, end = dt.date.fromisoformat(C.PILOT_START), dt.date.fromisoformat(C.PILOT_END)
    cal = broker.calendar_days(start - dt.timedelta(days=10), end + dt.timedelta(days=10))
    eff_end = max([d for d in cal if d <= end], default=end)
    is_td, in_window, t = day in cal, start <= day <= end, now_et.time()
    ds = day.isoformat()
    cfg = current_rules()
    log("tick", et=now_et.isoformat(timespec="minutes"), ist=now_et.astimezone(C.IST).isoformat(timespec="minutes"),
        open=clock["is_open"], trading_day=is_td, in_window=in_window)

    _step("inbox", mail.handle_inbound)
    cfg = current_rules()  # a change may just have landed
    spy = _step("spy", spy_price, broker)
    acct = _step("account", broker.account)
    if acct:
        ex("INSERT OR REPLACE INTO equity_points(ts,equity,spy) VALUES(?,?,?)", (now_iso(), float(acct["equity"]), spy))

    last_news = q1("SELECT ts FROM job_runs WHERE job='news' AND day='last'")
    if not last_news or (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last_news["ts"])).total_seconds() > 600:
        _step("news", _ingest, broker)

    if is_td and in_window:
        if t >= T_ANALYSIS and t < dt.time(16, 0) and not job_done("analysis", ds):
            if _step("analysis", analyst.analyze, broker, ds, cfg) is not None:
                mark_job("analysis", ds)
        if t >= T_REPORT and t < dt.time(16, 0) and job_done("analysis", ds) and not job_done("daily_report", ds):
            _step("daily_report", report.send_daily, ds, cal)
        if clock["is_open"]:
            if q("SELECT 1 FROM trades WHERE status IN ('open','pending_entry')"):
                _step("reconcile", _reconcile, broker, spy)
            if t >= dt.time(9, 45):
                _step("reprotect", trader.reprotect, broker, cfg)
                _step("cap", trader.enforce_cap_and_untracked, broker, cfg)
            if T_ENTRY_START <= t < T_ENTRY_END and job_done("analysis", ds):
                bucket = f"{ds}-{t.hour}{t.minute // 30}"
                if not job_done("analysis_refresh", bucket):  # pick up news that arrived since the last pass
                    if _step("analysis_refresh", analyst.analyze, broker, ds, cfg) is not None:
                        mark_job("analysis_refresh", bucket)
                _step("entries", trader.enter_approved, broker, ds, cfg)  # idempotent: candidate status gates every order
            _step("exits", trader.manage_exits, broker, cfg, cal, now_et, eff_end)
        if not clock["is_open"] and t >= T_CLOSE_DONE and not job_done("eod", ds):
            _eod(broker, ds, spy, cfg, eff_end)
    elif q("SELECT 1 FROM trades WHERE status IN ('open','pending_entry')"):
        # outside the window or on a non-trading day: keep records reconciled; anything overdue exits at next open
        _step("reconcile", _reconcile, broker, spy)
        if clock["is_open"]:
            _step("exits", trader.manage_exits, broker, cfg, cal, now_et, eff_end)
    if day > eff_end or (day == eff_end and not clock["is_open"] and t >= T_CLOSE_DONE):
        if job_done("eod", eff_end.isoformat()) or day > eff_end:
            if not q1("SELECT 1 x FROM trades WHERE status IN ('open','pending_entry')"):
                _step("final_report", report.send_final, eff_end.isoformat())
    _step("export", export.build, broker)


def _ingest(broker):
    from . import news
    r = news.ingest_all(broker)
    mark_job("news", "last")
    return r


def _reconcile(broker, spy):
    r = trader.reconcile(broker, spy)
    for t in q("SELECT * FROM trades WHERE status='closed' AND learned=0"):
        learning.record_outcome(t)
    return r


def _eod(broker, ds, spy, cfg, eff_end):
    log("eod_start", day=ds)
    _step("reconcile", _reconcile, broker, spy)
    acct = broker.account()
    pos = sum(float(p["market_value"]) for p in broker.positions())
    prev = q1("SELECT equity FROM daily_snapshots ORDER BY day DESC LIMIT 1")
    hosting = float(C.env("HOSTING_USD_PER_DAY", "0") or 0)
    if hosting:
        add_cost("hosting", "n/a", "pro-rata hosting", usd=hosting, note="HOSTING_USD_PER_DAY")
    day_cost = q1("SELECT coalesce(sum(usd),0) s FROM costs WHERE day=?", (ds,))["s"]
    ex("INSERT OR REPLACE INTO daily_snapshots(day,ts,equity,cash,positions_value,spy,completed_trades,open_positions,day_pnl,cost_usd) "
       "VALUES(?,?,?,?,?,?,?,?,?,?)",
       (ds, now_iso(), float(acct["equity"]), float(acct["cash"]), pos, spy,
        q1("SELECT count(*) n FROM trades WHERE status='closed'")["n"],
        q1("SELECT count(*) n FROM trades WHERE status IN ('open','pending_entry')")["n"],
        float(acct["equity"]) - (prev["equity"] if prev else C.START_EQUITY), day_cost))
    leftover = q("SELECT id FROM trades WHERE status IN ('open','pending_entry')")
    if leftover and dt.date.fromisoformat(ds) >= eff_end:
        mail.alert_owner("NOT FLAT after final close", f"Open trades at end of pilot: {leftover}")
    mark_job("eod", ds)
    log("eod_done", day=ds)


# ---------------- state persistence (data branch, one orphan commit each push: repo never grows) ----------------
_last_push = 0.0


def push_state(force=False):
    global _last_push
    d = C.env("STATE_DIR", "state")
    if not os.path.isdir(os.path.join(d, ".git")) or not C.env("PUSH_STATE"):
        return
    if not force and time.time() - _last_push < 150:
        return
    _last_push = time.time()
    sh = lambda *a: subprocess.run(["git", "-C", d, *a], capture_output=True, text=True)  # noqa: E731
    sh("config", "user.email", "pilot@anchorline.invalid"); sh("config", "user.name", "anchorline-bot")
    sh("add", "-A")
    tree = sh("write-tree").stdout.strip()
    commit = sh("commit-tree", tree, "-m", f"state {now_iso()}").stdout.strip()  # parentless: history never grows
    r = sh("push", "-f", "origin", f"{commit}:refs/heads/data")
    log("state_pushed", ok=r.returncode == 0, err=r.stderr[-200:] if r.returncode else "")


def main(argv):
    mode = argv[1] if len(argv) > 1 else "tick"
    if mode == "dry":
        os.environ["DRY_RUN"] = "1"
    connect()
    broker = Alpaca()  # hard-fails unless PAPER
    log("startup", mode=mode, paper=True, window=[C.PILOT_START, C.PILOT_END])
    _step("lockdown", broker.lock_down_account)
    if mode in ("tick", "dry"):
        tick(broker, dry=mode == "dry")
        push_state(True)
        return
    minutes = int(argv[2]) if len(argv) > 2 else 340
    end_at = time.time() + minutes * 60
    while time.time() < end_at:
        t0 = time.time()
        try:
            tick(broker)
        except Exception as e:  # noqa: BLE001
            log("tick_failed", level="error", error=str(e)[:300], tb=traceback.format_exc()[-600:])
            mail.alert_owner("tick failed", str(e))
        push_state()
        time.sleep(max(20, 90 - (time.time() - t0)))
    push_state(True)


if __name__ == "__main__":
    main(sys.argv)
