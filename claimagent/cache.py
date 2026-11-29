"""Shared on-disk caches for external lookups, reused across sweeps.

Every entry keeps the time it was retrieved, so a price reused from an earlier sweep is
still cited with its real retrieval date. Entries older than the freshness limit are
fetched again. The per-sweep evidence (URL + retrieved_at) lives in the packet itself.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import settings

FRESH_DAYS = {"serp": 7, "catalog": 30, "fx": 1}


def cache_path(name: str) -> Path:
    d = settings.sweeps_dir.parent / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{name}_cache.json"


def is_fresh(retrieved_at: str, days: float) -> bool:
    try:
        t = datetime.fromisoformat(retrieved_at)
    except (TypeError, ValueError):
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - t <= timedelta(days=days)
