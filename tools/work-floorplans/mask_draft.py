"""Private review drafts. Never writes the approval manifest or the original."""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import subprocess
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw

from plan_bounds import crop_box
from work import digest, image, jpeg, source_image


def read_words(frame, windows_exe=None):
    stream = io.BytesIO()
    frame.convert("L").save(stream, "PNG", compress_level=1)
    # Both OCR engines use pipes. Do not log recognized strings or stderr.
    command = (
        [str(Path(windows_exe).resolve(strict=True))]
        if windows_exe
        else ["tesseract", "stdin", "stdout", "-l", "kor+eng", "--psm", "11", "tsv"]
    )
    proc = subprocess.run(
        command, input=stream.getvalue(), capture_output=True, timeout=45, check=True
    )
    if windows_exe:
        words = json.loads(proc.stdout)
        if not isinstance(words, list):
            raise ValueError("invalid word list")
        return words
    lines = proc.stdout.decode("utf8").splitlines()
    if not lines or not lines[0].startswith("level\t"):
        raise ValueError("invalid OCR response")
    words = []
    for line in lines[1:]:
        fields = line.split("\t", 11)
        if fields[0] == "5":
            x, y, w, h = map(int, fields[6:10])
            words.append({"text": fields[11], "box": [x, y, x + w, y + h]})
    return words


def numeric(text):
    text = unicodedata.normalize("NFKC", text).casefold().strip()
    return any(c.isdecimal() for c in text) or bool(
        re.fullmatch(r"(?:mm|cm|m|평|축척|scale)", text)
    )


def detect(
    img, reader, *, angles=(0, 90, 270), all_text=False, on_box=None, parallel=False
):
    """Return only image-space rectangles, never text. Coords use half-open ends."""
    w, h = img.size
    boxes = set()

    def scan(angle):
        frame = img if angle == 0 else img.rotate(angle, expand=True)
        return angle, frame.size, list(reader(frame))

    if parallel:
        # Same one-shot reader and angle order. Do not share an OCR session
        # between rotations or keep the rotated image in the result.
        with ThreadPoolExecutor(max_workers=2) as pool:
            scans = list(pool.map(scan, angles))
    else:
        scans = map(scan, angles)
    for angle, (width, height), words in scans:
        for word in words:
            if not word["text"].strip() or not (all_text or numeric(word["text"])):
                continue
            left, t, r, b = word["box"]
            if not all(type(v) is int for v in (left, t, r, b)) or not (
                0 <= left < r <= width and 0 <= t < b <= height
            ):
                raise ValueError("invalid OCR bounds")
            if angle == 90:
                box = (w - b, left, w - t, r)
            elif angle == 270:
                box = (t, h - r, b, h - left)
            elif angle == 180:
                box = (w - r, h - b, w - left, h - t)
            elif angle == 0:
                box = (left, t, r, b)
            else:
                raise ValueError("unsupported angle")
            boxes.add(box)
            if on_box is not None:
                on_box(box, word)
    return sorted(boxes)


def paint(img, boxes):
    """Opaque masks, plus unusually large areas that need a human decision."""
    w, h = img.size
    result = img.copy()
    draw = ImageDraw.Draw(result)
    applied, pending = [], []
    for x, y, r, b in boxes:
        if (r - x) * (b - y) > w * h * 0.01 or r - x > w * 0.25 or b - y > h * 0.25:
            pending.append((x, y, r, b))
            continue
        pad = max(2, min(10, math.ceil(min(r - x, b - y) * 0.13)))
        x0, y0, x1, y1 = (
            max(x - pad, 0),
            max(y - pad, 0),
            min(r + pad, w),
            min(b + pad, h),
        )
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill="white")
        applied.append((x0, y0, x1, y1))
    if not applied:
        raise ValueError("no reliable boxes")
    result.info.clear()
    return result, applied, pending


