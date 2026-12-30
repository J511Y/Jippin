"""Keep real as-built pixels. Only crop coordinates, masks and hashes are cached."""

from __future__ import annotations

import io
import json
import math
import os
import re
import subprocess
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from mask_draft import detect, numeric, read_words
from plan_bounds import _bounds
from work import digest, image, jpeg, read_file, source_image

VERSION = "as-built-4"
LIMIT = 1_400_000
PREVIEW_LIMIT = 160 * 1024
_EDGES = (4096, 3072, 2560, 2048, 1792, 1536)
_QUALITIES = (94, 92, 90, 88, 86, 84)
_PREVIEWS = (1080, 960, 840, 720)
# Run-length spans one recipe may hold. A storage bound, not a privacy rule.
_SPANS = 300_000
# Only ordinary room labels are useful to the user. Source labels, contact
# details, dimension strings, sheet numbers and stamps are never allowlisted.
_ROOMS = frozenset(
    "거실 주방 식당 부엌 침실 안방 작은방 큰방 방 현관 발코니 베란다 다용도실 드레스룸 욕실 "
    "화장실 샤워실 파우더룸 창고 실외기실 대피공간 화단 전실 보일러실 세탁실 계단실 복도 "
    "팬트리 팬트리실 알파룸 가족실 신발장 공용욕실 부부욕실 거실욕실".split()
)
_TITLE = re.compile(
    r"소유자|주민등록|법인등록|성명|휴대폰|연락처|전화번호|주소|소재지|고유번호|지번|"
    r"발급번호|신청인|건축물대장|사무소|도면번호|건축사|세움터|호수/가구|"
    # A bare "@" is ordinary spacing notation on a drawing (@450).
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+[.][A-Za-z]{2,}|"
    r"0(?:10|11|16|17|18|19)[-.)]?\d{3,4}[-.]?\d{4}|\d{6}-?\d{7}"
)
# A sheet is held only for a word the reader is sure of. A faint stroke read as
# a keyword must not withhold a whole drawing. Such a word is still masked.
_SURE = 0.8


def local_reader(frame):
    try:
        return read_words(frame, Path(os.environ["WORK_VISION_BIN"]))
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 3:
            raise ValueError("title block") from None
        raise


def locate(handler, img):
    # This small, whole-sheet pass locates the apartment inside the title
    # frame. Never return its classifications or use it in a customer's review.
    frame = img.copy()
    frame.thumbnail((990, 990), Image.Resampling.LANCZOS)
    stream = io.BytesIO()
    frame.save(stream, "PNG")
    result = handler({"inputs": stream.getvalue(), "parameters": {"threshold": 0.35}})
    return bounds(result, frame.size, img.size)


def _main_group(known, reach):
    """Rooms of one home touch. Keep the largest group of nearby detections."""
    groups = []
    for box in known:
        linked = [
            g
            for g in groups
            if any(
                box[0] - reach <= o[2]
                and o[0] - reach <= box[2]
                and box[1] - reach <= o[3]
                and o[1] - reach <= box[3]
                for o in g
            )
        ]
        merged = [box]
        for g in linked:
            merged.extend(g)
            groups.remove(g)
        groups.append(merged)

    def weight(group):
        return len(group), sum((r - x) * (b - y) for x, y, r, b in group)

    return max(groups, key=weight) if groups else []


def bounds(result, size, original):
    """Crop to the home when it is found. Otherwise serve the whole sheet.

    The file is already the as-built drawing of this case. Where the home sits
    on the sheet only decides how much margin is cut, never whether it is
    offered. A title block left inside the crop is still caught by the reader.
    """
    rows = result.get("predictions") or []
    width, height = size
    if (
        result.get("image") != {"width": width, "height": height}
        or result.get("truncated")
        or result.get("tiling", {}).get("deduplicated_predictions", len(rows))
        != len(rows)
    ):
        raise ValueError("incomplete segmentation")
    whole = [0, 0, *original]
    known, others = {}, []
    for row in rows:
        name = row["class_name"]
        if row["score"] < 0.60 or not name.startswith("space_"):
            continue
        box = _bounds(row, width, height)
        if name == "space_other":
            others.append(box)
        else:
            known[box] = name
    # A title column, a table or the desk behind the paper can be read as a
    # room. It sits apart from the home, so it must not stretch the crop.
    home = _main_group(list(known), round(min(size) * 0.12))
    labels = {known[box] for box in home}
    if (
        len(home) < 5
        or len(labels) < 3
        or not labels.intersection(
            {"space_living_room", "space_bedroom", "space_kitchen"}
        )
    ):
        return whole
    x = min(b[0] for b in home)
    y = min(b[1] for b in home)
    r = max(b[2] for b in home)
    btm = max(b[3] for b in home)
    # Include nearby shafts/voids, never let isolated text frames grow the crop.
    near = round(min(size) * 0.04)
    inside = [
        (left, t, r1, b)
        for left, t, r1, b in others
        if x - near <= left < r1 <= r + near and y - near <= t < b <= btm + near
    ]
    boxes = home + inside
    margin = math.ceil(min(size) * 0.048)
    left = max(0, min(b[0] for b in boxes) - margin)
    top = max(0, min(b[1] for b in boxes) - margin)
    right = min(width, max(b[2] for b in boxes) + margin)
    bottom = min(height, max(b[3] for b in boxes) + margin)
    if right - left < 0.24 * width or bottom - top < 0.24 * height:
        # Too small to be a whole home. Do not cut the drawing down to it.
        return whole
    crop = (left, top, right, bottom)
    return [
        min(
            original[i % 2],
            (math.floor if i < 2 else math.ceil)(v * original[i % 2] / size[i % 2]),
        )
        for i, v in enumerate(crop)
    ]


