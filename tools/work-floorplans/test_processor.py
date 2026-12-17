import json
from io import BytesIO
from uuid import uuid4

from PIL import Image
import pytest

import bridge
import processor
import watch
import work


@pytest.mark.parametrize(
    "filename,fmt",
    [
        ("준공도면.JPG", "JPEG"),
        ("준공도면.jpeg", "JPEG"),
        ("준공도면.png", "PNG"),
    ],
)
def test_real_pixel_redaction_revalidation_and_withdrawal(
    tmp_path, monkeypatch, filename, fmt
):
    import asbuilt
    from PIL import ImageDraw

    folder = tmp_path / "cache"
    approvals = tmp_path / "approvals.json"
    approvals.write_text("{}")
    monkeypatch.setenv("WORK_FLOORPLANS_APPROVALS", str(approvals))
    monkeypatch.setenv("WORK_AS_BUILT_CACHE", str(folder))
    img = Image.new("RGB", (700, 600), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((120, 100, 590, 510), outline=(25, 50, 81), width=9)
    draw.rectangle((200, 120, 220, 140), fill="black")
    fp = BytesIO()
    exif = Image.Exif()
    exif[270] = "PRIVATE"
    img.save(fp, fmt, exif=exif)
    raw = fp.getvalue()
    calls = []

    def prepare(model, data):
        calls.append(True)
        masks = [[195, 115, 225, 145]]
        body = asbuilt.encode(work.source_image(data), masks)
        return {
            "crop": [0, 0, 700, 600],
            "masks": masks,
            "output": work.digest(body),
            "preview": work.digest(asbuilt.preview_bytes(body)),
        }

    monkeypatch.setattr(processor, "prepare_original", prepare)
    for module in (processor, bridge):
        monkeypatch.setattr(module, "source", lambda r: ("as_built", raw))
    rows = [
        {
            "case_id": uuid4(),
            "file_id": uuid4(),
            "local_path": "private/" + filename,
            "size_bytes": len(raw),
            "filesystem_modified_at": "a",
            "road1": None,
            "road_addr": "서울 강서구 가상로 1",
            "jibun_addr": None,
            "dong": "101",
            "ho": "1302",
            "usable": True,
        }
        for _ in range(2)
    ]
    monkeypatch.setattr(bridge, "query", lambda p: rows)
    a = work.Address(
        road_address=rows[0]["road_addr"], building_dong="101동", unit_line="02"
    )
    assert processor.cycle(rows, folder, lambda: None)["available"] == 0
    assert bridge.search(a)["status"] == "preparing"
    assert processor.cycle(rows, folder, lambda: None)["available"] == 1
    assert processor.cycle(rows, folder, lambda: None, bulk=True)["available"] == 2
    assert len(calls) == 1
    candidates = bridge.search(a)["candidates"]
    assert len(candidates) == 1 and candidates[0]["kind"] == "as_built"
    sel = work.Selection(**a.model_dump(), sha256=candidates[0]["sha256"])
    body = bridge.select(sel).body
    assert b"PRIVATE" not in body and work.digest(body) == sel.sha256
    assert work.image(body).getpixel((215, 130))[0] > 250
    assert work.image(body).getpixel((123, 300))[0] < 50
    assert body.startswith(b"\xff\xd8")
    assert work.source_image(raw).getpixel((215, 130))[0] < 10
    raw = b"CHANGED"
    assert bridge.select(sel).status_code == 409
    raw = fp.getvalue()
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


def _mounted_reader(listings, opens):
    # Exercise the actual isolated reader without depending on Docker or the
    # filesystem's Unicode normalization behavior on this test machine.
    from types import SimpleNamespace
    from unittest.mock import Mock

    import mounted

    namespace = {}
    exec(mounted.READ.split("def read(parts):", 1)[0], namespace)
    fs = SimpleNamespace(
        O_NOFOLLOW=8, open=Mock(side_effect=opens), listdir=Mock(side_effect=listings)
    )
    namespace["os"] = fs
    return namespace["exact"], fs


def test_mount_retry_keeps_exact_spelling_and_no_follow():
    import unicodedata
    from unittest.mock import call

    name = "준공 자료"
    listed = unicodedata.normalize("NFD", name)
    read, fs = _mounted_reader(
        [[listed, "other"], [listed]],
        [FileNotFoundError(), FileNotFoundError(), 77],
    )
    assert read(51, name, 2) == 77
    assert fs.open.call_args_list == [
        call(name, 10, dir_fd=51),
        call(listed, 10, dir_fd=51),
        call(listed, 10, dir_fd=51),
    ]
    assert fs.listdir.call_args_list == [call(51), call(51)]


@pytest.mark.parametrize(
    "change", ["gone", "ambiguous", "moved", "case", "still_absent"]
)
def test_mount_never_follows_uncertain_matches(change):
    import unicodedata

    name = "A준공도면.jpg"
    listed = unicodedata.normalize("NFD", name)
    first = [listed]
    second = [listed]
    if change == "gone":
        second = []
    if change == "ambiguous":
        second = [listed, name]
    if change == "moved":
        second = [name]
    if change == "case":
        first = [listed.lower()]
    read, fs = _mounted_reader([first, second], [FileNotFoundError() for _ in range(3)])
    with pytest.raises(FileNotFoundError):
        read(21, name, 1)
    assert fs.open.call_count == {"case": 1, "still_absent": 3}.get(change, 2)


def test_mount_does_not_retry_denied_or_same_spelling():
    for listings, failure in (
        ([["도면"]], FileNotFoundError()),
        ([["도면"]], PermissionError()),
    ):
        read, fs = _mounted_reader(listings, [FileNotFoundError(), failure])
        with pytest.raises(type(failure)):
            read(10, "도면", 2)
        assert fs.listdir.call_count == 1 and fs.open.call_count == 2


def test_connector_health_is_aggregate_only(monkeypatch, tmp_path):
    import connector

    path = tmp_path / "health.json"
    monkeypatch.setenv("WORK_CONNECTOR_HEALTH", str(path))
    for ok in (True, False):
        connector.heartbeat(ok)
        record = json.loads(path.read_bytes())
        assert record["ok"] is ok and set(record) == {"ok", "at"}
        assert record["at"] > 0


def test_connector_warns_on_outage_and_reports_recovery_without_payloads(
    monkeypatch, capsys
):
    from contextlib import nullcontext
    from types import SimpleNamespace

    import connector
    import httpx

    clock = [0]
    health = []
    replies = iter([503] * 32 + [204, 200, 401, 204])

    def post(url, **_):
        code = next(replies, None)
        if code is None:
            raise KeyboardInterrupt
        return httpx.Response(
            code,
            request=httpx.Request(
                "POST", url, headers={"authorization": "private-test"}
            ),
            content=b"response-secret" if code >= 400 else b"",
        )

    def wait(seconds):
        clock[0] += seconds

    monkeypatch.setenv("WORK_FLOORPLANS_TOKEN", "private-test")
    monkeypatch.setenv("JIPPIN_API_ORIGIN", "https://hidden.invalid")
    monkeypatch.delenv("WORK_CONNECTOR_KEY_FILE", raising=False)
    monkeypatch.setattr(connector, "heartbeat", health.append)
    monkeypatch.setattr(connector.time, "sleep", wait)
    monkeypatch.setattr(connector.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        httpx, "Client", lambda **_: nullcontext(SimpleNamespace(post=post))
    )
    with pytest.raises(KeyboardInterrupt):
        connector.main()
    out = capsys.readouterr().out
    assert not any(s in out for s in ("hidden", "private-test", "response-secret"))
    logs = [json.loads(line) for line in out.splitlines()]
    assert [x["failures"] for x in logs] == [1, 31, 32, 1, 1]
    assert [x.get("status") for x in logs] == [503, 503, None, 401, None]
    assert [x.get("stage") for x in logs] == ["poll", "poll", None, "poll", None]
    assert all(x["at"] for x in logs)
    assert all(logs[i]["event"] == "work_connector_recovered" for i in (2, 4))
    assert health == [False] * 32 + [True, True, False, True]


def test_worker_spreads_coverage_and_avoids_repeating_held_redaction(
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
        return {"output": work.digest(data), "preview": work.digest(b"thumbnail")}

    monkeypatch.setattr(processor, "prepare_original", infer)
    monkeypatch.setattr(processor, "source", lambda r: ("as_built", r["data"]))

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
    assert processor.read(tmp_path / (work.digest(b"hold") + ".json"))["held"]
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
    monkeypatch.setattr(processor, "prepare_drawing", infer)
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
    monkeypatch.setattr(watch, "sync", lambda event: seen.append(event["event"]))
    assert watch.intake(tmp_path) == ({"case"}, {"events": 1, "sync_errors": 0})
    assert not seen
    flag.unlink()
    watch.intake(tmp_path)
    assert seen == [124]


def test_progress_never_exposes_source_or_raw_errors():
    counts = processor.deferred_stats(
        {
            "folder/file": {"reason": "DrawingHeld", "group": "private reason"},
            "file": {"reason": "OSError", "group": "private path"},
            "older": {"reason": "DrawingHeld"},
        }
    )
    assert counts == {"deferred": 3, "deferred_groups": {"other": 2, "retry": 1}}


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
            "version": "old-policy",
            "source_sha256": key,
            "held": True,
        },
    )
    processor.atomic(
        tmp_path / "deferred.json",
        {
            str(r["file_id"]): {
                "reason": "DrawingHeld",
                "version": "old-policy",
                "until": 9999999999,
            }
            for r in rows
        },
    )
    calls = []

    def inference(model, data):
        calls.append(data)
        return {"output": work.digest(data), "preview": work.digest(b"thumbnail")}

    monkeypatch.setattr(processor, "source", lambda r: ("as_built", b"same"))
    monkeypatch.setattr(processor, "prepare_original", inference)
    stats = processor.cycle(rows, tmp_path, lambda: None, bulk=True, limit=2)
    assert stats["deferred"] == 0 and stats["available"] == 2 and stats["unique"] == 1
    assert calls == [b"same"]
    assert processor.read(tmp_path / (key + ".json"))["version"] == processor.VERSION


