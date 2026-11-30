"""Code-owned state of one sweep. The voice agent reads it; it never invents it.

The reference app's agent told the user "your claim packet is drafted" after the
background update had failed. Here, anything the agent says about progress must come
from ``SweepSession.status()``, which is computed from what has actually been recorded.

What lives here:
- shelves: which shelf the camera is on, its keyframes, quality problems, recapture asks
- sightings: things the live model says it sees. Always ``provisional``; identification,
  counting and pricing are done later by the background stages from the saved keyframes
- user facts: corrections and answers by voice ("skip that shelf", "it's a print")
- coaching: code-decided capture prompts (blur, glare, dark) with a cooldown
"""

from __future__ import annotations

import json
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Literal, Optional

from claimagent.capture.store import FrameRecord

FactKind = Literal["ownership", "edition", "art_status", "condition", "exclusion", "other"]

RELATIVE_BLUR = 0.35       # a frame below 35% of the recent median sharpness is motion blur
MIN_HISTORY = 5            # frames needed before the relative check applies
# Sweep 20261128-222015: coaching on every single bad frame with an 8 s cooldown produced
# ~14 "slow down" prompts for 22 blurred frames out of 186, drowning out the user's
# questions. A prompt now needs a run of bad frames, and the cooldown is longer.
COACH_RUN = 2              # consecutive keyframes with the same issue before coaching
COACH_COOLDOWN_S = 20.0    # at most one prompt per issue kind per 20 s
ROOM = "ROOM"              # pseudo-shelf for the wall-and-floor pan
# Phone sweep 20261129-001211: shelf frames were taken from ~0.95 m (LiDAR median), where a
# 1.3 cm spine is ~17 px wide at 1920x1440, and the two thinnest titles were not read.
# On a shelf, frames farther than this count as "far" and trigger "step closer".
FAR_FROM_SHELF_M = 0.75
MIN_ROOM_KEYFRAMES = 6     # ~9 s of room pan at one keyframe per 1.5 s
_QUESTION_START = ("is ", "are ", "was ", "do ", "does ", "did ", "can ", "could ", "would ",
                   "should ", "what ", "which ", "who ", "how ", "where ", "when ", "why ")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Shelf:
    label: str
    description: str = ""
    first_seen_s: float = 0.0
    last_seen_s: float = 0.0
    keyframes: list[str] = field(default_factory=list)
    good_keyframes: int = 0
    quality_issues: dict[str, int] = field(default_factory=dict)
    recaptures_requested: list[str] = field(default_factory=list)
    excluded: bool = False
    exclusion_reason: str = ""
    provisional_book_estimate: Optional[int] = None  # the live model's guess; never used for totals


@dataclass
class Sighting:
    id: str
    kind: Literal["book", "item"]
    label: str
    shelf: str
    category: str
    t_s: float
    frame_ref: str
    status: str = "provisional"
    source: str = "live_model"


@dataclass
class UserFact:
    t_s: float
    kind: FactKind
    subject: str
    fact: str


@dataclass
class CoachingNote:
    kind: str
    message: str
    frame_ref: str


