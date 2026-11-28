import io

import numpy as np
import pytest
from PIL import Image, ImageFilter

from claimagent.capture.quality import assess_image, assess_jpeg
from claimagent.capture.store import DepthLayout, FrameMeta, Intrinsics, KeyframeStore


def _spines(w=1280, h=960) -> Image.Image:
    """Synthetic shelf: vertical stripes of varying width and tone, like book spines."""
    rng = np.random.default_rng(0)
    arr = np.zeros((h, w), dtype=np.uint8)
    x = 0
    while x < w:
        sw = int(rng.integers(15, 60))
        arr[:, x:x + sw] = int(rng.integers(40, 200))
        arr[h // 3: h // 3 + 8, x + 4:x + sw - 4] = 230  # a line of "title text"
        x += sw
    return Image.fromarray(arr).convert("RGB")


def _jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def test_sharp_frame_passes_and_blurred_frame_is_flagged():
    sharp = assess_image(_spines())
    blurred = assess_image(_spines().filter(ImageFilter.GaussianBlur(8)))
    assert sharp.ok, sharp
    assert blurred.sharpness < sharp.sharpness / 5
    assert "blur" in blurred.issues


def test_glare_and_dark_frames_are_flagged():
    img = _spines()
    arr = np.asarray(img).copy()
    arr[:, : arr.shape[1] // 4] = 255  # a blown-out quarter of the frame
    assert "glare" in assess_image(Image.fromarray(arr)).issues
    dark = Image.fromarray((np.asarray(img) * 0.15).astype(np.uint8))
    assert "dark" in assess_image(dark).issues


def test_quality_is_resolution_independent():
    big, small = _spines(2560, 1920), _spines(2560, 1920).resize((640, 480))
    a, b = assess_image(big), assess_image(small)
    assert a.ok == b.ok


META = FrameMeta(t_s=1.5, captured_at="2026-11-28T22:00:00Z", intrinsics=Intrinsics(fx=1400, fy=1400, cx=640, cy=480))


def test_store_round_trip_with_depth(tmp_path):
    store = KeyframeStore(tmp_path)
    depth = np.full((192, 256), 1.25, dtype="<f4")
    conf = np.full((192, 256), 2, dtype=np.uint8)
    meta = META.model_copy(update={"depth": DepthLayout(width=256, height=192, has_confidence=True)})
    rec = store.save("sweep1", _jpeg(_spines()), meta, depth.tobytes(), conf.tobytes())
    assert rec.frame_ref == "frames/000001.jpg"
    assert (tmp_path / "sweep1" / rec.frame_ref).exists()  # frame_ref opens
    assert store.records("sweep1")[0].sharpness == rec.sharpness
    loaded = store.load_depth("sweep1", rec)
    assert loaded.shape == (192, 256) and float(loaded[0, 0]) == pytest.approx(1.25)


def test_store_numbers_frames_and_survives_restart(tmp_path):
    jpg = _jpeg(_spines(320, 240))
    KeyframeStore(tmp_path).save("s", jpg, META)
    rec = KeyframeStore(tmp_path).save("s", jpg, META)
    assert rec.seq == 2


@pytest.mark.parametrize("bad", ["../etc", "a/b", "", "x" * 65])
def test_store_rejects_unsafe_sweep_ids(tmp_path, bad):
    with pytest.raises(ValueError):
        KeyframeStore(tmp_path).save(bad, _jpeg(_spines(64, 64)), META)


def test_store_rejects_wrong_depth_size_and_non_jpeg(tmp_path):
    store = KeyframeStore(tmp_path)
    meta = META.model_copy(update={"depth": DepthLayout(width=4, height=4)})
    with pytest.raises(ValueError, match="float32"):
        store.save("s", _jpeg(_spines(64, 64)), meta, b"\x00" * 10)
    with pytest.raises(ValueError, match="JPEG"):
        store.save("s", b"PNG...", META)


def test_jpeg_entry_point():
    assert assess_jpeg(_jpeg(_spines())).ok
