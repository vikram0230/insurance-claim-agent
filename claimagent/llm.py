"""Gemini clients with key and model fallback.

``with_fallback`` runs one call over the (key, model) grid in order:
- 429 RESOURCE_EXHAUSTED: this key's quota is spent; mark it exhausted, try the next key.
- 503 UNAVAILABLE / 504 / 404: this model is overloaded or not available; try the next model.
- anything else: raise. A bad request should not be retried on every key.

The order and the reasons for every skip are recorded in ``attempts`` so latency and
fallback behaviour can be reported per stage.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, TypeVar

from google import genai
from google.genai import errors, types

from .config import google_api_keys

log = logging.getLogger(__name__)
T = TypeVar("T")

_clients: dict[str, genai.Client] = {}
_exhausted: set[tuple[str, str]] = set()   # (key, model) pairs whose daily quota is spent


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
    if code in (503, 504, 404):
        return "model_unavailable"
    return "fatal"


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
    for model in models:
        for ki, key in enumerate(keys):
            label = _key_label(ki, key)
            if is_exhausted(key, model):
                attempts.append(Attempt(label, model, "skipped: daily quota spent earlier"))
                continue
            for retry in range(2):
                try:
                    value = await call(client_for(key), model)
                    attempts.append(Attempt(label, model, "ok"))
                    return FallbackResult(value, label, model, attempts)
                except errors.APIError as exc:
                    kind = _classify(exc)
                    attempts.append(Attempt(label, model, f"{kind} ({getattr(exc, 'code', '?')})"))
                    log.warning("Gemini %s/%s failed: %s", label, model, kind)
                    if kind == "fatal":
                        raise
                    if kind == "rate_limited" and retry == 0:
                        await asyncio.sleep(RATE_LIMIT_RETRY_S)
                        continue
                    if kind == "key_exhausted":
                        mark_exhausted(key, model)
                    break
    raise NoModelAvailable(attempts)


def reset_exhausted() -> None:
    _exhausted.clear()