def synthetic_rows(n):
    return [
        {
            "case_id": uuid4(),
            "file_id": uuid4(),
            "local_path": "example/준공도면.png",
            "size_bytes": 4,
            "filesystem_modified_at": 1,
        }
        for _ in range(n)
    ]


def test_address_hint_only_reorders_historic_backlog(tmp_path, monkeypatch):
    rows = synthetic_rows(8)
    for i, row in enumerate(rows):
        row["has_locator"] = i in (1, 2, 4)
    rows[2]["case_id"] = rows[1]["case_id"]  # second located sheet
    rows[3]["case_id"] = rows[0]["case_id"]  # second sheet without an address
    del rows[5]["has_locator"]  # old input with no hint
    fresh = {str(rows[6]["case_id"])}
    bridge.prioritize(tmp_path, str(rows[7]["file_id"]))
    calls = []

    def prepare(row, folder, handler):
        calls.append(rows.index(row))
        raise processor.DrawingHeld("quality")

    monkeypatch.setattr(processor, "prepare_drawing", prepare)
    stats = processor.cycle(rows, tmp_path, None, bulk=True, new_cases=fresh, limit=8)
    # Customer, fresh completion, first located sheets, their variants,
    # then missing addresses. The latter are still processed.
    assert calls == [7, 6, 1, 4, 5, 2, 0, 3]
    assert stats["queued"] == 0 and stats["held"] == 8
    assert "has_locator" not in (tmp_path / "deferred.json").read_text()


