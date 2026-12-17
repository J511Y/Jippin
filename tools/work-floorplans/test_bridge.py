from __future__ import annotations

import argparse
import base64
import json
from io import BytesIO
from random import Random
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

import bridge
import connector
import duplicate_audit
import review
import work

SEARCH = "/v1/floorplans/search"
SELECT = "/v1/floorplans/select"
ADDRESS = {
    "road_address": "서울 강서구 가상로 12 (가상동)",
    "building_dong": "101동",
    "unit_ho": "402호",
}
TOKEN = "x" * 32


def drawing(x, quality=94, exif=False):
    img = Image.new("RGB", (512, 384), "white")
    pen = ImageDraw.Draw(img)
    pen.rectangle((40, 32, 448, 324), outline="black", width=6)
    pen.line((x, 32, x, 324), fill="black", width=4)
    out = BytesIO()
    metadata = Image.Exif()
    if exif:
        metadata[270] = "SENSITIVE"
    img.save(out, "JPEG", quality=quality, exif=metadata)
    return out.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("WORK_FLOORPLANS_TOKEN", TOKEN)
    monkeypatch.setenv("CASE_FOLDER_ROOT", r"\\host\share")
    monkeypatch.setenv("CASE_FOLDER_STORAGE_ROOT", str(tmp_path))
    path = tmp_path / "approval.json"
    path.write_bytes(b"{}")
    monkeypatch.setenv("WORK_FLOORPLANS_APPROVALS", str(path))
    rows = []
    for module in (bridge, review):
        monkeypatch.setattr(module, "query", lambda _: rows)
    with TestClient(bridge.app, headers={"Authorization": "Bearer " + TOKEN}) as client:
        yield client, rows, tmp_path


def add(env, x=96, quality=94, approve=True, name="준공도면.jpg"):
    _, rows, root = env
    folder = "SECRET" + str(len(rows))
    fp = root / folder / name
    fp.parent.mkdir()
    raw = drawing(117, exif=True)
    fp.write_bytes(raw)
    row = {
        "file_id": uuid4(),
        "case_id": uuid4(),
        "road_addr": "서울특별시 강서구 가상로 12",
        "jibun_addr": None,
        "road1": None,
        "dong": "101",
        "ho": "402",
        "usable": True,
        "smb_folder_path": r"\\host\share" + "\\" + folder,
        "local_path": folder + "/" + name,
        "size_bytes": len(raw),
    }
    rows.append(row)
    if approve:
        target = root / "reviewed.jpg"
        target.write_bytes(drawing(x, quality, exif=True))
        review.review(
            work.Address(**ADDRESS),
            argparse.Namespace(
                command="approve",
                file_id=row["file_id"],
                sha256=work.digest(raw),
                masked=target,
            ),
        )
    return row


def test_explicit_single_building_is_not_a_dong_wildcard(env):
    client, rows, _ = env
    address = {
        "road_address": ADDRESS["road_address"],
        "dong_absent": True,
        "unit_line": "02",
    }

    def status(**change):
        return client.post(SEARCH, json={**address, **change}).json()["status"]

    assert status() == "no_match"
    row = add(env)
    assert status() == "unverified"
    row.update(dong=None, block_conflict=False)
    assert status() == "found"
    assert status(unit_ho="402") == "found"
    assert status(unit_line="03") == "unverified"
    assert status(dong_absent=False) == "needs_address"
    assert status(building_dong="101") == "needs_address"
    assert (
        status(road_address=None, jibun_address="서울 강서구 시험동 23")
        == "needs_address"
    )
    assert client.post(SEARCH, json={**address, "dong_absent": 1}).status_code == 422
    plan = client.post(SEARCH, json=address).json()["candidates"][0]
    chosen = {**address, "sha256": plan["sha256"]}
    assert client.post(SELECT, json=chosen).status_code == 200
    for bad in ("1동", "없음", "동미정", "0", "가동"):
        row["dong"] = bad
        assert status() == "unverified"
    row["dong"] = None
    rows.append({**row, "block_conflict": True, "dong": "201동", "ho": "501"})
    assert status() == "unverified"
    assert client.post(SELECT, json=chosen).status_code == 409