@dataclass
class SweepSession:
    id: str
    country: str
    currency: str
    device: str = ""
    captured_at: str = field(default_factory=_now_iso)
    started_monotonic: float = field(default_factory=time.monotonic)
    ended_at: Optional[str] = None
    duration_s: Optional[float] = None
    current_shelf: Optional[str] = None
    shelves: dict[str, Shelf] = field(default_factory=dict)
    sightings: list[Sighting] = field(default_factory=list)
    facts: list[UserFact] = field(default_factory=list)
    transcript: list[dict] = field(default_factory=list)
    keyframe_count: int = 0
    last_frame_ref: str = ""
    media_stats: dict = field(default_factory=dict)
    tool_log: list[dict] = field(default_factory=list)
    live_model: str = ""                     # which Gemini Live model ran the conversation
    packet_state: str = "not started"        # not started | building | ready | failed
    packet_summary: str = ""
    revision: int = 0
    _recent_sharpness: deque = field(default_factory=lambda: deque(maxlen=12), repr=False)
    _last_coached: dict[str, float] = field(default_factory=dict, repr=False)
    _issue_run: dict[str, int] = field(default_factory=dict, repr=False)

    @classmethod
    def new(cls, country: str, currency: str, device: str = "") -> "SweepSession":
        sid = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        return cls(id=sid, country=country.upper(), currency=currency.upper(), device=device)

    # ---- time -------------------------------------------------------------------------
    def t(self) -> float:
        return round(time.monotonic() - self.started_monotonic, 2)

    def _touch(self) -> None:
        self.revision += 1

    # ---- keyframes and coaching ---------------------------------------------------------
    def on_keyframe(self, rec: FrameRecord) -> Optional[CoachingNote]:
        """Attach a saved keyframe to the current shelf; return a capture prompt if needed."""
        self.keyframe_count += 1
        self.last_frame_ref = rec.frame_ref
        issues = list(rec.issues)
        history = list(self._recent_sharpness)
        if len(history) >= MIN_HISTORY and "blur" not in issues and rec.sharpness < RELATIVE_BLUR * median(history):
            issues.append("blur")
        if "blur" not in issues:
            self._recent_sharpness.append(rec.sharpness)
        if (self.current_shelf and self.current_shelf != ROOM and rec.center_depth_m is not None
                and rec.center_depth_m > FAR_FROM_SHELF_M):
            issues.append("far")
        shelf = self.shelves.get(self.current_shelf or "")
        if shelf:
            shelf.keyframes.append(rec.frame_ref)
            shelf.last_seen_s = rec.t_s
            if issues:
                for i in issues:
                    shelf.quality_issues[i] = shelf.quality_issues.get(i, 0) + 1
            else:
                shelf.good_keyframes += 1
        for kind in ("blur", "glare", "dark", "far"):
            self._issue_run[kind] = self._issue_run.get(kind, 0) + 1 if kind in issues else 0
        self._touch()
        return self._coach(rec.frame_ref)

    def _coach(self, frame_ref: str) -> Optional[CoachingNote]:
        messages = {
            "blur": "The last few frames are blurred. Ask the user to slow down and hold the phone steady.",
            "glare": "The last few frames have glare washing out the spines. Ask the user to tilt the phone or step to one side.",
            "dark": "The last few frames are too dark to read spines. Ask the user to turn on a light or move closer.",
            "far": f"The phone is more than {FAR_FROM_SHELF_M:.2f} m from the shelf, so thin spines are unreadable. "
                   "Ask the user to step closer, about an arm's length from the books.",
        }
        now = time.monotonic()
        for kind in ("blur", "glare", "dark", "far"):
            if self._issue_run.get(kind, 0) >= COACH_RUN and now - self._last_coached.get(kind, -1e9) >= COACH_COOLDOWN_S:
                self._last_coached[kind] = now
                where = f" (shelf {self.current_shelf})" if self.current_shelf else ""
                return CoachingNote(kind, messages[kind] + where, frame_ref)
        return None

    # ---- tool handlers (called by the live model) ---------------------------------------
    def log_shelf(self, label: str, description: str = "", book_estimate: Optional[int] = None) -> dict:
        if self.ended_at:
            # Final phone sweep: after Finish the agent kept asking for re-captures and said
            # "we'll be all set". Capture tools refuse once the sweep has ended.
            return {"ok": False, "error": "The sweep has ended. Do not ask for more capture; the packet is "
                                          "built from the frames already saved."}
        label = label.strip().upper()[:16]
        if not label:
            return {"ok": False, "error": "shelf label is required, e.g. A1"}
        shelf = self.shelves.get(label)
        if shelf is None:
            shelf = self.shelves[label] = Shelf(label=label, first_seen_s=self.t())
        if description:
            shelf.description = description[:200]
        if book_estimate is not None and book_estimate >= 0:
            shelf.provisional_book_estimate = int(book_estimate)
        shelf.last_seen_s = self.t()
        self.current_shelf = label
        self._touch()
        return {"ok": True, "current_shelf": label, "shelves_logged": sorted(self.shelves)}

    def request_recapture(self, label: str, reason: str) -> dict:
        if self.ended_at:
            # Final phone sweep: after Finish the agent kept asking for re-captures and said
            # "we'll be all set". Capture tools refuse once the sweep has ended.
            return {"ok": False, "error": "The sweep has ended. Do not ask for more capture; the packet is "
                                          "built from the frames already saved."}
        label = label.strip().upper()[:16]
        shelf = self.shelves.get(label)
        if shelf is None:
            return {"ok": False, "error": f"shelf {label} has not been logged yet; call log_shelf first"}
        shelf.recaptures_requested.append(reason[:200])
        self._touch()
        return {"ok": True, "shelf": label, "recaptures_requested": len(shelf.recaptures_requested)}

    def record_user_fact(self, kind: str, subject: str, fact: str) -> dict:
        kind = kind if kind in {"ownership", "edition", "art_status", "condition", "exclusion", "other"} else "other"
        f = fact.strip()
        # Sweep 20261128-222015 recorded the agent's own question ("Is that an original or a
        # print?") as an art_status fact before the user had answered. A question is not a fact.
        if not f or f.endswith("?") or f.lower().startswith(_QUESTION_START):
            return {"ok": False, "error": "That is a question, not the user's answer. Ask the user, wait for "
                                          "their reply, then record their answer in their words."}
        self.facts.append(UserFact(self.t(), kind, subject[:200], fact[:500]))  # type: ignore[arg-type]
        if kind == "exclusion":
            label = subject.strip().upper()[:16]
            if label in self.shelves:
                self.shelves[label].excluded = True
                self.shelves[label].exclusion_reason = fact[:200]
        self._touch()
        return {"ok": True, "facts_recorded": len(self.facts)}

    def note_sighting(self, kind: str, label: str, category: str = "") -> dict:
        if kind not in ("book", "item"):
            return {"ok": False, "error": "kind must be 'book' or 'item'"}
        label = label.strip()[:200]
        if not label:
            return {"ok": False, "error": "label is required"}
        shelf = self.current_shelf or ""
        for s in self.sightings:
            if s.kind == kind and s.label.casefold() == label.casefold() and s.shelf == shelf:
                return {"ok": True, "duplicate": True, "id": s.id}
        s = Sighting(id=f"{kind[0]}{len(self.sightings) + 1:03d}", kind=kind, label=label, shelf=shelf,
                     category=(category or ("book" if kind == "book" else "other"))[:40],
                     t_s=self.t(), frame_ref=self.last_frame_ref)
        self.sightings.append(s)
        self._touch()
        return {"ok": True, "id": s.id, "status": "provisional"}

    def status(self) -> dict:
        """Everything the agent may say about progress. Computed, never remembered."""
        shelves = []
        for s in self.shelves.values():
            if s.label == ROOM:
                continue
            shelves.append({
                "shelf": s.label, "keyframes": len(s.keyframes), "good_keyframes": s.good_keyframes,
                "quality_issues": s.quality_issues, "excluded": s.excluded,
                "needs_recapture": s.good_keyframes == 0 and not s.excluded,
            })
        room = self.shelves.get(ROOM)
        room_frames = room.good_keyframes if room else 0
        return {
            "sweep_id": self.id,
            "elapsed_s": self.t(),
            "ended": self.ended_at is not None,
            "current_shelf": self.current_shelf,
            "keyframes_saved": self.keyframe_count,
            "shelves": shelves,
            "room_pan": {"good_keyframes": room_frames, "done": room_frames >= MIN_ROOM_KEYFRAMES},
            "provisional_sightings": {"books": sum(s.kind == "book" for s in self.sightings),
                                      "items": sum(s.kind == "item" for s in self.sightings)},
            "user_facts": len(self.facts),
            "packet_status": {"not started": "not started: the packet is built after the sweep ends",
                              "building": "building now from the saved frames",
                              "ready": "ready: " + self.packet_summary,
                              "failed": "failed: a human will build it from the saved frames"}.get(self.packet_state, self.packet_state),
            "note": "Sightings are provisional. Counts, titles and prices come from the background "
                    "stages after the sweep; do not state totals or prices.",
        }

    def coverage_gaps(self) -> list[str]:
        gaps = [f"shelf {s.label} has no sharp keyframe" for s in self.shelves.values()
                if s.label != ROOM and not s.excluded and s.good_keyframes == 0]
        if not any(s.label != ROOM for s in self.shelves.values()):
            gaps.append("no shelf has been logged")
        room = self.shelves.get(ROOM)
        if not room or room.good_keyframes < MIN_ROOM_KEYFRAMES:
            gaps.append("the walls and floor have not been panned (log_shelf with shelf='ROOM')")
        return gaps

    def end(self, force: bool = False) -> dict:
        """End the sweep. Refuses (unless forced) while coverage has gaps, so the agent can
        ask for the missing capture while the user is still in the room."""
        if self.ended_at is None:
            gaps = self.coverage_gaps()
            if gaps and not force:
                return {"ok": False, "ended": False, "gaps": gaps,
                        "hint": "Ask the user to capture what is missing. If they insist they are done, "
                                "call end_sweep with force=true."}
            self.ended_at = _now_iso()
            self.duration_s = self.t()
            self._touch()
            return {"ok": True, "ended": True, "duration_s": self.duration_s,
                    "keyframes_saved": self.keyframe_count, "gaps_at_end": gaps}
        return {"ok": True, "ended": True, "duration_s": self.duration_s, "keyframes_saved": self.keyframe_count}

    # ---- persistence ----------------------------------------------------------------------
    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("started_monotonic", "_recent_sharpness", "_last_coached", "_issue_run"):
            d.pop(k, None)
        return d

    def save(self, sweeps_dir: Path) -> Path:
        path = Path(sweeps_dir) / self.id / "sweep.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False))
        tmp.replace(path)
        return path