def test_filling_address_moves_pending_work_without_invalidating_cache(
    tmp_path, monkeypatch
):
    rows = synthetic_rows(4)
    for row in rows:
        row["has_locator"] = False
    calls = []

    def prepare(row, folder, handler):
        calls.append(rows.index(row))
        key = work.digest(str(row["file_id"]).encode())
        processor.atomic(folder / (key + ".json"), {})
        return {
            "case": str(row["case_id"]),
            "version": processor.version(row),
            "sha": key,
        }

    monkeypatch.setattr(processor, "prepare_drawing", prepare)
    assert processor.cycle(rows, tmp_path, None)["queued"] == 0
    assert calls == []
    assert processor.cycle(rows, tmp_path, None, bulk=True)["available"] == 1
    rows[0]["has_locator"] = rows[3]["has_locator"] = True
    stats = processor.cycle(
        rows, tmp_path, None, bulk=True, limit=4, refresh_due=lambda: True
    )
    assert calls == [0, 3]
    assert stats["available"] == 2 and stats["queued"] == 2
    assert "has_locator" not in (tmp_path / "ready.json").read_text()
    stats = processor.cycle(
        rows, tmp_path, None, bulk=True, limit=4, refresh_due=lambda: True
    )
    assert calls == [0, 3, 1] and stats["queued"] == 1


