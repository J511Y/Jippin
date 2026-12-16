import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

import mask_draft as masks
import work


def source_bytes():
    img = Image.new("RGB", (600, 500), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((90, 90, 150, 113), fill="black")
    draw.line((50, 50, 50, 450), fill="black", width=8)
    data = io.BytesIO()
    exif = Image.Exif()
    exif[270] = "DO NOT COPY"
    img.save(data, "JPEG", quality=99, exif=exif)
    return data.getvalue()


@pytest.mark.parametrize(
    ("angle", "box"),
    [(0, [12, 20, 42, 40]), (90, [20, 78, 40, 108]), (270, [40, 12, 60, 42])],
)
def test_rotation(angle, box):
    img = Image.new("RGB", (120, 80))

    def reader(_):
        return [{"text": "３,５００㎜", "box": box}]

    assert masks.detect(img, reader, angles=(angle,)) == [(12, 20, 42, 40)]


def test_numbers_and_units_only():
    img = Image.new("RGB", (120, 80))

    def words(_):
        return [
            {"text": "거실", "box": [10, 10, 20, 30]},
            {"text": "㎡", "box": [26, 30, 38, 44]},
        ]

    assert masks.detect(img, words, angles=(0,)) == [(26, 30, 38, 44)]
    assert len(masks.detect(img, words, angles=(0,), all_text=True)) == 2


def test_paint_excludes_overlarge_regions():
    img = Image.new("RGB", (600, 400), "black")
    result, _, skipped = masks.paint(img, [(75, 75, 125, 100), (0, 0, 600, 400)])
    assert len(skipped) == 1 and result.getpixel((100, 80)) == (255, 255, 255)
    assert result.getpixel((180, 80)) == img.getpixel((100, 80)) == (0, 0, 0)


def test_bound_and_mask(tmp_path):
    raw = source_bytes()

    def reader(img):
        if img.size == (360, 340):
            return [{"text": "5.4", "box": [80, 60, 128, 84]}]
        return []

    wall = {
        "source_sha256": work.digest(raw),
        "result": {
            "image": {"width": 600, "height": 500},
            "predictions": [{"class_name": "wall_other", "bbox": [70, 80, 260, 240]}],
        },
    }
    with pytest.raises(ValueError, match="wrong wall result"):
        masks.prepare(raw, reader, wall={**wall, "source_sha256": "wrong"})
    report = masks.write_draft(tmp_path, raw, reader, wall=wall, margin=50)
    assert report["review_required"] and report["residual_boxes"] == 1
    (target,) = tmp_path.glob("*.jpg")
    edits = json.loads(target.with_suffix(".json").read_bytes())
    assert edits["size"] == [600, 500] and edits["crop"] == [20, 30, 380, 370]
    assert edits["pending"] == [[100, 90, 148, 114]]
    assert edits["masks"] == [[96, 86, 152, 118]]
    result = target.read_bytes()
    assert b"DO NOT COPY" not in result
    img = work.image(result)
    assert img.size == (360, 340)
    assert min(img.getpixel((95, 70))) >= 250
    assert max(img.getpixel((30, 100))) <= 5
    with pytest.raises(FileExistsError):
        masks.write_draft(tmp_path, raw, reader, wall=wall, margin=50)
    assert not (tmp_path / "approval.json").exists()


def test_no_ocr_no_draft(tmp_path):
    for words in [[], [{"text": "123", "box": [-1, 0, 20, 20]}]]:
        with pytest.raises(ValueError):
            masks.write_draft(tmp_path, source_bytes(), lambda _: words)
    assert not list(tmp_path.iterdir())


def test_tesseract(monkeypatch):
    def run(cmd, **kw):
        assert cmd[0] == "tesseract"
        assert kw["input"].startswith(b"\x89PNG")
        return SimpleNamespace(
            stdout=b"level\tpage_num\n5\t1\t2\t3\t4\t5\t30\t45\t50\t21\t9\t1200\n"
        )

    monkeypatch.setattr(masks.subprocess, "run", run)
    assert masks.read_words(Image.new("RGB", (120, 80))) == [
        {"text": "1200", "box": [30, 45, 80, 66]}
    ]
