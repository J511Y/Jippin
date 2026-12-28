"""에이전트 세션 라우터 — SSE 스트리밍(CMP-DIRECT).

엔드포인트(prefix ``/sessions``):
- ``POST   /{id}/agent/runs``                 런 시작 → SSE 스트림
- ``POST   /{id}/agent/runs/{run_id}/resume`` 후속 입력으로 재개 → SSE 스트림
- ``POST   /{id}/agent/runs/{run_id}/interrupt`` 런 취소
- ``GET    /{id}/agent/runs/{run_id}``        런 상태(재연결용, 재스트림 없음)

브라우저는 api.jippin.ai 로 직접 연결한다(Vercel 우회). EventSource 는 헤더를 못
실으므로 클라이언트는 fetch+ReadableStream POST + Authorization 헤더로 연결한다.
런 루프는 요청 커넥션과 분리된 DB 경로(main_flow→get_engine 풀러)로 기록한다.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import StreamingResponse

from ..agent.runner import AgentRunner
from ..agent.warmup import maybe_warm_segmentation
from ..auth.request_token import RequestUser, require_supabase_request_user
from ..config import get_settings
from ..errors import ZippinException
from ..logging import get_logger
from ..schemas.agent import (
    AgentMessageHistoryResponse,
    AgentMessageItem,
    AgentRunResumeRequest,
    AgentRunStartRequest,
    AgentRunStatusResponse,
)
from ..services import main_flow, session_activity

logger = get_logger("zippin.agent")
router = APIRouter(prefix="/sessions", tags=["agent"])

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    # nginx/프록시 버퍼링 차단 — SSE 가 즉시 flush 되도록.
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


def _require_agent_ready(request: Request) -> None:
    """체크포인터 스키마 누락 등 fail-safe 비활성화 시 503(lifespan 이 설정)."""

    if not getattr(request.app.state, "agent_ready", True):
        raise ZippinException(
            "Agent is temporarily unavailable.",
            code="AGENT_UNAVAILABLE",
            http_status=503,
        )


@router.post("/{session_id}/agent/runs")
async def start_agent_run(
    payload: AgentRunStartRequest,
    request: Request,
    session_id: uuid.UUID = Path(...),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> StreamingResponse:
    _require_agent_ready(request)
    # 런 시작 = 세션이 활성이라는 확실한 신호 — 웨이크업 핑으로 도면 추론 엔드포인트를
    # 깨워 두거나 idle 타이머를 리셋한다(스로틀·fire-and-forget, 런 흐름 비블로킹).
    maybe_warm_segmentation(get_settings())
    # 활성 런 빠른 409 사전판정(읽기). 실제 row 는 generator 안에서 만든다 — 스트림이
    # 시작 안 되면(클라이언트가 본문 iterate 전에 끊김) row 를 미리 만들어 두면 generator
    # 의 try/finally 가 안 돌아 pending 고아가 남아 다음 send 를 막는다(#pre-stream-orphan).
    # 헤더 노출 후 generator insert 전의 이른 /interrupt 레이스는 cancel_agent_run 의
    # cancelled 톰스톤 + 멱등 create 가 처리한다(#early-interrupt-race).
    active = await main_flow.get_active_agent_run(
        session_id=session_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
    )
    if active is not None:
        # 활성 런 id/상태를 details 로 알려 클라이언트가 resume/interrupt 로 복구할 수
        # 있게 한다(헤더를 못 받은 새 탭/유실 케이스 #active-run-recovery).
        raise ZippinException(
            "An agent run is already active for this session.",
            code="AGENT_RUN_ALREADY_ACTIVE",
            http_status=409,
            details={"active_run_id": str(active["id"]), "status": active["status"]},
        )
    run_id = uuid.uuid4()
    logger.info("agent_run_started", session_id=str(session_id), run_id=str(run_id))
    runner = AgentRunner(
        session_id=session_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
        run_id=run_id,
    )
    generator = runner.stream(
        user_message=payload.message.content,
        metadata=payload.metadata,
        is_disconnected=request.is_disconnected,
        create_run=True,
    )
    # 클라이언트가 resumable 종료(interrupted/awaiting_input) 후 /resume 를 호출할 수
    # 있도록 run_id 를 헤더로 노출한다(SSE 본문 파싱 전에 읽힘). CORS expose 필요.
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={**_SSE_HEADERS, "X-Agent-Run-Id": str(run_id)},
    )


@router.post("/{session_id}/agent/runs/{run_id}/resume")
async def resume_agent_run(
    payload: AgentRunResumeRequest,
    request: Request,
    session_id: uuid.UUID = Path(...),
    run_id: uuid.UUID = Path(...),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> StreamingResponse:
    _require_agent_ready(request)
    # 런 재개도 세션 활성 신호 — start_agent_run 과 같은 웨이크업 핑(스로틀).
    maybe_warm_segmentation(get_settings())
    # 빠른 사전판정(읽기) — resumable 아니거나 없으면 409/404. 실제 원자적 점유는
    # generator 안에서 한다(claim_resumable_agent_run) — 스트림이 시작 안 되면
    # finally 가 running 으로 남은 row 를 풀어 주도록(#resume-claim-orphan). 동시
    # resume race 는 generator 의 조건부 claim 이 최종적으로 막는다.
    run = await main_flow.get_agent_run(
        session_id=session_id,
        run_id=run_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
    )
    if run["status"] not in ("awaiting_input", "interrupted"):
        raise ZippinException(
            "Run is not resumable.",
            code="AGENT_RUN_NOT_RESUMABLE",
            http_status=409,
        )
    logger.info("agent_run_resumed", session_id=str(session_id), run_id=str(run_id))
    runner = AgentRunner(
        session_id=session_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
        run_id=run_id,
    )
    generator = runner.stream(
        # message 없음(no-message reconnect) → 끊긴 런을 이어 받기만 한다.
        user_message=payload.message.content if payload.message else None,
        is_disconnected=request.is_disconnected,
        resume=True,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={**_SSE_HEADERS, "X-Agent-Run-Id": str(run_id)},
    )


@router.post(
    "/{session_id}/agent/runs/{run_id}/interrupt",
    response_model=AgentRunStatusResponse,
)
async def interrupt_agent_run(
    session_id: uuid.UUID = Path(...),
    run_id: uuid.UUID = Path(...),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> AgentRunStatusResponse:
    # 조건부 취소 — status read 이후 자연 종료되는 race 에서 terminal 을 덮어쓰지
    # 않는다(이미 terminal 이면 그 row 를 그대로 반환, idempotent).
    row = await main_flow.cancel_agent_run(
        session_id=session_id,
        run_id=run_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
    )
    logger.info("agent_run_interrupted", session_id=str(session_id), run_id=str(run_id))
    return AgentRunStatusResponse.model_validate(row)


@router.get(
    "/{session_id}/agent/runs/active",
    response_model=AgentRunStatusResponse,
)
async def get_active_agent_run_status(
    session_id: uuid.UUID = Path(...),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> AgentRunStatusResponse:
    # 세션의 현재 활성 런 조회(재연결/복구용). `/active` 는 `/{run_id}` 보다 먼저
    # 선언해 uuid path 로 가려지지 않게 한다.
    active = await main_flow.get_active_agent_run(
        session_id=session_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
    )
    if active is None:
        raise ZippinException(
            "No active agent run for this session.",
            code="AGENT_RUN_NOT_ACTIVE",
            http_status=404,
        )
    return AgentRunStatusResponse.model_validate(active)


@router.get(
    "/{session_id}/agent/messages",
    response_model=AgentMessageHistoryResponse,
)
async def get_agent_message_history(
    session_id: uuid.UUID = Path(...),
    after: uuid.UUID | None = Query(
        default=None,
        description="이 메시지 id 뒤의 메시지만 반환(병합 조회 커서). 세션에 없으면 무시.",
    ),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> AgentMessageHistoryResponse:
    # 마운트/새로고침 시 과거 transcript 복원 — 완료된 런은 resume 스트림이 없어 SSE 로
    # 다시 받을 수 없으므로 영속된 user/assistant 메시지를 돌려준다(#load-history-on-mount).
    # ``after`` 는 활성 런 대기 후 새 턴만 합치는 프론트 병합 조회의 커서(#history-after-cursor).
    rows = await main_flow.list_session_chat_messages(
        session_id=session_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
        after_message_id=after,
    )
    # 각 턴이 한 작업을 그 답변에 붙여 내려 준다(#turn-activity) — 화면이 새로고침 뒤에도
    # "무엇을 했는지"를 답변 옆에 그대로 보여 준다.
    steps = await session_activity.turn_activity(session_id, rows)
    return AgentMessageHistoryResponse(
        messages=[
            AgentMessageItem.model_validate(
                {**row, "activity": steps.get(row["id"], [])}
            )
            for row in rows
        ]
    )


@router.get(
    "/{session_id}/agent/runs/{run_id}",
    response_model=AgentRunStatusResponse,
)
async def get_agent_run_status(
    session_id: uuid.UUID = Path(...),
    run_id: uuid.UUID = Path(...),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> AgentRunStatusResponse:
    run = await main_flow.get_agent_run(
        session_id=session_id,
        run_id=run_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
    )
    return AgentRunStatusResponse.model_validate(run)


@router.get(
    "/{session_id}/agent/steps", response_model=list[session_activity.ActivityStep]
)
async def activity_history(
    session_id: uuid.UUID,
    before: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=100),
    requester: RequestUser = Depends(require_supabase_request_user),
):
    return await session_activity.history(session_id, requester, before, limit)


@router.post(
    "/{session_id}/agent/steps/{step_id}/retry",
    response_model=session_activity.ActivityStep,
)
async def retry_activity(
    session_id: uuid.UUID,
    step_id: uuid.UUID,
    payload: session_activity.RetryRequest,
    requester: RequestUser = Depends(require_supabase_request_user),
):
    return await session_activity.retry(session_id, requester, step_id, payload)


@router.post("/agent/warmup")
async def warmup_segmentation() -> dict[str, bool]:
    """HF 세그멘테이션 엔드포인트 웨이크업 핑(콜드스타트 체감 제거 + 세션 웜 유지).

    프론트(SessionChat)가 두 시점에 부른다 — (1) /sessions/* 진입 1회, (2) 세션이
    활성인 동안(탭이 보이는 동안) 10분 간격 keep-alive. /health 200 이 idle 타이머
    (15분)를 리셋하므로 실추론 없이 세션 동안 웜이 유지되고, 세션을 떠나면 호출이
    멈춰 15분 뒤 자연히 잠든다(scale-to-zero 과금 경계).

    정적 경로(`/sessions/agent/warmup`)라 `/{session_id}/agent/...` 와 충돌하지 않는다.
    로그인 없이 받는다 — 처음 온 방문자는 세션을 만들기 전이라 토큰이 없고, 그때 401 로
    거절하면 가장 필요한 진입 시점의 웨이크업이 걸리지 않는다(우리집 체크 워밍업과 같은
    방식). 부수효과는 HF 스케일업 트리거/idle 리셋뿐이고 고객 정보를 읽거나 돌려주지
    않으며, 프로세스당 스로틀(120초)로 비용을 제한한다. fire-and-forget 이라 즉시 반환한다.
    """

    warmed = maybe_warm_segmentation(get_settings())
    return {"warmed": warmed}
