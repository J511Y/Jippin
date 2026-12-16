"""Compare crop margins with COCO labels. Never reads images or emits file names.

python evaluate_bounds.py instances_val.json --predictions <r2a directory>
Omit --predictions to measure the ideal bounds from labels alone.
"""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from plan_bounds import _WALLS, crop_box


def outside(rows, box):
    x0, y0, x1, y1 = box
    return {
        row["class_name"]
        for row in rows
        for x, y, w, h in [row["bbox"]]
        if x < x0 or y < y0 or x + w > x1 or y + h > y1
    }


def evaluate(labels, directory, margins):
    names = {c["id"]: c["name"] for c in labels["categories"]}
    truth = defaultdict(list)
    for a in labels["annotations"]:
        truth[a["image_id"]].append(
            {"class_name": names[a["category_id"]], "bbox": a["bbox"]}
        )
    rejected = Counter()
    results = {
        m: Counter(clipped=0, clipped_walls=0, clipped_doors=0, clipped_windows=0)
        for m in margins
    }
    retained = defaultdict(list)
    n = without_walls = 0
    for item in labels["images"]:
        rows = truth[item["id"]]
        if not any(r["class_name"] in _WALLS for r in rows):
            without_walls += 1
            continue
        width, height = size = (item["width"], item["height"])
        if directory is None:
            data = {"image": {"width": width, "height": height}, "predictions": rows}
        else:
            file = directory / f"devb_{int(item['id'])}" / "scale1.json"
            try:
                data = json.loads(file.read_bytes())
            except FileNotFoundError:
                rejected["missing prediction"] += 1
                continue
            except (OSError, ValueError):
                rejected["unreadable prediction"] += 1
                continue
        try:
            boxes = {m: crop_box(data, size, m) for m in results}
        except ValueError as e:
            rejected[str(e)] += 1
            continue
        n += 1
        for m, box in boxes.items():
            missed = outside(rows, box)
            counts = results[m]
            counts["clipped"] += bool(missed)
            counts["clipped_walls"] += bool(missed & _WALLS)
            counts["clipped_doors"] += "door" in missed
            counts["clipped_windows"] += "window" in missed
            x, y, right, bottom = box
            retained[m].append((right - x) * (bottom - y) / (width * height))
    return {
        "source": "predictions" if directory else "labels",
        "images": len(labels["images"]),
        "excluded_without_wall_label": without_walls,
        "rejected": dict(rejected),
        "evaluated": n,
        "margins_px": {
            m: {
                **counts,
                "median_area_fraction": round(median(retained[m]), 4) if n else None,
            }
            for m, counts in results.items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", type=Path)
    parser.add_argument(
        "--predictions", type=Path, help="Contains devb_<id>/scale1.json"
    )
    parser.add_argument("--margins", type=int, nargs="+", default=[0, 25, 50, 75, 100])
    args = parser.parse_args()
    if min(args.margins) < 0:
        parser.error("margins must be non-negative")
    try:
        report = evaluate(
            json.loads(args.labels.read_bytes()), args.predictions, args.margins
        )
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit("Invalid COCO input") from None
    print(json.dumps(report, indent=2))
    if not report["evaluated"]:
        raise SystemExit(1)
