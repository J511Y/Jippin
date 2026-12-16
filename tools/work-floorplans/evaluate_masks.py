"""Local detection counts only. Re-OCR measures residual detections, not recall."""

import argparse
import json
import time
from pathlib import Path

from local_walls import samples
from mask_draft import detect, paint, read_words
from plan_bounds import crop_box
from work import digest, image, jpeg


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("--pairs", action="store_true")
    cli.add_argument("--windows-ocr", type=Path)
    cli.add_argument("--walls", type=Path)
    cli.add_argument("--limit", type=int, default=5)
    cli.add_argument("--margin", type=int, default=75)
    args = cli.parse_args()
    seen = set()

    def reader(frame):
        words = read_words(frame, args.windows_ocr)
        counts.append(
            sum(sum(ch.isdecimal() for ch in word["text"]) >= 3 for word in words)
        )
        return words

    for path in samples(args.folder, args.pairs):
        if len(seen) >= args.limit:
            break
        if path.is_symlink() or not 0 < path.stat().st_size <= 32 * 1024**2:
            continue
        raw = path.read_bytes()
        sha = digest(raw)
        if sha in seen:
            continue
        seen.add(sha)
        start = time.perf_counter()
        record = {"sample": len(seen)}
        try:
            img = image(raw)
            if args.walls:
                wall = json.loads((args.walls / (sha + ".json")).read_bytes())
                if wall["source_sha256"] != sha:
                    raise ValueError("wrong source")
                region = crop_box(wall["result"], img.size, args.margin)
                img = img.crop(region)
                record["crop_size"] = img.size
            counts = []
            boxes = detect(img, reader)
            record["boxes"] = len(boxes)
            record["long_numeric_hits"] = sum(counts)
            counts.clear()
            masked, _, skipped = paint(img, boxes)
            record["oversized"] = len(skipped)
            preview = image(jpeg(masked, 4096, 94, 10 * 1024 * 1024))
            record["residual"] = len(detect(preview, reader))
            record["long_numeric_residual"] = sum(counts)
        except Exception as exc:
            record["failed"] = type(exc).__name__
        record["seconds"] = round(time.perf_counter() - start, 2)
        print(json.dumps(record), flush=True)


if __name__ == "__main__":
    main()