def test_large_reviewed_plan_is_selectable_through_encrypted_relay(env, monkeypatch):
    _, _, root = env
    row = add(env, approve=False)
    target = root / "reviewed.jpg"
    size = (1600, 1280)
    img = Image.frombytes("RGB", size, Random(7).randbytes(1600 * 1280 * 3))
    img.save(target, "JPEG", quality=97)
    masked = target.read_bytes()
    large = work.jpeg(work.image(masked), 4096, 94, 10 * 1024 * 1024)
    assert len(large) > 1_400_000
    review.review(
        work.Address(**ADDRESS),
        argparse.Namespace(
            command="approve",
            file_id=row["file_id"],
            sha256=work.digest((root / row["local_path"]).read_bytes()),
            masked=target,
        ),
    )
    cipher = Fernet(Fernet.generate_key())

    def call(action, data):
        frame = cipher.encrypt(json.dumps(["nonce", action, data]).encode())
        reply = cipher.decrypt(connector.dispatch(frame, cipher))
        assert reply.startswith(b"nonce:")
        return reply[6:]

    (candidate,) = json.loads(call("search", ADDRESS))["candidates"]
    selected = call("select", {**ADDRESS, "sha256": candidate["sha256"]})
    assert work.digest(selected) == candidate["sha256"]
    assert len(selected) <= 1_400_000
    out = work.image(selected)
    assert abs(out.height - out.width * size[1] / size[0]) <= 1
    assert (root / "masked" / (work.digest(masked) + ".jpg")).read_bytes() == masked

    # A future oversized producer still cannot bypass the connector guard.
    monkeypatch.setattr(connector, "select", lambda _: bridge.Response(large))
    assert call("select", {**ADDRESS, "sha256": candidate["sha256"]}) == b"unavailable"


def test_status_and_auth(env, monkeypatch):
    client, rows, _ = env

    def status(addr=ADDRESS):
        return client.post(SEARCH, json=addr).json()["status"]

    assert (
        client.post(
            SEARCH, json=ADDRESS, headers={"Authorization": "wrong"}
        ).status_code
        == 401
    )
    assert status({}) == "needs_address"
    assert status({"apartment_name": "가상"}) == "needs_address"
    assert (
        status({**ADDRESS, "jibun_address": "인천 남동구 가상동 12"}) == "needs_address"
    )
    assert status() == "no_match"
    row = add(env, approve=False)
    assert status() == "unverified"
    fid = row["file_id"]
    row["file_id"] = None
    assert status() == "not_indexed"
    row.update(indexed=True, held_format=True)
    assert status() == "unverified"
    row.update(held_format=False)
    assert status() == "no_match"
    row["file_id"] = fid
    row["road1"] = "서울 강서구 가상로 123"
    assert status() == "needs_address"
    monkeypatch.setattr(
        bridge, "query", lambda _: (_ for _ in ()).throw(OSError("private"))
    )
    assert status() == "unavailable"
    invalid = client.post(SEARCH, json={"foo": "SECRET"})
    assert invalid.status_code == 422 and "SECRET" not in invalid.text


