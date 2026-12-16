"""Daily report (before the US open), final wrap-up, and plain facts for answering questions."""
from __future__ import annotations

import datetime as dt
import html
import json

from . import config as C, learning, mail, rules
from .db import add_cost, current_rules, ex, job_done, log, mark_job, q, q1

DASH = lambda: (C.env("DASHBOARD_URL", "") or "").rstrip("/")  # noqa: E731


def portfolio(broker=None) -> dict:
    snap = q1("SELECT * FROM equity_points ORDER BY ts DESC LIMIT 1") or {}
    first = q1("SELECT * FROM equity_points ORDER BY ts ASC LIMIT 1") or {}
    eq = snap.get("equity") or C.START_EQUITY
    spy_ret = (snap["spy"] / first["spy"] - 1) if snap.get("spy") and first.get("spy") else None
    closed = q("SELECT * FROM trades WHERE status='closed'")
    return {"equity": eq, "ret": eq / C.START_EQUITY - 1, "spy_ret": spy_ret, "completed": len(closed),
            "wins": sum(1 for t in closed if (t["pnl"] or 0) > 0), "closed": closed}


def cost_today(day: str) -> float:
    return q1("SELECT coalesce(sum(usd),0) s FROM costs WHERE day=?", (day,))["s"]


def cost_total() -> float:
    return q1("SELECT coalesce(sum(usd),0) s FROM costs")["s"]


def _money(x):
    return "n/a" if x is None else f"${x:,.2f}"


def _pct(x):
    return "n/a" if x is None else f"{x:+.2%}"


def status_facts() -> str:
    p = portfolio()
    opn = q("SELECT ticker,entry_price,qty,entry_day FROM trades WHERE status='open'")
    return json.dumps({"equity": p["equity"], "return": p["ret"], "spy_return": p["spy_ret"], "completed_trades": p["completed"],
                       "target_trades": C.TARGET_TRADES, "open_positions": opn, "rules": current_rules(),
                       "paper_account_only": True, "total_cost_usd": cost_total()}, default=str)


def _trade_line(t, link=True):
    u = f"{DASH()}/trade/{t['id']}" if DASH() else t["id"]
    return f"{t['ticker']} ({t['id']}) {u}"


def build_daily(day: str, calendar: list[dt.date]) -> tuple[str, str, str]:
    p = portfolio()
    cfg = current_rules()
    first_day = not q1("SELECT 1 x FROM trades WHERE status!='failed'")
    new_today = q("SELECT t.*, r.news_headline, r.news_url, r.news_source, r.news_published_at, r.reason, r.planned_exit "
                  "FROM trades t JOIN rationales r ON r.trade_id=t.id WHERE t.entry_day=? AND t.status!='failed'", (day,))
    closed_recent = q("SELECT * FROM trades WHERE status='closed' ORDER BY exit_at DESC LIMIT 8")
    opn = q("SELECT * FROM trades WHERE status IN ('open','pending_entry')")
    approved = q("SELECT c.*, n.headline, n.url FROM candidates c JOIN news_items n ON n.id=c.news_id WHERE c.day=? AND c.status='approved'", (day,))
    rejected = q("SELECT ticker, reasons, score, event_type FROM candidates WHERE day=? AND status IN ('rejected','skipped') ORDER BY score DESC LIMIT 8", (day,))
    trust = [t for t in q("SELECT * FROM trust_history WHERE date(ts)>=date(?,'-1 day') ORDER BY id DESC LIMIT 6", (day,))]
    changes = q("SELECT * FROM config_versions WHERE source LIKE 'email:%' ORDER BY version DESC LIMIT 3")
    emails_ign = q("SELECT sender,subject,note FROM emails WHERE direction='in' AND authenticated=0 AND date(ts)>=date(?,'-1 day')", (day,))
    news_n = q1("SELECT count(*) n FROM news_items WHERE date(fetched_at)>=date(?,'-1 day')", (day,))["n"]
    spend = cost_today(day)

    L = [f"Anchorline pilot - daily report for {day} (sent before the US open)", ""]
    L.append(f"PORTFOLIO: {_money(p['equity'])} vs $100,000 start ({_pct(p['ret'])}); SPY over the same period {_pct(p['spy_ret'])}.")
    L.append(f"PROGRESS: {p['completed']} of {C.TARGET_TRADES} completed round-trip trades (quality bar min_score={cfg['min_score']}, never lowered to hit the count).")
    L.append("")
    L.append("TODAY'S PLAN / TRADES:")
    if approved:
        for c in approved:
            L.append(f" - PLAN BUY {c['ticker']} (score {c['score']:.2f}, {c['event_type']}): {c['rationale']}\n   News: {c['headline']} - {c['url']}")
    elif new_today:
        pass
    else:
        why = "; ".join(f"{r['ticker']} ({', '.join(json.loads(r['reasons'] or '[]')) or 'low score'})" for r in rejected)
        L.append(f" - No trades planned today. {news_n} news items reviewed in the last day; "
                 + (f"{len(rejected)} candidates rejected: {why}." if rejected else "no candidate met the quality bar."))
    for t in new_today:
        L.append(f" - BOUGHT {t['ticker']} [{t['id']}] ({t['status']}): {t['reason']}\n   News: {t['news_source']} | {t['news_headline']} | {t['news_published_at']} | {t['news_url']}\n   Exit plan: {t['planned_exit']}")
    L.append("")
    L.append("EARLIER TRADES:")
    if not closed_recent and not opn:
        L.append(" - None yet (this is the first report)." if first_day else " - None.")
    for t in closed_recent:
        L.append(f" - CLOSED {t['ticker']} [{t['id']}]: {_pct(t['ret'])} ({_money(t['pnl'])}) vs SPY {_pct(t['spy_ret'])}; exit {t['exit_reason']}.")
    L.append("")
    L.append("OPEN POSITIONS:")
    if not opn:
        L.append(" - none (flat).")
    for t in opn:
        n = rules.trading_day_number(dt.date.fromisoformat(t['entry_day']), dt.date.fromisoformat(day), calendar)
        L.append(f" - {t['ticker']} qty {t['qty'] or t['qty_planned']} entry {_money(t['entry_price'])}; day {max(n,1)} of {cfg['max_hold_days']}; planned exit day {t['planned_hold_days']}; stop {t['stop_price']} / target {t['target_price']}.")
    L.append("")
    L.append("SOURCE TRUST CHANGES: " + ("; ".join(f"{h['key']} {h['before']:.2f}->{h['after']:.2f} ({h['outcome']})" for h in trust) if trust else "none since the last report."))
    L.append("CONDITION CHANGES (latest): " + ("; ".join(f"v{c['version']}: {c['interpretation']}" for c in changes) if changes else "none received."))
    if emails_ign:
        L.append("UNAUTHENTICATED/OTHER EMAIL IGNORED: " + "; ".join(f"{e['sender']} '{e['subject']}' ({e['note']})" for e in emails_ign))
    L.append(f"RUNNING COST TODAY: ${spend:.4f} (total ${cost_total():.4f}).")
    if DASH():
        L.append(f"Dashboard: {DASH()}/karthik")
    text = "\n".join(L)
    body = "<div style='font-family:Arial,sans-serif;font-size:14px;line-height:1.45'><pre style='white-space:pre-wrap;font-family:inherit'>" + html.escape(text) + "</pre></div>"
    return f"Anchorline daily report {day}: {_money(p['equity'])} ({_pct(p['ret'])}), {p['completed']}/{C.TARGET_TRADES} trades", body, text