def test_on_demand_wakes_idle_without_db_queries(tmp_path, monkeypatch):
    waited = []
    first = str(uuid4())

    def tick(s):
        waited.append(s)
        if len(waited) == 2:
            bridge.prioritize(tmp_path, first)

    bridge.prioritize(tmp_path, "not-an-id")
    monkeypatch.setattr(watch.time, "sleep", tick)
    monkeypatch.setattr(watch, "rows", lambda _: pytest.fail("idle DB polling"))
    watch.wait_for_request(tmp_path)
    assert waited == [1, 1]
    assert processor.requested_files(tmp_path) == {first}
    processor.cycle([], tmp_path, lambda: None)
    assert not processor.requested_files(tmp_path)
    watch.wait_for_request(tmp_path, seconds=3)
    assert len(waited) == 5


def test_live_request_preempts_next_bulk_item(tmp_path, monkeypatch):
    rows = synthetic_rows(5)
    called = []

    def prepare(row, folder, handler):
        called.append(row)
        if len(called) == 1:
            bridge.prioritize(folder, str(rows[-1]["file_id"]))
        key = work.digest(str(row["file_id"]).encode())
        processor.atomic(folder / (key + ".json"), {})
        return {
            "case": str(row["case_id"]),
            "version": processor.version(row),
            "sha": key,
        }

    monkeypatch.setattr(processor, "prepare_drawing", prepare)
    started = []
    first = processor.cycle(
        rows, tmp_path, None, bulk=True, limit=5, on_start=started.append
    )
    assert called == [rows[0]]
    assert first["queued"] == 4 and first["processed"] == 1
    next_batch = processor.cycle(rows, tmp_path, None, bulk=True, limit=5)
    assert called == [rows[0], rows[-1], *rows[1:4]]
    assert next_batch["available"] == 5 and next_batch["queued"] == 0
    assert not processor.requested_files(tmp_path)


@pytest.mark.parametrize("permanent", [True, False])
def test_retry_priority_without_spinning(tmp_path, monkeypatch, permanent):
    rows = synthetic_rows(1)
    file_id = str(rows[0]["file_id"])
    calls = []

    def prepare(row, folder, handler):
        calls.append(1)
        if permanent:
            raise processor.DrawingHeld("privacy")
        raise OSError("sample")

    monkeypatch.setattr(processor, "prepare_drawing", prepare)
    bridge.prioritize(tmp_path, file_id)

    def step(t):
        return processor.cycle(rows, tmp_path, None, now=lambda: t)

    assert step(10)["held"] == 1
    assert not processor.requested_files(tmp_path)
    bridge.prioritize(tmp_path, file_id)
    assert step(11)["held"] == 0
    assert not processor.requested_files(tmp_path)
    assert step(1810)["held"] == int(not permanent)
    assert len(calls) == (1 if permanent else 2)
    rows[0]["filesystem_modified_at"] += 1
    bridge.prioritize(tmp_path, file_id)
    assert step(1812)["held"] == 1
    assert not processor.requested_files(tmp_path)