def prepare(raw, reader, *, wall=None, margin=75, all_text=False):
    img = source_image(raw)
    size = img.size
    crop = (0, 0, *size)
    if wall is not None:
        if wall.get("source_sha256") != digest(raw):
            raise ValueError("wrong wall result")
        crop = crop_box(wall["result"], size, margin)
        img = img.crop(crop)
    boxes = detect(img, reader, all_text=all_text)
    masked, applied, pending = paint(img, boxes)
    skipped = len(pending)
    out = jpeg(masked, 4096, 94, 10 * 1024 * 1024)
    preview = image(out)
    residual = detect(preview, reader)
    for x, y, r, b in residual:
        pending.append(
            (
                x * img.width // preview.width,
                y * img.height // preview.height,
                math.ceil(r * img.width / preview.width),
                math.ceil(b * img.height / preview.height),
            )
        )

    def offset(rects):
        return [
            [x + crop[0], y + crop[1], r + crop[0], b + crop[1]] for x, y, r, b in rects
        ]

    edits = {
        "source_sha256": digest(raw),
        "size": size,
        "crop": crop,
        "masks": offset(applied),
        "pending": offset(pending),
    }
    return (
        out,
        edits,
        {
            "detected_boxes": len(boxes),
            "oversized": skipped,
            "residual_boxes": len(residual),
            "review_required": True,
        },
    )


def write_draft(directory, raw, reader, **options):
    data, edits, report = prepare(raw, reader, **options)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / (digest(raw) + ".draft.jpg")
    if path.exists():
        raise FileExistsError()
    with path.with_suffix(".json").open("x", encoding="utf-8") as sidecar:
        json.dump(edits, sidecar)
    with path.open("xb") as f:
        f.write(data)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--image", type=Path, help="one local JPEG")
    inputs.add_argument(
        "--address", type=Path, help="same local address JSON as review.py"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--windows-ocr", type=Path)
    parser.add_argument(
        "--walls", type=Path, help="directory of SHA-bound results from local_walls.py"
    )
    parser.add_argument("--margin", type=int, default=75)
    parser.add_argument("--limit", type=int, default=4)
    parser.add_argument("--all-text", action="store_true")
    args = parser.parse_args()
    if args.limit < 1 or args.margin < 0:
        parser.error("invalid limit or margin")
    out = args.output.resolve()
    for var in ("CASE_FOLDER_STORAGE_ROOT", "WORK_FLOORPLANS_APPROVALS"):
        if os.environ.get(var):
            private = Path(os.environ[var]).resolve()
            if out.is_relative_to(
                private if var == "CASE_FOLDER_STORAGE_ROOT" else private.parent
            ):
                parser.error("Use a separate private staging directory")

    def reader(frame):
        return read_words(frame, args.windows_ocr)

    if args.image:
        from work import read_file

        rows = [None]
    else:
        from work import Address, parameters, query, source, matches, approvals

        params = parameters(Address.model_validate_json(args.address.read_bytes()))
        if not params:
            raise ValueError("address missing")
        approved = approvals()
        rows = [row for row in query(params) if row["file_id"] and matches(row, params)]
    seen = set()
    errors = 0
    for row in rows:
        try:
            if row is None:
                raw = read_file(args.image.parent, args.image.name)
            else:
                _, raw = source(row)
                prior = approved.get(row["file_id"])
                if (
                    prior
                    and prior.case_id == row["case_id"]
                    and prior.source == digest(raw)
                ):
                    continue
            sha = digest(raw)
            if sha in seen or (out / (sha + ".draft.jpg")).exists():
                continue
            if len(seen) >= args.limit:
                break
            seen.add(sha)
            wall = None
            if args.walls:
                wall = json.loads((args.walls / (sha + ".json")).read_bytes())
                if not isinstance(wall, dict):
                    raise ValueError("missing bounds")
            stats = write_draft(
                out, raw, reader, wall=wall, margin=args.margin, all_text=args.all_text
            )
            print(json.dumps({"index": len(seen), **stats}), flush=True)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            Image.DecompressionBombError,
            subprocess.SubprocessError,
        ) as exc:
            errors += 1
            print(
                json.dumps({"skipped": True, "reason": type(exc).__name__}), flush=True
            )
    print(json.dumps({"unique_attempts": len(seen), "errors": errors}))
    if errors:
        raise SystemExit(2)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
