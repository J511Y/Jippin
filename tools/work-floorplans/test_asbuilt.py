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
    monkeypatch.setattr(asbuilt, "protected_masks", lambda _img, boxes, **kwargs: boxes)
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


def test_retain_original_grid_and_recheck_the_two_real_encodings(tmp_path, monkeypatch):
    import json

    sheet = _busy_scan()
    buf = io.BytesIO()
    sheet.save(buf, "PNG")
    raw = buf.getvalue()
    crop = [0, 0, *sheet.size]
    masks = [[131, 396, 162, 417]]
    monkeypatch.setattr(asbuilt, "locate", lambda *_: crop)
    monkeypatch.setattr(asbuilt, "protected_masks", lambda *a, **kw: masks)
    legacy = asbuilt.encode(sheet, masks)
    assert max(image(legacy).size) == 1024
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
    assert image(full).getpixel((145, 405))[0] > 240
    assert image(full).getpixel((101, 405))[0] < 40
    assert len(checked) == 12
    for frame, start in ((sheet, 0), (image(full), 4), (image(small), 8)):
        assert checked[start] == (frame.size, digest(frame.tobytes()))
        assert [s for s, _ in checked[start : start + 4]] == [
            frame.size,
            frame.size[::-1],
            frame.size[::-1],
            frame.size,
        ]

    path.write_text(json.dumps(dict(stored, quality=94)))
    with pytest.raises(ValueError, match="stale redaction"):
        asbuilt.read_delivery(tmp_path, recipe, raw)
    path.write_text(json.dumps(dict(stored, preview_edge=1080)))
    with pytest.raises(ValueError, match="stale preview"):
        asbuilt.read_delivery(tmp_path, recipe, raw)

    # Previously approved outputs remain byte-identical without reprocessing.
    old_preview = asbuilt.preview_bytes(legacy)
    old = {
        k: v for k, v in stored.items() if k not in ("edge", "quality", "preview_edge")
    }
    old.update(output=digest(legacy), preview=digest(old_preview))
    path.write_text(json.dumps(old))
    assert asbuilt.read_delivery(tmp_path, old, raw) == (legacy, old_preview)
    with pytest.raises(ValueError, match="stale redaction"):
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


def test_never_retry_with_a_blurry_preview_to_hide_a_rejected_label(monkeypatch):
    sheet = _busy_scan()
    buf = io.BytesIO()
    sheet.save(buf, "PNG")
    masks = [[131, 396, 162, 417]]
    monkeypatch.setattr(asbuilt, "locate", lambda *_: [0, 0, *sheet.size])
    monkeypatch.setattr(asbuilt, "protected_masks", lambda *a, **kw: masks)
    sizes = []

    def reader(frame):
        n = max(frame.size)
        sizes.append(n)
        if 540 < n < 1080:
            return [{"text": "4,500", "box": [12, 12, 50, 26]}]
        return []

    with pytest.raises(ValueError, match="residual text"):
        asbuilt.prepare_original(None, buf.getvalue(), reader=reader)
    assert any(540 < n < 1080 for n in sizes) and 540 not in sizes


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


def test_refine_only_repeated_numeric_labels():
    frame = Image.new("RGB", (1200, 980), "white")
    numbers = set()
    reader = Mock(
        side_effect=[
            [
                {"text": "1,２00", "box": [70, 140, 138, 160]},
                {"text": "A123", "box": [170, 140, 238, 160]},
                {"text": "88", "box": [270, 140, 338, 160]},
            ],
            [{"text": "400", "box": [120, 440, 164, 460]}],
            [],
            [],
        ]
    )
    boxes = asbuilt.privacy_boxes(frame, reader, numbers=numbers)
    assert len(boxes) == 4
    assert numbers == {(67, 137, 141, 163), (737, 117, 763, 167)}
    assert asbuilt.repeated_number([69, 138, 139, 164], numbers)
    assert not asbuilt.repeated_number([110, 138, 180, 164], numbers)
    assert not asbuilt.repeated_number([170, 140, 238, 160], numbers)


@pytest.mark.parametrize("vertical", [True, False])
def test_connected_digits_detach_without_cutting_long_strokes(vertical):
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    strokes = np.zeros((210, 340), dtype=np.uint8)
    strokes[99:101, 10:330] = 1
    strokes[:, 178:184] = 1
    cv2.line(strokes, (10, 24), (250, 145), 1, 2)
    source = strokes.copy()
    # A printed glyph touches the baseline on the right of the long strokes.
    cv2.rectangle(source, (191, 79), (202, 99), 1, 2)
    rect = [100, 70, 219, 110]
    if vertical:
        source = source.T.copy()
        strokes = strokes.T.copy()
        rect = [70, 100, 110, 219]
    before = source.copy()
    asbuilt.detach_number(source, rect)
    assert np.all(source[strokes > 0] == 1)
    assert np.all(source <= before)
    assert source[191, 85] == 0 if vertical else source[85, 191] == 0
    x, y, r, b = rect
    before[y:b, x:r] = source[y:b, x:r]
    assert np.array_equal(before, source)


@pytest.mark.parametrize("shape", ["wide", "double", "isolated"])
def test_ambiguous_strokes_never_detached(shape):
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    strokes = np.zeros((210, 340), dtype=np.uint8)
    if shape == "wide":
        strokes[90:103, :] = 1
    if shape == "double":
        strokes[71:73, :] = 1
        strokes[99:101, :] = 1
    cv2.rectangle(strokes, (191, 79), (202, 99), 1, 2)
    expected = strokes.copy()
    asbuilt.detach_number(strokes, [100, 70, 219, 110])
    assert np.array_equal(expected, strokes)


