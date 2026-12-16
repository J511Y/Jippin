"""Serial, resumable Work-side inference. Reconcile by file version, publish geometry only."""

import json
import os
import tempfile
import time
from collections import Counter
from uuid import UUID

from layout import QUALITY_VERSION, VERSION, geometry, render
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


_HOLD_GROUPS = {
    "insufficient evidence": "confidence",
    "invalid structure": "structure",
    "unusual bounds": "bounds",
    "unexpected density": "density",
    "incomplete segmentation": "incomplete",
    "empty segmentation": "incomplete",
    "no walls": "incomplete",
    "oversize": "bounds",
}


class LayoutHeld(ValueError):
    """The current model rejected these bytes. Retry on file, model or quality policy change."""

    def __init__(self, group=None):
        self.group = group if group in _HOLD_GROUPS.values() else "other"
        super().__init__(self.group)


def deferred_stats(delayed):
    # Never copy images, paths, exception messages or file IDs into progress.
    groups = Counter()
    for v in delayed.values():
        if v.get("reason") == "LayoutHeld":
            group = v.get("group")
            groups[group if group in _HOLD_GROUPS.values() else "other"] += 1
        else:
            groups["retry"] += 1
    return {"deferred": len(delayed), "deferred_groups": dict(groups)}


def make_layout(row, folder, handler):
    _, raw = source(row)
    key = digest(raw)
    target = folder / (key + ".json")
    cached = read(target)
    changed = cached.get("version") != VERSION or cached.get("source_sha256") != key
    if not changed and cached.get("held"):
        if cached.get("quality_version") == QUALITY_VERSION:
            raise LayoutHeld(cached.get("group"))
        # Earlier holds contain no geometry. Re-evaluate just once per hash.
        changed = True
    model = handler() if changed else None
    try:
        if changed:
            cached = {"version": VERSION, **infer(model, raw)}
        data = geometry(cached["result"])
        render(data)
    except ValueError as exc:
        # A failed quality check must not consume another inference per duplicate.
        # Model startup, mount and I/O failures remain retryable.
        held = LayoutHeld(_HOLD_GROUPS.get(str(exc)))
        atomic(
            target,
            {
                "version": VERSION,
                "source_sha256": key,
                "held": True,
                "quality_version": QUALITY_VERSION,
                "group": held.group,
            },
        )
        raise held from None
    if changed:
        atomic(target, cached)
    return {"sha": key, "case": str(row["case_id"]), "version": version(row)}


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
):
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
        if k in active
        and v["version"] == version(active[k])
        and (
            v.get("reason") != "LayoutHeld"
            or v.get("quality_version") == QUALITY_VERSION
        )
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
    for i, (_, key) in enumerate(jobs[:limit]):
        if on_start is not None:
            # Large sheets can take minutes. Publish counts without file IDs or
            # source paths before entering the model, including the first sheet.
            on_start(
                {
                    **counts,
                    "processing": 1,
                    "queued": len(jobs) - i - 1,
                    "available": len(ready),
                    "unique": len({v["sha"] for v in ready.values()}),
                    **deferred_stats(delayed),
                }
            )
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
                "quality_version": QUALITY_VERSION,
                "group": exc.group if isinstance(exc, LayoutHeld) else "retry",
            }
            counts["held"] += 1
    atomic(errors, delayed)
    return {
        **counts,
        "processing": 0,
        "queued": max(0, len(jobs) - limit),
        "available": len(ready),
        "unique": len({v["sha"] for v in ready.values()}),
        **deferred_stats(delayed),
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
