"""Run the existing offline EndpointHandler on a review set, once per exact file.

Set PYTHONPATH to the trusted deployment handler directory. Input images are read
as bytes, never interpreted as URLs. Cache geometry only, away from any approval.
"""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import time
import unicodedata

from PIL import Image, ImageOps

from plan_bounds import crop_box


def samples(folder: Path, pairs: bool):
    if pairs:
        for label in sorted(folder.glob("*.json")):
            row = json.loads(label.read_text("utf-8-sig"))
            name = (
                unicodedata.normalize(
                    "NFC",
                    str(row["paired_image_path"]).replace("\\", "/").split("/")[-1],
                )
                .strip()
                .lower()
            )
            if name in {"준공도면.jpg", "변경전-모형.jpg"}:
                file = str(row["output_image"]).replace("\\", "/").split("/")[-1]
                if file and ":" not in file:
                    yield folder / file
    else:
        yield from sorted(
            p for p in folder.iterdir() if p.suffix.lower() in {".jpg", ".jpeg"}
        )


def infer(handler, raw):
    with Image.open(io.BytesIO(raw), formats=["JPEG"]) as img:
        if img.width * img.height > 24_000_000:
            raise ValueError("oversize")
        oriented = ImageOps.exif_transpose(img).convert("RGB")
    payload = io.BytesIO()
    oriented.save(payload, "PNG")
    result = handler({"inputs": payload.getvalue()})
    crop_box(result, oriented.size)
    return {"source_sha256": hashlib.sha256(raw).hexdigest(), "result": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pairs", action="store_true", help="CAD-pair manifests")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    if args.limit < 1 or not args.model.is_dir():
        parser.error("Provide a local model and a positive limit")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    import torch
    from handler import EndpointHandler

    torch.set_num_threads(3)
    model = EndpointHandler(str(args.model.resolve()))
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    seen = set()
    for path in samples(args.folder, args.pairs):
        if len(seen) >= args.limit:
            break
        start = time.perf_counter()
        try:
            if path.is_symlink() or not 0 < path.stat().st_size <= 32 * 1024**2:
                continue
            raw = path.read_bytes()
            key = hashlib.sha256(raw).hexdigest()
            if key in seen:
                continue
            seen.add(key)
            target = args.output / (key + ".json")
            if target.exists():
                continue
            response = infer(model, raw)
            with target.open("x", encoding="utf-8") as file:
                json.dump(response, file)
            status = "ok"
        except (OSError, ValueError, Image.DecompressionBombError, RuntimeError) as exc:
            status = type(exc).__name__
        print(
            json.dumps(
                {
                    "attempt": len(seen),
                    "status": status,
                    "seconds": round(time.perf_counter() - start, 2),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
