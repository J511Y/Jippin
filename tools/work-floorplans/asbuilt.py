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

from PIL import Image, ImageDraw

from mask_draft import detect, numeric, read_words
from plan_bounds import _bounds
from work import digest, image, jpeg, read_file, source_image

VERSION = "as-built-3"
LIMIT = 1_400_000
PREVIEW_LIMIT = 160 * 1024
_EDGES = (4096, 3072, 2560, 2048, 1792, 1536)
_QUALITIES = (94, 92, 90, 88, 86, 84)
_PREVIEWS = (1080, 960, 840, 720)
# Only ordinary room labels are useful to the user. Source labels, contact
# details, dimension strings, sheet numbers and stamps are never allowlisted.
_ROOMS = frozenset(
    "거실 주방 식당 부엌 침실 안방 작은방 큰방 방 현관 발코니 베란다 다용도실 드레스룸 욕실 "
    "화장실 샤워실 파우더룸 창고 실외기실 대피공간 화단 전실 보일러실 세탁실 계단실 복도 "
    "팬트리 팬트리실 알파룸 가족실 신발장 공용욕실 부부욕실 거실욕실".split()
)
_TITLE = re.compile(
    r"소유자|주민등록|법인등록|성명|휴대폰|연락처|전화번호|주소|소재지|고유번호|지번|"
    r"발급번호|신청인|건축물대장|사무소|도면번호|건축사|세움터|호수/가구|@|"
    r"0(?:10|11|16|17|18|19)[-.)]?\d{3,4}[-.]?\d{4}|\d{6}-?\d{7}"
)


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


def bounds(result, size, original):
    rows = result.get("predictions") or []
    width, height = size
    if (
        result.get("image") != {"width": width, "height": height}
        or result.get("truncated")
        or result.get("tiling", {}).get("deduplicated_predictions", len(rows))
        != len(rows)
    ):
        raise ValueError("incomplete segmentation")
    known, others = [], []
    labels = set()
    for row in rows:
        name = row["class_name"]
        if row["score"] < 0.60 or not name.startswith("space_"):
            continue
        box = _bounds(row, width, height)
        if name == "space_other":
            others.append(box)
        else:
            known.append(box)
            labels.add(name)
    if (
        len(known) < 5
        or len(labels) < 3
        or not labels.intersection(
            {"space_living_room", "space_bedroom", "space_kitchen"}
        )
    ):
        raise ValueError("insufficient evidence")
    x = min(b[0] for b in known)
    y = min(b[1] for b in known)
    r = max(b[2] for b in known)
    btm = max(b[3] for b in known)
    # Include nearby shafts/voids, never let isolated text frames grow the crop.
    near = round(min(size) * 0.04)
    inside = [
        (left, t, r1, b)
        for left, t, r1, b in others
        if x - near <= left < r1 <= r + near and y - near <= t < b <= btm + near
    ]
    boxes = known + inside
    margin = math.ceil(min(size) * 0.048)
    crop = (
        min(b[0] for b in boxes) - margin,
        min(b[1] for b in boxes) - margin,
        max(b[2] for b in boxes) + margin,
        max(b[3] for b in boxes) + margin,
    )
    left, top, right, bottom = crop
    if (
        left <= 0
        or top <= 0
        or right >= width
        or bottom >= height
        or right - left < 0.24 * width
        or bottom - top < 0.24 * height
        or (right - left) * (bottom - top) > 0.72 * width * height
    ):
        raise ValueError("unusual bounds")
    return [
        (math.floor if i < 2 else math.ceil)(v * original[i % 2] / size[i % 2])
        for i, v in enumerate(crop)
    ]