@pytest.mark.parametrize("reason", ["privacy", "unreachable", "invalid"])
def test_lookup_distinguishes_held_files_from_transient_read_errors(
    tmp_path, monkeypatch, reason
):
    approvals = tmp_path / "approvals.json"
    approvals.write_text("{}")
    folder = tmp_path / "cache"
    monkeypatch.setenv("WORK_FLOORPLANS_APPROVALS", str(approvals))
    monkeypatch.setenv("WORK_AS_BUILT_CACHE", str(folder))
    rows = synthetic_rows(2)
    for r in rows:
        r.update(
            road_addr="서울 강서구 가상로 1",
            road1=None,
            jibun_addr=None,
            dong="101",
            ho="502",
            usable=True,
        )
    first, second = (str(r["file_id"]) for r in rows)
    address = work.Address(
        road_address=rows[0]["road_addr"], building_dong="101", unit_line="02"
    )
    monkeypatch.setattr(bridge, "query", lambda params: rows[:1])
    now = bridge.time.time()

    def prepare(*args):
        if reason == "privacy":
            raise processor.DrawingHeld("privacy")
        if reason == "invalid":
            raise ValueError("case boundary")
        raise OSError("temporary")

    monkeypatch.setattr(processor, "prepare_drawing", prepare)

    def step(*, bulk=False):
        return processor.cycle(rows, folder, None, now=lambda: now, bulk=bulk)

    def expect(status):
        assert bridge.search(address) == {"status": status, "candidates": []}

    assert step(bulk=True)["held"] == 1
    if reason == "unreachable":
        expect("preparing")
        assert processor.requested_files(folder) == {first}
        assert step()["held"] == 1
        assert processor.read(folder / "deferred.json")[first]["requested"]
    expect("unverified" if reason == "privacy" else "unavailable")
    assert not processor.requested_files(folder)
    assert step()["held"] == 0
    # A second viable candidate should still be prepared and polled.
    monkeypatch.setattr(bridge, "query", lambda params: rows)
    expect("preparing")
    assert processor.requested_files(folder) == {second}
    assert step()["held"] == 1
    monkeypatch.setattr(bridge, "query", lambda params: rows[:1])
    if reason == "unreachable":
        monkeypatch.setattr(bridge.time, "time", lambda: now + 1801)
        expect("preparing")
        assert processor.requested_files(folder) == {first}
    rows[0]["filesystem_modified_at"] += 1
    expect("preparing")
    assert processor.requested_files(folder) == {first}


