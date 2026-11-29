"""Offline tests for the combined, batched vision stage and the shared caches."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from claimagent.cache import is_fresh
from claimagent.identify import perceive as pv
from tests.test_identify import frame


def _fake_response(images):
    body = {"images": images}
    return SimpleNamespace(value=SimpleNamespace(text=json.dumps(body), usage_metadata=SimpleNamespace(
        prompt_token_count=3000, candidates_token_count=900)), model="gemini-3.6-flash", key="GOOGLE_API_KEY5", attempts=[])


BOOK = {"box_2d": [300, 400, 700, 440], "orientation": "vertical", "spine_text": "SAPIENS", "title": "Sapiens",
        "author": "Harari", "publisher": "", "language": "English", "legibility": "clear"}
ITEM = {"box_2d": [100, 100, 400, 300], "category": "lamp", "description": "floor lamp", "material": "metal",
        "brand_model": "", "in_retail_box": False}


def test_batch_maps_each_image_back_to_its_frame(monkeypatch, tmp_path):
    recs = [frame(1), frame(2), frame(3)]
    monkeypatch.setattr(pv, "upright_jpeg", lambda sd, r: b"\xff\xd8\xff")

    async def fake_fallback(models, call):
        # image 2 is answered first and image 3 is missing: mapping must use image_index, not order
        return _fake_response([{"image_index": 2, "books": [], "items": [ITEM]},
                               {"image_index": 1, "books": [BOOK], "items": []}])

    monkeypatch.setattr(pv, "with_fallback", fake_fallback)
    results, meta = asyncio.run(pv.perceive_batch(tmp_path, recs))
    assert set(results) == {recs[0].frame_ref, recs[1].frame_ref}
    assert results[recs[0].frame_ref].books[0].title == "Sapiens"
    assert results[recs[1].frame_ref].items[0].category == "lamp"
    det, item_entry = pv.to_stage_outputs(recs[0], results[recs[0].frame_ref], meta)
    assert det.model == "gemini-3.6-flash" and det.input_tokens == 1000          # tokens shared across the 3 frames
    assert item_entry["meta"]["batch"] == [r.frame_ref for r in recs]
    missing, _ = pv.to_stage_outputs(recs[2], None, meta)
    assert missing.books == [] and "missing" in missing.attempts[0]


def test_freshness_window():
    now = datetime.now(timezone.utc)
    assert is_fresh((now - timedelta(days=2)).isoformat(), 7)
    assert not is_fresh((now - timedelta(days=8)).isoformat(), 7)
    assert not is_fresh("not a date", 7)
