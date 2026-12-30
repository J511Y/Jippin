"""Work-only read operations. No Jippin, background scan, file sync or write dependency."""

from __future__ import annotations

import hashlib
import os
import re
import threading
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Annotated
from uuid import UUID

import psycopg
from PIL import Image, ImageChops, ImageOps
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

SQL = Path(__file__).with_name("lookup.sql").read_text("utf-8")
DIGEST = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
TEXT = Annotated[str, Field(max_length=256)]
AS_BUILT = ("준공도면.jpg", "준공도면.jpeg", "준공도면.png")
PROVINCES = {
    "서울": "서울특별시",
    "부산": "부산광역시",
    "대구": "대구광역시",
    "인천": "인천광역시",
    "광주": "광주광역시",
    "대전": "대전광역시",
    "울산": "울산광역시",
    "세종": "세종특별자치시",
    "경기": "경기도",
    "강원": "강원특별자치도",
    "충북": "충청북도",
    "충남": "충청남도",
    "전북": "전북특별자치도",
    "전남": "전라남도",
    "경북": "경상북도",
    "경남": "경상남도",
    "제주": "제주특별자치도",
}
# Only the province prefix changed. Never let the integrated name turn a
# city/county in Jeonnam into an old Gwangju ward, or vice versa.
INTEGRATED_NAMES = ("전남광주통합특별시", "광주특별시")
INTEGRATED_DISTRICTS = {
    "광주": frozenset("동구 서구 남구 북구 광산구".split()),
    "전남": frozenset(
        "목포시 여수시 순천시 나주시 광양시 담양군 곡성군 구례군 고흥군 보성군 화순군 "
        "장흥군 강진군 해남군 영암군 무안군 함평군 영광군 장성군 완도군 진도군 신안군".split()
    ),
}
PROVINCE_NAMES = set(PROVINCES) | set(PROVINCES.values()) | set(INTEGRATED_NAMES)