def test_residual_number_can_only_remove_ink_inside_it(tmp_path, monkeypatch):
    pytest.importorskip("cv2")
    im = Image.new("RGB", (1300, 1024), "white")
    d = ImageDraw.Draw(im)
    d.rectangle((80, 80, 1200, 930), outline="black", width=12)
    d.line((90, 500, 1190, 500), fill="black", width=2)
    d.line((600, 80, 600, 930), fill="black", width=6)
    for x in (620, 639, 658):
        d.rectangle((x, 478, x + 11, 500), outline="black", width=2)
    b = io.BytesIO()
    im.save(b, "PNG")
    original = b.getvalue()
    monkeypatch.setattr(asbuilt, "locate", lambda *_: [0, 0, 1300, 1024])
    landmark = {"text": "300", "box": [614, 475, 674, 502]}
    reader = Mock(side_effect=([[landmark], [], [], []] * 2 + [[]] * 12))
    recipe = asbuilt.prepare_original(None, original, reader=reader)
    assert reader.call_count == 20 and recipe["masks"]
    assert all(
        610 <= x < r <= 678 and 471 <= y < t <= 506 for x, y, r, t in recipe["masks"]
    )
    import json

    key = digest(original)
    (tmp_path / (key + ".json")).write_text(
        json.dumps({**recipe, "source_sha256": key, "version": asbuilt.VERSION})
    )
    masked = image(asbuilt.read_masked(tmp_path, recipe, original))
    assert masked.getpixel((620, 486))[0] > 235
    assert max(masked.getpixel((x, 500))[0] for x in range(590, 696)) < 40
    assert max(masked.getpixel((600, y))[0] for y in range(469, 510)) < 40


def test_upside_down_box_on_non_square_sheet():
    sheet = Image.new("RGB", (1200, 800), "white")
    label = {"text": "3100", "box": [36, 120, 108, 140]}
    reader = Mock(side_effect=[[], [], [], [label]])
    numbers = set()
    assert asbuilt.privacy_boxes(sheet, reader, numbers=numbers) == [
        [1089, 657, 1167, 683]
    ]
    assert numbers == {(1089, 657, 1167, 683)}
    assert asbuilt.map_box((1, 2, 13, 17), (1440, 960), (1080, 720)) == (1, 2, 18, 23)


def test_check_actual_preview_including_180_degrees(tmp_path, monkeypatch):
    pytest.importorskip("cv2")
    sheet = Image.new("RGB", (1440, 960), "white")
    pen = ImageDraw.Draw(sheet)
    pen.line((0, 500, 1439, 500), width=8, fill="black")
    pen.rectangle((1260, 770, 1290, 790), fill="black")
    stream = io.BytesIO()
    sheet.save(stream, "PNG")
    raw = stream.getvalue()
    monkeypatch.setattr(asbuilt, "locate", lambda *_: [0, 0, 1440, 960])
    label = {"text": "4700", "box": [108, 124, 140, 146], "confidence": 0.25}
    sizes = []

    def reader(frame):
        sizes.append(frame.size)
        if len(sizes) == 12:
            assert frame.size == (1080, 720)
            assert frame.getpixel((124, 135))[0] < 45
            return [label]
        return []

    recipe = asbuilt.prepare_original(None, raw, reader=reader)
    assert sizes[:4] == [(1440, 960), (960, 1440), (960, 1440), (1440, 960)]
    assert (
        sizes[4:12]
        == sizes[12:]
        == sizes[:4] + [(1080, 720), (720, 1080), (720, 1080), (1080, 720)]
    )
    key = digest(raw)
    import json

    path = tmp_path / (key + ".json")
    stored = dict(recipe, source_sha256=key, version=asbuilt.VERSION)
    path.write_text(json.dumps(stored))
    full, small = asbuilt.read_delivery(tmp_path, recipe, raw)
    assert digest(small) == recipe["preview"] and digest(full) == recipe["output"]
    assert image(full).getpixel((1275, 780))[0] > 235
    assert image(small).getpixel((956, 585))[0] > 235
    assert image(full).getpixel((1275, 500))[0] < 40
    with pytest.raises(ValueError, match="stale preview"):
        asbuilt.read_delivery(tmp_path, dict(recipe, preview=digest(full)), raw)
    del stored["preview"]
    path.write_text(json.dumps(stored))
    with pytest.raises(ValueError, match="stale preview"):
        asbuilt.read_delivery(tmp_path, recipe, raw)
    reader = Mock(side_effect=[[]] * 11 + [[dict(label, text="소유자")]])
    with pytest.raises(ValueError, match="^title block$"):
        asbuilt.prepare_original(None, raw, reader=reader)


@pytest.mark.parametrize("vertical", [True, False])
def test_refuse_even_a_small_gap_across_a_long_line(monkeypatch, vertical):
    pytest.importorskip("cv2")
    sheet = Image.new("RGB", (1200, 800), "white")
    line = (500, 0, 500, 799) if vertical else (0, 500, 1199, 500)
    ImageDraw.Draw(sheet).line(line, width=3, fill="black")
    box = [482, 482, 518, 518]

    def unsafe_cut(connected, _box):
        connected[494:506, 494:506] = 0

    monkeypatch.setattr(asbuilt, "detach_number", unsafe_cut)
    with pytest.raises(ValueError, match="overlapping linework"):
        asbuilt.protected_masks(sheet, [box], attached=[box])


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
