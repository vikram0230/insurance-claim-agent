"""Settings from the environment (.env), with ordered fallbacks for keys and models.

Keys: ``GOOGLE_API_KEY`` first, then ``GOOGLE_API_KEY2`` (and ``GOOGLE_API_KEY3``…). A key
is skipped once Google says its quota is exhausted (HTTP 429).

Models: each role has an ordered list. A model is skipped while Google says it is
overloaded (HTTP 503) or unavailable to this key (404). Free-tier traffic to the newest
models is often refused with 503, so every role names a fallback.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name, "")
    items = [x.strip() for x in raw.split(",") if x.strip()]
    return items or default


def google_api_keys() -> list[str]:
    keys = []
    for name in ["GOOGLE_API_KEY"] + [f"GOOGLE_API_KEY{i}" for i in range(2, 6)]:
        v = os.getenv(name, "").strip()
        if v and v != "replace-me" and v not in keys:
            keys.append(v)
    return keys


@dataclass(frozen=True)
class Settings:
    country: str = field(default_factory=lambda: os.getenv("CLAIM_COUNTRY", "US"))
    currency: str = field(default_factory=lambda: os.getenv("CLAIM_CURRENCY", "USD"))
    second_country: str = field(default_factory=lambda: os.getenv("CLAIM_SECOND_COUNTRY", "GB"))
    second_currency: str = field(default_factory=lambda: os.getenv("CLAIM_SECOND_CURRENCY", "GBP"))
    live_models: list[str] = field(default_factory=lambda: _list(
        "GEMINI_LIVE_MODEL", ["gemini-3.8-live", "gemini-3.1-flash-live-preview"]))
    vision_models: list[str] = field(default_factory=lambda: _list(
        "GEMINI_VISION_MODEL", ["gemini-3.8-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]))
    voice: str = field(default_factory=lambda: os.getenv("GEMINI_VOICE", "Kore"))
    sweeps_dir: Path = field(default_factory=lambda: Path(os.getenv("SWEEPS_DIR", str(ROOT / "data" / "sweeps"))))
    appraisal_threshold: float = field(default_factory=lambda: float(os.getenv("APPRAISAL_THRESHOLD", "250")))


settings = Settings()
