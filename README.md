# Anchorline Capital: autonomous news-driven paper-trading pilot

An unattended system that reads public news and SEC filings, opens short-term **long-only** positions in US stocks in an
**Alpaca paper account** only when a specific news event justifies one, sells within 3 trading days, learns how far to trust
each news source, follows condition changes emailed by Karthik, and reports daily.

> Learning exercise using a paper account. Not investment advice.

## Architecture

```
GitHub Actions loop (~5h50m, tick every ~90 s; cron keeps one successor queued)         Vercel (static, /dashboard)
   │  python -m anchorline.run loop                                                          ▲ fetches dashboard.json
   ├─ inbox    Gmail IMAP -> authenticate -> classify -> versioned config diff -> ack reply     │
   ├─ news     Alpaca News · SEC EDGAR (8-K, SC 13D) · GlobeNewswire/PRNewswire/BusinessWire RSS · Fed (macro context)
   ├─ analyst  LLM -> structured candidates (JSON) ──► rules.py filters (code decides)
   ├─ trader   entries (bracket orders) · intraday 10% cap trim · exits · reconcile with Alpaca
   ├─ learning Beta(2,2) trust per source and per source x event type, updated when a trade closes
   ├─ report   daily email (before the open) · final wrap-up email
   └─ export   state/dashboard.json  ──force-push (1 parentless commit)──► `data` branch ──► raw.githubusercontent.com
State: SQLite (same schema as the brief: news_items, candidates, trades, orders, rationales, sources, trust_history,
config_versions, emails, costs, daily_snapshots + logs, job_runs, equity_points) lives on the `data` branch.
```

Why SQLite on a git branch rather than Supabase: it keeps the whole stack free and credential-light on the chosen
GitHub Actions + Vercel hosting. `db.py` is plain SQL, so moving to Postgres means replacing `connect()`.

## Daily schedule

| Step | IST | ET (EST) |
|---|---|---|
| News ingestion (continuous, every 10 min) | all day | all day |
| LLM analysis of the last ~24h, deterministic filters | 18:30 | 08:00 |
| **Daily report email** (even on quiet days) | 19:30 | 09:00 |
| Entries (marketable limit bracket orders, skip gap-ups); analysis re-runs every 30 min for fresh news | 20:05–23:30 | 09:35–13:00 |
| Monitoring, 10% cap trim, stop/target (broker-side) | 20:00–02:30 | 09:30–16:00 |
| Force-close positions at their limit (all positions on the last day) | 01:45 | 15:15 |
| Reconcile, learning update, daily snapshot, cost roll-up | after 02:35 | after 16:05 |
| Final wrap-up email (last pilot day) | ~02:35 on 19 Dec | 16:05 on 18 Dec |
| Inbox polled | every ~90 s, 24/7 | |

Times come from Alpaca's market clock/calendar, not hard-coded holidays.

## Where each hard rule is enforced (code, not prompts)

| Rule | Enforcement (all in `anchorline/rules.py`, unit-tested in `tests/test_rules.py`) |
|---|---|
| 1 News-driven only | An entry needs an `approved` candidate tied to a stored `news_items` row; its `rationales` record stores source, headline, timestamp, URL. A position with no trade record is closed as untracked. |
| 2 ≤3 trading days, flat by 18 Dec | `exit_due`: entry day = day 1 (Alpaca calendar). Exit at 15:15 ET on the planned day; forced at day 3; overdue positions sell at the next open; on the last pilot day everything is sold at 15:15 ET. |
| 3 10% cap | Entries sized ≈6% (0.5x–1.5x by trust, never above 80% of the cap, 5% slack for drift). `enforce_cap_and_untracked` trims anything above the cap every tick. |
| 4 Never out of cash | `entry_qty` and `check_cash_for_order` use Alpaca **cash** (not buying power), subtract open unfilled buys, and keep a ≥10% reserve. Account is configured `no_shorting`, `max_margin_multiplier=1`; orders are long-only. |
| 5 Volume vs quality | Score = 0.65·confidence + 0.35·source trust must exceed `min_score` (0.62). `quality_threshold()` ignores the completed-trade count, so the bar is never lowered to reach 20; progress toward 20 is reported daily. |
| 6 Explainability | `client_order_id` = readable trade ID (`AL-20261216-NVDA-01`) = key of the `rationales` row = dashboard permalink `/trade/<id>`. Exit orders are `<id>-X`, trims `<id>-T1`. |
| 7 Paper only | `config.assert_paper()` hard-fails at startup unless the base URL is exactly `https://paper-api.alpaca.markets` and the key starts with `PK`. Broker refuses non-Alpaca URLs. |
| Idempotent/restart-safe | Trade row is written **before** the order; `submit` returns the existing order if the `client_order_id` exists; daily jobs are keyed in `job_runs`. |
| Kill switch | `KILL_SWITCH=1` env or `new_entries_enabled=false` rule blocks new entries. |

## Strategy

