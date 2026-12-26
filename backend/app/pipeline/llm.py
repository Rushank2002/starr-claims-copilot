"""LLM client: a chain of OpenAI-compatible providers (Groq first, Gemini as fallback), JSON output only.

Why a chain: free tiers have small daily quotas. A short rate limit (tokens per minute) is waited out
on the same provider; a daily quota or a long wait puts that provider on cooldown and the call moves
to the next one. Every call records tokens, cost and which provider/model answered.
"""
import base64
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field

import httpx

from app.config import get_settings

log = logging.getLogger("llm")


class LLMUnavailable(RuntimeError):
    pass


@dataclass
class Provider:
    name: str
    base_url: str
    key: str
    vision_model: str
    text_model: str
    price_in: float  # USD per 1M input tokens
    price_out: float


@dataclass
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0
    cost_inr: float = 0.0
    calls: int = 0
    ms: float = 0.0
    by_step: dict = field(default_factory=dict)
    by_provider: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, step: str, provider: str, tin: int, tout: int, cost: float, ms: float) -> None:
        with self._lock:  # pages are extracted in parallel threads
            self.tokens_in += tin
            self.tokens_out += tout
            self.cost_inr += cost
            self.calls += 1
            self.ms += ms
            s = self.by_step.setdefault(step, {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_inr": 0.0})
            s["calls"] += 1
            s["tokens_in"] += tin
            s["tokens_out"] += tout
            s["cost_inr"] = round(s["cost_inr"] + cost, 4)
            self.by_provider[provider] = self.by_provider.get(provider, 0) + 1


def providers() -> list[Provider]:
    s = get_settings()
    out = []
    if s.groq_api_key:
        out.append(Provider("groq", s.groq_base_url, s.groq_api_key, s.vision_model, s.text_model,
                            s.vision_price_in, s.vision_price_out))
    if s.gemini_api_key:
        out.append(Provider("gemini", s.gemini_base_url, s.gemini_api_key, s.gemini_model, s.gemini_model,
                            s.gemini_price_in, s.gemini_price_out))
    if s.llm_provider == "none":
        return []
    return out


def available() -> bool:
    return any(p.name not in _cooldown or _cooldown[p.name] < time.time() for p in providers())


# provider name -> unix time until which it is skipped (daily quota hit, auth error, outage)
_cooldown: dict[str, float] = {}


def provider_status() -> dict:
    now = time.time()
    return {p.name: {"model": p.vision_model, "cooling_down_s": max(0, round(_cooldown.get(p.name, 0) - now))}
            for p in providers()}


def _parse_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text.strip(), flags=re.S)  # reasoning models
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model output")
    return json.loads(text[start : end + 1])


def _retry_after(r: httpx.Response) -> float:
    ra = r.headers.get("retry-after")
    if ra:
        try:
            return float(ra)
        except ValueError:
            pass
    # Groq: "Please try again in 2m3.5s" / "in 450ms"; Gemini: "retryDelay": "30s"
    m = re.search(r"try again in ([\dhms.]+)", r.text) or re.search(r'"retryDelay":\s*"([\d.]+s)"', r.text)
    return _duration_s(m.group(1)) if m else 0.0


def _duration_s(text: str) -> float:
    total = 0.0
    for num, unit in re.findall(r"([\d.]+)(ms|h|m|s)", text):
        total += float(num) * {"h": 3600, "m": 60, "s": 1, "ms": 0.001}[unit]
    return total


class _Skip(Exception):
    """This provider cannot serve the call now; try the next one."""


def _call(p: Provider, messages: list[dict], vision: bool, max_tokens: int, step: str, usage: Usage | None) -> dict:
    s = get_settings()
    model = p.vision_model if vision else p.text_model
    body = {"model": model, "messages": messages, "temperature": 0, "max_tokens": max_tokens,
            "response_format": {"type": "json_object"}}
    headers = {"Authorization": f"Bearer {p.key}"}
    last: Exception | None = None
    for attempt in range(s.llm_max_retries + 1):
        t0 = time.monotonic()
        try:
            r = httpx.post(f"{p.base_url.rstrip('/')}/chat/completions", json=body, headers=headers, timeout=s.llm_timeout_s)
        except httpx.TransportError as exc:
            last = exc
            time.sleep(min(2 ** attempt, 15))
            continue
        if r.status_code == 429:
            wait = _retry_after(r)
            daily = bool(re.search(r"per day|RPD|daily|quota", r.text, re.I)) and "per minute" not in r.text.lower()
            if daily:
                _cooldown[p.name] = time.time() + max(wait, 600)
                raise _Skip(f"{p.name} daily quota exhausted (retry in {wait:.0f}s)")
            if wait > s.llm_max_wait_s:
                # per-minute limit with a long wait: let other providers serve meanwhile, back soon
                _cooldown[p.name] = time.time() + wait
                raise _Skip(f"{p.name} rate limited for {wait:.0f}s")
            time.sleep(max(wait, 2) + 0.5)
            last = RuntimeError(f"{p.name} 429")
            continue
        if r.status_code in (401, 403):
            _cooldown[p.name] = time.time() + 3600
            raise _Skip(f"{p.name} auth failed ({r.status_code})")
        if r.status_code == 400 and "response_format" in body and ("json" in r.text.lower() or "response_format" in r.text):
            body.pop("response_format")  # some model/endpoint pairs reject json mode; prompt still asks for JSON
            continue
        if r.status_code == 404 or (r.status_code == 400 and "model" in r.text.lower()):
            _cooldown[p.name] = time.time() + 3600
            raise _Skip(f"{p.name} model {model} unavailable: {r.text[:150]}")
        if r.status_code >= 500:
            last = RuntimeError(f"{p.name} HTTP {r.status_code}")
            time.sleep(min(2 ** attempt, 15))
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"{p.name} HTTP {r.status_code}: {r.text[:300]}")
        try:
            data = r.json()
            content = data["choices"][0]["message"]["content"] or ""
            out = _parse_json(content)
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            last = exc
            continue
        u = data.get("usage") or {}
        tin, tout = int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0))
        if usage is not None:
            cost = (tin * p.price_in + tout * p.price_out) / 1e6 * s.usd_to_inr
            usage.add(step, p.name, tin, tout, cost, (time.monotonic() - t0) * 1000)
        out["_model"] = f"{p.name}:{model}"
        return out
    raise _Skip(f"{p.name} failed after retries: {last}")


def chat_json(messages: list[dict], *, vision: bool, step: str, usage: Usage | None = None, max_tokens: int = 2000) -> dict:
    """Try each provider in order; returns the parsed JSON (with "_model" naming who answered)."""
    chain = providers()
    if not chain:
        raise LLMUnavailable("no LLM provider configured (GROQ_API_KEY / GEMINI_API_KEY)")
    errors: list[str] = []
    for _round in range(3):
        for p in chain:
            if _cooldown.get(p.name, 0) > time.time():
                continue
            try:
                return _call(p, messages, vision, max_tokens, step, usage)
            except _Skip as e:
                log.warning("LLM fallback: %s", e)
                errors.append(str(e))
        # every provider is cooling down: wait if one comes back soon, otherwise give up (caller degrades)
        soonest = min(_cooldown.get(p.name, 0) for p in chain) - time.time()
        if soonest > get_settings().llm_max_block_s:
            break
        time.sleep(max(soonest, 0) + 1)
    raise LLMUnavailable("all LLM providers unavailable: " + "; ".join(errors[-3:]))


def configured() -> bool:
    return bool(providers())


def image_part(jpeg: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}
