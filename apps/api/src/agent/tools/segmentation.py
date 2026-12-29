"""평면도 세그멘테이션 도구(HuggingFace Inference Endpoint) — 실패 처리 핵심.

모델: ``confirmed573v4_ft_tile_19c`` (Mask2Former, **19클래스** = STR 6 door/window/
wall_reinforced_concrete/wall_nonbearing/wall_other/wall_unknown + SPA 13 공간).

v4(2026-08-12)에서 두 가지가 바뀌었다:

1. **벽 어휘 3종의 의미가 갈렸다.** ``wall_nonbearing`` 은 라벨 작업자가 *확정한*
   비내력벽, ``wall_other`` 는 도면만으로 판단을 *보류한* 미확정 벽이다(v3 까지는
   비내력벽이 매핑 누락으로 wall_unknown 에 조용히 폴백돼, 오히려 wall_other 를
   비내력으로 읽던 반전이 있었다). ``wall_unknown`` 은 과거 데이터 호환용으로만
   남는다 — v4 확정 라벨 경로에서는 산출되지 않는다.
2. **입력을 축소하면 성능이 붕괴한다.** 핸들러가 원본 픽셀을 1536 타일/256 겹침으로
   잘라 각각 추론한 뒤 전체 좌표로 합친다. 앱은 도면을 **원본 해상도 그대로** 보내야
   하며(리사이즈 파라미터 금지), 입력이 작으면 응답 ``notes`` 에
   ``input_long_side_below_expected`` 가 실려 온다(경고 로깅 대상).

요청 계약: ``{"inputs": <data URL|base64|HTTP(S) URL>, "parameters": {threshold,
mask_threshold, max_tiles}}``. tile_size/tile_overlap 은 학습값이라 넘기지 않고 핸들러
기본값을 쓴다. threshold 는 어휘 세대로 고른다 — v4 의 벽 후보(특히 비내력 계열)는 점수가
낮게 나와 0.5 에서 상당수가 걸러지므로 0.35(모델 평가 축과 동일), v3 은 기존 운영값 0.5.
**요청 파라미터는 응답을 보기 전에 정해야 해서** 아래 응답 기반 판별로는 못 맞춘다 —
설정 ``hf_segmentation_expected_vocab_version`` 을 엔드포인트 교체와 함께 뒤집는다.

응답: per-region ``predictions[]``(class_name/score/polygon/bbox/tile_index/
touches_tile_border…) — 여기서 라벨별 count + score 평균으로 집계해
segmentation-result 계약(instances)으로 환원한다(좌표는 계약상 미포함).

엔드포인트는 GPU(nvidia-l4, 2026-08-26 전환) + scale-to-zero(15분)라 유휴 후 첫 요청은
**즉시 503** 으로 반환되며 스케일업이 시작되고, 서빙 가능까지 약 26초 걸린다(실측).
세션 시작 시 웨이크업 핑(agent/warmup.py)이 미리 깨워 두지만, 핑 후 26초가 지나기 전에
도면이 제출되는 창은 3초 간격 폴링(첫 503 부터 wall-clock 60초 예산)으로 흡수한다.
어떤 실패도 **절대 uncaught raise 하지 않고** 구조화 dict 를 반환한다(미배포/콜드스타트/
타임아웃 모두 ok=false). 에이전트는 ok=false 면 ASK_MORE 로 degrade, 반복 실패 시
HOLD_OR_HANDOFF 한다.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import time
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx

from ...services.floorplan_regions import distinct_regions, expert_check_walls
from ...errors import ZippinException
from ...logging import get_logger

if TYPE_CHECKING:
    from ...config import Settings

log = get_logger("zippin.agent.tools.segmentation")

SCHEMA_VERSION = "1.5.0"

# segmentation-result 계약의 라벨 enum(검증·요약용).
_KNOWN_LABELS: frozenset[str] = frozenset(
    {
        "door",
        "window",
        "wall_reinforced_concrete",
        "wall_nonbearing",
        "wall_other",
        "wall_unknown",
        "space_multipurpose",
        "space_elevator_hall",
        "space_stairwell",
        "space_living_room",
        "space_bedroom",
        "space_kitchen",
        "space_entrance",
        "space_balcony",
        "space_bathroom",
        "space_ac_room",
        "space_dress_room",
        "space_other",
        "space_elevator",
    }
)

# 미확정 벽 라벨 — 비내력 후보군에는 들되(커버리지) 신뢰 등급이 낮아 HITL 우선순위가
# 높은 벽들. wall_other 는 v4 의 '판단 보류' 벽, wall_unknown 은 v3 이하 과거 데이터.
_UNCERTAIN_WALL_LABELS: frozenset[str] = frozenset({"wall_other", "wall_unknown"})

# 콜드스타트(503) 재시도 1회 대기 상한(초). Retry-After/estimated_time 힌트가 더 커도
# 이 값으로 캡한다 — GPU 웨이크가 약 26초라 정상 힌트는 이 안에 들어온다.
_MAX_RETRY_DELAY_SECONDS = 30.0

# 핸들러가 "입력이 학습 해상도보다 작다"고 알리는 note 키. 이 값이 오면 앱이 도면을
# 축소해 보내고 있다는 뜻이고, v4 는 축소 입력에서 성능이 붕괴하므로 경고로 남긴다.
_NOTE_INPUT_TOO_SMALL = "input_long_side_below_expected"

# v4 클래스 수. 응답이 이 어휘인지 판별하는 1차 기준.
_V4_NUM_CLASSES = 19
# v3 → v4 라벨 대응. **엔드포인트 모델 교체는 앱 배포와 별개의 수동 작업**이라, 앱이 먼저
# 나가면 v3 응답에 v4 의미를 씌우게 된다. 그러면 v3 이 비내력벽을 흘려보내던 wall_unknown
# 은 여전히 UNKNOWN 이고 wall_other 마저 UNKNOWN 으로 강등돼 **초록 후보가 하나도 남지 않아
# 모든 세션이 HOLD 로 떨어진다**(기능 정지). 그래서 응답 어휘를 판별해 v3 이면 옛 역할대로
# (wall_other = 선택 가능한 비내력 후보) 되돌려 놓는다 — 교체 전까지는 오늘과 동일하게
# 동작하고, 엔드포인트가 19클래스를 서빙하는 순간 자동으로 v4 의미로 넘어간다.
_V3_TO_V4_LABEL: dict[str, str] = {"wall_other": "wall_nonbearing"}

# 어휘 세대별 기본 threshold. v3 은 기존 운영값(0.5), v4 는 비내력 계열의 낮은 점수를
# 감안한 0.35. **요청 파라미터는 응답을 보기 전에 정해야 해서** 응답 기반 판별로는 못
# 맞춘다 — 설정의 expected_vocab_version 으로 고른다(#threshold-cutover).
_THRESHOLD_BY_VOCAB: dict[int, float] = {3: 0.5, 4: 0.35}


def _expected_vocab_version(settings: "Settings") -> int:
    raw = getattr(settings, "hf_segmentation_expected_vocab_version", 4)
    return raw if isinstance(raw, int) and raw in _THRESHOLD_BY_VOCAB else 3


def _resolve_threshold(settings: "Settings") -> float:
    """요청에 실을 threshold — 명시값이 있으면 그 값, 없으면 어휘 세대 기본값."""
    override = getattr(settings, "hf_segmentation_threshold", None)
    if isinstance(override, (int, float)) and not isinstance(override, bool):
        return float(override)
    return _THRESHOLD_BY_VOCAB[_expected_vocab_version(settings)]


def _detect_vocab_version(
    data: dict[str, Any], raw_predictions: list[Any], *, fallback: int
) -> int:
    """응답이 v4(19클래스) 어휘인지 v3 인지 판별한다.

    1순위는 핸들러가 싣는 ``model.num_classes``, 2순위는 ``model.source_run`` 표기,
    3순위는 v4 에만 있는 ``wall_nonbearing`` 의 실제 등장이다(있으면 v4 확정 — 다만
    **없다고 v3 인 건 아니다**: v4 도 확정 비내력벽이 하나도 없는 도면을 낼 수 있다).

    메타데이터가 전혀 없으면 ``fallback``(설정의 expected_vocab_version)을 따른다.
    여기서 무조건 v3 으로 떨어뜨리면, 메타데이터 없는 **v4** 응답이 wall_other 만 담았을 때
    미확정 벽이 전부 wall_nonbearing 으로 승격돼 초록으로 그려지고 NON_LOAD_BEARING 으로
    영속된다 — HOLD 를 우회하는, 이 마이그레이션이 없애려던 바로 그 반전이다
    (#metadata-free-fallback).
    """

    model = data.get("model")
    model = model if isinstance(model, dict) else {}
    num_classes = model.get("num_classes")
    if isinstance(num_classes, int) and not isinstance(num_classes, bool):
        return 4 if num_classes >= _V4_NUM_CLASSES else 3
    source_run = model.get("source_run")
    if isinstance(source_run, str) and f"{_V4_NUM_CLASSES}c" in source_run:
        return 4
    if any(
        isinstance(p, dict) and p.get("class_name") == "wall_nonbearing"
        for p in raw_predictions
    ):
        return 4
    log.warning("segmentation_vocab_metadata_missing", fallback=fallback)
    return fallback


def _normalize_v3_predictions(raw_predictions: list[Any]) -> list[Any]:
    """v3 응답의 라벨을 v4 어휘로 옮긴다(역할 보존).

    ``wall_other``(v3 의 '선택 가능한 비내력 후보' 역할)만 ``wall_nonbearing`` 으로 바꾼다.
    ``wall_unknown`` 은 v3 에서도 회색 '확인 필요'였으므로 그대로 두면 v4 의 미확정 벽과
    같은 취급을 받는다. 이후 파이프라인(매핑·오버레이·판단객체·요약)은 v4 어휘 하나만 안다.
    """

    out: list[Any] = []
    for item in raw_predictions:
        if isinstance(item, dict) and item.get("class_name") in _V3_TO_V4_LABEL:
            item = {**item, "class_name": _V3_TO_V4_LABEL[item["class_name"]]}
        out.append(item)
    return out


#: 응답 시간 초과 때 자동으로 다시 시도하는 횟수.
SEGMENTATION_TIMEOUT_RETRIES = 1
#: 자동 재시도에 들어갈 때 화면에 내보내는 진행 안내(tool_step started 의 summary).
TIMEOUT_RETRY_PROGRESS = "분석이 오래 걸려 한 번 더 시도하고 있어요"
#: 잠든 분석 서버를 깨우는 동안 한 번 내보내는 진행 안내.
COLD_START_PROGRESS = "분석 서버를 깨우고 있어요. 평소보다 조금 더 걸려요"


def _result(
    ok: bool,
    *,
    error_code: str | None = None,
    summary: str | None = None,
    instances: list[dict[str, Any]] | None = None,
    mask_asset_id: str | None = None,
    image: dict[str, Any] | None = None,
    regions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": ok,
        "error_code": error_code,
        "mask_asset_id": mask_asset_id,
        "instances": instances or [],
        # 오버레이 렌더용(좌표 포함). LLM 컨텍스트엔 싣지 않고 카드로만 전달한다 —
        # segment_session_floorplan 이 카드 방출 후 LLM 반환분에서 떼어 낸다.
        "image": image,
        "regions": regions or [],
        "summary": summary,
    }


def _image_url_rejected(url: str, settings: "Settings") -> bool:
    """이미지 URL 을 거절해야 하면 True.

    image_url 은 LLM/도구 인자(대화에서 유도)라 임의 URL 이 우리 bearer 와 함께 HF 로
    전달될 수 있다. SSRF 가드(https 강제 + 사설/로컬/링크로컬/메타데이터 차단)를 항상
    적용하고, 허용 호스트가 설정돼 있으면 그 목록만 통과시킨다(세션 경계).
    """

    try:
        parsed = urlparse(url)
    except ValueError:
        return True
    if parsed.scheme != "https" or not parsed.hostname:
        return True
    host = parsed.hostname.lower()
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return True
    except ValueError:
        pass  # 호스트명(IP 아님) — DNS 단계 차단은 어려우므로 allowlist 로 보강
    allowed = settings.hf_segmentation_allowed_image_hosts
    if allowed and host not in {h.lower() for h in allowed}:
        return True
    return False


def _valid_uuid(value: Any) -> str | None:
    """UUID 로 파싱되는 문자열만 반환(아니면 None) — 계약의 mask_asset_id 형식 보장."""
    if not isinstance(value, str) or not value:
        return None
    try:
        uuid.UUID(value)
    except ValueError:
        return None
    return value


def _retry_delay(resp: httpx.Response, fallback: float) -> float:
    raw = resp.headers.get("Retry-After")
    if raw is not None:
        try:
            return min(float(raw), _MAX_RETRY_DELAY_SECONDS)
        except ValueError:
            pass
    # HF 추론 엔드포인트는 503 body 에 estimated_time(초)을 주기도 한다.
    try:
        body = resp.json()
        est = body.get("estimated_time")
        if isinstance(est, (int, float)):
            return min(float(est), _MAX_RETRY_DELAY_SECONDS)
    except Exception:  # noqa: BLE001 - body 파싱 실패는 무시
        pass
    # 전용 엔드포인트는 503 에 힌트를 안 주기도 한다 — 설정된 폴링 간격으로 폴백.
    return min(fallback, _MAX_RETRY_DELAY_SECONDS)


def _parse_ok(data: Any, *, expected_vocab: int = 4) -> dict[str, Any]:
    """200 응답 파싱 — 모델 카드(cmp180_full)의 per-region ``predictions[]`` 를 라벨별로
    집계해 계약의 ``instances[{label, count, mean_confidence}]`` 로 환원한다.

    모델은 인스턴스마다 한 region(class_name/score/polygon/bbox…)을 낸다. 계약(다운스트림
    에이전트 추론·evaluate_rules)은 라벨별 집계만 쓰므로 여기서 count(=region 수)와
    mean_confidence(=score 평균)로 줄인다. 폴리곤/bbox 등 좌표는 계약상 싣지 않는다
    (오버레이 UI 는 계약 확장이 필요한 별도 작업).
    """

    if not isinstance(data, dict):
        return _result(
            False, error_code="SEGMENTATION_BAD_RESPONSE", summary="응답 형식 오류."
        )

    raw_predictions = data.get("predictions")
    if not isinstance(raw_predictions, list):
        return _result(
            False,
            error_code="SEGMENTATION_BAD_RESPONSE",
            summary="응답에 predictions 가 없습니다.",
        )

    # 배포된 모델의 어휘로 해석한다 — 앱 배포와 엔드포인트 모델 교체는 별개 작업이다.
    # 응답에 단서가 없으면 설정값(expected_vocab)을 따른다.
    vocab_version = _detect_vocab_version(
        data, raw_predictions, fallback=expected_vocab
    )
    if vocab_version < 4:
        raw_predictions = _normalize_v3_predictions(raw_predictions)

    counts: dict[str, int] = {}
    score_sum: dict[str, float] = {}
    score_n: dict[str, int] = {}
    for item in raw_predictions:
        if not isinstance(item, dict):
            continue
        label = item.get("class_name")
        # 18 클래스(모델 id2label) 밖이면 드롭 — 모델/버전 불일치 방어.
        if label not in _KNOWN_LABELS:
            continue
        counts[label] = counts.get(label, 0) + 1
        score = item.get("score")
        # score 는 [0,1] 만 평균에 반영(bool 은 int subclass 라 배제). 범위 밖은 무시.
        if (
            isinstance(score, (int, float))
            and not isinstance(score, bool)
            and 0 <= score <= 1
        ):
            score_sum[label] = score_sum.get(label, 0.0) + float(score)
            score_n[label] = score_n.get(label, 0) + 1

    instances: list[dict[str, Any]] = []
    for label in sorted(counts):  # 결정적 순서.
        entry: dict[str, Any] = {"label": label, "count": counts[label]}
        if score_n.get(label):
            entry["mean_confidence"] = round(score_sum[label] / score_n[label], 4)
        instances.append(entry)

    summary = summarize_counts(counts)
    _log_tiling_notes(data, vocab_version=vocab_version, expected_vocab=expected_vocab)
    # 현재 모델 응답엔 저장된 마스크 자산이 없다(폴리곤만). 다만 핸들러가 향후
    # mask_asset_id(UUID)를 줄 수 있으니 방어적으로 보존한다.
    mask = _valid_uuid(data.get("mask_asset_id"))
    image = _parse_image(data.get("image"))
    regions = _parse_regions(raw_predictions)
    return _result(
        True,
        summary=summary,
        instances=instances,
        mask_asset_id=mask,
        image=image,
        regions=regions,
    )


def summarize_counts(counts: dict[str, int]) -> str:
    """라벨별 count → 사용자·에이전트가 읽는 한 줄 요약.

    타일 병합 전/후 어느 시점에서든 같은 문장을 만들 수 있게 분리했다 —
    ``segment_session_floorplan`` 은 조각 병합·VLM 교정이 끝난 뒤 이 함수로 요약을
    **다시** 만든다(#summary-after-merge). 그러지 않으면 "비내력벽 후보 5"라고
    말해 놓고 실제 선택 가능한 벽은 2곳인 불일치가 난다.
    """

    if not counts:
        return "세그멘테이션 완료(검출된 영역 없음)."
    nonbearing = counts.get("wall_nonbearing", 0)
    rc = counts.get("wall_reinforced_concrete", 0)
    uncertain = sum(counts.get(label, 0) for label in _UNCERTAIN_WALL_LABELS)
    window_count = counts.get("window", 0)
    # 미확정 벽(wall_other/wall_unknown)은 도면만으로 내력/비내력을 가르지 못한 벽 —
    # 검출됐을 때만 요약에 노출해 에이전트가 '확인 필요' 흐름을 타게 한다.
    uncertain_txt = f", 미확정 벽 {uncertain}" if uncertain else ""
    return (
        f"세그멘테이션 완료 — 비내력벽 후보 {nonbearing}, 내력(RC)벽 후보 {rc}, "
        f"창호 {window_count}{uncertain_txt}."
    )


def _counts_by_class(regions: list[dict[str, Any]]) -> dict[str, int]:
    """region 목록 → 클래스별 개수(요약 재계산용)."""
    counts: dict[str, int] = {}
    for r in regions:
        cls = r.get("class_name") if isinstance(r, dict) else None
        if isinstance(cls, str):
            counts[cls] = counts.get(cls, 0) + 1
    return counts


def _log_tiling_notes(
    data: dict[str, Any], *, vocab_version: int = 4, expected_vocab: int = 4
) -> None:
    """응답의 ``notes``/``tiling``/``timing`` 을 로그로 남긴다(계약엔 싣지 않음).

    핵심은 ``input_long_side_below_expected`` 다 — 앱이 도면을 축소해 보내고 있다는
    신호이고, v4 는 축소 입력에서 성능이 붕괴하므로(structure mean IoU 0.67 → 0.0007)
    운영에서 알림 대상으로 잡아야 한다. 나머지는 타일 수·지연 추적용 info.
    """

    notes = data.get("notes")
    notes = [n for n in notes if isinstance(n, str)] if isinstance(notes, list) else []
    if any(_NOTE_INPUT_TOO_SMALL in n for n in notes):
        log.warning("segmentation_input_downscaled", notes=notes)
    tiling = data.get("tiling") if isinstance(data.get("tiling"), dict) else {}
    timing = data.get("timing") if isinstance(data.get("timing"), dict) else {}
    if vocab_version < 4:
        # 엔드포인트가 아직 옛 모델을 서빙 중 — 교체 완료 시 이 경고가 멈춘다.
        log.warning("segmentation_legacy_vocab", vocab_version=vocab_version)
    if vocab_version != expected_vocab:
        # 설정(expected_vocab_version)과 실제 서빙 모델이 어긋났다. 응답 의미는 실제
        # 기준으로 해석하지만 **요청 threshold 는 설정 기준으로 나갔다** — 교체 전후로
        # 스위치 뒤집기를 잊으면 여기서 드러난다(#threshold-cutover).
        log.warning(
            "segmentation_vocab_mismatch",
            detected=vocab_version,
            expected=expected_vocab,
        )
    log.info(
        "segmentation_tiling",
        vocab_version=vocab_version,
        windows=tiling.get("windows"),
        raw_predictions=tiling.get("raw_predictions"),
        deduplicated_predictions=tiling.get("deduplicated_predictions"),
        returned_predictions=tiling.get("returned_predictions"),
        seconds=timing.get("seconds"),
        notes=notes or None,
    )


def _parse_image(raw: Any) -> dict[str, Any] | None:
    """원본 이미지 크기(width/height)만 추려 계약(Image)으로 환원. 좌표 스케일에 쓴다."""
    if not isinstance(raw, dict):
        return None
    w = raw.get("width")
    h = raw.get("height")
    if isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0:
        return {"width": w, "height": h}
    return None


def _parse_regions(raw_predictions: list[Any]) -> list[dict[str, Any]]:
    """per-region predictions 를 오버레이 계약(Region)으로 환원.

    좌표(polygon/bbox)는 원본 픽셀 그대로 보존한다(오버레이가 표시 크기로 스케일).
    polygon 이 비었거나(짝수 좌표 < 6=삼각형 미만) 라벨이 19클래스 밖이면 드롭한다.
    ``tile_index``/``touches_tile_border`` 는 타일 경계에서 쪼개진 조각을 뒤에서 병합
    (``_merge_overlapping_regions``)하기 위해 함께 보존한다.
    """
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_predictions):
        if not isinstance(item, dict):
            continue
        label = item.get("class_name")
        if label not in _KNOWN_LABELS:
            continue
        polygon = item.get("polygon")
        if not isinstance(polygon, list) or len(polygon) < 6 or len(polygon) % 2 != 0:
            continue  # 최소 삼각형(3점=6좌표) + 짝수만.
        if not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in polygon
        ):
            continue
        region: dict[str, Any] = {
            "region_id": str(item.get("region_id") or f"pred:{idx + 1}"),
            "class_name": label,
            "polygon": [float(v) for v in polygon],
            "requires_hitl": bool(item.get("requires_hitl"))
            or str(label).startswith("wall_"),
            # 계약(1.4.0)이 boolean 인 필드 — **실제 bool 만** 받는다. bool(...) 로 넘기면
            # 핸들러가 잘못 보낸 문자열 "false" 가 truthy 라 True 가 되고, 그 region 이
            # 병합 단계에서 부풀려져 남남 벽까지 한 덩어리로 묶인다(#tile-meta-validation).
            "touches_tile_border": item.get("touches_tile_border") is True,
        }
        tile_index = item.get("tile_index")
        # 계약상 0 이상 정수. 음수/실수/bool 은 형식 위반이라 싣지 않는다.
        if isinstance(tile_index, int) and not isinstance(tile_index, bool):
            if tile_index >= 0:
                region["tile_index"] = tile_index
        score = item.get("score")
        if (
            isinstance(score, (int, float))
            and not isinstance(score, bool)
            and 0 <= score <= 1
        ):
            region["score"] = float(score)
        bbox = item.get("bbox")
        if (
            isinstance(bbox, list)
            and len(bbox) == 4
            and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) for v in bbox
            )
        ):
            region["bbox"] = [float(v) for v in bbox]
        out.append(region)
    return out


# class_name → 계약 WallObject.wall_type (common-judgment-schema). 모델 출력은 후보일
# 뿐 확정 아님 — UI 어휘는 '후보/검토 필요'로 표시한다.
#
# v4 어휘 반영(#wall-vocab-v4): 비내력 후보군 = wall_nonbearing ∪ wall_other 이지만
# **신뢰 등급을 나누는 것이 이 분리의 목적**이다. wall_nonbearing 만 NON_LOAD_BEARING
# 으로 승격하고, 판단 보류 벽(wall_other)과 과거 데이터(wall_unknown)는 UNKNOWN 으로
# 둬 룰엔진의 HOLD(추가 확인 필요) 경로를 타게 한다 — v3 까지는 wall_other 를 비내력으로
# 읽어 미확정 벽에 철거 가능성 판단이 붙던 반전이 있었다.
_WALL_TYPE_BY_CLASS: dict[str, str] = {
    "wall_nonbearing": "NON_LOAD_BEARING",
    "wall_reinforced_concrete": "LOAD_BEARING",
    "wall_other": "UNKNOWN",
    "wall_unknown": "UNKNOWN",
}
# class_name → 계약 SpaceObject.type. 매핑 없는 공간은 ETC.
_SPACE_TYPE_BY_CLASS: dict[str, str] = {
    "space_living_room": "LIVING_ROOM",
    "space_kitchen": "KITCHEN",
    "space_bedroom": "BEDROOM",
    "space_bathroom": "BATHROOM",
    "space_balcony": "BALCONY",
    "space_stairwell": "STAIRWELL",
    "space_elevator_hall": "CORRIDOR",
    "space_entrance": "CORRIDOR",
}
# class_name → 사람이 읽는 라벨(SpaceObject.label).
_SPACE_LABEL_BY_CLASS: dict[str, str] = {
    "space_living_room": "거실",
    "space_kitchen": "주방",
    "space_bedroom": "침실",
    "space_bathroom": "욕실",
    "space_balcony": "발코니",
    "space_stairwell": "계단실",
    "space_elevator_hall": "엘리베이터홀",
    "space_entrance": "현관",
    "space_multipurpose": "다목적실",
    "space_ac_room": "실외기실",
    "space_dress_room": "드레스룸",
    "space_elevator": "엘리베이터",
    "space_other": "기타 공간",
}


def _polygon_to_maskcoords(polygon: list[float]) -> list[dict[str, float]]:
    """평면 [x1,y1,x2,y2,...] → 계약 MaskCoord[{x,y}]."""
    return [
        {"x": float(polygon[i]), "y": float(polygon[i + 1])}
        for i in range(0, len(polygon) - 1, 2)
    ]


# 도면 여백(치수·표제란 등)을 잘라내기 위한 크롭 패딩(원본 픽셀). 검출된 엔티티
# 전체를 감싸는 최대 박스에 이만큼 여유를 둔다(MASK 대체: 인퍼런스 결과 기반 크롭).
_CROP_PADDING_PX = 24.0


def _compute_crop_box(
    regions: list[dict[str, Any]], image: dict[str, Any] | None
) -> dict[str, float] | None:
    """검출된 모든 region 폴리곤을 감싸는 최대 박스 + 24px 크롭 영역을 계산한다.

    MASK-001(수치 마스킹) 대체 구현 — 도면 외곽 여백(치수·면적 수치·표제란)을 잘라
    내기 위해, 세그멘테이션이 잡아낸 엔티티 전체의 bounding box 에 패딩을 둔 크롭
    프레임을 돌려준다. 프론트(FloorplanOverlay)가 이 프레임을 SVG viewBox 로 써서
    이미지와 오버레이를 같은 비율로 확대·표시한다(좌표 변환 없음 — 같은 좌표계).

    검출 region 이 없으면 None(전체 표시로 폴백). image 크기가 있으면 그 안으로 클램프.
    """

    min_x = min_y = float("inf")
    max_x = max_y = float("-inf")
    for r in regions:
        poly = r.get("polygon") if isinstance(r, dict) else None
        if not isinstance(poly, list):
            continue
        for i in range(0, len(poly) - 1, 2):
            x, y = poly[i], poly[i + 1]
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                continue
            min_x, max_x = min(min_x, float(x)), max(max_x, float(x))
            min_y, max_y = min(min_y, float(y)), max(max_y, float(y))
    if min_x == float("inf") or max_x <= min_x or max_y <= min_y:
        return None

    x0 = min_x - _CROP_PADDING_PX
    y0 = min_y - _CROP_PADDING_PX
    x1 = max_x + _CROP_PADDING_PX
    y1 = max_y + _CROP_PADDING_PX
    # 이미지 경계로 클램프(여백을 둔 박스가 캔버스 밖으로 나가지 않게).
    img_w = (
        float(image["width"])
        if isinstance(image, dict) and image.get("width")
        else None
    )
    img_h = (
        float(image["height"])
        if isinstance(image, dict) and image.get("height")
        else None
    )
    x0 = max(0.0, x0)
    y0 = max(0.0, y0)
    if img_w is not None:
        x1 = min(img_w, x1)
    if img_h is not None:
        y1 = min(img_h, y1)
    w = x1 - x0
    h = y1 - y0
    if w <= 0 or h <= 0:
        return None
    return {
        "x": round(x0, 2),
        "y": round(y0, 2),
        "w": round(w, 2),
        "h": round(h, 2),
    }


# 오버레이 payload 의 벽 어휘 버전. 카드가 class_name 을 해석하는 규칙이 v4 에서 바뀌어
# (wall_other: 비내력 후보 → 미확정), **저장된 옛 카드를 새 규칙으로 읽으면 안 된다** —
# chat_messages.ui_components 에 남은 v3 카드는 wall_other 를 초록 비내력 후보로 그렸고,
# 그 세션의 judgment_schema.wall_objects 도 NON_LOAD_BEARING 으로 굳어 있다. 이 값이 없는
# payload = v3 로 보고 옛 규칙으로 그린다(#overlay-vocab-version).
OVERLAY_VOCAB_VERSION = 4


def _overlay_safe_regions(regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """오버레이 payload 전용 — 미확정 벽을 ``wall_unknown`` 으로 통일한다.

    web(Vercel)과 api(Fly)는 **따로 배포된다**(ADR-0006). 그래서 새 payload 를 옛 번들이
    받는 구간이 생기고, 이미 열려 있던 탭은 배포 후에도 옛 번들로 남는다. 옛 카드는
    ``wall_other`` 를 초록 '비내력벽 후보'로 그리므로, v4 의 미확정 벽을 그대로 실어 보내면
    **철거할 수 없을지 모르는 벽이 철거 가능 후보로 보인다** — 이 마이그레이션이 없애려던
    반전이 클라이언트 쪽에서 되살아난다(#deploy-skew).

    ``wall_unknown`` 은 옛 카드·새 카드 **양쪽 모두 회색 '확인 필요'**로 읽으므로 안전한
    공통 어휘다. 확정 비내력(``wall_nonbearing``)은 옛 카드가 선택 대상에서 빼 버리지만
    (덜 보일 뿐 틀리지는 않음), 새 카드는 정상적으로 초록으로 그린다 — 안전한 방향의 degrade.

    판단객체·룰 입력은 이 변환과 무관하게 **원본 regions** 로 만든다(여기서 복사본을 낸다).
    """

    out: list[dict[str, Any]] = []
    for r in regions:
        if isinstance(r, dict) and r.get("class_name") in _UNCERTAIN_WALL_LABELS:
            r = {**r, "class_name": "wall_unknown"}
        if isinstance(r, dict) and "member_ids" in r:
            # 병합 출처 id 는 서버 내부 정보(#assessment-remap) — 카드 payload 에서 제외.
            r = {k: v for k, v in r.items() if k != "member_ids"}
        out.append(r)
    return out


def build_overlay_spec(
    *,
    asset_id: Any,
    image: dict[str, Any] | None,
    regions: list[dict[str, Any]],
    supplement: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """오버레이 카드(FloorplanOverlay) json-render spec — 서버가 구성한다(LLM 미관여).

    asset_id 로 프론트가 표시용 서명 URL 을 발급받고, image(원본 크기)로 좌표를 스케일해
    polygon 을 그린다. ``crop`` 은 검출 엔티티를 감싼 크롭 프레임으로, 프론트가 viewBox 로
    써서 도면 외곽 여백(치수·표제란)을 잘라낸 채 확대 표시한다(MASK 대체).

    ``vocab_version`` 은 카드가 class_name 을 어느 어휘로 읽어야 하는지 알려 준다 — 저장된
    옛 카드가 새 의미로 재해석되지 않게 하는 판별자다.

    ``supplement``(도면 판독 결과)를 주면, 비내력벽 후보 가운데 판독이 달리 봐서 고르면
    전문가 확인으로 보류될 벽에 ``needs_expert`` 를 싣는다(#hold-hint). 화면이 고르기
    전에 그 벽을 미확정 벽처럼 구분해 보여 준다. 옛 번들은 모르는 키라 무시한다.
    """
    # 고를 때 보이는 위치 이름을 서버가 싣는다 — 검토 뒤 화면이 쓰는 이름과 같은 계산이다
    # (#place-name-one-source). 옛 번들은 모르는 키라 무시하고 제 계산을 쓴다.
    from ..places import place_names

    walls, spaces, windows = build_judgment_objects(regions)
    names = place_names(
        {"wall_objects": walls, "space_objects": spaces, "window_objects": windows}
    )
    shown = [
        {**r, "place": names[r["region_id"]]} if r.get("region_id") in names else r
        for r in _overlay_safe_regions(regions)
    ]
    shown = stamp_expert_hints(
        shown, {"wall_objects": walls, "vlm_supplement": supplement}
    )
    props: dict[str, Any] = {
        "asset_id": str(asset_id),
        "image": image or {},
        "regions": shown,
        "vocab_version": OVERLAY_VOCAB_VERSION,
    }
    crop = _compute_crop_box(regions, image)
    if crop is not None:
        props["crop"] = crop
    return {
        "root": "ov",
        "elements": {"ov": {"type": "FloorplanOverlay", "props": props}},
    }


def stamp_expert_hints(
    regions: list[dict[str, Any]], judgment_schema: dict[str, Any]
) -> list[dict[str, Any]]:
    """카드 region 의 ``needs_expert`` 를 **현재** 판단객체 기준으로 다시 매긴다.

    저장된 옛 카드를 다시 띄울 때도 부른다 — 표시가 없던 카드에는 붙이고, 판독이 바뀌어
    더는 보류되지 않는 벽의 표시는 뗀다(#hold-hint).
    """

    held = expert_check_walls(judgment_schema)
    out: list[dict[str, Any]] = []
    for r in regions:
        if isinstance(r, dict):
            r = {k: v for k, v in r.items() if k != "needs_expert"}
            if r.get("region_id") in held:
                r["needs_expert"] = True
        out.append(r)
    return out


def build_judgment_objects(
    regions: list[dict[str, Any]],
    vlm_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """regions → (wall_objects, space_objects, window_objects) 계약 형태. door 는 제외.

    좌표가 부족하면(벽·창호 <2점, 공간 <3점) 그 객체는 드롭한다(계약 minItems 준수).
    region_id 를 객체 id 로 써서 OVERLAY 의 selected_walls/selected_windows(region_id[])
    와 정합시킨다. ``vlm_ids`` 에 든 region 은 VLM(AI-002)이 교정한 것이라 source_engine
    을 VLM 으로 둔다. 창호(window)는 1.1.0 부터 별도 객체로 담는다 — 발코니-실 경계
    창호 철거(거실 통합) 검토를 오버레이 선택으로 받기 위함. 외창/내창 구분은 세그멘테
    이션이 못 하므로 객체에 두지 않고 CHAT(LLM) 판단으로 위임한다.
    """
    vlm_ids = vlm_ids or set()
    walls: list[dict[str, Any]] = []
    spaces: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []
    for r in regions:
        cls = r.get("class_name")
        rid = r.get("region_id")
        if not isinstance(cls, str) or not isinstance(rid, str):
            continue
        engine = "VLM" if rid in vlm_ids else "MASK2FORMER"
        pts = _polygon_to_maskcoords(r.get("polygon") or [])
        conf = float(r["score"]) if isinstance(r.get("score"), (int, float)) else 0.0
        if cls in _WALL_TYPE_BY_CLASS:
            if len(pts) < 2:
                continue
            walls.append(
                {
                    "id": rid,
                    "wall_type": _WALL_TYPE_BY_CLASS[cls],
                    "confidence": conf,
                    "coords": pts,
                    "source_engine": engine,
                }
            )
        elif cls == "window":
            if len(pts) < 2:
                continue
            windows.append(
                {
                    "id": rid,
                    "confidence": conf,
                    "coords": pts,
                    "source_engine": engine,
                }
            )
        elif cls in _SPACE_LABEL_BY_CLASS:
            if len(pts) < 3:
                continue
            spaces.append(
                {
                    "id": rid,
                    "label": _SPACE_LABEL_BY_CLASS[cls],
                    "type": _SPACE_TYPE_BY_CLASS.get(cls, "ETC"),
                    "mask_coords": pts,
                    "confidence": conf,
                    "source_engine": engine,
                }
            )
    return walls, spaces, windows


# 타일 경계에서 갈라진 조각을 이어 붙일 때 허용하는 최대 틈(원본 픽셀). 겹침(256px)
# 구간에서 나온 조각들은 보통 실제로 겹쳐 unary_union 이 그대로 합치지만, 경계에서
# 딱 맞아떨어지게 잘린 조각은 미세한 틈을 두고 떨어져 있을 수 있다. 양쪽 모두
# touches_tile_border 인 경우에만 이 만큼의 틈을 메워 하나로 본다.
_TILE_BORDER_JOIN_PX = 3.0
# 틈을 메울 때 쓰는 closing(팽창→수축) 반지름 — closing 은 2×반지름 만큼의 틈을 메우므로
# 허용 틈의 절반이어야 한다(#join-gap-doubling).
_TILE_BORDER_JOIN_RADIUS_PX = _TILE_BORDER_JOIN_PX / 2


def _uf_find(parent: list[int], i: int) -> int:
    """union-find 루트 찾기(경로 압축)."""
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def _member_tiles(members: list[dict[str, Any]]) -> set[int]:
    """성분이 걸쳐 있는 타일 번호 집합 — **경계 조각 여부와 무관하게 모든 멤버**를 센다.

    경계 조각만 세면 성분의 타일 점유를 과소 보고한다: 타일 1 경계 조각 + 타일 2 평범한
    예측이 한 성분이어도 집합이 ``{1}`` 로 잡혀, 타일 2 의 다른 벽과 '타일이 안 겹친다'며
    이어 붙는다(#component-tile-coverage). '각 성분이 경계 조각을 품을 것'은 별도 조건으로
    남기고, 겹침 판정만 전체 멤버 기준으로 본다.
    """
    return {
        m["tile_index"]
        for m in members
        if isinstance(m.get("tile_index"), int)
        and not isinstance(m.get("tile_index"), bool)
    }


def _joinable_border_components(
    a_members: list[dict[str, Any]], b_members: list[dict[str, Any]]
) -> bool:
    """두 연결 성분을 '타일 경계에서 갈라진 한 벽'으로 볼 수 있으면 True.

    조건은 **양쪽 모두** 경계 조각을 품고 있을 것 — 한쪽만 경계 조각인데 이어 붙이면
    경계와 무관한 이웃 벽이 딸려 들어온다(#both-sides-border). 그리고 두 타일 집합이
    **양쪽 모두 알려져 있고 겹치지 않을 것**: 한 타일 안에서 서로 떨어져 나온 두 인스턴스는
    경계로 갈라진 조각이 아니라 원래 다른 벽이다. 집합이 '같을 때'만 막으면 ``{1,2}`` 와
    ``{2}`` 처럼 일부만 겹치는 쌍이 빠져나간다(#tile-overlap-not-equality).

    **출처를 모르면 잇지 않는다.** 타일 번호가 없으면 '경계로 갈린 한 벽'인지 '가까운 남남
    벽'인지 구분할 근거가 없다 — 이때 이어 붙이면 서로 다른 벽이 하나의 선택 대상·판단
    객체가 되므로, 조각으로 남겨 두는 쪽(과소 병합)을 택한다(#unknown-tile-provenance).
    1차 병합 결과는 타일 번호를 갖지 않으므로 2차(VLM 후) 병합에서 자동으로 이 규칙에
    걸린다 — 겹치는 조각은 그대로 합쳐지고, 틈을 사이에 둔 결합만 보류된다.
    """

    if not any(m.get("touches_tile_border") for m in a_members):
        return False
    if not any(m.get("touches_tile_border") for m in b_members):
        return False
    a_tiles, b_tiles = _member_tiles(a_members), _member_tiles(b_members)
    if not a_tiles or not b_tiles:
        return False  # 출처 불명 → 보수적으로 병합하지 않는다.
    return a_tiles.isdisjoint(b_tiles)


def _merge_overlapping_regions(
    regions: list[dict[str, Any]],
    *,
    id_prefix: str = "merged",
) -> list[dict[str, Any]]:
    """겹치거나(intersect) 타일 경계에서 갈라진 같은-클래스 region 을 하나로 병합(후처리).

    ``id_prefix`` 는 새로 부여할 병합 id 의 접두사다. VLM 교정 뒤 **다시** 병합할 때
    기본값을 그대로 쓰면 1차 병합이 남긴 ``merged:1`` 과 2차 병합의 ``merged:1`` 이
    충돌해 서로 다른 벽이 같은 id 를 갖는다 — 2차는 다른 접두사를 넘긴다.

    세그멘테이션이 한 벽을 여러 인스턴스로 쪼개 내보내 오버레이가 서로 겹쳐 보이던 문제를
    정리한다 — shapely unary_union 으로 클래스별 폴리곤을 합쳐 연결된 영역을 단일 region 으로
    만든다. region_id 는 ``merged:N`` 으로 새로 부여(선택은 이 id 기준). shapely 부재/실패는
    원본을 그대로 돌려 degrade 한다.

    v4(원본 해상도 타일 추론)부터는 **긴 벽이 타일 경계에서 조각으로 나뉘어** 반환된다.
    핸들러의 mask-IoU dedup 은 겹침 구간의 중복만 지우고, 경계를 걸친 좌/우 조각은 서로
    다른 부분이라 남긴다(``touches_tile_border=true`` 가 그 신호). 그래서 2단계로 묶는다:
    ① 실제로 겹치는 것들을 연결 성분으로 만들고, ② **양쪽 모두 경계 조각인** 성분 쌍만
    원본 도형 사이 거리가 ``_TILE_BORDER_JOIN_PX`` 이내일 때 잇는다. 최종 좌표는 원본
    폴리곤의 합집합이고, 그래도 끊겨 있으면 closing(팽창→수축)으로 틈만 메운다.
    """

    if not regions:
        return regions
    try:
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
    except Exception:  # noqa: BLE001 - shapely 미존재 시 병합 없이 진행
        return regions

    by_class: dict[str, list[dict[str, Any]]] = {}
    for r in regions:
        cls = r.get("class_name")
        if isinstance(cls, str):
            by_class.setdefault(cls, []).append(r)

    out: list[dict[str, Any]] = []
    counter = 0
    for cls, group in by_class.items():
        shaped: list[tuple[Any, dict[str, Any]]] = []
        for r in group:
            poly = r.get("polygon") or []
            pts = [(poly[i], poly[i + 1]) for i in range(0, len(poly) - 1, 2)]
            try:
                g = Polygon(pts)
                if not g.is_valid:
                    g = g.buffer(0)  # self-intersection 보정
                if g.is_empty or g.area <= 0:
                    out.append(r)  # 폴리곤화 불가 → 원본 유지
                    continue
                shaped.append((g, r))
            except Exception:  # noqa: BLE001
                out.append(r)
        if not shaped:
            continue

        # 1단계 — 실제로 겹치는 것들만 연결 성분으로 묶는다(팽창 없음).
        merged = unary_union([g for g, _ in shaped])
        parts = list(merged.geoms) if merged.geom_type == "MultiPolygon" else [merged]
        comps: list[tuple[Any, list[dict[str, Any]]]] = []
        for part in parts:
            if part.is_empty or part.geom_type != "Polygon":
                continue
            # 소속 판정은 **양(+)의 면적 겹침**으로 한다. intersects 는 꼭짓점 한 점만
            # 닿아도 True 라, 모서리로 맞닿은 두 벽이 각각의 part 에 **양쪽 다** 배정돼
            # 같은 멤버 집합이 두 번 처리되고 병합본이 중복 생성된다(오버레이·요약·판단
            # 객체가 모두 부풀려짐, #point-touch-duplication). 폴리곤은 연결 성분 하나에만
            # 면적을 겹칠 수 있으므로 이 기준이면 정확히 한 곳에 배정된다.
            part_members = [r for g, r in shaped if part.intersection(g).area > 0]
            if part_members:
                comps.append((part, part_members))

        # 2단계 — 타일 경계 조각끼리만 허용 틈 이내에서 잇는다. 도형을 부풀려 판정하면
        # 경계 조각 하나가 옆의 평범한 벽까지 끌어당기므로, **원본 도형 사이의 실제
        # 거리**를 재고 양쪽 모두 경계 조각인 쌍에만 적용한다(#both-sides-border).
        parent = list(range(len(comps)))
        # 합쳐진 그룹이 지금까지 품은 타일 집합. 쌍 단위 검사만으로는 **전이적 결합**을
        # 막지 못한다 — 타일 1·2·1 이 사슬로 이어지면 1→2, 2→1 이 각각 통과해 결국 타일 1
        # 두 조각이 한 덩어리가 된다. 실제로 합치기 직전에 **루트의 누적 집합**으로 다시
        # 확인한다(#transitive-tile-union).
        root_tiles = [_member_tiles(members) for _, members in comps]
        for i in range(len(comps)):
            for j in range(i + 1, len(comps)):
                if not _joinable_border_components(comps[i][1], comps[j][1]):
                    continue
                if comps[i][0].distance(comps[j][0]) > _TILE_BORDER_JOIN_PX:
                    continue
                root_i, root_j = _uf_find(parent, i), _uf_find(parent, j)
                if root_i == root_j:
                    continue
                tiles_i, tiles_j = root_tiles[root_i], root_tiles[root_j]
                if not tiles_i.isdisjoint(tiles_j):
                    continue  # 누적 기준으로 타일이 겹침 → 남남 벽이 섞인다.
                parent[root_j] = root_i
                root_tiles[root_i] = tiles_i | tiles_j

        grouped: dict[int, list[int]] = {}
        for i in range(len(comps)):
            grouped.setdefault(_uf_find(parent, i), []).append(i)

        for idxs in grouped.values():
            members = [m for i in idxs for m in comps[i][1]]
            if len(members) <= 1:
                # 겹친 게 없음 → 원본 region 그대로(id·좌표 보존, 불필요한 변형 방지).
                out.extend(members)
                continue
            member_ids = {id(r) for r in members}
            body = unary_union([g for g, r in shaped if id(r) in member_ids])
            if body.geom_type == "MultiPolygon":
                # 경계 틈으로만 이어진 조각들 — 틈만 메우고(closing) 도형 두께는 보존.
                body = body.buffer(_TILE_BORDER_JOIN_RADIUS_PX).buffer(
                    -_TILE_BORDER_JOIN_RADIUS_PX
                )
            if body.is_empty or body.geom_type != "Polygon":
                out.extend(members)  # 끝내 하나로 못 이으면 병합 포기(원본 유지).
                continue
            counter += 1
            flat: list[float] = []
            for x, y in body.exterior.coords:
                flat += [float(x), float(y)]
            scores = [
                m["score"] for m in members if isinstance(m.get("score"), (int, float))
            ]
            merged_region: dict[str, Any] = {
                "region_id": f"{id_prefix}:{counter}",
                "class_name": cls,
                "polygon": flat,
                "score": (sum(scores) / len(scores)) if scores else None,
                "requires_hitl": any(bool(m.get("requires_hitl")) for m in members)
                or cls.startswith("wall_"),
                "touches_tile_border": any(
                    bool(m.get("touches_tile_border")) for m in members
                ),
                # 출처 id(구성원 + 그 구성원의 출처) — VLM 영역별 평가를 최종 id 로
                # 옮기는 근거(#assessment-remap). 오버레이 payload 에는 싣지 않는다.
                "member_ids": [
                    mid
                    for m in members
                    for mid in (
                        [str(m.get("region_id"))]
                        + [
                            str(x)
                            for x in (m.get("member_ids") or [])
                            if isinstance(x, str)
                        ]
                    )
                    if mid
                ],
            }
            # VLM 이 교정한 조각이 하나라도 섞였으면 병합본도 VLM 출처다 — 이 값을 잃으면
            # 판단객체의 source_engine 이 MASK2FORMER 로 되돌아가 교정 이력이 사라진다.
            if any(m.get("source_engine") == "VLM" for m in members):
                merged_region["source_engine"] = "VLM"
            out.append(merged_region)
    return distinct_regions(out, "region_id")


# 내력벽 우선 규칙(#rc-priority)에서 잘린 비내력 잔여 조각을 살릴 최소 크기. 원본 대비
# 비율(슬리버 방지)과 절대 면적(원본 픽셀 기준)을 모두 넘어야 한다 — RC 가 벽의
# 대부분을 덮으면 남는 작은 조각이 '선택 가능한 벽'으로 그려지는 것을 막는다.
# 절대 하한은 **10×10px = 100px²**(2026-08-19 모델 레포 지시) — 원본 해상도(중앙값
# 4963×3509) 기준 10px 은 실제 벽이라 보기 어려운 크기다.
_RC_PRIORITY_MIN_REMAINDER_RATIO = 0.05
_RC_PRIORITY_MIN_REMAINDER_AREA_PX = 100.0


def _clip_geometry_digest(flat_polygon: list[float]) -> str:
    """잘린 조각 id 에 넣는 기하 지문(8 hex, #rc-clip-geometry-id).

    0.1px 로 라운딩해 부동소수 노이즈는 흡수하고, RC 경계 이동 같은 실제 기하 변화는
    다른 지문 → 다른 id 가 되게 한다. 같은 도면을 같은 결과로 재분석하면 지문이 같아
    저장된 선택이 보존되고, 기하가 달라지면 id 교집합 프루닝이 선택을 무효화한다.

    좌표 나열을 그대로 해시하면 **표현이 지문을 바꾼다** — 같은 링이라도 시작 꼭짓점
    순환이나 감기 방향(시계/반시계), 닫힘점 포함 여부가 달라지면 다른 문자열이 된다.
    라운딩 후 (1) 닫힘 중복점 제거, (2) 정방향·역방향 각각을 최소 꼭짓점에서 시작하게
    회전시킨 뒤 사전순으로 작은 쪽을 채택해 **정준형**으로 해시한다
    (#canonical-ring-digest) — '같은 기하 = 같은 지문' 이 표현과 무관하게 성립한다.
    """

    pts = [
        (f"{flat_polygon[i]:.1f}", f"{flat_polygon[i + 1]:.1f}")
        for i in range(0, len(flat_polygon) - 1, 2)
    ]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]  # 닫힘 중복점 제거(표현 차이 흡수)
    if not pts:  # 방어 — 호출부는 항상 실제 폴리곤(≥3점)을 넘긴다.
        return hashlib.md5(b"").hexdigest()[:8]

    def _rotated_min(seq: list[tuple[str, str]]) -> list[tuple[str, str]]:
        pivot = seq.index(min(seq))
        return seq[pivot:] + seq[:pivot]

    canonical = min(_rotated_min(pts), _rotated_min(list(reversed(pts))))
    data = ";".join(f"{x},{y}" for x, y in canonical)
    return hashlib.md5(data.encode("ascii")).hexdigest()[:8]


def _suppress_rc_overlapped_nonbearing(
    regions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """``wall_reinforced_concrete`` 와 면적이 겹치는 ``wall_nonbearing`` 영역을 잘라낸다.

    내력벽 우선 규칙(#rc-priority, 모델 레포 인계 2026-08-19): 같은 벽이 비내력·RC 양쪽
    으로 판정되면 **겹치는 영역의 비내력 판정은 무시**한다 — 내력 가능성이 있는 영역이
    초록 '철거 가능 후보'로 그려지고 NON_LOAD_BEARING 으로 영속되는 안전 역전을 막는다.

    - 겹침 판정은 **양(+)의 면적 교집합**이다. 점/모서리 접촉(intersects=True, 면적 0)은
      겹침이 아니다 — 벽은 원래 서로 맞닿는다(#point-touch-duplication 과 같은 기준).
    - 부분 겹침이면 RC 와의 교집합만 도려내고 잔여를 남긴다. 잔여가 원본 대비
      ``_RC_PRIORITY_MIN_REMAINDER_RATIO`` 미만이거나 절대 면적이 10×10px(100px²) 미만
      이면 후보에서 제외한다(작은 조각이 선택 대상으로 남지 않게). 이 판정은 **구멍
      분해 전 연결 잔여** 기준이다 — 분해가 만든 인공 절단 조각에는 적용하지 않는다
      (#threshold-before-decomposition).
    - RC 가 벽 가운데를 가로질러 잔여가 여러 조각이면 각각을 별도 region 으로 살린다 —
      실제로 서로 떨어진 후보 벽들이다. 잘린 조각은 원본 id 를 버리고 **기하 지문 id**
      ``{id}~<지문8>`` 을 받는다(#rc-clip-geometry-id) — 같은 기하로 재분석되면 id 가
      같아 저장된 선택이 보존되고, RC 경계가 이동해 기하가 달라지면 id 도 달라져 id
      기준 프루닝·검증이 선택을 자동 무효화한다(순번 접미사는 호출 간 결정적으로
      재사용돼 이 보장을 못 한다). 지문 충돌 시 ``:N`` 을 덧붙여 전체 region 집합에서
      유일성을 지킨다(#rc-split-id-collision).
    - RC 가 벽 안에 **완전히 포함**되면 difference 가 구멍 뚫린 폴리곤을 낸다 — 단일
      외곽 링 계약으로는 구멍을 못 싣으므로 구멍 없는 조각들로 분해해 보존한다
      (#rc-hole-preservation). 잘린 조각은 ``touches_tile_border`` 를 해제한다(경계에
      닿던 부분이 도려내졌을 수 있어, 2차 병합의 경계 잇기가 무관한 벽을 붙이는 것 차단).
    - **미확정 벽(wall_other/wall_unknown)은 건드리지 않는다** — UNKNOWN 이라 애초에
      철거 후보로 승격되지 않고, HITL 확인 흐름의 입력을 임의로 줄이지 않는다.
    - shapely 부재/폴리곤화 실패는 원본 유지로 degrade(병합과 동일 정책).

    호출 시점: 1차 병합 직후와 VLM 교정 재병합 직후 — VLM 이 벽을 RC 로 교정하면 그때
    새로 생기는 겹침도 같은 규칙을 탄다.
    """

    try:
        from shapely.geometry import Polygon, box
        from shapely.ops import unary_union
    except Exception:  # noqa: BLE001 - shapely 미존재 시 억제 없이 진행
        return regions

    def _split_across(p: Any, *, cut_x: float | None, cut_y: float | None) -> list[Any]:
        """폴리곤을 수직(cut_x) 또는 수평(cut_y) 절단선으로 두 반쪽에 교차시킨다."""
        minx, miny, maxx, maxy = p.bounds
        if cut_x is not None:
            halves = [
                p.intersection(box(minx - 1.0, miny - 1.0, cut_x, maxy + 1.0)),
                p.intersection(box(cut_x, miny - 1.0, maxx + 1.0, maxy + 1.0)),
            ]
        else:
            halves = [
                p.intersection(box(minx - 1.0, miny - 1.0, maxx + 1.0, cut_y)),
                p.intersection(box(minx - 1.0, cut_y, maxx + 1.0, maxy + 1.0)),
            ]
        parts: list[Any] = []
        for half in halves:
            for part in list(half.geoms) if hasattr(half, "geoms") else [half]:
                if part.geom_type == "Polygon" and not part.is_empty and part.area > 0:
                    parts.append(part)
        return parts

    def _hole_free_pieces(p: Any) -> list[Any]:
        """내부 링(구멍)이 있는 폴리곤을 구멍 없는 조각들로 분해한다(반복 처리).

        RC 가 비내력벽 **안에 완전히 포함**되면 difference 가 구멍 뚫린 폴리곤을 내는데,
        region 계약의 polygon 은 단일 외곽 링이라 구멍을 표현하지 못한다 — exterior 만
        직렬화하면 도려낸 RC 영역이 다시 초록 후보로 살아나 이 규칙의 목적이 무너진다.

        첫 구멍의 중심을 지나는 절단선으로 잘라 워크리스트로 반복 분해한다 — 진행
        판정(총 구멍 수 감소)을 통과한 절단만 스택에 되돌아가므로 **스택 전체의 구멍
        총합이 단조 감소**하고, 구멍 없는 조각은 pop 즉시 out 으로 빠진다. 따라서 구멍
        개수와 무관하게 종료가 보장되며 **개수 상한을 두지 않는다** — 상한(재귀 깊이
        캡·처리 횟수 캡)은 정상 진행 중에도 스택에 남은 유효 잔여를 통째로 버린다
        (#hole-cap-drop, #hole-count-cap-drop). 수직 절단이 진행을 못 만들면(퇴화 구멍
        중심이 경계에 정렬) 수평으로 재시도하고, 그래도 안 되면 **그 조각만** 포기한다
        (큐에 남은 다른 조각은 계속 처리).
        """

        out: list[Any] = []
        stack = [p]
        while stack:
            cur = stack.pop()
            if not cur.interiors:
                out.append(cur)
                continue
            hole = cur.interiors[0]
            progressed = False
            for cut_x, cut_y in (
                (float(hole.centroid.x), None),
                (None, float(hole.centroid.y)),
            ):
                parts = _split_across(cur, cut_x=cut_x, cut_y=cut_y)
                # 진행 판정 — 총 구멍 수가 줄었을 때만 채택(경계 정렬 절단은 원본을
                # 그대로 돌려줘 무한 루프가 된다).
                if sum(len(part.interiors) for part in parts) < len(cur.interiors):
                    stack.extend(parts)
                    progressed = True
                    break
            if not progressed:
                log.warning("segmentation_hole_decompose_no_progress")
        return out

    def _to_geom(r: dict[str, Any]) -> Any | None:
        poly = r.get("polygon") or []
        pts = [(poly[i], poly[i + 1]) for i in range(0, len(poly) - 1, 2)]
        try:
            g = Polygon(pts)
            if not g.is_valid:
                g = g.buffer(0)
            return g if (not g.is_empty and g.area > 0) else None
        except Exception:  # noqa: BLE001
            return None

    rc_geoms = [
        g
        for r in regions
        if isinstance(r, dict)
        and r.get("class_name") == "wall_reinforced_concrete"
        and (g := _to_geom(r)) is not None
    ]
    if not rc_geoms:
        return regions
    rc_union = unary_union(rc_geoms)

    out: list[dict[str, Any]] = []
    dropped = 0
    trimmed = 0
    # 분할 조각 id 는 **전체 region 집합 기준으로 유일**해야 한다 — 1차 억제가 만든
    # `pred:2:2` 가 남아 있는 상태에서 2차(VLM 후) 억제가 `pred:2` 를 다시 쪼개면 같은
    # 접미사를 재사용해 SVG key/selected_walls 가 충돌한다(#rc-split-id-collision).
    used_ids = {str(r.get("region_id")) for r in regions if isinstance(r, dict)}
    for r in regions:
        if not isinstance(r, dict) or r.get("class_name") != "wall_nonbearing":
            out.append(r)
            continue
        g = _to_geom(r)
        if g is None:
            out.append(r)  # 폴리곤화 불가 → 원본 유지(degrade)
            continue
        overlap = rc_union.intersection(g).area
        if overlap <= 0:
            out.append(r)
            continue
        remainder = g.difference(rc_union)
        raw_pieces = (
            list(remainder.geoms)
            if remainder.geom_type == "MultiPolygon"
            else [remainder]
        )
        # 크기 임계값은 **연결 잔여**(구멍 분해 전) 기준으로 판정한다 — 구멍 분해는
        # 단일 외곽 링 계약 때문에 만드는 인공 절단이라, 절단 조각에 비율 컷을 적용하면
        # RC 와 겹치지도 않은 유효 영역이 잘려 나간다(예: 벽 가장자리 근처의 작은 RC
        # 구멍이 만드는 얇은 절단 스트립, #threshold-before-decomposition).
        min_area = max(
            _RC_PRIORITY_MIN_REMAINDER_AREA_PX,
            g.area * _RC_PRIORITY_MIN_REMAINDER_RATIO,
        )
        survivors = [
            p for p in raw_pieces if p.geom_type == "Polygon" and p.area >= min_area
        ]
        # RC 가 벽 안에 완전히 포함된 경우의 구멍을 조각 분해로 보존한다 — exterior 만
        # 직렬화하면 도려낸 영역이 되살아난다(#rc-hole-preservation). 분해 조각은 크기
        # 임계값 면제 — 절단선이 만든 퇴화 조각만 노이즈 컷(1px²)으로 거른다.
        kept = [
            hp
            for p in survivors
            for hp in _hole_free_pieces(p)
            if hp.geom_type == "Polygon" and hp.area >= 1.0
        ]
        if not kept:
            dropped += 1
            continue  # 사실상 전부 RC 안 → 비내력 판정 자체를 무시.
        trimmed += 1
        base_id = str(r.get("region_id"))
        for p in kept:
            flat: list[float] = []
            for x, y in p.exterior.coords:
                flat += [float(x), float(y)]
            piece = {**r, "polygon": flat}
            # 도형이 잘렸으므로 타일 경계 표식은 더 이상 믿을 수 없다 — 경계에 닿던
            # 부분이 도려내졌을 수 있는데 표식이 남으면 2차 병합의 경계 잇기(≤3px)가
            # 무관한 벽을 이 조각에 이어 붙인다. 과소 병합(보수) 쪽으로 눕힌다
            # (#unknown-tile-provenance 와 같은 방향). tile_index 는 여전히 사실이라
            # 남긴다(겹침 판정에만 쓰임).
            piece["touches_tile_border"] = False
            # 잘린 조각은 **원본 id 를 물려받지 않고, 기하 지문이 id 가 된다**
            # (#rc-clip-geometry-id). 순번 접미사(`{id}:N`)는 호출 안에서만 유일해
            # 재분석에서 결정적으로 재사용된다 — RC 경계가 조금만 이동해도 같은
            # `pred:2:1` 이 **다른 기하**를 가리켜, id 교집합 프루닝과 SELECTION_STALE
            # 검증(둘 다 id 기준)이 기하가 바뀐 선택을 통과시킨다. 폴리곤 지문을 id 에
            # 넣어 '같은 기하 = 같은 id(선택 보존), 다른 기하 = 다른 id(선택 무효화)'
            # 를 id 체계 자체로 보장한다.
            digest = _clip_geometry_digest(flat)
            rid = f"{base_id}~{digest}"
            n = 1
            while rid in used_ids:  # 동일 기하 중복(비정상) 방어
                n += 1
                rid = f"{base_id}~{digest}:{n}"
            piece["region_id"] = rid
            used_ids.add(rid)
            out.append(piece)
    if dropped or trimmed:
        log.info(
            "segmentation_rc_priority_suppressed", dropped=dropped, trimmed=trimmed
        )
    return out


def scan_allows_analysis(asset: dict[str, Any], settings: "Settings") -> bool:
    scan_status = asset.get("scan_status")
    allowed_unscanned = bool(
        getattr(settings, "agent_allow_unscanned_floorplans", False)
    )
    return scan_status in ("clean", "not_required") or (
        scan_status == "pending" and allowed_unscanned
    )


async def segment_session_floorplan(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool,
    settings: "Settings",
    client: httpx.AsyncClient | None = None,
    run_context: Any | None = None,
    run_id: uuid.UUID | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """세션에 선택된 도면 asset 을 서명해 세그멘테이션한다.

    LLM 이 임의 ``image_url`` 을 넘기지 않게 한다(SSRF/세션 경계) — 도면 출처는 항상
    세션의 ``selected_floorplan_asset_id`` 다. 도면 미업로드면 ``SEGMENTATION_NO_IMAGE``,
    서명 실패(스토리지/설정 문제)는 ``ENDPOINT_UNAVAILABLE`` 로 degrade 한다.

    ``run_context`` 가 주어지면 분석 시작 시점의 입력 지문(asset_id/address_id)을 기록해
    evaluate_rules 가 verdict 영속을 그 지문 기준 조건부로 만들 수 있게 한다 — 분석
    도중 도면/주소가 바뀌면 옛 판정이 새 입력에 붙는 race 차단(#analysis-input-fingerprint).
    ``run_id`` 가 함께 오면 그 지문을 런에 **내구화**해 SSE 단절→resume 로 RunContext 가
    새로 생겨도 복원되게 한다(메모리 지문만 두면 resume 가 현재 입력으로 폴백해 stale
    판정이 새 입력에 붙는다).
    """

    from ...services import main_flow, storage

    if progress is not None:
        progress("도면 파일을 불러오고 있어요")
    asset = await main_flow.get_selected_floorplan_asset(
        session_id=session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    if asset and main_flow.retired_work_plan(asset.get("object_key")):
        asset = None
    if asset is None:
        return _result(
            False,
            error_code="SEGMENTATION_NO_IMAGE",
            summary="선택된 도면이 없어요. 도면 요청 카드에서 다음 단계를 확인해 주세요.",
        )
    # 분석 입력 지문을 기록 — 도면을 분석하는 시점의 (asset, address). resume 로
    # RunContext 가 비어 새로 생긴 경우 런너가 내구 지문을 복원하므로, **같은 asset**
    # 이면 재기록하지 않는다. 단 지문의 asset 이 지금 분석하는 asset 과 다르면(같은
    # 런에서 STALE_INPUT 후 교체된 도면을 재분석하는 경우) **최신 시도로 갱신**한다 —
    # 안 그러면 이후 카드 스탬프·verdict 지문이 이번 런의 첫 asset 에 묶여, 재요청
    # 카드가 '이미 이행됨'으로 잠기고 새 분석의 판정 영속이 거부된다
    # (#analysis-inputs-latest-attempt).
    if run_context is not None:
        existing = getattr(run_context, "analysis_inputs", None)
        if existing is None or existing[0] != asset["id"]:
            inputs = await main_flow.get_session_inputs(session_id)
            if inputs is not None:
                run_context.analysis_inputs = inputs
                if run_id is not None:
                    await main_flow.set_run_analysis_inputs(
                        run_id=run_id,
                        asset_id=inputs[0],
                        address_id=inputs[1],
                    )
    # 보안 스캔 가드: 사용자 업로드 원본은 clean(또는 not_required)일 때만 분석한다.
    # pending 은 설정(agent_allow_unscanned_floorplans)이 허용할 때만. infected 등은 항상
    # 차단 — 미검사 콘텐츠를 HF 로 전달하지 않는다(#scan-gate).
    if not scan_allows_analysis(asset, settings):
        return _result(
            False,
            error_code="SEGMENTATION_NOT_SCANNED",
            summary="도면 보안 검사가 끝난 뒤 분석할 수 있습니다.",
        )
    signed = await storage.sign_object_url(
        settings,
        bucket=asset["bucket"],
        object_path=asset["object_key"],
        operation="sign_floorplan_asset",
    )
    if not signed:
        return _result(
            False,
            error_code="SEGMENTATION_ENDPOINT_UNAVAILABLE",
            summary="도면 접근 URL 발급에 실패했습니다.",
        )
    if progress is not None:
        progress("도면에서 벽과 공간을 찾고 있어요")
    result = await segment_floorplan_impl(
        image_url=signed, settings=settings, client=client, progress=progress
    )
    if not result.get("ok"):
        return result
    work_plan = "/work/" in str(asset.get("object_key"))
    no_targets = "준공도면에서 벽과 창호를 구분하기 어려워요. 전문가 확인이 필요해요."
    asset_id = asset["id"]

    async def store_empty(outcome: dict[str, Any]) -> dict[str, Any]:
        # 검출 0 인 **완료된** 분석도 빈 산출로 영속한다(#empty-analysis-persist) —
        # wall_objects 키가 없으면 다음 턴 세션 상태가 '분석 진행/대기(재요청 금지)'로
        # 오인해, 같은 턴 재요청이 유실됐을 때 사용자가 갇힌다. asset 지문으로 조건부
        # 병합해(#analysis-merge-fingerprint) 그 사이 교체된 새 도면을 덮지 않는다.
        try:
            await main_flow.merge_judgment_schema(
                session_id=session_id,
                owner_user_id=owner_user_id,
                owner_is_anonymous=owner_is_anonymous,
                patch={
                    "wall_objects": [],
                    "space_objects": [],
                    "window_objects": [],
                    # 같은 asset 의 이전 분석이 남긴 VLM 관찰도 이번(빈) 런 기준으로
                    # 소거한다 — 아무것도 못 찾은 분석에 옛 관찰이 붙지 않게
                    # (#vlm-freshness).
                    "vlm_supplement": None,
                },
                expected_asset_id=asset_id,
            )
        except ZippinException as exc:
            if exc.code == "ANALYSIS_INPUT_STALE":
                # 검출 0 은 이미 교체된 옛 도면의 결과다 — '후보 0' 요약을 돌려주면
                # 에이전트가 멀쩡한 새 도면을 두고 또 재업로드를 요청한다. 새 도면
                # 재분석 흐름으로 유도한다(비어 있지 않은 분기와 동일 처리).
                return _result(
                    False,
                    error_code="SEGMENTATION_STALE_INPUT",
                    summary=(
                        "분석 중에 도면이 새 도면으로 교체되어 이 결과는 저장하지 "
                        "않았어요. 새 도면으로 다시 분석해 주세요."
                    ),
                )
            log.warning(
                "segmentation_judgment_persist_failed", session_id=str(session_id)
            )
        except Exception:  # noqa: BLE001 - 영속 실패는 분석 자체를 무르지 않는다
            log.warning(
                "segmentation_judgment_persist_failed", session_id=str(session_id)
            )
        return outcome

    if not result.get("regions"):
        if work_plan:
            return await store_empty(
                {**result, "summary": no_targets, "overlay_emitted": False}
            )
        return await store_empty(result)
    # 분석 성공 — 오버레이 카드 방출 + 공통 판단 스키마(wall/space objects) 누적 + LLM
    # 반환분에서 좌표 제거(컨텍스트 leanness). 카드 방출/판단 누적 실패는 분석 자체를
    # 무르지 않는다(best-effort) — 좌표 없는 요약만 LLM 에 돌려도 흐름은 유지된다.
    regions = result.get("regions") or []
    # 후처리: 겹치는 같은-클래스 엔티티를 하나로 병합(세그멘테이션이 한 벽을 여러 조각으로
    # 쪼개 오버레이가 겹치던 문제 정리). 이후 VLM/오버레이/선택이 모두 병합본 기준.
    regions = _merge_overlapping_regions(regions)
    # 내력벽 우선(#rc-priority): RC 와 면적이 겹치는 비내력 판정은 그 영역만큼 무시한다.
    regions = _suppress_rc_overlapped_nonbearing(regions)
    image = result.get("image")
    # 원본 이미지 크기를 asset 에 기록(best-effort, #asset-dimensions) — 카드 이력 없이
    # 판단객체만으로 오버레이를 재구성할 때 같은 좌표계를 쓰게 한다.
    if isinstance(image, dict):
        w, h = image.get("width"), image.get("height")
        if isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0:
            with contextlib.suppress(Exception):
                await main_flow.set_floorplan_asset_dimensions(
                    asset_id=asset["id"], width_px=w, height_px=h
                )

    # AI-002 VLM 문맥 해석 — 도면 이미지로 Mask2Former 레이블을 보완(실패 시 None=단독 degrade).
    supplement: dict[str, Any] | None = None
    if progress is not None:
        progress("벽의 종류와 도면 구성을 확인하고 있어요")
    with contextlib.suppress(Exception):
        from .vlm import interpret_floorplan_impl

        supplement = await interpret_floorplan_impl(
            image_url=signed, regions=regions, image=image, settings=settings
        )

    # VLM 이 "평면도가 아니다(is_floorplan=false)"라고 판단하면, 사진·스크린샷 등에서 나온
    # 오탐 영역으로 오버레이/판정까지 흘러가지 않게 여기서 degrade 한다 — 다른(진짜) 도면을
    # 요청하도록 ok=false 로 돌린다(#not-floorplan).
    if supplement is not None and supplement.get("is_floorplan") is False:
        invalid = _result(
            False,
            error_code="SEGMENTATION_NOT_FLOORPLAN",
            summary="준공도면을 분석하기 어려워요. 전문가 확인이 필요해요."
            if work_plan
            else (
                "업로드하신 이미지가 평면도가 아닌 것 같아요. 우리 집 한 세대의 벽 두께가 "
                "그려진 단위세대 평면도 이미지를 전체가 보이게 올려 주세요."
            ),
        )
        # A failed recheck of an attached Work drawing must not leave an
        # earlier selection available for a new report on that same drawing.
        return await store_empty(invalid) if work_plan else invalid

    # 분석 성공(세그멘테이션 + VLM 평면도 검증 통과) 시에만 status 를 analyzing 으로 전진한다 —
    # 서명/엔드포인트/도면판정/not-floorplan 실패로 early-return 하는 경로에서 배지가 analyzing
    # 에 stuck 되지 않게(리뷰 지적). 직후 merge_judgment_schema 가 awaiting_overlay 로 전진한다.
    # 분석하던 asset 이 여전히 선택돼 있을 때만 — 분석 중 교체가 재개(floorplan_selected)한
    # 배지를 이 stale 전이가 다시 밀어 올리지 않게(#advance-recheck-asset).
    await main_flow.advance_session_status(
        session_id=session_id,
        target="analyzing",
        reason="segmentation_succeeded",
        only_if_selected_asset=asset["id"],
    )

    # AI-003 정합성 검증·정규화 — VLM 교정(reclassifications)을 regions 에 머지한다.
    if progress is not None:
        progress("분석 결과를 도면 위에 정리하고 있어요")
    vlm_ids: set[str] = set()
    if supplement and supplement.get("reclassifications"):
        by_id = {r.get("region_id"): r for r in regions if isinstance(r, dict)}
        reclassified = False
        for rc in supplement["reclassifications"]:
            reg = by_id.get(rc.get("object_id"))
            if reg is not None:
                reg["class_name"] = rc["new_label"]  # VLM 교정 적용
                reg["source_engine"] = "VLM"
                vlm_ids.add(rc["object_id"])
                reclassified = True
        if reclassified:
            # 교정으로 **클래스가 같아진 조각들**을 다시 병합한다(#remerge-after-vlm).
            # 1차 병합은 클래스별로 묶으므로, 한 벽의 타일 조각이 서로 다른 클래스로
            # 나왔다면 그때는 남남으로 남는다. VLM 이 그 불일치를 정리해 같은 클래스로
            # 만들면 비로소 하나로 합칠 수 있고, 그러지 않으면 오버레이에 같은 벽이 둘로
            # 뜨고 개수도 부풀려진다. id 접두사를 달리해 1차 병합 id 와의 충돌을 피하고,
            # VLM 출처는 병합본에 보존된다.
            regions = _merge_overlapping_regions(regions, id_prefix="vlm-merged")
            # VLM 이 벽을 RC 로(또는 RC 이웃으로) 교정하면 새 겹침이 생길 수 있다 —
            # 내력벽 우선 규칙을 재적용한다(#rc-priority).
            regions = _suppress_rc_overlapped_nonbearing(regions)
            # 병합으로 region_id 가 바뀌므로 출처는 id 목록이 아니라 region 자체에서 읽는다.
            vlm_ids = {
                str(r.get("region_id"))
                for r in regions
                if isinstance(r, dict) and r.get("source_engine") == "VLM"
            }

    # VLM 영역별 평가는 1차 병합 id 기준이다 — 교정 재병합/RC 잘라내기로 바뀐 최종 id 에
    # 옮겨 붙인다. 안 그러면 선택 벽에 위치·의견이 붙지 않는다(#assessment-remap).
    if supplement and supplement.get("region_assessments"):
        from .vlm import remap_region_assessments

        supplement["region_assessments"] = remap_region_assessments(
            supplement["region_assessments"], regions
        )

    walls, spaces, windows = build_judgment_objects(regions, vlm_ids=vlm_ids)
    patch: dict[str, Any] = {
        "wall_objects": walls,
        "space_objects": spaces,
        "window_objects": windows,
    }
    # 재분석은 region id 를 새로 만든다(병합 merged:N, RC 억제의 드롭/분할, VLM 재병합).
    # 저장된 선택(selected_walls/windows)의 프루닝은 여기서 하지 않는다 —
    # merge_judgment_schema 가 wall/window_objects 패치를 영속하는 **같은 행잠금
    # 트랜잭션에서** 새 선택 가능 id 와의 교집합으로 줄인다(#atomic-merge-prune).
    # 도구 쪽에서 미리 읽어 patch 에 실으면, 그 스냅숏과 영속 사이에 옛 카드 제출이
    # 끼어드는 창이 생긴다(#stale-overlay-submission 의 잔여 race).
    # VLM 산출은 **항상** patch 에 싣는다(None 포함, 계약상 nullable) — 같은 asset 의
    # 재분석에서 이번 런에 VLM 이 없었는데 이전 런의 관찰/보정이 남아 있으면, 세션
    # 상태·룰 힌트가 서로 다른 런의 산출을 섞어 쓴다(#vlm-freshness).
    patch["vlm_supplement"] = supplement
    # **판단객체를 먼저 영속하고, 성공했을 때만 오버레이 카드를 방출한다**
    # (#persist-before-emit). 카드를 먼저 내보내면 사용자가 즉시 제출했을 때
    # PATCH /selected-walls 가 아직 옛 wall_objects 로 검증해 새 카드가
    # SELECTION_STALE 로 만료 표시되고, 영속이 끝내 실패하면 그 카드는 영영 제출
    # 불가가 된다 — 방출된 오버레이는 항상 그 즉시 제출 가능해야 한다.
    judgment_persisted = True
    try:
        await main_flow.merge_judgment_schema(
            session_id=session_id,
            owner_user_id=owner_user_id,
            owner_is_anonymous=owner_is_anonymous,
            patch=patch,
            # 분석이 도는 동안(수 분) 다른 탭/재제출 카드가 도면을 교체했을 수 있다 —
            # 분석을 시작한 asset 이 여전히 선택돼 있을 때만 산출을 영속한다
            # (#analysis-merge-fingerprint). 교체됐으면 이 결과는 옛 도면의 것이므로
            # 버리고, 에이전트에게 재분석을 유도한다.
            expected_asset_id=asset["id"],
        )
    except ZippinException as exc:
        if exc.code == "ANALYSIS_INPUT_STALE":
            return _result(
                False,
                error_code="SEGMENTATION_STALE_INPUT",
                summary=(
                    "분석 중에 도면이 새 도면으로 교체되어 이 결과는 저장하지 "
                    "않았어요. 새 도면으로 다시 분석해 주세요."
                ),
            )
        judgment_persisted = False
        log.warning("segmentation_judgment_persist_failed", session_id=str(session_id))
    except Exception:  # noqa: BLE001 - 영속 실패는 분석 자체를 무르지 않는다(best-effort)
        judgment_persisted = False
        log.warning("segmentation_judgment_persist_failed", session_id=str(session_id))

    overlay_emitted = False
    # 벽·창호(선택 가능 객체)가 하나도 없으면 오버레이를 내지 않는다 — 공간만 잡힌
    # 도면에 비인터랙티브 오버레이를 띄우면, 같은 턴의 재업로드 안내(#no-overlay-for-
    # empty-analysis)와 화면이 모순되고 에이전트도 overlay_emitted=true 를 '고를 수
    # 있는 카드가 떴다'로 오독한다. 검출 상세는 요약·세션 상태로 충분하다.
    selectable_found = bool(walls or windows)
    if (
        judgment_persisted
        and selectable_found
        and run_context is not None
        and run_id is not None
    ):
        from .domain import emit_ui_component_impl

        # 오버레이는 머지된(VLM 교정 반영) regions 로 띄운다.
        spec = build_overlay_spec(
            asset_id=asset["id"], image=image, regions=regions, supplement=supplement
        )
        try:
            await emit_ui_component_impl(
                run_context=run_context, run_id=run_id, components=[spec]
            )
            overlay_emitted = True
        except Exception:  # noqa: BLE001 - 방출 실패는 분석을 무르지 않는다
            # emit 은 in-memory 버퍼에 먼저 넣고 내구 버퍼(pending_ui)에 쓴다 — 내구
            # 쓰기가 실패해도 in-memory 에 들어갔으면 이번 스트림의 drain 이 카드를
            # 첨부한다. 그때 False 를 돌리면 에이전트가 "오버레이 없음"으로 재시도해
            # 카드가 중복되거나 안내가 모순된다 — **버퍼 도달 여부**로 판정한다
            # (#emit-flag-from-buffer).
            overlay_emitted = spec in getattr(run_context, "pending_ui_components", [])

    # 요약 — 세그멘테이션 + VLM 보완. ANALYSIS_LOW_CONFIDENCE(0.6 미만)면 재확인 권장.
    #
    # 요약은 **병합·VLM 교정이 끝난 최종 regions 로 다시 만든다**(#summary-after-merge).
    # segment_floorplan_impl 이 낸 요약은 원시 predictions 기준이라, v4 타일 추론에서
    # 한 벽이 경계로 쪼개져 온 조각들이 그대로 세어진다 — 그 값을 그대로 쓰면 에이전트가
    # "비내력벽 후보 5곳"이라 말하는데 오버레이엔 선택 가능한 벽이 2곳만 보이는 불일치가
    # 난다. VLM 교정으로 클래스가 바뀐 것도 여기서 함께 반영된다.
    counts = _counts_by_class(regions)
    # 도면 판독이 달리 본 비내력벽 후보는 화면이 미확정 벽으로 보여 준다(#hold-hint).
    # 요약의 개수도 화면과 같게 센다.
    doubted = len(
        expert_check_walls({"wall_objects": walls, "vlm_supplement": supplement})
    )
    if doubted:
        counts["wall_nonbearing"] = counts.get("wall_nonbearing", 0) - doubted
        counts["wall_unknown"] = counts.get("wall_unknown", 0) + doubted
    summary = summarize_counts(counts)
    from .vlm import is_low_confidence

    low_conf = is_low_confidence(supplement)
    if supplement:
        summary = (summary or "") + " VLM 문맥 검토도 함께 반영했어요."
        if vlm_ids:
            summary += f" (벽 {len(vlm_ids)}곳은 이미지 기준으로 분류를 보정했어요.)"
        if low_conf:
            summary += " 다만 분석 신뢰도가 낮아 재확인이 필요할 수 있어요."
    if work_plan and not selectable_found:
        summary = no_targets
    # LLM 반환은 **최소·생활어 요약만** 싣는다. 좌표·instances·VLM notes/confidence/
    # reclassify 같은 원시 분석값은 절대 싣지 않는다 — 모델이 그 raw 데이터를 받으면 답변
    # 본문에 JSON/분석 덤프로 그대로 토해 내(스트리밍 중 raw JSON 이 보이고 끝나서야 카드가
    # 뜸) B2C 경험을 깬다(#no-analysis-dump). 상세는 오버레이 카드가 보여 주고, VLM 관찰은
    # 다음 턴 '[현재 세션 상태]' 스냅샷으로 에이전트에 전달돼 설명에 쓰인다.
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": True,
        "summary": summary,
        # 실제 방출 여부(#persist-before-emit) — 영속 실패로 카드를 안 냈으면 False.
        # 에이전트는 False 면 오버레이 안내 대신 재분석/재시도 흐름을 탄다.
        "overlay_emitted": overlay_emitted,
        "region_count": len(regions),
        "analysis_low_confidence": low_conf,
    }


async def segment_floorplan_impl(
    *,
    image_url: str,
    settings: "Settings",
    client: httpx.AsyncClient | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """엔드포인트 호출 + 실패 분류. segmentation-result 형태 dict 반환(raise 안 함).

    응답 시간 초과는 **한 번 자동으로 다시 시도**한다(#segmentation-timeout-retry).
    잠든 엔드포인트가 503 없이 연결만 받고 깨어나는 동안 첫 요청이 시간 초과로 끝나는
    일이 운영에서 확인됐다. 예전에는 실패를 돌려준 뒤 모델이 도구를 다시 불러, 고객은
    실패 안내를 본 다음 말없이 재시도가 이어졌다. 이제는 실패를 알리기 전에 여기서
    다시 시도하고, 다시 시도한다는 사실을 진행 안내로 내보낸다. 두 번째도 시간 초과면
    ``auto_retried=True`` 와 함께 실패를 돌려준다.
    """

    endpoint = settings.hf_segmentation_endpoint_url
    if not endpoint:
        return _result(
            False,
            error_code="SEGMENTATION_ENDPOINT_UNAVAILABLE",
            summary="세그멘테이션 엔드포인트가 설정되지 않았습니다(미배포).",
        )

    # SSRF/세션 경계 가드 — 임의 URL 을 우리 bearer 와 함께 HF 로 보내지 않는다.
    if _image_url_rejected(image_url, settings):
        return _result(
            False,
            error_code="SEGMENTATION_BAD_REQUEST",
            summary="허용되지 않은 이미지 URL 입니다(허용 호스트의 https 자산만 가능).",
        )

    headers: dict[str, str] = {}
    if settings.hf_segmentation_token:
        headers["Authorization"] = f"Bearer {settings.hf_segmentation_token}"

    max_wait = settings.hf_segmentation_cold_start_max_wait_seconds
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=settings.hf_segmentation_timeout_seconds)
    try:
        # 콜드스타트 재시도 예산은 **첫 503 부터의 wall-clock**(기본 120초)이다 — 횟수
        # 예산은 Retry-After 힌트가 개입하면 실제 대기 시간이 불투명해진다. GPU 웨이크가
        # 약 26초이므로 세션 시작 핑 직후 제출돼도 이 예산 안에서 서빙이 시작된다.
        cold_start_deadline: float | None = None
        timeouts = 0
        while True:
            try:
                # 모델 카드 계약: inputs 는 data URL/base64/HTTP(S) URL 중 하나. 우리는
                # 스토리지 서명 URL(1h TTL)을 그대로 inputs 로 넘긴다 — 핸들러가 HTTP(S)
                # URL 을 디코드한다(백엔드에서 별도 다운로드/base64 불필요).
                #
                # 리사이즈 파라미터는 **절대 넘기지 않는다**(#v4-original-resolution).
                # v4 는 원본 픽셀을 타일로 잘라 추론하는 전제라, 입력을 축소하면 성능이
                # 붕괴한다(structure mean IoU 0.672 → 0.0007). tile_size/tile_overlap 도
                # 학습값이라 건드리지 않고 핸들러 기본값(1536/256)을 쓴다.
                #
                # 대신 max_tiles 로 **작업량 상한을 명시**한다(#tile-budget). 원본을 그대로
                # 보내는 이상 픽셀 수가 곧 비용인데, 업로드 게이트는 인코딩 크기(50MiB)만
                # 보므로 고압축 이미지가 디코드 후 거대한 캔버스로 펼쳐지면 타일 루프가
                # 폭주한다. 초과 시 핸들러가 추론 전에 거절(400 → BAD_REQUEST)해 에이전트가
                # 곧바로 degrade 한다 — 긴 타임아웃을 끝까지 태우지 않는다.
                resp = await client.post(
                    endpoint,
                    json={
                        "inputs": image_url,
                        "parameters": {
                            "threshold": _resolve_threshold(settings),
                            "mask_threshold": settings.hf_segmentation_mask_threshold,
                            "max_tiles": settings.hf_segmentation_max_tiles,
                        },
                    },
                    headers=headers,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                return _result(
                    False,
                    error_code="SEGMENTATION_ENDPOINT_UNAVAILABLE",
                    summary="엔드포인트에 연결할 수 없습니다(미배포/DNS).",
                )
            except httpx.TimeoutException:
                timeouts += 1
                if timeouts <= SEGMENTATION_TIMEOUT_RETRIES:
                    log.warning("segmentation_timeout_retry", attempt=timeouts)
                    if progress is not None:
                        progress(TIMEOUT_RETRY_PROGRESS)
                    continue
                failed = _result(
                    False,
                    error_code="SEGMENTATION_TIMEOUT",
                    summary="추론 시간이 초과되었습니다.",
                )
                # 서버가 이미 다시 시도했다 — 모델이 같은 턴에 또 부르지 않게 알린다.
                failed["auto_retried"] = True
                return failed
            except httpx.RequestError:
                # ReadError/RemoteProtocolError 등(연결 리셋·중도 끊김) 도 raise 하지
                # 않고 구조화 에러로 degrade — 런 전체가 AGENT_RUNTIME_ERROR 되지 않게.
                return _result(
                    False,
                    error_code="SEGMENTATION_UPSTREAM_ERROR",
                    summary="세그멘테이션 요청이 전송/응답 중 실패했습니다.",
                )

            status = resp.status_code
            if status == 404:
                return _result(
                    False,
                    error_code="SEGMENTATION_ENDPOINT_UNAVAILABLE",
                    summary="엔드포인트가 아직 배포되지 않았습니다(404).",
                )
            if status == 503:
                now = time.monotonic()
                if cold_start_deadline is None:
                    cold_start_deadline = now + max_wait
                    if progress is not None:
                        progress(COLD_START_PROGRESS)
                if now >= cold_start_deadline:
                    failed = _result(
                        False,
                        error_code="SEGMENTATION_COLD_START_TIMEOUT",
                        summary="콜드스타트 대기 한도를 초과했습니다.",
                    )
                    # 서버가 이미 한도까지 기다렸다 — 모델이 같은 턴에 또 불러 고객을 두 배로
                    # 기다리게 하거나 상담으로 넘기지 않게, 시간 초과와 같은 신호를 준다.
                    failed["auto_retried"] = True
                    return failed
                delay = _retry_delay(
                    resp, settings.hf_segmentation_cold_start_poll_seconds
                )
                # 남은 예산 이내로 캡 — 마지막 재시도가 예산 끝에서 한 번 더 나간다.
                await asyncio.sleep(min(delay, cold_start_deadline - now))
                continue
            if status in (400, 422):
                return _result(
                    False,
                    error_code="SEGMENTATION_BAD_REQUEST",
                    summary="세그멘테이션 요청이 거부되었습니다.",
                )
            if status >= 500:
                return _result(
                    False,
                    error_code="SEGMENTATION_UPSTREAM_ERROR",
                    summary=f"세그멘테이션 업스트림 오류({status}).",
                )
            if status >= 400:
                return _result(
                    False,
                    error_code="SEGMENTATION_BAD_REQUEST",
                    summary=f"세그멘테이션 요청 오류({status}).",
                )

            try:
                data = resp.json()
            except Exception:  # noqa: BLE001
                return _result(
                    False,
                    error_code="SEGMENTATION_BAD_RESPONSE",
                    summary="응답 JSON 파싱에 실패했습니다.",
                )
            return _parse_ok(data, expected_vocab=_expected_vocab_version(settings))
    finally:
        if owns_client:
            await client.aclose()
