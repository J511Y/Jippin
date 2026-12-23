"""에이전트 세션 라우터 Pydantic 계약 (CMP-DIRECT).

JSON Schema 정본은 ``packages/contracts/schemas/agent-*.schema.json`` 이다. 본
모듈은 라우터 입출력용 서버측 모델로, chat.py 와 같은 패턴을 따른다.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..agent import followups

# 요청 메모리/chat_messages row/LLM 호출 비대화 방지용 서버측 상한(계약 maxLength 와 동일).
MAX_AGENT_MESSAGE_CHARS = 8000


class AgentUserMessage(BaseModel):
    """클라이언트가 만들 수 있는 유일한 메시지 — role=user.

    계약상 ``role`` 은 required(const "user") 다 — default 를 두지 않아 누락/오류
    role 을 422 로 거절한다(서버 경계를 계약과 일치시킨다). 계약의 additionalProperties
    :false 와 맞추려 extra="forbid" 로 미지원 필드를 거절한다.
    """

    model_config = ConfigDict(extra="forbid")

    role: Literal["user"] = Field(...)
    content: str = Field(min_length=1, max_length=MAX_AGENT_MESSAGE_CHARS)


class AgentRunStartRequest(BaseModel):
    """`POST /sessions/{id}/agent/runs` body — agent-run-request 계약 정합.

    ``schema_version`` required, ``metadata`` optional. 계약과 동일하게 extra 필드를
    forbid 한다(미지원 필드를 조용히 버리지 않고 422).
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = Field(...)
    message: AgentUserMessage
    metadata: dict[str, Any] | None = None


class AgentRunResumeRequest(BaseModel):
    """`POST /sessions/{id}/agent/runs/{run_id}/resume` body.

    ``message`` 는 선택이다: 값이 있으면 awaiting_input 후속 입력으로 처리하고, 없으면
    (no-message reconnect) 끊긴 in-flight 런을 체크포인트에서 이어 받기만 한다 —
    클라이언트가 drop 복구(reconnect)와 새 입력(reply)을 명확히 구분하게 한다(#reconnect).
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = Field(...)
    message: AgentUserMessage | None = None
    metadata: dict[str, Any] | None = None


class AgentActivityStep(BaseModel):
    """한 답변(또는 답변 없이 끝난 입력)에 속한 도구 작업 한 단계.

    도구 식별자와 성공/실패만 싣는다 — 입력·출력·오류 코드는 내려가지 않는다. 고객용
    문구와 숨김 분류는 프론트 ``tool-labels`` 가 맡는다(SSE ``tool_step`` 과 같은 계약).
    """

    id: uuid.UUID
    tool: str
    status: Literal["succeeded", "failed"]


class AgentMessageItem(BaseModel):
    """채팅 transcript 한 줄(마운트 복원용). chat_messages 투영의 안전 필드만 노출."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    ui_components: list[Any] = Field(default_factory=list)
    created_at: datetime
    # True only for a user turn whose following reply the server retired.
    reply_retired: bool = False
    # 에이전트가 이 답변에 붙인 이어서 물을 질문. 서버가 쓴 assistant 행에서만 읽는다.
    suggested_questions: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _suggested_from_metadata(cls, row: Any) -> Any:
        if isinstance(row, dict):
            return {
                **row,
                followups.METADATA_KEY: followups.from_metadata(row.get("metadata"))
                if row.get("role") == "assistant"
                else [],
            }
        return row

    # 이 메시지에 속한 작업 내역(새로고침 뒤에도 답변과 함께 남는다). 없으면 빈 배열.
    activity: list[AgentActivityStep] = Field(default_factory=list)


class AgentMessageHistoryResponse(BaseModel):
    """`GET /sessions/{id}/agent/messages` — 시간순 user/assistant 메시지."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    messages: list[AgentMessageItem]


class AgentRunStatusResponse(BaseModel):
    """`GET /sessions/{id}/agent/runs/{run_id}` — agent_runs row 투영."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    schema_version: Literal["1.0.0"] = "1.0.0"
    id: uuid.UUID
    session_id: uuid.UUID
    thread_id: uuid.UUID
    status: str
    model: str
    current_step: str | None
    langsmith_run_url: str | None
    error_code: str | None
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
