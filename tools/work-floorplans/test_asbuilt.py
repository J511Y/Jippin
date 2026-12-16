"""Regression tests for serving source pixels from a single real as-built sheet."""

import io
from unittest.mock import Mock

from PIL import Image, ImageDraw
import pytest

import asbuilt
from work import digest, image, source_image


def plan():
    labels = [
        "space_bedroom",
        "space_living_room",
        "space_kitchen",
        "space_bathroom",
        "space_balcony",
        "space_other",
    ]
    return {
        "image": {"width": 900, "height": 800},
        "predictions": [
            {
                "class_name": k,
                "score": 0.98,
                "bbox": [175 + i % 3 * 165, 180 + i // 3 * 160, 160, 150],
            }
            for i, k in enumerate(labels)
        ],
    }


def test_locates_only_the_floorplan_without_using_predicted_walls():
    sheet = plan()
    box = asbuilt.bounds(sheet, (900, 800), (1800, 1600))
    assert box[0] < 350 and box[2] > 1330
    assert box[1] < 360 and box[3] > 980
    sheet["predictions"][0]["bbox"][0] = 0
    with pytest.raises(ValueError, match="bounds"):
        asbuilt.bounds(sheet, (900, 800), (1800, 1600))
    with pytest.raises(ValueError):
        asbuilt.bounds(plan(), (800, 900), (1800, 1600))
    with pytest.raises(ValueError):
        asbuilt.bounds({**plan(), "truncated": True}, (900, 800), (1800, 1600))


@pytest.mark.parametrize(
    "sensitive",
    [
        "주민등록번호",
        "건축사사무소",
        "발급번호",
        "소유자",
        "소재지",
        "test@invalid.example",
    ],
)
def test_rejects_title_blocks_without_logging_recognized_content(sensitive):
    with pytest.raises(ValueError, match="^title block$"):
        asbuilt.privacy_boxes(
            Image.new("RGB", (700, 700)),
            lambda _: [{"text": sensitive, "box": [12, 12, 55, 55]}],
        )


def test_recheck_and_fail_closed(monkeypatch):
    f = io.BytesIO()
    Image.new("RGB", (900, 800), "white").save(f, "JPEG")
    monkeypatch.setattr(asbuilt, "locate", lambda *_: [80, 80, 820, 720])
    monkeypatch.setattr(asbuilt, "protected_masks", lambda _img, boxes: boxes)
    with pytest.raises(ValueError, match="residual text"):
        asbuilt.prepare_original(
            None,
            f.getvalue(),
            reader=lambda _: [{"text": "4,600", "box": [120, 130, 180, 145]}],
        )
    with pytest.raises(ValueError, match="unverified sheet"):
        asbuilt.prepare_original(None, f.getvalue(), reader=lambda _: [])
    with pytest.raises(OSError):
        asbuilt.prepare_original(None, f.getvalue(), reader=Mock(side_effect=OSError()))


def test_linework_and_full_resolution_protected():
    pytest.importorskip("cv2")
    before = Image.new("RGB", (1200, 980), "white")
    draw = ImageDraw.Draw(before)
    draw.line((300, 0, 300, 979), fill="black", width=10)
    draw.rectangle((316, 450, 323, 466), fill="black")
    masks = asbuilt.protected_masks(before, [(280, 440, 330, 480)])
    after = image(asbuilt.encode(before, masks))
    assert before.size == after.size
    assert after.getpixel((300, 455))[0] < 40
    assert after.getpixel((321, 455))[0] > 240
    assert before.getpixel((321, 455))[0] < 40


def test_no_use_of_stale_cache(tmp_path):
    raw = b"old"
    import json

    p = tmp_path / (digest(raw) + ".json")
    p.write_text(
        json.dumps(
            {"version": "layout-v1", "source_sha256": digest(raw), "geometry": {}}
        )
    )
    with pytest.raises(ValueError, match="unverified sheet"):
        asbuilt.read_masked(tmp_path, {}, raw)


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P", "RGB", "L"])
def test_transparency_cannot_reveal_hidden_ink_or_metadata(mode):
    from PIL.PngImagePlugin import PngInfo

    im = Image.new(mode, (64, 32))
    if mode == "P":
        im.putpalette([0, 0, 0, 255, 255, 255])
    if mode == "RGB":
        im.info["transparency"] = (0, 0, 0)
    if mode in ("P", "L"):
        im.info["transparency"] = 0
    info = PngInfo()
    info.add_text("Comment", "PRIVATE")
    stream = io.BytesIO()
    im.save(stream, "PNG", pnginfo=info)
    raw = stream.getvalue()
    assert b"PRIVATE" in raw
    result = source_image(raw)
    assert result.mode == "RGB" and result.info == {}
    assert result.getextrema() == ((255, 255),) * 3
    with pytest.raises(OSError):
        image(raw)


def test_reject_animation_and_corrupt_original():
    first = Image.new("RGB", (64, 32))
    out = io.BytesIO()
    first.save(
        out, "PNG", save_all=True, append_images=[Image.new("RGB", first.size, "white")]
    )
    with pytest.raises(ValueError, match="unsupported sheet"):
        source_image(out.getvalue())
    simple = io.BytesIO()
    first.save(simple, "PNG")
    with pytest.raises(ValueError, match="unsupported sheet"):
        source_image(simple.getvalue()[:-14])