def privacy_boxes(img, reader):
    """Boxes of lettering to cover. Raise only for a title block read with certainty."""

    def recognize(frame):
        words = reader(frame)
        for word in words:
            text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", word["text"]))
            if _TITLE.search(text) and word.get("confidence", 1.0) >= _SURE:
                raise ValueError("title block")
            if text in _ROOMS:
                continue
            # Ignore punctuation-only OCR artifacts on walls, never digits.
            letters = re.search(r"[가-힣A-Za-z一-龥]{2,}", text)
            if not numeric(text) and not letters:
                continue
            yield word

    boxes = detect(
        img,
        recognize,
        angles=(0, 90, 270, 180),
        all_text=True,
        parallel=(
            reader is local_reader
            and os.getenv("WORK_VISION_JOBS") == "2"
            and img.width * img.height <= 4_000_000
        ),
    )
    result = []
    for left, t, r, b in boxes:
        if (r - left) * (b - t) > img.width * img.height * 0.009 or max(
            (r - left) / img.width, (b - t) / img.height
        ) > 0.26:
            # A misread this large would blank part of the plan. Leave it.
            continue
        pad = max(2, math.ceil(min(r - left, b - t) * 0.12))
        result.append(
            [
                max(left - pad, 0),
                max(t - pad, 0),
                min(r + pad, img.width),
                min(b + pad, img.height),
            ]
        )
    return result


def _long_strokes(ink, long_edge):
    # Keep the full-size int32 label map out of the later dilation and RLE
    # steps. Convert the small component table before expanding it to pixels.
    import cv2
    import numpy as np

    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    continuous = np.max(stats[:, 2:4], axis=1) > long_edge
    continuous[0] = False
    return continuous.astype(np.uint8)[labels]


def protected_masks(img, regions):
    """Mask bounded lettering. Preserve ink continuous with long walls or frames."""
    if not regions:
        return []
    import cv2
    import numpy as np

    ink = cv2.adaptiveThreshold(
        np.asarray(img.convert("L")),
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        35,
        12,
    )
    long_edge = max(24, round(min(img.size) * 0.046))
    # Limit subtraction to genuinely connected long strokes. Rectangle padding
    # otherwise erases walls next to a dimension string.
    connected = _long_strokes(ink, long_edge)
    protected = cv2.dilate(connected, np.ones((3, 3), np.uint8))
    del connected
    target = np.zeros_like(ink)
    for x, y, r, b in regions:
        target[y:b, x:r] = 1
    target[protected != 0] = 0
    del protected
    # Represent the redactions as opaque, run-length-encoded spans. Replaying
    # the saved mask needs only Pillow, never a second classifier.
    changes = np.diff(np.pad(target, ((0, 0), (1, 1))), axis=1)
    ys, xs = np.nonzero(changes)
    if len(xs) > 2 * _SPANS:
        raise ValueError("mask budget")
    return [
        [int(x), int(y), int(r), int(y) + 1]
        for x, y, r in zip(xs[::2], ys[::2], xs[1::2], strict=True)
    ]