def test_six_sheet_backlog_shares_one_snapshot(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    rows = synthetic_rows(7)
    rows[0]["case_id"] = rows[1]["case_id"]
    reads, calls = [], []
    (tmp_path / "backlog").touch()

    def prepare(row, folder, handler):
        calls.append(row)
        raise processor.DrawingHeld("privacy")

    monkeypatch.setattr(watch, "intake", lambda _: (set(), {}))
    monkeypatch.setattr(watch, "rows", lambda q: reads.append(q) or rows)
    monkeypatch.setattr(processor, "prepare_drawing", prepare)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = watch.run_cycle(tmp_path, None, pool)
    assert reads == [watch.COMPLETED]
    assert calls == [rows[0], *rows[2:]]
    assert result["held"] == result["deferred"] == 6
    assert result["queued"] == 1 and result["processing"] == 0


def test_event_sync_does_not_block_a_requested_sheet(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    rows = synthetic_rows(2)
    started, release = Event(), Event()
    intakes = []
    model_calls = []
    bridge.prioritize(tmp_path, str(rows[1]["file_id"]))

    def slow(state):
        intakes.append(state)
        started.set()
        assert release.wait(5)
        return {str(rows[0]["case_id"])}, {"events": 1, "sync_errors": 0}

    def verify(row, folder, handler):
        assert started.wait(1)
        model_calls.append(row)
        raise processor.DrawingHeld("privacy")

    monkeypatch.setattr(watch, "intake", slow)
    monkeypatch.setattr(watch, "rows", lambda q: rows)
    monkeypatch.setattr(processor, "prepare_drawing", verify)
    with ThreadPoolExecutor(max_workers=2) as pool:
        poller = watch.EventPoller(pool, tmp_path)
        try:
            first = watch.run_cycle(tmp_path, None, pool, poller=poller)
            assert first["held"] == 1 and model_calls == [rows[1]]
            assert not poller.ready()
            assert watch.run_cycle(tmp_path, None, pool, poller=poller)["held"] == 0
            assert not poller.pending.done()
        finally:
            release.set()
        poller.pending.result(timeout=3)
        assert poller.ready()
        watch.wait_for_request(tmp_path, poller=poller)
        assert watch.run_cycle(tmp_path, None, pool, poller=poller)["held"] == 1
        assert model_calls == [rows[1], rows[0]]
        assert intakes == [tmp_path]
    status = processor.read(tmp_path / "status.json")
    assert status["events"] == 1 and not status["intake_errors"]


def test_event_poll_failure_recovers_without_overlapping_sync(
    tmp_path, monkeypatch, capsys
):
    from concurrent.futures import Future
    from types import SimpleNamespace

    tasks = []
    clock = [800]
    monkeypatch.setattr(watch.time, "monotonic", lambda: clock[0])

    def submit(fn, state):
        assert fn is watch.intake and state == tmp_path
        job = Future()
        tasks.append(job)
        return job

    processor.atomic(tmp_path / "status.json", {"events": 5, "sync_errors": 1})
    poller = watch.EventPoller(SimpleNamespace(submit=submit), tmp_path)
    assert poller.ready()
    assert poller.refresh(tmp_path)[1]["events"] == 5
    tasks[0].set_exception(OSError("secret raw input"))
    assert poller.refresh(tmp_path)[1] == {
        "events": 5,
        "sync_errors": 1,
        "intake_errors": 1,
    }
    assert capsys.readouterr().out.strip() == "OSError"
    clock[0] += 119
    assert not poller.ready()
    poller.refresh(tmp_path)
    assert len(tasks) == 1
    clock[0] += 1
    assert poller.ready()
    poller.refresh(tmp_path)
    clock[0] += 240
    poller.refresh(tmp_path)
    assert len(tasks) == 2
    tasks[1].set_result(({"current"}, {"events": 6, "sync_errors": 0}))
    assert poller.refresh(tmp_path) == (
        {"current"},
        {"events": 6, "sync_errors": 0, "intake_errors": 0},
    )
    assert len(tasks) == 3


def test_backlog_yields_to_refresh_after_current_item(tmp_path, monkeypatch):
    rows = synthetic_rows(4)
    seen = []

    def prepare(row, folder, handler):
        seen.append(row)
        raise processor.DrawingHeld()

    monkeypatch.setattr(processor, "prepare_drawing", prepare)
    stats = processor.cycle(
        rows, tmp_path, None, bulk=True, limit=4, refresh_due=lambda: True
    )
    assert seen == [rows[0]]
    assert stats["queued"] == 3 and stats["held"] == 1


def test_only_historical_sheets_rest_after_a_durable_result(tmp_path, monkeypatch):
    rows = synthetic_rows(5)
    fresh, live = rows[-2:]
    bridge.prioritize(tmp_path, str(live["file_id"]))
    order, rests = [], []

    def prepare(row, folder, handler):
        order.append(row)
        if row == rows[0]:
            raise processor.DrawingHeld("privacy")
        return {
            "case": str(row["case_id"]),
            "version": processor.version(row),
            "sha": str(row["file_id"]),
        }

    def rest(elapsed, stats):
        assert elapsed >= 0 and stats["processing"] == 0
        assert stats["held"] == 1 and stats["queued"] == len(rows) - len(order)
        assert len(processor.read(tmp_path / "deferred.json")) == 1
        assert len(processor.read(tmp_path / "ready.json")) == stats["available"]
        assert str(rows[0]["file_id"]) not in str(stats)
        rests.append(order[-1])
        return len(rests) == 2

    monkeypatch.setattr(processor, "prepare_drawing", prepare)
    stats = processor.cycle(
        rows,
        tmp_path,
        None,
        bulk=True,
        limit=5,
        new_cases={str(fresh["case_id"])},
        after_bulk=rest,
    )
    assert order == [live, fresh, *rows[:2]]
    assert rests == rows[:2] and stats["queued"] == 1


@pytest.mark.parametrize("wake", ["priority", "intake", "pause", "timeout"])
def test_rest_is_interruptible_without_touching_db(tmp_path, monkeypatch, wake):
    from types import SimpleNamespace

    marker = tmp_path / "backlog"
    marker.touch()
    clock = [0.0]

    def advance(seconds):
        assert 0 < seconds <= 1
        clock[0] += seconds
        if wake == "priority":
            bridge.prioritize(tmp_path, str(uuid4()))
        if wake == "pause":
            marker.unlink()

    monkeypatch.setattr(watch.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(watch.time, "sleep", advance)
    poller = SimpleNamespace(ready=lambda: wake == "intake" and clock[0] >= 1)
    interrupt = watch.wait_for_request(
        tmp_path, seconds=12.5, poller=poller, backlog=marker
    )
    assert interrupt is (wake != "timeout")
    assert clock[0] == (12.5 if wake == "timeout" else 1)


@pytest.mark.parametrize("percent,seconds", [(0, 0), (50, 15), (200, 60)])
def test_rest_tracks_actual_work_without_delaying_last_job(
    tmp_path, monkeypatch, percent, seconds
):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    rows = synthetic_rows(2)
    (tmp_path / "backlog").touch()
    clock = [100.0]
    pauses = []

    def verify(row, folder, handler):
        clock[0] += 30
        raise processor.DrawingHeld("bounds")

    def rest(folder, *, seconds, backlog, **kwargs):
        stats = processor.read(tmp_path / "status.json")
        assert stats["queued"] == 1 and stats["processing"] == 0
        assert stats["held"] == 1 and "started_at" not in stats
        assert 0 <= stats["rest_until"] - stats["at"] <= 60
        assert folder == tmp_path and backlog.is_file()
        pauses.append(seconds)
        return False

    monkeypatch.setattr(processor, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(watch, "intake", lambda _: (set(), {}))
    monkeypatch.setattr(watch, "rows", lambda _: rows)
    monkeypatch.setattr(watch, "wait_for_request", rest)
    monkeypatch.setattr(processor, "prepare_drawing", verify)
    with ThreadPoolExecutor(max_workers=1) as pool:
        stats = watch.run_cycle(tmp_path, None, pool, rest_percent=percent)
    assert pauses == ([seconds] if seconds else [])
    assert stats["held"] == 2 and stats["queued"] == 0
    assert "rest_until" not in processor.read(tmp_path / "status.json")


def test_indexing_started_mid_sync_preserves_checkpoint_and_pauses(
    tmp_path, monkeypatch
):
    marker = tmp_path / "events.json"
    processor.atomic(marker, {"baseline": 2, "events": {"1": {"error": "old"}}})
    flag = tmp_path / "indexing"
    monkeypatch.setenv("WORK_SYNC_COMMAND", "internal")
    monkeypatch.setattr(
        watch, "rows", lambda _: [{"case_id": str(i), "event": i} for i in (4, 3)]
    )
    seen = []

    def attempt(event):
        seen.append(event["event"])
        if len(seen) == 1:
            flag.touch()
        else:
            raise OSError("sensitive")

    monkeypatch.setattr(watch, "sync", attempt)
    _, stats = watch.intake(tmp_path)
    assert stats == {"events": 2, "sync_errors": 0}
    assert seen == [4] and processor.read(marker)["events"]["4"]["pass"] == 1
    assert "3" not in processor.read(marker)["events"]
    watch.intake(tmp_path)
    assert seen == [4]
    flag.unlink()
    _, stats = watch.intake(tmp_path)
    assert stats["sync_errors"] == 1 and seen == [4, 3]
    record = processor.read(marker)["events"]["3"]
    assert record["pass"] == 0 and record["error"] == "OSError"
    assert "sensitive" not in marker.read_text()
    watch.intake(tmp_path)
    assert seen == [4, 3]