def send_daily(day: str, calendar) -> bool:
    if job_done("daily_report", day):
        return True
    s, h, t = build_daily(day, calendar)
    ok = mail.send(s, h, t)
    if ok:
        mark_job("daily_report", day)
    return ok


def send_final(day: str) -> bool:
    if job_done("final_report", "final"):
        return True
    p = portfolio()
    closed = p["closed"]
    best = max(closed, key=lambda t: t["ret"] or -9, default=None)
    worst = min(closed, key=lambda t: t["ret"] or 9, default=None)
    L = [f"Anchorline pilot - FINAL WRAP-UP (after the last close, {day})", "",
         f"Final value {_money(p['equity'])} vs $100,000 start ({_pct(p['ret'])}); SPY over the period {_pct(p['spy_ret'])}.",
         f"Completed trades: {p['completed']} (target {C.TARGET_TRADES}); win rate {p['wins']}/{p['completed']}" + (f" = {p['wins']/p['completed']:.0%}." if p['completed'] else "."),
         "Open positions at the end: " + str(q1("SELECT count(*) n FROM trades WHERE status IN ('open','pending_entry')")["n"]),
         ""]
    if best: L.append(f"Best: {best['ticker']} {_pct(best['ret'])}. Worst: {worst['ticker']} {_pct(worst['ret'])}.")
    L.append("\nALL COMPLETED TRADES:")
    for t in sorted(closed, key=lambda t: t["entry_at"] or ""):
        L.append(f" - {t['id']}: {_pct(t['ret'])} ({_money(t['pnl'])}) vs SPY {_pct(t['spy_ret'])}; {t['exit_reason']}  {DASH()}/trade/{t['id']}")
    L.append("\nSOURCE TRUST (now): " + "; ".join(f"{s['key']}={s['trust']:.2f} (a={s['a']:.0f},b={s['b']:.0f})" for s in learning.all_trust() if '|' not in s['key']))
    L.append("CONDITION CHANGES APPLIED: " + ("; ".join(f"v{c['version']} {c['effective_at']}: {c['interpretation']}" for c in q("SELECT * FROM config_versions WHERE source LIKE 'email:%'")) or "none"))
    L.append(f"TOTAL RUNNING COST: ${cost_total():.4f}")
    text = "\n".join(L)
    ok = mail.send(f"Anchorline FINAL wrap-up: {_money(p['equity'])} ({_pct(p['ret'])})",
                   "<pre style='white-space:pre-wrap;font-family:Arial,sans-serif;font-size:14px'>" + html.escape(text) + "</pre>", text)
    if ok:
        mark_job("final_report", "final")
    return ok
