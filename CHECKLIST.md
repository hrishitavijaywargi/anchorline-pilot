# Final checklist (every rule in the brief)

Status key: **Done** = implemented and unit-tested, **Live** = seen working on the real paper account, **Pending** = not yet observable.

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 1 | News-driven only; specific event with working URL | Done, Live | Trades ABM/RCL each store source, headline, time, URL (`/trade/<id>`) |
| 2 | Sold within 3 trading days; flat by close of 18 Dec | Done (tests), Pending live | `rules.exit_due`, `tests/test_rules.py`; first exits due 17 Dec |
| 3 | 10% position cap, size ≤8%, intraday trim | Done, Live | ABM and RCL ≈6% of equity; `enforce_cap_and_untracked` each tick |
| 4 | Long-only, cash (not buying power), ≥10% reserve, no margin | Done, Live | Account lockdown logged (`no_shorting`, `max_margin_multiplier=1`) |
| 5 | ≥20 trades vs quality; threshold never lowered; progress reported | Done | `quality_threshold` ignores trade count (tested); report shows "n of 20". 20 likely unreachable in the window |
| 6 | Explainability; client_order_id = trade ID = permalink | Done, Live | `AL-20261216-ABM-01` is the Alpaca order id and `/trade/AL-20261216-ABM-01` |
| 7 | Paper only; hard-fail otherwise | Done, Live | `assert_paper` tested; logs show `paper: true` |
| – | News sources + learned trust; Beta(2,2); before/after logged | Done (tested) | `learning.py`; `trust_history`; shown on `/karthik`. No closed trade yet |
| – | Pipeline: analysis → filters → report → entries → monitor → force-close → reconcile → learn | Done | `run.tick`; idempotent via `job_runs` and client_order_id |
| – | Kill switch | Done | `KILL_SWITCH=1` or `new_entries_enabled=false` |
| – | Daily report before open, even on quiet days; first-day wording | Done, Live | Sent 21:45 IST 16 Dec; test for first report |
| – | Inbound email: authenticate, classify, versioned diff, ack, conservative on ambiguity | Done (tests) | `tests/test_inbound.py`. Real squad_1 mail not yet received |
| – | Several changes in a row; full history | Done (tested) | v1…vN in `config_versions` |
| – | Injection / impersonation ignored | Done (tested) | spoof, other senders, "ignore previous instructions" |
| – | Dashboard: /karthik, /family/<id>, /owner, /trade/<id>; mobile; from DB | Done, Live | https://anchorline-pilot-omega.vercel.app |
| – | Cost per call and per day | Done, Live | `costs` table; `/karthik` cost section |
| – | Disclaimer on dashboard and emails | Done | Footer on every page and email |
| – | Final wrap-up email after last close | Done, Pending | Sends after 16:05 ET on the last pilot day |
| – | Assumptions in README and on Karthik's view | Done | README + `/karthik` |
| – | Secrets only in env/GitHub secrets; .env.example | Done | No keys in repo |
| – | Alert email on failure | Done, Live | `[Anchorline ALERT]` mails received earlier |