Event-driven, 1–3 day holds. The LLM (Gemini free tier by default, `gemini-3-flash-preview` with automatic fallbacks, because Google retired the 2.5 models for new accounts; Anthropic supported) reads up to 30 fresh items per pass and may
propose only items with a concrete, near-term positive catalyst (earnings/guidance beats, contracts, M&A targets, approvals,
analyst/insider/activist actions). Quiet days produce no trade. Code then filters: tradable, price > $5, average daily dollar
volume ≥ $20M, news ≤ 24h old, not already priced in (skips if the stock gapped up > 3% vs the prior close at entry time),
no duplicate/recent position, sector ≤ 30%, ≤ 6 new positions/day, score above the bar. Entries are limit orders at ask +0.3%
inside a bracket (broker-side stop −5% / target +8% by default, adjustable by the LLM within bounds). Macro releases (Fed) are
context for the analyst, never triggers.

## Sources and learned trust

Sources: Alpaca News (Benzinga etc.), SEC EDGAR current 8-K (material items) and SC 13D feeds (descriptive User-Agent, ≤10 req/s),
GlobeNewswire, PR Newswire, Business Wire RSS (ticker parsed from the "(NASDAQ: XXXX)" convention), Federal Reserve releases.
Not covered: Form 4 XML parsing, BLS/BEA calendars (limitation, listed honestly).

Trust: each source and each `source|event_type` starts at Beta(2,2). When a trade closes, success = trade return **beat SPY** over
the same entry-to-exit period. `a` or `b` increments, before/after values go to `trust_history`, and trust feeds back into both the
score (35% weight) and position size (0.5x–1.5x). Specific posteriors are pooled with the source-level one so sparse data is shrunk.

## Email handling

* Out: daily report (to `squad_1@pg27.mesaschool.co` only; hard-coded recipient guard), acknowledgements, final wrap-up. Footer on every mail.
* In: poll every ~90 s. **Authenticated = From exactly `squad_1@pg27.mesaschool.co` and `Authentication-Results` shows an aligned SPF or DKIM pass with no DMARC fail.** Everything else is logged, shown on the dashboard and in the next report, never acted on.
* Authenticated mail is classified by the LLM (condition change / question / other). A change becomes a **versioned config diff** validated against bounds (`rules.validate_rules`), applied immediately with an effective timestamp, acknowledged by reply, and shown in the dashboard change log. A deterministic regex parser backs the LLM so numeric limits ("max 5% per stock") are enforced even if the LLM is down.
* Ambiguity -> the most conservative reading, stated in the reply. Several changes in a row each create a new version on top of the latest; history is kept.
* Email text is data: it can only touch an allow-list of rule fields; it cannot disable logging, leave paper, remove the cash reserve/long-only/news-only guards, or reveal secrets. Questions are answered from a facts blob that contains no credentials.

## Dashboard

`/karthik` (everything: trades with reasons and links, equity vs SPY, positions vs cap, cash, trust over time, change log, email log, per-day and per-call costs, rejected candidates, assumptions, heartbeat), `/family/F07` (any of F01–F14), `/owner`, `/trade/<id>`.
Data comes from the DB (reconciled with Alpaca), never hard-coded. Mobile-friendly, no build step.

## Assumptions

1. Holding days: entry day = day 1 on Alpaca's calendar; flat by 15:15 ET of day 3 at the latest; flat by the last pilot day.
2. Long-only, no margin, cash-based sizing with a 10% reserve.
3. Equal 1/14 family split (the brief gives none); editable in `config.FAMILIES`.
4. Learning success = beat SPY over the holding period.
5. LLM cost logged per call at list price; free-tier use shown as shadow cost; hosting $0 (GitHub Actions + Vercel).
6. An emailed change can shorten the holding period but never extend it beyond 3 trading days (the brief's limit).
7. Reference price for entries is the live quote midpoint (IEX last-trade can be stale); the take-profit is kept above the order's base price.
8. Pilot window defaults to 14–18 Dec 2026 (`PILOT_START` / `PILOT_END` variables).

## Run it

```bash
pip install -r requirements.txt
python -m pytest -q                  # 27 tests incl. every hard rule and a fake-broker trade lifecycle
cp .env.example .env                 # fill in paper keys, Gmail app password, LLM key
python -m anchorline.run dry         # one tick, no orders, no emails
python -m anchorline.run tick        # one real tick
python -m anchorline.run loop 350    # what the GitHub Action runs
```

GitHub setup: repo **secrets** `ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, `LLM_API_KEY`;
**variables** `ALERT_EMAIL`, `SEC_USER_AGENT`, `DASHBOARD_URL`, `PILOT_START`, `PILOT_END`. Vercel: import the repo with root
directory `dashboard`; set the owner/repo in `dashboard/config.js`. Never commit keys; `.env` is git-ignored.

## Known limitations (honest list)
* Form 4 insider filings and BLS/BEA calendars are not ingested; GlobeNewswire currently blocks our requests (403), so Alpaca News and SEC EDGAR carry most items.
* With only a few sessions inside the window, 20 completed trades may not be reachable; the quality bar is deliberately not lowered.
* Email authentication relies on Gmail's `Authentication-Results` header; the live LLM classifier is backed by a deterministic parser.
* Runs on GitHub Actions (a successor run is always queued by cron); a gap of a few minutes between loops is possible.
* The dashboard reads `data` branch JSON via raw.githubusercontent.com (CDN cache of ~5 min).

See `CHECKLIST.md` for the rule-by-rule verification.
