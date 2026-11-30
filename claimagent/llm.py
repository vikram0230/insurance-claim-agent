"""Gemini clients with key and model fallback.

``with_fallback`` runs one call over the (key, model) grid in order:
- 429 per minute: wait and retry once; 429 per day: this (key, model) is spent, try the next key.
- 5xx (500, 502, 503, 504) or a timed-out call: the model itself is overloaded, so other keys
  will not help. Go straight to the next model, and skip this one for MODEL_COOLDOWN_S on
  later calls too. (Live log: one 503 model was retried on keys 1..9 for every frame.)
- 404, or a 400/403 saying the model is not found or not supported: the model does not exist
  for this API; it is skipped on every key for the rest of the process.
- anything else (a genuine bad request): raise. It would fail the same way on every model.

The order and the reasons for every skip are recorded in ``attempts`` so latency and
fallback behaviour can be reported per stage.
"""

from __future__ import annotations

import asyncio
import logging
import time
import httpx
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, TypeVar

from google import genai
from google.genai import errors, types

from .config import google_api_keys

log = logging.getLogger(__name__)
T = TypeVar("T")

_clients: dict[str, genai.Client] = {}
_exhausted: set[tuple[str, str]] = set()   # (key, model) pairs whose daily quota is spent
_missing: set[str] = set()                   # models the API says do not exist / are not supported


API_VERSION = "v1beta"  # google-genai 3.x defaults to v1, where the Live models return 404


def client_for(key: str) -> genai.Client:
    if key not in _clients:
        _clients[key] = genai.Client(api_key=key, http_options=types.HttpOptions(api_version=API_VERSION))
    return _clients[key]


def _key_label(i: int, key: str | None = None) -> str:
    """Env-var name of a key for logs (never the key). Uses the configured name when known,
    so a custom GOOGLE_API_KEY_ORDER is reported correctly; else the position."""
    from .config import _LABELS
    if key is not None and key in _LABELS:
        return _LABELS[key]
    return "GOOGLE_API_KEY" if i == 0 else f"GOOGLE_API_KEY{i + 1}"


@dataclass
class Attempt:
    key: str  # env var name, never the key itself
    model: str
    outcome: str


@dataclass
class FallbackResult:
    value: Any
    key: str
    model: str
    attempts: list[Attempt] = field(default_factory=list)


class NoModelAvailable(RuntimeError):
    def __init__(self, attempts: list[Attempt]):
        super().__init__("no key/model combination succeeded: " + "; ".join(
            f"{a.key}/{a.model}: {a.outcome}" for a in attempts))
        self.attempts = attempts


RATE_LIMIT_RETRY_S = 20.0


def _classify(exc: Exception) -> str:
    """429 is either a per-minute rate limit (wait and retry) or a spent daily quota (next
    key). Treating every 429 as a spent key stopped a batch of 6 parallel vision calls
    from ever retrying (Phase 3, sweep 20261129-002307)."""
    code = getattr(exc, "code", None)
    if code == 429:
        text = str(exc).lower()
        return "key_exhausted" if ("perday" in text or "per day" in text or "daily" in text) else "rate_limited"
    text = str(exc).lower()
    if code == 404 or (code in (400, 403) and any(
            p in text for p in ("is not found", "not supported", "model not found", "unknown model",
                                "does not exist", "not available"))):
        return "model_missing"
    if isinstance(code, int) and 500 <= code < 600:
        return "model_unavailable"
    return "fatal"


TIMEOUTS = (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)


def is_missing(model: str) -> bool:
    return model in _missing


def mark_missing(model: str) -> None:
    _missing.add(model)


MODEL_COOLDOWN_S = 120.0
_cooling: dict[str, float] = {}               # model -> monotonic time until which it is skipped


def is_cooling(model: str) -> bool:
    return _cooling.get(model, 0.0) > time.monotonic()


def mark_cooling(model: str) -> None:
    _cooling[model] = time.monotonic() + MODEL_COOLDOWN_S


def is_exhausted(key: str, model: str) -> bool:
    return (key, model) in _exhausted


def mark_exhausted(key: str, model: str) -> None:
    _exhausted.add((key, model))


async def with_fallback(models: list[str], call: Callable[[genai.Client, str], Awaitable[T]],
                        keys: list[str] | None = None) -> FallbackResult:
    """Best model first, on every key, before falling back to the next model.

    Free-tier quotas are per (key, model): a spent daily quota for gemini-3.8-flash on one
    key says nothing about gemini-3.5-flash on that key, or about 3.8-flash on another
    key. (Earlier code marked the whole key spent and skipped its other models.)"""
    keys = keys if keys is not None else google_api_keys()
    if not keys:
        raise NoModelAvailable([Attempt("(none)", "-", "no GOOGLE_API_KEY configured")])
    attempts: list[Attempt] = []
    # If every model is cooling down, try them anyway rather than fail without a call.
    honour_cooldown = any(not is_missing(m) and not is_cooling(m) for m in models)
    for model in models:
        if is_missing(model):
            attempts.append(Attempt("*", model, "skipped: model not available to this API"))
            continue
        if honour_cooldown and is_cooling(model):
            attempts.append(Attempt("*", model, f"skipped: overloaded in the last {MODEL_COOLDOWN_S:.0f} s"))
            continue
        for ki, key in enumerate(keys):
            label = _key_label(ki, key)
            if is_exhausted(key, model):
                attempts.append(Attempt(label, model, "skipped: daily quota spent earlier"))
                continue
            next_model = False
            for retry in range(2):
                try:
                    value = await call(client_for(key), model)
                    attempts.append(Attempt(label, model, "ok"))
                    return FallbackResult(value, label, model, attempts)
                except errors.APIError as exc:
                    kind = _classify(exc)
                    attempts.append(Attempt(label, model, f"{kind} ({getattr(exc, 'code', '?')})"))
                    if kind == "fatal":
                        raise
                    if kind == "rate_limited" and retry == 0:
                        log.warning("Gemini %s/%s rate limited; retrying in %.0f s", label, model, RATE_LIMIT_RETRY_S)
                        await asyncio.sleep(RATE_LIMIT_RETRY_S)
                        continue
                    if kind == "key_exhausted":
                        mark_exhausted(key, model)            # next key, same model
                    elif kind == "model_missing":
                        mark_missing(model)
                        next_model = True
                    elif kind == "model_unavailable":
                        mark_cooling(model)
                        next_model = True
                    log.warning("Gemini %s/%s failed: %s; %s", label, model, kind,
                                "next model" if next_model else "next key")
                    break
                except TIMEOUTS as exc:
                    attempts.append(Attempt(label, model, f"model_unavailable (timeout: {type(exc).__name__})"))
                    log.warning("Gemini %s/%s timed out; next model", label, model)
                    mark_cooling(model)
                    next_model = True
                    break
            if next_model:
                break
    raise NoModelAvailable(attempts)


def reset_exhausted() -> None:
    _exhausted.clear()
    _missing.clear()
    _cooling.clear()
