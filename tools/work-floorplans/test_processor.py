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
