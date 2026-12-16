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
EVENTS = """
SELECT d.case_event_id AS event,c.id AS case_id,c.job_no,c.smb_folder_path AS folder
FROM portfolio_automation_deliveries d
JOIN cases c ON c.id=d.case_id
JOIN services s ON s.id=d.service_id AND s.case_id=c.id
WHERE d.case_event_id > {baseline}
  AND c.deleted_at IS NULL AND c.status <> 'canceled' AND c.smb_folder_path IS NOT NULL
  AND s.deleted_at IS NULL AND s.status='done' AND s.service_type='permit'
  AND NOT EXISTS (SELECT 1 FROM cases other WHERE other.id<>c.id AND other.deleted_at IS NULL
    AND other.smb_folder_path IS NOT NULL AND trim(other.smb_folder_path)<>''
    AND (starts_with(lower(normalize(c.smb_folder_path,NFC))||chr(92),lower(normalize(other.smb_folder_path,NFC))||chr(92))
      OR starts_with(lower(normalize(other.smb_folder_path,NFC))||chr(92),lower(normalize(c.smb_folder_path,NFC))||chr(92))))
ORDER BY d.case_event_id DESC
"""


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


def catch_up(events, state, now, operation=sync):
    # Retry late exports even after a successful scan. Failure of one case does not
    # acknowledge the other events, or consume the website's outbox.
    delays = [900, 3600, 86400, 604800]
    attempted = 0
    for event in events:
        key = str(event["event"])
        record = state.get(key, {"pass": 0, "next": 0})
        if record["next"] > now or record["pass"] > len(delays):
            continue
        if attempted >= 5:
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
    return attempted


def intake(folder):
    marker = folder / "events.json"
    state = read(marker)
    events = rows(EVENTS.format(baseline=int(state["baseline"])))
    if os.environ.get("WORK_SYNC_COMMAND") and not (
        (folder / "indexing").exists()
        and time.time() - (folder / "indexing").stat().st_mtime < 86400
    ):
        catch_up(events, state["events"], time.time())
        atomic(marker, state)
    return {e["case_id"] for e in events}, {
        "events": len(events),
        "sync_errors": sum("error" in v for v in state["events"].values()),
    }


def run_cycle(folder, handler, pool, *, state=None):
    state = state or folder
    new_cases, counts = intake(state)

    def publish(stats):
        atomic(
            state / "status.json",
            {**stats, **counts, "at": int(time.time()), "mode": "as_built"},
        )

    def started(stats):
        publish({**stats, "started_at": int(time.time())})

    bulk = (state / "backlog").is_file()
    future = pool.submit(
        cycle,
        rows(COMPLETED),
        folder,
        handler,
        bulk=bulk,
        limit=6 if bulk else 1,
        new_cases=new_cases,
        on_start=started,
    )
    # One model job at a time. Keep polling the existing outbox independently
    # while a large drawing runs, without starting another inference on error.
    while not wait([future], timeout=120).done:
        try:
            _, counts = intake(state)
            status = read(state / "status.json")
            if status.get("processing"):
                publish(status)
        except Exception as exc:
            print(type(exc).__name__, flush=True)
    stats = future.result()
    publish(stats)
    return stats


def wait_for_request(folder, *, seconds=120):
    # Local hint checks do not open a DB connection or touch the file share.
    for _ in range(seconds):
        if requested_files(folder):
            return
        time.sleep(1)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--once", action="store_true")
    cli.add_argument("--check", action="store_true")
    args = cli.parse_args()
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
    with ThreadPoolExecutor(max_workers=1) as pool:
        while True:
            try:
                stats = run_cycle(folder, handler, pool, state=state)
                if args.once:
                    print(json.dumps(stats))
                    return
                if stats["queued"]:
                    time.sleep(1)
                else:
                    wait_for_request(folder)
            except Exception as exc:
                if args.once:
                    raise
                print(type(exc).__name__, flush=True)
                time.sleep(120)


if __name__ == "__main__":
    main()