def test_dedup_select_and_metadata(env):
    client, rows, root = env
    add(env)
    add(env)  # identical masked bytes
    add(env, quality=90)  # re-encoded
    add(env, x=416, name="준공도면.JPG")
    add(env, x=341, name="변경전-모형.JPG", approve=False)
    result = client.post(SEARCH, json=ADDRESS)
    assert result.headers["Cache-Control"] == "no-store"
    assert "SECRET" not in result.text and "강서구" not in result.text
    assert result.json()["status"] == "found"
    plans = result.json()["candidates"]
    assert [p["kind"] for p in plans] == ["as_built", "as_built"]
    preview = base64.b64decode(plans[0]["preview_base64"], validate=True)
    assert len(preview) <= 160 * 1024 and b"SENSITIVE" not in preview
    selected = client.post(SELECT, json={**ADDRESS, "sha256": plans[0]["sha256"]})
    assert (
        selected.status_code == 200 and selected.headers["Content-Type"] == "image/jpeg"
    )
    assert work.digest(selected.content) == plans[0]["sha256"]
    assert b"SENSITIVE" not in selected.content
    assert selected.content != (root / rows[0]["local_path"]).read_bytes()
    assert (
        client.post(
            SELECT,
            json={
                "road_address": "서울 강서구 가상로 99",
                "sha256": plans[0]["sha256"],
            },
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    "change", ["source", "derivative", "revocation", "case", "moved", "path", "deleted"]
)
def test_select_revalidation(env, change):
    client, rows, root = env
    row = add(env)
    plan = client.post(SEARCH, json=ADDRESS).json()["candidates"][0]
    if change == "source":
        path = root / row["local_path"]
        path.write_bytes(b"A" * row["size_bytes"])
    elif change == "derivative":
        next((root / "masked").glob("*.jpg")).write_bytes(b"wrong")
    elif change == "revocation":
        review.save({})
    elif change == "case":
        row["smb_folder_path"] = r"\\host\share\other"
    elif change == "moved":
        row["case_id"] = uuid4()
    elif change == "path":
        row["local_path"] = "SECRET0/../SECRET0/준공도면.jpg"
    elif change == "deleted":
        rows.clear()
    assert (
        client.post(SELECT, json={**ADDRESS, "sha256": plan["sha256"]}).status_code
        == 409
    )


@pytest.mark.parametrize(
    "parts",
    [
        {"building_dong": None},
        {"unit_ho": None},
        {"building_dong": "미정"},
        {"unit_ho": "0"},
        {"unit_ho": "302호", "unit_line": "3라인"},
        {"unit_ho": "02"},
        {"unit_ho": "100호"},
    ],
)
def test_incomplete_units_never_query_work(env, monkeypatch, parts):
    monkeypatch.setattr(bridge, "query", lambda _: pytest.fail("incomplete search"))
    assert (
        bridge.search(work.Address(**{**ADDRESS, **parts}))["status"] == "needs_address"
    )


def test_line_required_and_revalidated_even_if_address_matches(env):
    row = add(env)
    a = work.Address(**{**ADDRESS, "unit_ho": None, "unit_line": "2라인"})
    row.update(dong="제 0101 동", ho="1202호")
    found = bridge.search(a)
    assert found["status"] == "found"
    pick = work.Selection(**a.model_dump(), sha256=found["candidates"][0]["sha256"])
    row.update(ho="1203호")
    assert bridge.select(pick).status_code == 409
    row.update(ho="1202호", dong="102동")
    assert bridge.select(pick).status_code == 409
    row.update(dong="101동", file_id=None, indexed=True)
    assert bridge.search(a)["status"] == "no_match"


def test_review_output_and_limit(env, capsys):
    client, _, _ = env
    for n in range(5):
        add(env, x=96 + 50 * n)
    review.review(work.Address(**ADDRESS), argparse.Namespace(command="list"))
    logs = capsys.readouterr().out
    assert "SECRET" not in logs and "강서구" not in logs
    assert json.loads(logs.splitlines()[1])["exact_duplicate"]
    assert len(client.post(SEARCH, json=ADDRESS).json()["candidates"]) == 4


@pytest.mark.parametrize("name", ["준공도면.png", "준공도면.JPEG", "준공도면.jPg"])
def test_real_original_extensions(env, name):
    import unicodedata

    client, _, _ = env
    row = add(env, name=unicodedata.normalize("NFD", name))
    assert work.is_as_built(row)
    assert client.post(SEARCH, json=ADDRESS).json()["status"] == "found"


@pytest.mark.parametrize(
    "name",
    [
        "변경전-모형.jpg",
        "준공도면.pdf",
        "준공도면.png.exe",
        "준공도면 .jpg",
        "준공도면.jpg ",
        "변경후-모형.png",
        "준공도면_참고.png",
    ],
)
def test_excluded_original_names(env, name):
    client, _, _ = env
    row = add(env, name=name, approve=False)
    assert not work.is_as_built(row)
    with pytest.raises(ValueError, match="case boundary"):
        work.source(row)
    assert client.post(SEARCH, json=ADDRESS).json()["candidates"] == []


def test_aggregate_duplicate_audit(env):
    _, rows, root = env
    for addr, quality in [
        ("SECRET A", 94),
        ("SECRET A", 94),
        ("SECRET A", 90),
        ("SECRET B", 94),
        (None, 94),
        (None, 94),
    ]:
        row = add(env, approve=False)
        row["address"] = addr
        raw = drawing(117, quality)
        (root / row["local_path"]).write_bytes(raw)
        row["size_bytes"] = len(raw)
    (root / row["local_path"]).unlink()
    report = duplicate_audit.audit(rows, delay=0)
    assert all(isinstance(n, int) for n in report.values())
    assert report == {
        "indexed": 6,
        "readable": 5,
        "unreadable": 1,
        "exact_unique": 2,
        "exact_duplicate_files": 3,
        "exact_duplicate_groups": 1,
        "no_address": 1,
        "visual_groups": 2,
        "visual_duplicate_files": 2,
        "visual_duplicate_groups": 1,
        "visual_unclassified": 0,
    }


def test_corrupt_approvals_cannot_escape_the_read_limit(env, monkeypatch):
    client, _, _ = env
    for _ in range(15):
        add(env)
    reads = []

    def stale(row, approval):
        reads.append(row["file_id"])
        raise ValueError("stale derivative")

    monkeypatch.setattr(bridge, "verified", stale)
    assert client.post(SEARCH, json=ADDRESS).json()["status"] == "unverified"
    assert len(reads) == 12


@pytest.mark.parametrize(
    "lot",
    [
        "서울특별시 강서구 가상동 101-3",
        "서울 강서구 가상동 101-3 가상 아파트",
        "서울 강서구 가상동 101-3 (가상아파트)",
    ],
)
def test_jibun_building_caption_preserves_address_and_unit(env, lot):
    client, _, _ = env
    item = add(env)
    item["jibun_addr"] = "서울특별시 강서구 가상동 101-3 가상아파트"
    address = {**ADDRESS, "jibun_address": lot}
    result = client.post(SEARCH, json=address).json()
    assert result["status"] == "found"
    pick = {**address, "sha256": result["candidates"][0]["sha256"]}
    assert client.post(SELECT, json=pick).status_code == 200
    item["jibun_addr"] = "서울 강서구 가상동 101-30 가상아파트"
    assert client.post(SELECT, json=pick).status_code == 409
    item["jibun_addr"] = "서울 강서구 가상동 101-3 가상아파트"
    item["ho"] = "1803"
    assert client.post(SELECT, json=pick).status_code == 409


@pytest.mark.parametrize(
    "other",
    [
        "101",
        "101-30",
        "산101-3",
        "101-3 다른 아파트",
        "101-3 외 1필지",
        "101-3 102동",
        "101-3 102동502호",
        "101-3 103-1",
        "101-3 서울 강서구 다른동 3",
        "가상 아파트",
    ],
)
def test_never_ignore_a_lot_conflict_even_on_the_same_road(env, other):
    client, _, _ = env
    item = add(env)
    item["jibun_addr"] = "서울 강서구 가상동 101-3 가상아파트"
    result = client.post(
        SEARCH, json={**ADDRESS, "jibun_address": "서울 강서구 가상동 " + other}
    ).json()
    assert result == {"status": "needs_address", "candidates": []}


@pytest.mark.parametrize(
    ("old", "district", "other"),
    [
        ("광주광역시", "북구", "서구"),
        ("광주", "광산구", "북구"),
        ("전라남도", "순천시", "여수시"),
        ("전남", "담양군", "장성군"),
    ],
)
def test_integrated_province_keeps_district_lot_and_unit(env, old, district, other):
    client, _, _ = env
    item = add(env)
    new = "전남광주통합특별시"
    road, lot = f"{district} 가상로 12", f"{district} 가상동 13-2"
    item.update(road_addr=f"{old} {road}", jibun_addr=f"{new} {lot} 가상아파트")
    address = {
        "road_address": f"{new} {road}",
        "jibun_address": f"{old} {lot}",
        "building_dong": "101동",
        "unit_line": "02",
    }
    params = work.parameters(work.Address(**address))
    assert item["road_addr"] in params["roads"]
    assert f"{new} {lot}" in params["lots"]
    (plan,) = client.post(SEARCH, json=address).json()["candidates"]
    select = {**address, "sha256": plan["sha256"]}
    assert client.post(SELECT, json=select).status_code == 200
    item.update(road_addr=f"{new} {road}", jibun_addr=f"{old} {lot}")
    old_address = {**address, "road_address": f"{old} {road}"}
    assert client.post(SEARCH, json=old_address).json()["status"] == "found"
    assert (
        client.post(
            SEARCH,
            json={
                **address,
                "road_address": None,
                "jibun_address": f"광주특별시 {lot}",
            },
        ).json()["status"]
        == "found"
    )
    for update in (
        {"road_address": f"{new} {other} 가상로 12"},
        {"road_address": f"{new} {district} 가상로 123"},
        {"jibun_address": f"{new} {district} 가상동 13-20"},
        {"jibun_address": f"{old} {lot} {new} 가상아파트"},
        {"building_dong": "102동"},
        {"unit_line": "03"},
        {"unit_line": None},
    ):
        assert (
            client.post(SEARCH, json={**address, **update}).json()["candidates"] == []
        )
    item["ho"] = "403"
    assert client.post(SELECT, json=select).status_code == 409


@pytest.mark.parametrize(
    "prefix",
    [
        "전남 북구",
        "광주광역시 담양군",
        "전남광주통합특별시 광주시",
        "광주특별시 강서구",
    ],
)
def test_integrated_province_never_guesses_unknown_jurisdiction(prefix):
    assert not work.variants(f"{prefix} 가상로 12")
    assert not work.parcel(f"{prefix} 가상동 13-2")[0]
    assert work.variants("경기 광주시 가상로 12") == [
        "경기 광주시 가상로 12",
        "경기도 광주시 가상로 12",
    ]


def test_lot_only_unit_line_and_mountain_prefix(env):
    client, _, _ = env
    item = add(env)
    item["jibun_addr"] = "경기도 가상시 가상읍 가상리 산 24-7 예시아파트"
    a = {
        "jibun_address": "경기 가상시 가상읍 가상리 산24-7",
        "building_dong": "101동",
        "unit_line": "02",
    }
    assert client.post(SEARCH, json=a).json()["status"] == "found"
    a["jibun_address"] = "경기 가상시 가상읍 가상리 24-7"
    assert client.post(SEARCH, json=a).json()["status"] == "needs_address"
