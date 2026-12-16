"""LLM wrapper. Providers: gemini (default, free tier) or anthropic. Every call is costed and logged."""
from __future__ import annotations

import json
import re
import time

import requests

from . import config as C
from .db import add_cost, log

# USD per 1M tokens, list price. Override via env for accuracy. Free tiers bill $0 but we log list-price "shadow" cost.
PRICES = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
}


def provider() -> str:
    return (C.env("LLM_PROVIDER", "gemini") or "gemini").lower()


_discovered: str | None = None


def discover_gemini_model(key: str) -> str | None:
    """Model names change; ask the API which generateContent models this key can use and pick a current Flash."""
    global _discovered
    if _discovered:
        return _discovered
    try:
        r = requests.get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                         headers={"x-goog-api-key": key}, timeout=30)
        names = [m["name"].split("/")[-1] for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
        good = [n for n in names if "flash" in n and not any(x in n for x in ("lite", "image", "tts", "live", "audio", "thinking", "preview-0", "exp"))]
        good.sort(key=lambda n: [int(x) if x.isdigit() else 0 for x in __import__("re").findall(r"\d+", n)], reverse=True)
        _discovered = (good or names or [None])[0]
        log("llm_model_discovered", model=_discovered, available=names[:15])
    except Exception as e:  # noqa: BLE001
        log("llm_discovery_failed", level="warn", error=str(e)[:200])
    return _discovered


def model() -> str:
    return C.env("LLM_MODEL") or _discovered or ("gemini-3-flash-preview" if provider() == "gemini" else "claude-haiku-5-5")


def _price(m: str) -> tuple[float, float]:
    if C.env("LLM_PRICE_IN") and C.env("LLM_PRICE_OUT"):
        return float(C.env("LLM_PRICE_IN")), float(C.env("LLM_PRICE_OUT"))
    return PRICES.get(m, (0.30, 2.50) if m.startswith("gemini") else (0.0, 0.0))  # unknown Gemini model: estimate at 2.5-flash list price


def _parse_json(text: str):
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise


def call_json(system: str, user: str, purpose: str, max_tokens=6000, retries=3):
    """Returns parsed JSON or None. Logs cost per call."""
    key = C.env("LLM_API_KEY")
    if not key:
        log("llm_no_key", level="warn", purpose=purpose)
        return None
    m0, p = model(), provider()
    rotation = [m0] + [x for x in ("gemini-3.5-flash-lite", "gemini-flash-latest", "gemini-flash-lite-latest") if x != m0]
    delay = 2.0
    m = m0
    for i in range(retries + 3):
        if p == "gemini":
            m = rotation[i % len(rotation)] if not C.env("LLM_MODEL") else m0
        try:
            if p == "gemini":
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json={"systemInstruction": {"parts": [{"text": system}]},
                          "contents": [{"role": "user", "parts": [{"text": user}]}],
                          "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json",
                                               "maxOutputTokens": max_tokens,
                                               "thinkingConfig": {"thinkingBudget": 0}}},
                    timeout=50)
                if r.status_code == 400 and "hinking" in r.text:  # model rejects the thinking switch: retry plain
                    r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                                      headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                                      json={"systemInstruction": {"parts": [{"text": system}]},
                                            "contents": [{"role": "user", "parts": [{"text": user}]}],
                                            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json",
                                                                 "maxOutputTokens": max_tokens}}, timeout=50)
                if r.status_code == 404 and not C.env("LLM_MODEL") and discover_gemini_model(key) and discover_gemini_model(key) != m:
                    m = discover_gemini_model(key); continue
                if r.status_code in (429, 500, 503):
                    time.sleep(min(delay, 4)); continue
                r.raise_for_status()
                d = r.json()
                txt = d["candidates"][0]["content"]["parts"][0]["text"]
                u = d.get("usageMetadata", {})
                tin, tout = u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)
            else:
                r = requests.post("https://api.anthropic.com/v1/messages",
                                  headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                                  json={"model": m, "max_tokens": max_tokens, "temperature": 0.2, "system": system,
                                        "messages": [{"role": "user", "content": user}]}, timeout=100)
                if r.status_code in (429, 500, 529) and i < retries - 1:
                    time.sleep(delay); delay *= 2; continue
                r.raise_for_status()
                d = r.json()
                txt = d["content"][0]["text"]
                tin, tout = d["usage"]["input_tokens"], d["usage"]["output_tokens"]
            pin, pout = _price(m)
            add_cost("llm", m, purpose, tin, tout, (tin * pin + tout * pout) / 1e6,
                     "free tier: list-price shadow cost" if p == "gemini" else "")
            return _parse_json(txt)
        except Exception as e:  # noqa: BLE001
            log("llm_error", level="warn", purpose=purpose, attempt=i, error=str(e)[:300])
            time.sleep(2)
    return None
