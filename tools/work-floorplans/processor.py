"""Serial, resumable Work-side inference. Reconcile by file version, publish geometry only."""

import json
import os
import tempfile
import time
from uuid import UUID

from layout import VERSION, geometry, render
from local_walls import infer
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


class LayoutHeld(ValueError):
    """The current model rejected these bytes. Retry on file or model change."""


def make_layout(row, folder, handler):
    _, raw = source(row)
    key = digest(raw)
    target = folder / (key + ".json")
    cached = read(target)
    changed = cached.get("version") != VERSION or cached.get("source_sha256") != key
    if not changed and cached.get("held"):
        raise LayoutHeld()
    model = handler() if changed else None
    try:
        if changed:
            cached = {"version": VERSION, **infer(model, raw)}
        data = geometry(cached["result"])
        render(data)
    except ValueError:
        # A failed quality check must not consume another inference per duplicate.
        # Model startup, mount and I/O failures remain retryable.
        atomic(target, {"version": VERSION, "source_sha256": key, "held": True})
        raise LayoutHeld() from None
    if changed:
        atomic(target, cached)
    return {"sha": key, "case": str(row["case_id"]), "version": version(row)}


def cycle(rows, folder, handler, *, bulk=False, new_cases=(), limit=1, now=time.time):
    folder.mkdir(exist_ok=True, mode=0o700, parents=True)
    index = folder / "ready.json"
    errors = folder / "deferred.json"
    active = {str(UUID(str(r["file_id"]))): r for r in rows}
    priority_dir = folder / "priority"
    priority_keys = (
        {item.name for item in priority_dir.iterdir()}
        if priority_dir.is_dir()
        else set()
    )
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
        if (
            key in ready
            or failure.get("reason") == "LayoutHeld"
            or failure.get("until", 0) > now()
        ):
            continue
        priority = key in priority_keys
        fresh = str(row["case_id"]) in new_cases
        if not (priority or fresh or bulk):
            continue
        jobs.append((0 if priority else 1 if fresh else 2, key))
    # Offer more addresses a first candidate before filling in variations.
    served = {v["case"] for v in ready.values()}
    jobs.sort(key=lambda t: (t[0], str(active[t[1]]["case_id"]) in served))
    # Publish removals before slow inference; never expose a partial manifest.
    atomic(index, ready)
    for _, key in jobs[:limit]:
        row = active[key]
        try:
            ready[key] = make_layout(row, folder, handler)
            atomic(index, ready)
            delayed.pop(key, None)
            (folder / "priority" / key).unlink(missing_ok=True)
            counts["processed"] += 1
        except Exception as exc:
            delayed[key] = {
                "until": now() + (86400 if isinstance(exc, ValueError) else 1800),
                "version": version(row),
                "reason": type(exc).__name__,
            }
            counts["held"] += 1
    atomic(errors, delayed)
    return {
        **counts,
        "queued": max(0, len(jobs) - limit),
        "available": len(ready),
        "unique": len({v["sha"] for v in ready.values()}),
        "deferred": len(delayed),
    }


def offline_model(path):
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_PROGRESS_BARS="1",
        TOKENIZERS_PARALLELISM="false",
    )
    import torch
    from handler import EndpointHandler

    torch.set_num_threads(int(os.getenv("WORK_THREADS", "1")))
    return EndpointHandler(str(path.resolve()))