def _paper(img):
    """The sheet without its ink, for filling a mask with what surrounds it.

    A photographed sheet is grey or yellow and unevenly lit. White patches on
    it look pasted on. Lettering and linework cover the smaller part of any
    neighbourhood, so a value above the middle of the nearby pixels is the
    paper there, in its own shade and lighting. The brightest one would be a
    highlight, lighter than the sheet. Pillow only and the same on every
    read, so the connector replays the worker's bytes.
    """
    small = img.copy()
    small.thumbnail((256, 256), Image.Resampling.BOX)
    small = small.filter(ImageFilter.RankFilter(11, 84))
    small = small.filter(ImageFilter.GaussianBlur(2))
    return small.resize(img.size, Image.Resampling.BILINEAR)


def _redacted(cropped, masks):
    if len(masks) > _SPANS:
        raise ValueError("mask budget")
    if not masks:
        return cropped.copy()
    stencil = Image.new("1", cropped.size)
    pen = ImageDraw.Draw(stencil)
    for left, t, r, b in masks:
        if not (0 <= left < r <= cropped.width and 0 <= t < b <= cropped.height):
            raise ValueError("bad mask")
        pen.rectangle((left, t, r - 1, b - 1), fill=1)
    img = cropped.copy()
    img.paste(_paper(cropped), (0, 0), stencil)
    return img


def _fit(img, edges, qualities, limit):
    """Spend the JPEG budget on spatial detail before discarding pixels."""
    previous = None
    for edge in edges:
        # Rebuild from the same protected pixels, never a lossy intermediate.
        extent = min(max(img.size), edge)
        if extent == previous:
            continue
        previous = extent
        thumb = img
        if max(img.size) > edge:
            thumb = img.copy()
            thumb.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        for quality in qualities:
            buf = io.BytesIO()
            thumb.save(buf, "JPEG", quality=quality)
            if buf.tell() <= limit:
                return buf.getvalue(), edge, quality
    # Pathological noise can exceed even the last target. Retain the old
    # bounded encoder in that case. Replay always checks both byte hashes.
    return jpeg(img, edges[0], qualities[0], limit), edges[0], qualities[0]


def encode(cropped, masks, *, edge=4096, quality=94):
    if (
        type(edge) is not int
        or edge not in _EDGES
        or type(quality) is not int
        or quality not in _QUALITIES
    ):
        raise ValueError("invalid encoding")
    return jpeg(_redacted(cropped, masks), edge, quality, LIMIT)


def preview_bytes(data, *, edge=1080):
    if type(edge) is not int or edge not in _PREVIEWS:
        raise ValueError("invalid encoding")
    return jpeg(image(data), edge, 86, PREVIEW_LIMIT)


def prepare_original(handler, raw, *, reader=local_reader):
    img = source_image(raw)
    crop = locate(handler, img)
    cropped = img.crop(crop)
    img.close()  # Rotations and masks only need the detached crop.
    # One pass over the original crop. Lettering the reader finds is covered.
    # What it misses is dimension text, never a reason to withhold the sheet.
    masks = protected_masks(cropped, privacy_boxes(cropped, reader))
    data, edge, quality = _fit(_redacted(cropped, masks), _EDGES, _QUALITIES, LIMIT)
    small, preview_edge, _ = _fit(image(data), _PREVIEWS, (86,), PREVIEW_LIMIT)
    return {
        "crop": crop,
        "masks": masks,
        "output": digest(data),
        "preview": digest(small),
        "edge": edge,
        "quality": quality,
        "preview_edge": preview_edge,
    }


def read_delivery(folder, record, raw):
    key = digest(raw)
    recipe = json.loads(read_file(folder, key + ".json"))
    if (
        recipe.get("version") != VERSION
        or recipe.get("source_sha256") != key
        or not isinstance(recipe.get("masks"), list)
        or recipe.get("held")
    ):
        raise ValueError("unverified sheet")
    img = source_image(raw)
    left, top, right, bottom = recipe["crop"]
    if not (0 <= left < right <= img.width and 0 <= top < bottom <= img.height):
        raise ValueError("invalid crop")
    # Never try a different rendition to recover a mismatched digest.
    cropped = img.crop(recipe["crop"])
    img.close()
    data = encode(
        cropped,
        recipe["masks"],
        edge=recipe.get("edge", 4096),
        quality=recipe.get("quality", 94),
    )
    # A sheet with nothing to cover can already be the very bytes we would
    # send. The recipe, not a difference from the source, is the approval.
    if not (digest(data) == recipe["output"] == record["output"]):
        raise ValueError("stale redaction")
    preview = preview_bytes(data, edge=recipe.get("preview_edge", 1080))
    if not (digest(preview) == recipe.get("preview") == record.get("preview")):
        raise ValueError("stale preview")
    return data, preview


def read_masked(folder, record, raw):
    return read_delivery(folder, record, raw)[0]