def privacy_boxes(img, reader, *, residual=False, numbers=None):
    def recognize(frame):
        words = reader(frame)
        for word in words:
            text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", word["text"]))
            if _TITLE.search(text):
                raise ValueError("title block")
            if text in _ROOMS:
                continue
            # Ignore punctuation-only OCR artifacts on walls, never digits.
            letters = re.search(r"[가-힣A-Za-z一-龥]{2,}", text)
            number = numeric(text)
            if not number and not letters:
                continue
            # A single unconnected stroke can be recognised as "1" on a
            # rotated plan. Recheck complete words and numbers, not strokes.
            if (
                residual
                and word.get("confidence", 1.0) < 0.5
                and not (
                    re.search(r"\d{3,}", text)
                    and len(re.sub(r"\D", "", text)) >= 0.6 * len(text)
                )
            ):
                continue
            yield word

    numeric_boxes = set()

    def remember_number(box, word):
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", word["text"]))
        if (
            numbers is not None
            and re.fullmatch(r"[\d.,]+", text)
            and sum(ch.isdecimal() for ch in text) >= 3
        ):
            numeric_boxes.add(box)

    boxes = detect(
        img,
        recognize,
        angles=(0, 90, 270, 180),
        all_text=True,
        on_box=remember_number,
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
            raise ValueError("oversized mask")
        pad = max(2, math.ceil(min(r - left, b - t) * 0.12))
        result.append(
            [
                max(left - pad, 0),
                max(t - pad, 0),
                min(r + pad, img.width),
                min(b + pad, img.height),
            ]
        )
        if numbers is not None and (left, t, r, b) in numeric_boxes:
            numbers.add(tuple(result[-1]))
    return result


def detach_number(connected, box):
    """Separate small glyphs touching an uninterrupted dimension line.

    The bitmap here protects ink, never paints replacement strokes. Restrict
    changes to the repeatedly recognized label. Crossing components stay intact.
    """
    import cv2
    import numpy as np

    x, y, r, b = box
    if b - y > r - x:
        connected = connected.T
        x, y, r, b = y, x, b, r
    h, w = b - y, r - x
    if h < 10 or w < 1.1 * h or w > 7 * h:
        return
    center = connected[y:b, x:r]
    lines = np.flatnonzero(np.count_nonzero(center, axis=1) >= 0.77 * w)
    if not len(lines) or lines[-1] - lines[0] + 1 > 0.22 * h:
        return
    # Work beyond the box to distinguish clipped stems from small printed
    # characters. Cutting the baseline in a copy leaves its pixels protected.
    margin = max(3, round(h * 0.22))
    left, top = max(0, x - margin), max(0, y - margin)
    fragments = connected[top : b + margin, left : r + margin].copy()
    fragments[y - top + lines[0] : y - top + lines[-1] + 1, :] = 0
    _, components, stats, _ = cv2.connectedComponentsWithStats(fragments)
    u, v, width, height, area = stats.T
    allowed = (
        (u > 0)
        & (v > 0)
        & (u + width < fragments.shape[1])
        & (v + height < fragments.shape[0])
        & (width <= 2.75 * h)
        & (height <= 1.05 * h)
        & (u + width > x - left)
        & (u < r - left)
        & (v + height > y - top)
        & (v < b - top)
        & ((area < 0.95 * height * width) | (height < 0.2 * h))
    )
    allowed[0] = False
    if not np.any(allowed & (height >= 0.18 * h)):
        return
    center[allowed[components[y - top : b - top, x - left : r - left]]] = 0


def repeated_number(box, numbers):
    x, y, r, b = box
    area = (r - x) * (b - y)
    for left, top, right, bottom in numbers:
        overlap = max(0, min(r, right) - max(x, left)) * max(
            0, min(b, bottom) - max(y, top)
        )
        if overlap >= area * 0.7:
            return True
    return False


def _long_strokes(ink, long_edge):
    # Keep the full-size int32 label map out of the later dilation and RLE
    # steps. Convert the small component table before expanding it to pixels.
    import cv2
    import numpy as np

    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    continuous = np.max(stats[:, 2:4], axis=1) > long_edge
    continuous[0] = False
    return continuous.astype(np.uint8)[labels]


def protected_masks(img, regions, *, attached=()):
    """Mask bounded lettering. Preserve ink continuous with long walls or frames."""
    import cv2
    import numpy as np

    if not regions:
        return []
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
    if attached:
        initial = np.count_nonzero(connected)
        for box in attached:
            detach_number(connected, box)
        if initial - np.count_nonzero(connected) > 0.05 * initial:
            raise ValueError("oversized mask")
    protected = cv2.dilate(connected, np.ones((3, 3), np.uint8))
    del connected
    target = np.zeros_like(ink)
    for x, y, r, b in regions:
        target[y:b, x:r] = 1
    target[protected != 0] = 0
    del protected
    if attached:
        # Refuse any refinement that overlaps a long straight stroke, even
        # inside a repeatedly detected label on a thin dimension line.
        length = (long_edge + 1) | 1
        for shape in ((1, length), (length, 1)):
            straight = cv2.morphologyEx(
                ink,
                cv2.MORPH_OPEN,
                np.ones(shape, np.uint8),
                borderType=cv2.BORDER_CONSTANT,
                borderValue=0,
            )
            if np.any(straight & target):
                raise ValueError("overlapping linework")
    # Represent the redactions as opaque, run-length-encoded spans. Replaying
    # the saved mask needs only Pillow, never a second classifier.
    if int(target.sum()) > img.width * img.height * 0.15:
        raise ValueError("oversized mask")
    removed = np.count_nonzero((ink != 0) & (target != 0))
    if removed > 0.24 * np.count_nonzero(ink):
        raise ValueError("oversized mask")
    changes = np.diff(np.pad(target, ((0, 0), (1, 1))), axis=1)
    ys, xs = np.nonzero(changes)
    if len(xs) > 300_000:
        raise ValueError("oversized mask")
    return [
        [int(x), int(y), int(r), int(y) + 1]
        for x, y, r in zip(xs[::2], ys[::2], xs[1::2], strict=True)
    ]


def _redacted(cropped, masks):
    if min(cropped.size) < 480 or len(masks) > 300000:
        raise ValueError("unusual bounds")
    stencil = Image.new("1", cropped.size)
    pen = ImageDraw.Draw(stencil)
    for left, t, r, b in masks:
        if not (0 <= left < r <= cropped.width and 0 <= t < b <= cropped.height):
            raise ValueError("bad mask")
        pen.rectangle((left, t, r - 1, b - 1), fill=1)
    if stencil.histogram()[1] > cropped.width * cropped.height * 0.15:
        raise ValueError("oversized mask")
    img = cropped.copy()
    img.paste("white", (0, 0, *img.size), stencil)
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


def map_box(box, original, frame):
    # Outward rounding in the original crop, including scaled thumbnails.
    return tuple(
        (math.floor if i < 2 else math.ceil)(v * original[i % 2] / frame[i % 2])
        for i, v in enumerate(box)
    )


def prepare_original(handler, raw, *, reader=local_reader):
    img = source_image(raw)
    crop = locate(handler, img)
    cropped = img.crop(crop)
    img.close()  # Rotations and masks only need the detached crop.
    numbers = set()
    boxes = privacy_boxes(cropped, reader, numbers=numbers)
    attached = set()
    previous = None
    # The two JPEG encodings can reveal different labels. Always regenerate
    # from the original crop, and recheck both outputs after every edit.
    for attempt in range(3):
        masks = protected_masks(cropped, boxes, attached=sorted(attached))
        data, edge, quality = _fit(_redacted(cropped, masks), _EDGES, _QUALITIES, LIMIT)
        output = digest(data)
        if output == previous:
            break  # no pixel change, no reason to repeat the same OCR
        previous = output
        small, preview_edge, _ = _fit(image(data), _PREVIEWS, (86,), PREVIEW_LIMIT)
        remaining = []
        for payload in (data, small):
            frame = image(payload)
            numeric_boxes = set()
            for box in privacy_boxes(
                frame, reader, residual=True, numbers=numeric_boxes
            ):
                if attempt == 2:
                    raise ValueError("residual text")
                mapped = map_box(box, cropped.size, frame.size)
                remaining.append(mapped)
                if tuple(box) in numeric_boxes and repeated_number(mapped, numbers):
                    attached.add(mapped)
        if not remaining:
            if not masks or output == digest(raw):
                raise ValueError("unverified sheet")
            return {
                "crop": crop,
                "masks": masks,
                "output": output,
                "preview": digest(small),
                "edge": edge,
                "quality": quality,
                "preview_edge": preview_edge,
            }
        boxes.extend(remaining)
    raise ValueError("residual text")


def read_delivery(folder, record, raw):
    key = digest(raw)
    recipe = json.loads(read_file(folder, key + ".json"))
    if (
        recipe.get("version") != VERSION
        or recipe.get("source_sha256") != key
        or not recipe.get("masks")
        or recipe.get("held")
    ):
        raise ValueError("unverified sheet")
    img = source_image(raw)
    left, top, right, bottom = recipe["crop"]
    if not (0 <= left < right <= img.width and 0 <= top < bottom <= img.height):
        raise ValueError("invalid crop")
    # Recipes from before detail preservation used precisely these defaults.
    # Never try a different rendition to recover a mismatched digest.
    cropped = img.crop(recipe["crop"])
    img.close()
    data = encode(
        cropped,
        recipe["masks"],
        edge=recipe.get("edge", 4096),
        quality=recipe.get("quality", 94),
    )
    if not (digest(data) == recipe["output"] == record["output"] != key):
        raise ValueError("stale redaction")
    preview = preview_bytes(data, edge=recipe.get("preview_edge", 1080))
    if not (digest(preview) == recipe.get("preview") == record.get("preview")):
        raise ValueError("stale preview")
    return data, preview


def read_masked(folder, record, raw):
    return read_delivery(folder, record, raw)[0]
