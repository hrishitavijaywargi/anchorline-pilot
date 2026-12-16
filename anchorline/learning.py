"""Source trust (Beta posterior) and the learning loop.

Trust key: "<source>" and "<source>|<event_type>", each Beta(2,2) prior. Effective trust blends both
(the specific posterior is pooled with the source-level one, so sparse event-type data is shrunk).
Outcome: trade return vs SPY over the same holding period. Beat = success (a+1), lag = failure (b+1).
"""
from __future__ import annotations

import json

from . import config as C
from .db import ex, log, now_iso, q, q1


def _get(key: str) -> dict:
    r = q1("SELECT * FROM sources WHERE key=?", (key,))
    if r:
        return r
    src, _, et = key.partition("|")
    a, b = C.TRUST_PRIOR
    ex("INSERT INTO sources(key,name,event_type,a,b,updated_at) VALUES(?,?,?,?,?,?)", (key, src, et or None, a, b, now_iso()))
    return q1("SELECT * FROM sources WHERE key=?", (key,))


def trust(source: str, event_type: str | None = None) -> float:
    s = _get(source)
    if not event_type:
        return s["a"] / (s["a"] + s["b"])
    e = _get(f"{source}|{event_type}")
    # pool: specific counts beyond the prior add to the source-level posterior
    pa, pb = C.TRUST_PRIOR
    a = s["a"] + (e["a"] - pa)
    b = s["b"] + (e["b"] - pb)
    return a / (a + b)


def record_outcome(trade: dict) -> None:
    """Update trust for the trade's triggering source after it closed. Logs before/after."""
    if trade.get("learned") or trade.get("spy_ret") is None or trade.get("ret") is None:
        return
    success = trade["ret"] > trade["spy_ret"]
    src, et = trade["source"], trade.get("event_type") or "other"
    for key in (src, f"{src}|{et}"):
        row = _get(key)
        before = row["a"] / (row["a"] + row["b"])
        a, b = row["a"] + (1 if success else 0), row["b"] + (0 if success else 1)
        ex("UPDATE sources SET a=?,b=?,updated_at=? WHERE key=?", (a, b, now_iso(), key))
        ex("INSERT INTO trust_history(ts,key,trade_id,outcome,trade_ret,spy_ret,before,after,a,b) VALUES(?,?,?,?,?,?,?,?,?,?)",
           (now_iso(), key, trade["id"], "beat_spy" if success else "lagged_spy", trade["ret"], trade["spy_ret"],
            before, a / (a + b), a, b))
        log("trust_update", key=key, trade=trade["id"], before=round(before, 4), after=round(a / (a + b), 4),
            outcome="beat" if success else "lag")
    ex("UPDATE trades SET beat_spy=?, learned=1 WHERE id=?", (1 if success else 0, trade["id"]))


def all_trust() -> list[dict]:
    return [{**r, "trust": r["a"] / (r["a"] + r["b"])} for r in q("SELECT * FROM sources ORDER BY key")]
