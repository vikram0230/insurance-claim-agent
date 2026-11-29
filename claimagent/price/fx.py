"""Currency conversion with a dated, sourced rate (Frankfurter: European Central Bank rates).

Used only when a price has to come from another market; the line is then marked
``converted`` and carries the rate, its date and source.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

import httpx

from claimagent.cache import is_fresh

ENDPOINT = "https://api.frankfurter.dev/v1/latest"   # api.frankfurter.app now 301-redirects here


@dataclass
class Rate:
    base: str
    quote: str
    rate: float
    date: str
    url: str


class FX:
    def __init__(self, cache_path: Path | None = None):
        self.cache_path = cache_path
        self.cache: dict = json.loads(cache_path.read_text()) if cache_path and cache_path.exists() else {}

    def rate(self, base: str, quote: str) -> Rate:
        base, quote = base.upper(), quote.upper()
        if base == quote:
            return Rate(base, quote, 1.0, "", "")
        key = f"{base}->{quote}"
        if key not in self.cache or not is_fresh(self.cache[key].get("fetched_at", ""), 1):
            url = str(httpx.URL(ENDPOINT, params={"from": base, "to": quote}))
            r = httpx.get(url, timeout=15, follow_redirects=True)
            r.raise_for_status()
            body = r.json()
            self.cache[key] = {"rate": body["rates"][quote], "date": body["date"], "url": url,
                               "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            if self.cache_path:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(json.dumps(self.cache))
        c = self.cache[key]
        return Rate(base, quote, float(c["rate"]), c["date"], c["url"])
