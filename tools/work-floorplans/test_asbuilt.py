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
    assert 0 < box[0] < 350 and 1330 < box[2] < 1800
    assert 0 < box[1] < 360 and 980 < box[3] < 1600
    with pytest.raises(ValueError):
        asbuilt.bounds(plan(), (800, 900), (1800, 1600))
    with pytest.raises(ValueError):
        asbuilt.bounds({**plan(), "truncated": True}, (900, 800), (1800, 1600))


def test_where_the_home_sits_never_withholds_the_sheet():
    whole = [0, 0, 1800, 1600]
    # A home drawn up to the paper edge is cut at the edge, not held.
    sheet = plan()
    sheet["predictions"][0]["bbox"][0] = 0
    box = asbuilt.bounds(sheet, (900, 800), (1800, 1600))
    assert box[0] == 0 and 1330 < box[2] < 1800
    # A title column or the desk behind the paper read as a room is left out.
    sheet = plan()
    sheet["predictions"] += [
        {"class_name": "space_stairwell", "score": 0.9, "bbox": [840, 20, 55, 760]},
        {"class_name": "space_bedroom", "score": 0.9, "bbox": [0, 700, 40, 100]},
    ]
    assert asbuilt.bounds(sheet, (900, 800), (1800, 1600)) == asbuilt.bounds(
        plan(), (900, 800), (1800, 1600)
    )
    # Too few rooms, or a crop too small to be a home: serve the whole sheet.
    sheet = plan()
    sheet["predictions"] = sheet["predictions"][:3]
    assert asbuilt.bounds(sheet, (900, 800), (1800, 1600)) == whole
    assert (
        asbuilt.bounds({**plan(), "predictions": []}, (900, 800), (1800, 1600)) == whole
    )
    sheet = plan()
    for i, row in enumerate(sheet["predictions"]):
        row["bbox"] = [400 + i % 3 * 22, 380 + i // 3 * 22, 20, 20]
    assert asbuilt.bounds(sheet, (900, 800), (1800, 1600)) == whole


@pytest.mark.parametrize(
    "sensitive",
    [
        "주민등록번호",
        "건축사사무소",
        "발급번호",
        "소유자",
        "소재지",
        "test@invalid.example",
        "010-1234-5678",
    ],
)
def test_rejects_title_blocks_without_logging_recognized_content(sensitive):
    frame = Image.new("RGB", (700, 700))
    word = {"text": sensitive, "box": [12, 12, 55, 55]}
    for sure in (word, dict(word, confidence=0.8), dict(word, confidence=1.0)):
        with pytest.raises(ValueError, match="^title block$"):
            asbuilt.privacy_boxes(frame, lambda _: [sure])
    # A doubtful read never withholds the sheet. The word is still covered.
    for doubt in (0.3, 0.5, 0.79):
        boxes = asbuilt.privacy_boxes(frame, lambda _: [dict(word, confidence=doubt)])
        assert len(boxes) == 4


def test_spacing_notation_and_oversized_reads_do_not_withhold():
    frame = Image.new("RGB", (1000, 800))
    reader = Mock(
        side_effect=[
            [
                {"text": "@450", "box": [100, 100, 150, 120], "confidence": 1.0},
                {"text": "D10@200", "box": [300, 100, 380, 120], "confidence": 1.0},
                # A misread spanning the plan is left alone, never blanked.
                {"text": "1,200", "box": [50, 300, 700, 330], "confidence": 1.0},
                {"text": "3,300", "box": [50, 400, 250, 480], "confidence": 1.0},
                {"text": "거실", "box": [500, 500, 540, 520], "confidence": 1.0},
            ],
            [],
            [],
            [],
        ]
    )
    assert asbuilt.privacy_boxes(frame, reader) == [
        [97, 97, 153, 123],
        [297, 97, 383, 123],
    ]


def test_one_pass_and_reader_failure_still_blocks(monkeypatch):
    f = io.BytesIO()
    Image.new("RGB", (900, 800), "white").save(f, "JPEG")
    monkeypatch.setattr(asbuilt, "locate", lambda *_: [80, 80, 820, 720])
    monkeypatch.setattr(asbuilt, "protected_masks", lambda _img, boxes: boxes)
    reader = Mock(return_value=[{"text": "4,600", "box": [120, 130, 180, 145]}])
    recipe = asbuilt.prepare_original(None, f.getvalue(), reader=reader)
    # Lettering that survives is no reason to hold. Nothing is read again.
    assert reader.call_count == 4 and len(recipe["masks"]) == 4
    # A sheet with nothing to cover is served as it is.
    assert (
        asbuilt.prepare_original(None, f.getvalue(), reader=lambda _: [])["masks"] == []
    )
    with pytest.raises(OSError):
        asbuilt.prepare_original(None, f.getvalue(), reader=Mock(side_effect=OSError()))


def test_mask_takes_the_colour_of_the_paper_around_it():
    # A photographed sheet: grey paper, lit unevenly, with a dark label on it.
    sheet = (
        Image.linear_gradient("L")
        .resize((1200, 900))
        .point([150 + round(i * 60 / 255) for i in range(256)])
        .convert("RGB")
    )
    paper = sheet.getpixel((600, 450))
    assert 150 <= paper[0] <= 210
    pen = ImageDraw.Draw(sheet)
    pen.rectangle((560, 440, 640, 460), fill="black")
    pen.line((300, 0, 300, 899), fill="black", width=8)
    out = image(asbuilt.encode(sheet, [[550, 430, 650, 470]]))
    assert sheet.getpixel((600, 450))[0] < 20
    for x, y in [(600, 450), (552, 432), (648, 468)]:
        value = out.getpixel((x, y))
        assert all(abs(c - p) <= 12 for c, p in zip(value, paper)), value
    # Nothing outside the mask changes, and no white patch appears.
    assert out.getpixel((300, 450))[0] < 40
    assert max(out.crop((540, 420, 660, 480)).getextrema()[0]) < 235
    assert asbuilt.encode(sheet, [[550, 430, 650, 470]]) == asbuilt.encode(
        sheet.copy(), [[550, 430, 650, 470]]
    )
    with pytest.raises(ValueError, match="bad mask"):
        asbuilt.encode(sheet, [[550, 430, 1300, 470]])


def test_large_photo_is_read_smaller_instead_of_refused():
    # Odd sides, as phone cameras produce.
    photo = Image.new("RGB", (8001, 6001), "white")
    ImageDraw.Draw(photo).rectangle((4000, 3000, 8000, 6000), fill="black")
    for kind in ("JPEG", "PNG"):
        out = io.BytesIO()
        photo.save(out, kind)
        raw = out.getvalue()
        first = source_image(raw)
        assert first.size == (4001, 3001)
        assert (
            first.getpixel((1000, 700))[0] > 240
            and first.getpixel((3000, 2200))[0] < 15
        )
        assert first.tobytes() == source_image(raw).tobytes()
        # Derived JPEGs are never this large. That limit stays.
        if kind == "JPEG":
            with pytest.raises(ValueError, match="pixel budget"):
                image(raw)
    exact = io.BytesIO()
    Image.new("L", (6000, 4000)).save(exact, "PNG")
    assert source_image(exact.getvalue()).size == (6000, 4000)
    # A 200MP phone photo is beyond Pillow's own opening guard. It is still
    # read, at a quarter of its size, and the guard is left as it was.
    guard = Image.MAX_IMAGE_PIXELS
    huge = io.BytesIO()
    Image.new("L", (16384, 12288), 200).save(huge, "JPEG")
    assert source_image(huge.getvalue()).size == (4096, 3072)
    assert Image.MAX_IMAGE_PIXELS == guard
    with pytest.raises(Image.DecompressionBombError):
        image(huge.getvalue())
    # A PNG cannot be decoded smaller, so it is never held in full past 96MP.
    wide = io.BytesIO()
    Image.new("1", (10000, 10000)).save(wide, "PNG")
    with pytest.raises(ValueError, match="pixel budget"):
        source_image(wide.getvalue())


def test_sheet_that_is_already_the_delivery_bytes_is_delivered(tmp_path, monkeypatch):
    import json

    sheet = Image.new("RGB", (1200, 900), "white")
    ImageDraw.Draw(sheet).rectangle((200, 150, 1000, 750), outline="black", width=6)
    # Someone saved an earlier delivery back as the as-built file. Encoding
    # it again settles on bytes that the encoder reproduces exactly.
    raw = asbuilt.encode(sheet, [])
    for _ in range(40):
        again = asbuilt.encode(image(raw), [])
        if again == raw:
            break
        raw = again
    assert asbuilt.encode(image(raw), []) == raw
    monkeypatch.setattr(asbuilt, "locate", lambda *_: [0, 0, 1200, 900])
    recipe = asbuilt.prepare_original(None, raw, reader=lambda _: [])
    key = digest(raw)
    assert recipe["masks"] == [] and recipe["output"] == key
    stored = dict(recipe, source_sha256=key, version=asbuilt.VERSION)
    (tmp_path / (key + ".json")).write_text(json.dumps(stored))
    full, small = asbuilt.read_delivery(tmp_path, recipe, raw)
    assert full == raw and digest(small) == recipe["preview"]
    with pytest.raises(ValueError, match="stale redaction"):
        asbuilt.read_delivery(tmp_path, dict(recipe, output=digest(small)), raw)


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


def test_original_is_released_before_any_ocr_and_crop_stays_usable(monkeypatch):
    sheet = Image.new("RGB", (1200, 900), "white")
    monkeypatch.setattr(asbuilt, "source_image", lambda _: sheet)
    monkeypatch.setattr(asbuilt, "locate", lambda *_: [100, 90, 1100, 810])
    checked = []

    def scan(crop):
        with pytest.raises(ValueError):
            sheet.getpixel((0, 0))
        assert crop.getpixel((0, 0)) == (255, 255, 255)
        checked.append(crop.size)
        raise OSError("stop")

    with pytest.raises(OSError, match="stop"):
        asbuilt.prepare_original(None, b"input", reader=scan)
    assert checked == [(1000, 720)]


def _busy_scan():
    # A deterministic synthetic scan. At quality 94 even a 2048px version
    # exceeds the relay budget. Faint paper texture must not cost wall detail.
    import random

    size = (2300, 1920)
    texture = random.Random(73).randbytes(size[0] * size[1])
    img = (
        Image.frombytes("L", size, texture)
        .point([200 + round(i * 32 / 255) for i in range(256)])
        .convert("RGB")
    )
    pen = ImageDraw.Draw(img)
    for x in range(100, 2150, 80):
        pen.line((x, 160, x, 1790), fill="black", width=4)
    pen.rectangle((141, 403, 152, 409), fill="black")
    return img


def test_retain_original_grid_and_replay_the_two_encodings(tmp_path, monkeypatch):
    import json

    sheet = _busy_scan()
    buf = io.BytesIO()
    sheet.save(buf, "PNG")
    raw = buf.getvalue()
    crop = [0, 0, *sheet.size]
    masks = [[131, 396, 162, 417]]
    monkeypatch.setattr(asbuilt, "locate", lambda *_: crop)
    monkeypatch.setattr(asbuilt, "protected_masks", lambda *a, **kw: masks)
    assert max(image(asbuilt.encode(sheet, masks)).size) == 1024
    checked = []

    def reader(frame):
        checked.append((frame.size, digest(frame.tobytes())))
        return []

    recipe = asbuilt.prepare_original(None, raw, reader=reader)
    key = digest(raw)
    path = tmp_path / (key + ".json")
    stored = dict(recipe, source_sha256=key, version=asbuilt.VERSION)
    path.write_text(json.dumps(stored))
    full, small = asbuilt.read_delivery(tmp_path, recipe, raw)
    assert len(full) <= 1_400_000 and len(small) <= 160 * 1024
    assert digest(full) == recipe["output"] and digest(small) == recipe["preview"]
    assert image(full).size == sheet.size and recipe["quality"] < 94
    assert 540 < max(image(small).size) == recipe["preview_edge"] < 1080
    assert max(image(asbuilt.preview_bytes(full)).size) == 540
    # The label is gone, filled like the paper beside it. The wall stays.
    assert 190 < image(full).getpixel((145, 405))[0] < 245
    assert image(full).getpixel((101, 405))[0] < 40
    # Only the original crop is read, once in each direction.
    assert checked[0] == (sheet.size, digest(sheet.tobytes()))
    assert [s for s, _ in checked] == [
        sheet.size,
        sheet.size[::-1],
        sheet.size[::-1],
        sheet.size,
    ]

    path.write_text(json.dumps(dict(stored, quality=94)))
    with pytest.raises(ValueError, match="stale redaction"):
        asbuilt.read_delivery(tmp_path, recipe, raw)
    path.write_text(json.dumps(dict(stored, preview_edge=1080)))
    with pytest.raises(ValueError, match="stale preview"):
        asbuilt.read_delivery(tmp_path, recipe, raw)
    # A recipe of the earlier policy was verified under other rules.
    path.write_text(json.dumps(dict(stored, version="as-built-3")))
    with pytest.raises(ValueError, match="unverified sheet"):
        asbuilt.read_delivery(tmp_path, recipe, raw)


@pytest.mark.parametrize(
    "option",
    [
        {"edge": 99999},
        {"edge": 2048.0},
        {"quality": 83},
        {"quality": "94"},
        {"preview_edge": 2048},
        {"preview_edge": True},
    ],
)
def test_invalid_encoding_cannot_escape_the_delivery_limits(tmp_path, option):
    import json

    img = Image.new("RGB", (640, 500), "white")
    img.putpixel((21, 24), (0, 0, 0))
    out = io.BytesIO()
    img.save(out, "PNG")
    raw = out.getvalue()
    masks = [[18, 20, 25, 30]]
    full = asbuilt.encode(img, masks)
    rec = {
        "version": asbuilt.VERSION,
        "source_sha256": digest(raw),
        "crop": [0, 0, *img.size],
        "masks": masks,
        "output": digest(full),
        "preview": digest(asbuilt.preview_bytes(full)),
        **option,
    }
    (tmp_path / (digest(raw) + ".json")).write_text(json.dumps(rec))
    with pytest.raises(ValueError, match="invalid encoding"):
        asbuilt.read_delivery(tmp_path, rec, raw)


def test_unfittable_detail_stays_bounded_and_reproducible():
    import random

    img = Image.frombytes(
        "RGB", (1200, 720), random.Random(85).randbytes(1200 * 720 * 3)
    )
    budget = 100_000
    payload, edge, quality = asbuilt._fit(img, (1080, 720), (86,), budget)
    assert 0 < len(payload) <= budget and max(image(payload).size) < 720
    assert payload == asbuilt.jpeg(img, edge, quality, budget)
    with pytest.raises(ValueError, match="budget"):
        asbuilt._fit(img, (1080, 720), (86,), 1)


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


def test_upside_down_box_on_non_square_sheet():
    sheet = Image.new("RGB", (1200, 800), "white")
    label = {"text": "3100", "box": [36, 120, 108, 140]}
    reader = Mock(side_effect=[[], [], [], [label]])
    assert asbuilt.privacy_boxes(sheet, reader) == [[1089, 657, 1167, 683]]


def test_sheet_without_lettering_replays_and_preview_must_match(tmp_path, monkeypatch):
    sheet = Image.new("RGB", (1440, 960), "white")
    pen = ImageDraw.Draw(sheet)
    pen.line((0, 500, 1439, 500), width=8, fill="black")
    stream = io.BytesIO()
    sheet.save(stream, "PNG")
    raw = stream.getvalue()
    monkeypatch.setattr(asbuilt, "locate", lambda *_: [0, 0, 1440, 960])
    sizes = []

    def reader(frame):
        sizes.append(frame.size)
        return []

    recipe = asbuilt.prepare_original(None, raw, reader=reader)
    assert sizes == [(1440, 960), (960, 1440), (960, 1440), (1440, 960)]
    assert recipe["masks"] == []
    key = digest(raw)
    import json

    path = tmp_path / (key + ".json")
    stored = dict(recipe, source_sha256=key, version=asbuilt.VERSION)
    path.write_text(json.dumps(stored))
    full, small = asbuilt.read_delivery(tmp_path, recipe, raw)
    assert digest(small) == recipe["preview"] and digest(full) == recipe["output"]
    assert image(full).getpixel((1275, 500))[0] < 40
    with pytest.raises(ValueError, match="stale preview"):
        asbuilt.read_delivery(tmp_path, dict(recipe, preview=digest(full)), raw)
    del stored["preview"]
    path.write_text(json.dumps(stored))
    with pytest.raises(ValueError, match="stale preview"):
        asbuilt.read_delivery(tmp_path, recipe, raw)
    del stored["masks"]
    path.write_text(json.dumps(stored))
    with pytest.raises(ValueError, match="unverified sheet"):
        asbuilt.read_delivery(tmp_path, recipe, raw)
    monkeypatch.setattr(asbuilt, "protected_masks", lambda _img, boxes: [])
    owner = {"text": "소유자", "box": [108, 124, 140, 146]}
    reader = Mock(side_effect=[[], [], [], [dict(owner, confidence=0.25)]])
    assert asbuilt.prepare_original(None, raw, reader=reader)["crop"] == [
        0,
        0,
        1440,
        960,
    ]
    reader = Mock(side_effect=[[], [], [], [owner]])
    with pytest.raises(ValueError, match="^title block$"):
        asbuilt.prepare_original(None, raw, reader=reader)


def test_rotations_run_in_isolated_reads_and_keep_source_order():
    from threading import Barrier, Lock
    from mask_draft import detect

    im = Image.new("RGB", (120, 90), "white")
    for x, y, value in [(0, 0, 1), (119, 0, 2), (0, 89, 3), (119, 89, 4)]:
        im.putpixel((x, y), (value, 0, 0))
    gate = Barrier(2, timeout=5)
    lock = Lock()
    active = peak = 0

    def single(frame):
        return [{"text": str(frame.getpixel((0, 0))[0]), "box": [1, 4, 9, 8]}]

    def pair(frame):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        gate.wait()
        words = single(frame)
        with lock:
            active -= 1
        return words

    observed = []
    angles = (0, 90, 270, 180)
    boxes = detect(
        im,
        pair,
        angles=angles,
        parallel=True,
        on_box=lambda box, word: observed.append(word["text"]),
    )
    assert boxes == detect(im, single, angles=angles)
    assert peak == 2 and active == 0
    assert observed == ["1", "2", "3", "4"]


def test_failure_in_one_orientation_blocks_both(monkeypatch):
    frame = Image.new("RGB", (900, 800), "white")
    frame.putpixel((899, 799), (0, 0, 0))

    def unavailable(rotated):
        if rotated.getpixel((0, 0))[0] == 0:
            raise OSError("offline")
        return []

    monkeypatch.setattr(asbuilt, "local_reader", unavailable)
    monkeypatch.setenv("WORK_VISION_JOBS", "2")
    with pytest.raises(OSError, match="offline"):
        asbuilt.privacy_boxes(frame, unavailable)


@pytest.mark.parametrize(
    "jobs,size,allowed",
    [
        ("1", (640, 480), False),
        ("2", (2000, 2000), True),
        ("2", (2001, 2000), False),
        ("3", (640, 480), False),
    ],
)
def test_only_small_local_frames_allow_two_reads(monkeypatch, jobs, size, allowed):
    detector = Mock(return_value=[])
    monkeypatch.setattr(asbuilt, "detect", detector)
    monkeypatch.setenv("WORK_VISION_JOBS", jobs)
    frame = Image.new("L", size)
    asbuilt.privacy_boxes(frame, asbuilt.local_reader)
    assert detector.call_args.kwargs["parallel"] is allowed
    asbuilt.privacy_boxes(frame, lambda _: [])
    assert not detector.call_args.kwargs["parallel"]
