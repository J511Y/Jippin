import base64
import json
from io import BytesIO
from uuid import uuid4

from PIL import Image
import pytest

import bridge
import layout
import processor
import watch
import work


def result():
    predictions = []
    for i, cls in enumerate(["wall_nonbearing"] * 8 + ["door"] * 2 + ["window"] * 2):
        x, y = 100 + (i % 4) * 160, 100 + (i // 4) * 220
        predictions.append(
            {
                "class_name": cls,
                "bbox": [x, y, 120, 16],
                "polygon": [x, y, x + 120, y, x + 120, y + 16, x, y + 16],
                "score": 0.94,
                "display_label": "PRIVATE",
            }
        )
    return {
        "image": {"width": 1000, "height": 900},
        "predictions": predictions,
        "model": "PRIVATE",
    }


def test_schematic_contains_only_geometry():
    data = layout.geometry(result())
    assert "PRIVATE" not in json.dumps(data)
    assert data["predictions"][0]["polygon"][:2] == [75, 75]
    assert layout.render(data).getpixel((80, 80)) != (255, 255, 255)
    for kind in ("window", "door", "wall_nonbearing"):
        bad = result()
        bad["predictions"] = [p for p in bad["predictions"] if p["class_name"] != kind]
        with pytest.raises(ValueError):
            layout.geometry(bad)


def test_duplicate_auto_layout_recheck_and_withdrawal(tmp_path, monkeypatch):
    folder = tmp_path / "cache"
    approvals = tmp_path / "approvals.json"
    approvals.write_text("{}")
    monkeypatch.setenv("WORK_FLOORPLANS_APPROVALS", str(approvals))
    monkeypatch.setenv("WORK_LAYOUT_CACHE", str(folder))
    raw = b"PRIVATE ORIGINAL"
    calls = []

    def infer(model, data):
        calls.append(True)
        return {"source_sha256": work.digest(data), "result": result()}

    monkeypatch.setattr(processor, "infer", infer)
    for module in (processor, bridge):
        monkeypatch.setattr(module, "source", lambda r: ("before", raw))
    rows = [
        {
            "case_id": uuid4(),
            "file_id": uuid4(),
            "local_path": "private",
            "size_bytes": len(raw),
            "filesystem_modified_at": "a",
            "road1": None,
            "road_addr": "서울 강서구 가상로 1",
            "jibun_addr": None,
        }
        for _ in range(2)
    ]
    monkeypatch.setattr(bridge, "query", lambda p: rows)
    a = work.Address(road_address=rows[0]["road_addr"])
    assert processor.cycle(rows, folder, lambda: None)["available"] == 0
    assert bridge.search(a)["status"] == "unverified"
    assert processor.cycle(rows, folder, lambda: None)["available"] == 1
    assert processor.cycle(rows, folder, lambda: None, bulk=True)["available"] == 2
    assert len(calls) == 1
    candidates = bridge.search(a)["candidates"]
    assert len(candidates) == 1 and candidates[0]["kind"] == "layout"
    sel = work.Selection(**a.model_dump(), sha256=candidates[0]["sha256"])
    body = bridge.select(sel).body
    assert b"PRIVATE" not in body and work.digest(body) == sel.sha256
    packet = json.loads(body)
    assert packet["geometry"] == layout.geometry(result())
    assert (
        Image.open(BytesIO(base64.b64decode(packet["jpeg"]))).size
        == layout.render(packet["geometry"]).size
    )
    raw = b"CHANGED"
    assert bridge.select(sel).status_code == 409
    raw = b"PRIVATE ORIGINAL"
    (tmp_path / "blocked").mkdir()
    for row in rows:
        (tmp_path / "blocked" / str(row["file_id"])).touch()
    assert bridge.select(sel).status_code == 409
    assert processor.cycle([], folder, lambda: None)["available"] == 0


def test_event_replay_late_export_and_failure_isolation():
    events = [{"event": 1}, {"event": 2}]
    state = {}
    calls = []

    def operation(e):
        calls.append(e["event"])
        if e["event"] == 1:
            raise OSError("private")

    assert watch.catch_up(events, state, 0, operation) == 2
    assert watch.catch_up(events, state, 1, operation) == 0
    assert watch.catch_up(events, state, 901, operation) == 2
    assert calls == [1, 2, 1, 2] and "private" not in json.dumps(state)
    assert state["2"]["pass"] == 2
    assert state["1"]["pass"] == 0


def test_mount_paths_use_stdin_only_and_reject_traversal(monkeypatch):
    import mounted

    calls = []

    def handle(payload):
        calls.append(payload)
        return b"data"

    monkeypatch.setattr(mounted, "_request", handle)
    for path in ("", "/abs", "a/b/../c", "a\\b/c", "a\x00b/c", "a:b/c", "a//b"):
        with pytest.raises(ValueError):
            mounted.mounted_bytes(path)
    assert not calls
    name = "2020/PRIVATE/준공도면.jpg"
    assert mounted.mounted_bytes(name) == b"data"
    assert json.loads(calls[0]) == name.split("/")
    monkeypatch.setattr(mounted, "_request", lambda p: b"")
    with pytest.raises(OSError):
        mounted.mounted_bytes(name)


def test_connector_health_is_aggregate_only(monkeypatch, tmp_path):
    import connector

    path = tmp_path / "health.json"
    monkeypatch.setenv("WORK_CONNECTOR_HEALTH", str(path))
    for ok in (True, False):
        connector.heartbeat(ok)
        record = json.loads(path.read_bytes())
        assert record["ok"] is ok and set(record) == {"ok", "at"}
        assert record["at"] > 0


def test_worker_spreads_coverage_and_avoids_repeating_held_inference(
    tmp_path, monkeypatch
):
    from collections import Counter

    first = uuid4()
    rows = [
        {
            "case_id": case,
            "file_id": uuid4(),
            "size_bytes": 4,
            "local_path": "fake",
            "filesystem_modified_at": 1,
            "data": data,
        }
        for case, data in [
            (first, b"good"),
            (first, b"same"),
            (uuid4(), b"hold"),
            (uuid4(), b"hold"),
        ]
    ]
    calls = Counter()

    def infer(model, data):
        calls[data] += 1
        if data == b"hold":
            raise ValueError("insufficient evidence")
        return {"source_sha256": work.digest(data), "result": result()}

    monkeypatch.setattr(processor, "infer", infer)
    monkeypatch.setattr(processor, "source", lambda r: ("before", r["data"]))

    def step(t):
        return processor.cycle(rows, tmp_path, lambda: None, now=lambda: t, bulk=True)

    assert step(0)["available"] == 1
    assert step(1)["held"] == 1
    duplicate = step(2)
    assert duplicate["held"] == 1
    assert duplicate["deferred_groups"] == {"confidence": 2}
    assert step(3)["available"] == 2
    assert step(100000)["held"] == 0
    assert calls[b"hold"] == 1
    assert layout.load_layout(tmp_path, b"hold") is None
    rows[2].update(data=b"next", filesystem_modified_at=2)
    assert step(100001)["available"] == 3
    assert calls[b"next"] == 1


def test_worker_displays_active_job_and_refreshes_intake_midway(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    case = uuid4()
    rows = [
        {
            "case_id": case,
            "file_id": uuid4(),
            "size_bytes": 4,
            "local_path": "never-report-this",
            "filesystem_modified_at": 1,
        }
        for _ in range(2)
    ]
    started, finish = Event(), Event()
    calls = []

    def intake(folder):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("intake retry")
        if len(calls) >= 3:
            current = processor.read(folder / "status.json")
            assert current["processing"] == 1
            assert current["queued"] == 1
            assert current["available"] == 0
            assert current["started_at"] <= current["at"]
            assert str(case) not in str(current)
            assert "never-report-this" not in str(current)
            finish.set()
        return {str(case)}, {"events": len(calls), "sync_errors": 0}

    def infer(row, folder, handler):
        started.set()
        assert finish.wait(5)
        return {"case": str(case), "sha": "x", "version": processor.version(row)}

    def wait(tasks, timeout):
        assert timeout == 120
        assert started.wait(5)
        if finish.is_set():
            tasks[0].result(timeout=5)
        from concurrent.futures import wait as wait_real

        return wait_real(tasks, timeout=0)

    monkeypatch.setattr(watch, "wait", wait)
    monkeypatch.setattr(watch, "intake", intake)
    monkeypatch.setattr(watch, "rows", lambda _: rows)
    monkeypatch.setattr(processor, "make_layout", infer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        stats = watch.run_cycle(tmp_path, lambda: None, pool)
    assert len(calls) == 3
    assert stats["processing"] == 0 and stats["queued"] == 1 and stats["available"] == 1
    summary = processor.read(tmp_path / "status.json")
    assert summary["events"] == 3 and "started_at" not in summary


def test_intake_defers_sync_during_backfill_and_resumes_after(tmp_path, monkeypatch):
    marker = tmp_path / "events.json"
    processor.atomic(marker, {"baseline": 123, "events": {}})
    flag = tmp_path / "indexing"
    flag.touch()
    seen = []
    monkeypatch.setenv("WORK_SYNC_COMMAND", "internal")
    monkeypatch.setattr(watch, "rows", lambda sql: [{"case_id": "case", "event": 124}])
    monkeypatch.setattr(
        watch, "catch_up", lambda events, state, now: seen.append(len(events))
    )
    assert watch.intake(tmp_path) == ({"case"}, {"events": 1, "sync_errors": 0})
    assert not seen
    flag.unlink()
    watch.intake(tmp_path)
    assert seen == [1]


def test_progress_never_exposes_source_or_raw_errors():
    counts = processor.deferred_stats(
        {
            "folder/file": {"reason": "LayoutHeld", "group": "private reason"},
            "file": {"reason": "OSError", "group": "private path"},
            "older": {"reason": "LayoutHeld"},
        }
    )
    assert counts == {"deferred": 3, "deferred_groups": {"other": 2, "retry": 1}}


def merged_tile(x=110):
    raw = result()
    raw["predictions"][0]["score"] = 0.97
    raw["predictions"].append(
        {
            "class_name": "wall_other",
            "bbox": [x, 104, 4, 4],
            "polygon": [x, 104, x + 3, 104, x + 3, 107, x, 107],
            "score": 0.65,
            "touches_tile_border": True,
        }
    )
    return raw


def test_redundant_seam_keeps_original_uncertainty_and_identical_pixels():
    raw = merged_tile()
    accepted = layout.geometry(raw)
    assert len(accepted["predictions"]) == len(raw["predictions"])
    other = accepted["predictions"][-1]
    assert other["requires_hitl"] and other["class_name"] == "wall_other"
    assert other["score"] == 0.65
    assert (
        layout.render(accepted).tobytes()
        == layout.render(layout.geometry(result())).tobytes()
    )


@pytest.mark.parametrize(
    "case",
    [
        "one_pixel",
        "window",
        "weak",
        "classified",
        "larger",
        "second",
        "interior",
        "strong",
        "few_walls",
        "bad_polygon",
    ],
)
def test_redundant_seam_cannot_hide_evidence_or_add_ink(case):
    raw = merged_tile(218 if case == "one_pixel" else 110)
    rows = raw["predictions"]
    seam = rows[-1]
    if case == "window":
        rows.append({**rows[0], "class_name": "window"})
    if case == "weak":
        rows[0]["score"] = 0.94
    if case == "classified":
        seam["class_name"] = "wall_nonbearing"
    if case == "larger":
        seam["bbox"][2] = 5
    if case == "second":
        rows.append(dict(seam))
    if case == "interior":
        seam["touches_tile_border"] = False
    if case == "strong":
        seam["score"] = 0.80
    if case == "few_walls":
        del rows[1]
    if case == "bad_polygon":
        seam["polygon"][0] -= 1
    with pytest.raises(ValueError):
        layout.geometry(raw)


def test_reconsider_previous_policy_hold_once_per_hash(tmp_path, monkeypatch):
    key = work.digest(b"same")
    rows = [
        {
            "case_id": uuid4(),
            "file_id": uuid4(),
            "local_path": "private",
            "size_bytes": 4,
            "filesystem_modified_at": 1,
        }
        for _ in range(2)
    ]
    processor.atomic(
        tmp_path / (key + ".json"),
        {
            "version": layout.VERSION,
            "source_sha256": key,
            "held": True,
        },
    )
    processor.atomic(
        tmp_path / "deferred.json",
        {
            str(r["file_id"]): {
                "reason": "LayoutHeld",
                "version": processor.version(r),
                "until": 9999999999,
            }
            for r in rows
        },
    )
    calls = []

    def inference(model, data):
        calls.append(data)
        return {"source_sha256": key, "result": merged_tile()}

    monkeypatch.setattr(processor, "source", lambda r: ("before", b"same"))
    monkeypatch.setattr(processor, "infer", inference)
    stats = processor.cycle(rows, tmp_path, lambda: None, bulk=True, limit=2)
    assert stats["deferred"] == 0 and stats["available"] == 2 and stats["unique"] == 1
    assert calls == [b"same"]
    assert layout.load_layout(tmp_path, b"same") is not None
