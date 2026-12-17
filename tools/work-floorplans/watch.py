"""Continuous permit intake, independent of portfolio success. One local worker."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, wait
import json
import os
import subprocess
import time
from pathlib import Path

from host_db import rows
from processor import atomic, cycle, offline_model, read, requested_files

COMPLETED = Path(__file__).with_name("completed.sql").read_text("utf8")
BASELINE = (
    "SELECT coalesce(max(case_event_id),0) AS n FROM portfolio_automation_deliveries"
)
EVENTS = Path(__file__).with_name("events.sql").read_text("utf8")


def sync(event):
    # The existing Work file-tab operation is optional, never called from search.
    proc = subprocess.run(
        json.loads(os.environ["WORK_SYNC_COMMAND"]),
        input=json.dumps(event).encode(),
        capture_output=True,
        timeout=150,
        check=True,
    )
    if proc.stdout.strip() != b"ok":
        raise ValueError("unexpected sync result")


def catch_up(events, state, now, operation=sync, *, paused=None, checkpoint=None):
    # Retry late exports even after a successful scan. Failure of one case does not
    # acknowledge the other events, or consume the website's outbox.
    delays = [900, 3600, 86400, 604800]
    attempted = 0
    for event in events:
        key = str(event["event"])
        record = state.get(key, {"pass": 0, "next": 0})
        if record["next"] > now or record["pass"] > len(delays):
            continue
        if attempted >= 5 or (paused and paused()):
            break
        attempted += 1
        try:
            operation(event)
            step = record["pass"]
            state[key] = {
                "pass": step + 1,
                "next": now + (delays[step] if step < len(delays) else 0),
            }
        except Exception as exc:
            state[key] = {**record, "next": now + 900, "error": type(exc).__name__}
        if checkpoint:
            checkpoint()
    return attempted


def indexing(folder):
    try:
        return time.time() - (folder / "indexing").stat().st_mtime < 86400
    except FileNotFoundError:
        return False


def intake(folder):
    marker = folder / "events.json"
    state = read(marker)
    events = rows(EVENTS.format(baseline=int(state["baseline"])))
    if os.environ.get("WORK_SYNC_COMMAND") and not indexing(folder):
        catch_up(
            events,
            state["events"],
            time.time(),
            sync,
            paused=lambda: indexing(folder),
            checkpoint=lambda: atomic(marker, state),
        )
    return {e["case_id"] for e in events}, {
        "events": len(events),
        "sync_errors": sum(
            "error" in state["events"].get(str(e["event"]), {}) for e in events
        ),
    }


class EventPoller:
    """Keep slow Work file sync off the path of on-demand reads.

    Only the main thread drives this poller. At most one task owns events.json,
    and the drawing worker still checks current eligibility on every batch.
    """

    def __init__(self, pool, state):
        self.pool = pool
        self.pending = None
        self.next_poll = 0
        previous = read(state / "status.json")
        self.latest = (
            set(),
            {
                key: previous.get(key, 0)
                for key in ("events", "sync_errors", "intake_errors")
            },
        )

    def ready(self):
        task = self.pending
        if task is not None:
            return task.done()
        return time.monotonic() >= self.next_poll

    def refresh(self, state):
        if self.pending is not None and self.pending.done():
            try:
                cases, counts = self.pending.result()
                self.latest = cases, {**counts, "intake_errors": 0}
            except Exception as exc:
                print(type(exc).__name__, flush=True)
                cases, counts = self.latest
                self.latest = (
                    cases,
                    {**counts, "intake_errors": counts["intake_errors"] + 1},
                )
            self.pending = None
        if self.pending is None and time.monotonic() >= self.next_poll:
            self.pending = self.pool.submit(intake, state)
            self.next_poll = time.monotonic() + 120
        return self.latest


def run_cycle(folder, handler, pool, *, state=None, poller=None, rest_percent=0):
    state = state or folder
    refresh = poller.refresh if poller else intake
    new_cases, counts = refresh(state)

    def publish(stats):
        atomic(
            state / "status.json",
            {**stats, **counts, "at": int(time.time()), "mode": "as_built"},
        )

    def started(stats):
        publish({**stats, "started_at": int(time.time())})

    backlog = state / "backlog"

    def after_bulk(elapsed, stats):
        seconds = min(60, elapsed * rest_percent / 100)
        publish({**stats, "rest_until": int(time.time() + seconds)})
        return wait_for_request(folder, seconds=seconds, poller=poller, backlog=backlog)

    bulk = backlog.is_file()
    future = pool.submit(
        cycle,
        rows(COMPLETED),
        folder,
        handler,
        bulk=bulk,
        limit=6 if bulk else 1,
        new_cases=new_cases,
        on_start=started,
        refresh_due=poller.ready if poller else None,
        after_bulk=after_bulk if rest_percent else None,
    )
    # One model job at a time. Keep polling the existing outbox independently
    # while a large drawing runs, without starting another inference on error.
    while not wait([future], timeout=120).done:
        try:
            _, counts = refresh(state)
            status = read(state / "status.json")
            if status.get("processing"):
                publish(status)
        except Exception as exc:
            print(type(exc).__name__, flush=True)
    stats = future.result()
    publish(stats)
    return stats


def wait_for_request(folder, *, seconds=120, poller=None, backlog=None):
    # Local hint checks do not open a DB connection or touch the file share.
    while True:
        if (
            requested_files(folder)
            or (poller and poller.ready())
            or (backlog is not None and not backlog.is_file())
        ):
            return True
        if seconds <= 0:
            return False
        interval = min(1, seconds)
        time.sleep(interval)
        seconds -= interval


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--once", action="store_true")
    cli.add_argument("--check", action="store_true")
    args = cli.parse_args()
    try:
        rest_percent = int(os.getenv("WORK_BULK_REST_PERCENT", "0"))
    except ValueError:
        rest_percent = -1
    if not 0 <= rest_percent <= 200:
        cli.error("WORK_BULK_REST_PERCENT must be between 0 and 200")
    state = Path(os.environ["WORK_AS_BUILT_STATE"])
    folder = Path(os.environ["WORK_AS_BUILT_CACHE"])
    if folder.resolve() == state.resolve() or not (
        state.is_absolute() and folder.is_absolute()
    ):
        raise ValueError("separate absolute event and redaction directories required")
    model = None

    def handler():
        nonlocal model
        if model is None:
            model = offline_model(Path(os.environ["WORK_MODEL_DIR"]))
        return model

    if args.check:
        baseline = int(rows(BASELINE)[0]["n"])
        print(
            json.dumps(
                {
                    "files": len(rows(COMPLETED)),
                    "baseline": baseline,
                    "pending": len(rows(EVENTS.format(baseline=baseline))),
                }
            )
        )
        return
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = state / "events.json"
    if not marker.exists():
        atomic(marker, {"baseline": rows(BASELINE)[0]["n"], "events": {}})
    with ThreadPoolExecutor(max_workers=2) as pool:
        poller = None if args.once else EventPoller(pool, state)
        while True:
            try:
                stats = run_cycle(
                    folder,
                    handler,
                    pool,
                    state=state,
                    poller=poller,
                    rest_percent=0 if args.once else rest_percent,
                )
                if args.once:
                    print(json.dumps(stats))
                    return
                if stats["queued"]:
                    time.sleep(1)
                else:
                    wait_for_request(folder, poller=poller)
            except Exception as exc:
                if args.once:
                    raise
                print(type(exc).__name__, flush=True)
                time.sleep(120)


if __name__ == "__main__":
    main()
