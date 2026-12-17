"""Serial, resumable redaction of Work as-built drawings on the private host."""

import json
import os
import tempfile
import time
from collections import Counter
from uuid import UUID

from asbuilt import VERSION, prepare_original
from work import digest, source


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(json.dumps(data, default=str, separators=(",", ":")).encode())
    os.replace(tmp.name, path)


def read(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


def version(row):
    # The selector independently re-hashes the source even for an unchanged index.
    return digest(
        json.dumps(
            [
                str(row[k])
                for k in (
                    "case_id",
                    "file_id",
                    "local_path",
                    "size_bytes",
                    "filesystem_modified_at",
                )
            ]
            + [VERSION]
        ).encode()
    )


_HOLD_GROUPS = {
    "insufficient evidence": "confidence",
    "pixel budget": "bounds",
    "unsupported sheet": "quality",
    "invalid structure": "quality",
    "overlapping linework": "quality",
    "unusual bounds": "bounds",
    "incomplete segmentation": "quality",
    "title block": "privacy",
    "residual text": "privacy",
    "oversized mask": "privacy",
    "unverified sheet": "privacy",
    "bad mask": "privacy",
    "oversize": "bounds",
}


class DrawingHeld(ValueError):
    """The sheet needs review or a new source/version before it can be offered."""

    def __init__(self, group=None):
        self.group = group if group in _HOLD_GROUPS.values() else "other"
        super().__init__(self.group)


def deferred_stats(delayed):
    # Never copy images, paths, exception messages or file IDs into progress.
    groups = Counter()
    for v in delayed.values():
        if v.get("reason") == "DrawingHeld":
            group = v.get("group")
            groups[group if group in _HOLD_GROUPS.values() else "other"] += 1
        else:
            groups["retry"] += 1
    return {"deferred": len(delayed), "deferred_groups": dict(groups)}


def prepare_drawing(row, folder, handler):
    kind, raw = source(row)
    if kind != "as_built":
        raise DrawingHeld()
    key = digest(raw)
    target = folder / (key + ".json")
    cached = read(target)
    changed = cached.get("version") != VERSION or cached.get("source_sha256") != key
    if not changed and cached.get("held"):
        raise DrawingHeld(cached.get("group"))
    if changed:
        model = handler()
        try:
            recipe = prepare_original(model, raw)
        except ValueError as exc:
            held = DrawingHeld(_HOLD_GROUPS.get(str(exc)))
            atomic(
                target,
                {
                    "version": VERSION,
                    "source_sha256": key,
                    "held": True,
                    "group": held.group,
                },
            )
            raise held from None
        cached = {"version": VERSION, "source_sha256": key, **recipe}
        atomic(target, cached)
    return {
        "sha": key,
        "case": str(row["case_id"]),
        "version": version(row),
        "policy": VERSION,
        "output": cached["output"],
        "preview": cached["preview"],
    }


def requested_files(folder):
    """Local wake-up hints. The live SQL result remains the only allowlist."""
    path = folder / "priority"
    if not path.is_dir():
        return set()
    names = set()
    for item in path.iterdir():
        try:
            name = str(UUID(item.name))
        except ValueError:
            continue
        if name == item.name and item.is_file() and not item.is_symlink():
            names.add(name)
    return names


def can_prepare(failure, now, *, requested):
    """Allow one customer retry of a background I/O failure, never a quality hold."""
    if failure.get("reason") == "DrawingHeld":
        return False
    if failure.get("until", 0) <= now:
        return True
    return (
        requested
        and failure.get("group") == "retry"
        and not failure.get("requested")
        and failure.get("reason") not in (None, "ValueError")
    )


def cycle(
    rows,
    folder,
    handler,
    *,
    bulk=False,
    new_cases=(),
    limit=1,
    now=time.time,
    on_start=None,
    refresh_due=None,
    after_bulk=None,
):
    folder.mkdir(exist_ok=True, mode=0o700, parents=True)
    index = folder / "ready.json"
    errors = folder / "deferred.json"
    active = {str(UUID(str(r["file_id"]))): r for r in rows}
    priority_dir = folder / "priority"
    priority_keys = requested_files(folder)
    for key in priority_keys - active.keys():
        (priority_dir / key).unlink(missing_ok=True)
    ready = {
        k: v
        for k, v in read(index).items()
        if k in active
        and k not in priority_keys
        and v["version"] == version(active[k])
        and (folder / (v["sha"] + ".json")).is_file()
    }
    delayed = {
        k: v
        for k, v in read(errors).items()
        if k in active and v["version"] == version(active[k])
    }
    counts = {"processed": 0, "held": 0}
    jobs = []
    for key, row in active.items():
        failure = delayed.get(key, {})
        if key in ready or not can_prepare(
            failure, now(), requested=key in priority_keys
        ):
            if key in priority_keys:
                (priority_dir / key).unlink(missing_ok=True)
            continue
        priority = key in priority_keys or failure.get("requested", False)
        fresh = str(row["case_id"]) in new_cases
        if not (priority or fresh or bulk):
            continue
        jobs.append((0 if priority else 1 if fresh else 2, key))
    # Offer more addresses a first candidate before filling in variations.
    served = {v["case"] for v in ready.values()}
    jobs.sort(key=lambda t: t[0])
    first, variants = [], []
    for rank, key in jobs:
        case = str(active[key]["case_id"])
        (variants if case in served else first).append((rank, key))
        served.add(case)

    # Keep live requests and new completions first. In the historic backlog,
    # even a second sheet at a searchable address is more useful than a
    # sheet nobody can find yet. Never discard a job or persist the hint.
    def order(job):
        rank, key = job
        missing = rank == 2 and active[key].get("has_locator") is False
        return rank, missing

    jobs = sorted(first + variants, key=order)

    def progress(processing=0):
        return {
            **counts,
            "processing": processing,
            "queued": len(jobs) - counts["processed"] - counts["held"] - processing,
            "available": len(ready),
            "unique": len({v["sha"] for v in ready.values()}),
            **deferred_stats(delayed),
        }

    # Publish removals before slow inference; never expose a partial manifest.
    atomic(index, ready)
    for i, (rank, key) in enumerate(jobs[:limit]):
        # A live request arriving during a large sheet takes the next slot.
        # Refresh eligibility first, including files exported during this batch.
        if i and rank:
            if requested_files(folder) - priority_keys:
                break
            if rank == 2 and refresh_due and refresh_due():
                break
        if on_start is not None:
            # Large sheets can take minutes. Publish counts without file IDs or
            # source paths before entering the model, including the first sheet.
            on_start(progress(processing=1))
        row = active[key]
        was_delayed = key in delayed
        started = time.monotonic()
        try:
            ready[key] = prepare_drawing(row, folder, handler)
        except Exception as exc:
            delayed[key] = {
                "until": now() + (86400 if isinstance(exc, ValueError) else 1800),
                "version": version(row),
                "reason": type(exc).__name__,
                "group": exc.group if isinstance(exc, DrawingHeld) else "retry",
                "requested": rank == 0,
            }
            counts["held"] += 1
        else:
            # Never classify a failed manifest write as a bad source.
            atomic(index, ready)
            delayed.pop(key, None)
            counts["processed"] += 1
        if key in priority_keys or key in delayed or was_delayed:
            atomic(errors, delayed)
        (priority_dir / key).unlink(missing_ok=True)
        # Rest only after a historical sheet is durably accounted for. An
        # interruption returns to the live query before picking another file.
        if rank == 2 and after_bulk and i + 1 < len(jobs):
            if after_bulk(time.monotonic() - started, progress()):
                break
    atomic(errors, delayed)
    return progress()


def offline_model(path):
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_PROGRESS_BARS="1",
        TOKENIZERS_PARALLELISM="false",
    )
    import cv2
    import torch
    import transformers
    from handler import EndpointHandler
    from mask_memory import for_reader

    cv2.setNumThreads(1)
    torch.set_num_threads(int(os.getenv("WORK_THREADS", "1")))
    handler = EndpointHandler(str(path.resolve()))
    handler.processor = for_reader(
        handler.processor,
        device_type=handler.device.type,
        version=transformers.__version__,
    )
    return handler