class Address(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    road_address: TEXT | None = None
    jibun_address: TEXT | None = None
    apartment_name: TEXT | None = None
    building_dong: TEXT | None = None
    dong_absent: bool = Field(default=False, strict=True)
    unit_ho: TEXT | None = None
    unit_line: TEXT | None = None


class Selection(Address):
    sha256: DIGEST


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: UUID
    source: DIGEST
    masked: DIGEST
    exclusive_area_m2: float | None = Field(default=None, gt=0, le=2000, allow_inf_nan=False)
    size_type: str | None = Field(default=None, pattern=r"^[0-9A-Za-z가-힣 .-]{1,24}$")


manifest = TypeAdapter(dict[UUID, Approval])


def approvals_path() -> Path:
    path = Path(os.environ["WORK_FLOORPLANS_APPROVALS"])
    if not path.is_absolute():
        raise ValueError("absolute approvals path required")
    return path.resolve(strict=True)


def approvals() -> dict[UUID, Approval]:
    return manifest.validate_json(approvals_path().read_bytes())


def normalize(value: str | None) -> str:
    return unicodedata.normalize("NFC", (value or "").strip())


def variants(value: str | None) -> list[str]:
    parts = normalize(value).split("(")[0].split()
    if len(parts) < 3 or not re.fullmatch(r"산?\d+(-\d+)?", parts[-1]):
        return []
    for short, full in PROVINCES.items():
        if short in INTEGRATED_DISTRICTS:
            if len(parts) < 4 or parts[1] not in INTEGRATED_DISTRICTS[short]:
                continue
            prefixes = (short, full, *INTEGRATED_NAMES)
        else:
            prefixes = (short, full)
        if parts[0] in prefixes:
            # Stable order gives road and parcel the same district key even
            # when one still uses the pre-integration name.
            return [" ".join([p, *parts[1:]]) for p in prefixes]
    return []


def parcel(value: str | None) -> tuple[list[str], str]:
    """Separate a building caption only after a complete legal-dong lot number."""
    parts = normalize(value).split("(")[0].split()
    for i, token in enumerate(parts):
        if i < 2 or not re.fullmatch(r"산?[0-9]+(?:-[0-9]+)?", token):
            continue
        place = i - 2 if parts[i - 1] == "산" else i - 1
        if place < 1 or not parts[place].endswith(("동", "리", "가", "읍", "면")):
            return [], ""
        label = " ".join(parts[i + 1 :])
        # A second lot, explicit unit, road or province must not be discarded
        # as if it were just the display label of this same parcel.
        if label and (
            not re.fullmatch(r"[가-힣A-Za-z0-9.·&_ -]+", label)
            or not re.search(r"[가-힣A-Za-z]", label)
            or re.search(r"[0-9]+(?:동|호|번지)(?:[0-9]| |$)", label)
            or re.search(
                r"(?:^| )(?:외(?:[0-9]*필지)?|산?[0-9]+(?:-[0-9]+)?(?:동|호|번지)?)(?: |$)",
                label,
            )
            or any(p in PROVINCE_NAMES for p in parts[i + 1 :])
        ):
            return [], ""
        stem = " ".join(parts[: i + 1])
        lots = variants(stem)
        if token.startswith("산") or parts[i - 1] == "산":
            alternate = "산 " + token[1:] if token.startswith("산") else "산" + token
            lots += variants(" ".join([*parts[: place + 1], alternate]))
        return lots, label.replace(" ", "").casefold()
    return [], ""


def dong_number(value: str | None) -> str | None:
    name = re.sub(r"\s+", "", normalize(value)).upper()
    name = re.sub(r"^제(?=[0-9])", "", name).removesuffix("동")
    if not re.fullmatch(
        r"(?:[0-9]{1,5}|[A-Z가-힣]{1,2}|[A-Z][0-9]{1,4}|[0-9]{1,4}[A-Z])", name
    ):
        return None
    if name in {"미정", "모름", "없음", "단지", "아파트", "건물"}:
        return None
    return name.lstrip("0") or None


def unit_number(value: str | None) -> str | None:
    number = normalize(value).removesuffix("호").strip()
    if re.fullmatch(r"[0-9]{3,5}", number) and int(number) >= 101 and int(number) % 100:
        return str(int(number))
    return None


def line_number(value: str | None) -> str | None:
    line = normalize(value).removesuffix("라인").strip()
    if re.fullmatch(r"[0-9]{1,2}", line) and int(line):
        return line.zfill(2)
    return None


def parameters(address: Address) -> dict | None:
    roads = variants(address.road_address)
    lots, lot_label = parcel(address.jibun_address)
    if not (roads or lots):
        return None
    if (address.road_address and not roads) or (address.jibun_address and not lots):
        return None
    words = (roads or lots)[0].split()
    district = (
        " ".join(words[1:3])
        if words[1].endswith("시") and words[2].endswith("구")
        else words[1]
    )
    if roads and lots and not (lots[0] + " ").startswith(f"{words[0]} {district} "):
        return None
    dong = dong_number(address.building_dong)
    ho = unit_number(address.unit_ho)
    line = line_number(address.unit_line)
    if address.dong_absent:
        if address.building_dong or not roads or not words[-2].endswith(("로", "길")):
            return None
        # Never match an unnumbered building by a shared parcel or name.
        lots = []
    elif not dong:
        return None
    if (address.unit_ho and not ho) or (address.unit_line and not line):
        return None
    if ho:
        if line and line != ho[-2:]:
            return None
        line = ho[-2:]
    if not line:
        return None
    return {
        "roads": roads,
        "lots": lots,
        "lot_label": lot_label,
        "dong": dong,
        "ho": ho,
        "line": line,
    }


def query(params: dict) -> list[dict]:
    if os.getenv("WORK_PSQL_COMMAND"):
        from host_db import query as local_query

        return local_query(params)
    with psycopg.connect(
        os.environ["WORK_FLOORPLANS_DSN"],
        row_factory=dict_row,
        connect_timeout=2,
        options="-c default_transaction_read_only=on -c statement_timeout=1800 -c lock_timeout=400",
    ) as db:
        if db.info.dbname != "sh_erp":
            raise ValueError("unexpected database")
        return db.execute(SQL, params).fetchall()


def matches(row: dict, params: dict) -> bool:
    # Also check the returned row. A stale or incompatible bridge cannot
    # promote an apartment-only match, a different building or a different line.
    ho = unit_number(row.get("ho"))
    if params["dong"] is None and (
        not params["roads"]
        or row.get("block_conflict") is not False
        or normalize(row.get("dong"))
        or not (normalize(row.get("road_addr")) or normalize(row.get("road1")))
    ):
        return False
    if (
        not ho
        or ho[-2:] != params["line"]
        or dong_number(row.get("dong")) != params["dong"]
    ):
        return False
    exact = False
    for field, allowed in (
        ("road1", params["roads"]),
        ("road_addr", params["roads"]),
        ("jibun_addr", params["lots"]),
    ):
        if not allowed or not normalize(row[field]):
            continue
        if field == "jibun_addr":
            values, label = parcel(row[field])
            if label and params.get("lot_label") and label != params["lot_label"]:
                return False
        else:
            values = variants(row[field])
        if not set(values).intersection(allowed):
            return False
        exact = True
    return exact


def read_file(root: Path, relative: str) -> bytes:
    parts = relative.split("/")
    if any(p in ("", ".", "..") or any(ch in p for ch in "\\:\0") for p in parts):
        raise ValueError("invalid path")
    root = root.resolve(strict=True)
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink() or (os.name == "nt" and path.is_junction()):
            raise ValueError("link")
    path = path.resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("invalid file")
    with path.open("rb") as fp:
        length = os.fstat(fp.fileno()).st_size
        if not 0 < length <= 32 * 1024 * 1024:
            raise ValueError("size")
        data = fp.read(length + 1)
        if len(data) != length:
            raise ValueError("changed during read")
        return data


def _basename(row: dict) -> str:
    return unicodedata.normalize("NFC", row["local_path"].split("/")[-1]).lower()


def is_as_built(row: dict) -> bool:
    return _basename(row) in AS_BUILT


def source(row: dict) -> tuple[str, bytes]:
    def unc(value):
        return normalize(value).replace("\\", "/").rstrip("/").casefold()

    folder = unc(row["smb_folder_path"])
    root = unc(os.environ["CASE_FOLDER_ROOT"])
    path = row["local_path"]
    if (
        not root.startswith("//")
        or not folder.startswith(root + "/")
        or not unc(root + "/" + path).startswith(folder + "/")
        or not is_as_built(row)
    ):
        raise ValueError("case boundary")
    mount = Path(os.environ["CASE_FOLDER_STORAGE_ROOT"])
    if not mount.is_absolute():
        raise ValueError("absolute mount required")
    if os.getenv("WORK_DOCKER_BIN"):
        from mounted import mounted_bytes

        raw = mounted_bytes(path)
    else:
        raw = read_file(mount, path)
    if len(raw) != row["size_bytes"]:
        raise ValueError("stale")
    return "as_built", raw


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


_PIXELS = 24_000_000
_OPENING = threading.Lock()


def _open(raw: bytes, formats: list[str], shrink: bool):
    if not shrink:
        return Image.open(BytesIO(raw), formats=formats)
    # Opening reads only the header. Pillow's own guard there would refuse a
    # 200MP phone photo before it can be read at a quarter of its size. The
    # budget in _decode bounds every frame that is actually decoded.
    with _OPENING:
        limit = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = _PIXELS * 64
        try:
            return Image.open(BytesIO(raw), formats=formats)
        finally:
            Image.MAX_IMAGE_PIXELS = limit


def _decode(raw: bytes, formats: list[str], *, shrink: bool = False) -> Image.Image:
    with _open(raw, formats, shrink) as original:
        step = 1
        if original.width * original.height > _PIXELS:
            # A phone photo of a sheet is often 48MP or more. Read it at a
            # fixed fraction instead of refusing a perfectly good drawing.
            # The same bytes always give the same step, so a recipe replays.
            # Only a JPEG can be decoded smaller. Anything else is decoded in
            # full first, so it may be at most four times the budget.
            scaled = original.format in ("JPEG", "MPO")
            step = next(
                (
                    n
                    for n in ((2, 4, 8) if scaled else (2,))
                    if -(-original.width // n) * -(-original.height // n) <= _PIXELS
                ),
                0,
            )
            if not shrink or not step:
                raise ValueError("pixel budget")
            if scaled:
                # Ask for the size rounded down: an odd side rounded up would
                # leave the frame at full size.
                original.draft("RGB", (original.width // step, original.height // step))
                if original.width * original.height <= _PIXELS:
                    step = 1
                elif step > 2:
                    # The decoder could not reduce it. Never hold such a frame.
                    raise ValueError("pixel budget")
        if original.format == "PNG":
            if original.n_frames != 1 or original.mode not in (
                "1",
                "L",
                "P",
                "RGB",
                "LA",
                "RGBA",
            ):
                raise ValueError("unsupported sheet")
            # Reject corrupt or incomplete PNG exports before flattening.
            with Image.open(BytesIO(raw), formats=["PNG"]) as check:
                check.verify()
        # Decode only the primary frame, including phone JPEGs with a gain map.
        original.load()
        ImageOps.exif_transpose(original, in_place=True)
        if "A" in original.getbands() or "transparency" in original.info:
            # Hidden RGB behind transparent pixels must never become visible.
            rgba = original.convert("RGBA")
            img = Image.new("RGB", original.size, "white")
            img.paste(rgba, mask=rgba.getchannel("A"))
        else:
            img = original.convert("RGB")
        if step > 1:
            img = img.reduce(step)
        img.info.clear()
        return img


def source_image(raw: bytes) -> Image.Image:
    """Work-side originals. All derived images still go through JPEG validation."""
    try:
        return _decode(raw, ["JPEG", "PNG"], shrink=True)
    except (Image.DecompressionBombError, SyntaxError, OSError) as exc:
        raise ValueError("unsupported sheet") from exc


def image(raw: bytes) -> Image.Image:
    return _decode(raw, ["JPEG"])


def jpeg(img: Image.Image, edge: int, quality: int, limit: int) -> bytes:
    thumb = img.copy()
    while edge >= 256:
        thumb.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        buf = BytesIO()
        thumb.save(buf, "JPEG", quality=quality)
        if buf.tell() <= limit:
            return buf.getvalue()
        edge //= 2
    raise ValueError("image budget")


@dataclass
class Fingerprint:
    aspect: float
    pixels: Image.Image

    @classmethod
    def of(cls, img: Image.Image) -> Fingerprint:
        return cls(
            img.width / img.height, img.resize((256, 256), Image.Resampling.LANCZOS)
        )

    def close(self, other: Fingerprint) -> bool:
        # Preserve orientation, narrow edits and color marks. Only group near
        # copies if both global error and the worst 8x8 block stay small.
        if abs(self.aspect / other.aspect - 1) > 0.003:
            return False
        diff = ImageChops.difference(self.pixels, other.pixels)
        if any(
            mx > 6 for _, mx in diff.resize((32, 32), Image.Resampling.BOX).getextrema()
        ):
            return False
        return all(
            mx <= 2 for _, mx in diff.resize((1, 1), Image.Resampling.BOX).getextrema()
        )
