from __future__ import annotations

from functools import lru_cache
from typing import Annotated
from urllib.parse import urlparse

from pydantic import (
    AliasChoices,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Sealed APP_ENV enum; DB branch selection comes from environment URLs.
# Any other value is treated as a human error signal and blocks boot.
ALLOWED_APP_ENVS: frozenset[str] = frozenset(
    {"development", "test", "staging", "production"}
)

# 알림톡 템플릿 ID 기본값(현재 SOLAPI 콘솔 승인본). 환경변수로 override 가능하되,
# 빈 문자열은 이 기본값으로 되돌린다(Settings._blank_template_to_default).
_DEFAULT_SOLAPI_TEMPLATE_EXPERT_LEAD_RECEIVED = "KA01TP260615064637638M5QKDCkV5cY"
_DEFAULT_SOLAPI_TEMPLATE_QUICK_LEAD_RECEIVED = "KA01TP260615064659016yiyiJPMBPAp"
_DEFAULT_SOLAPI_TEMPLATE_ASSIGNEE_ASSIGNED = "KA01TP260615064924018oPQFFMUCshw"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    app_env: str = Field(default="development")
    log_level: str = Field(default="INFO")
    request_id_header: str = Field(default="x-request-id")
    api_port: int = Field(default=8000)
    api_version: str = Field(default="0.1.0")

    database_url: str | None = Field(default=None)
    database_pool_url: str | None = Field(default=None)

    test_mode: bool = Field(default=False)
    anon_session_ttl_days: int = Field(default=30)
    redis_url: str = Field(default="redis://redis:6379/0")

    # 워크 전용 브리지. 파일 색인용 키와 분리하고 미설정 시 직접 업로드만 제공한다.
    work_floorplan_url: str = ""
    work_floorplan_peer_sha256: str = ""
    work_floorplan_ephemeral: bool = False
    work_floorplan_token: str = Field(default="", repr=False)
    work_floorplan_signing_key: str = Field(default="", repr=False)

    @property
    def work_floorplan_enabled(self) -> bool:
        url = urlparse(self.work_floorplan_url)
        return bool(
            url.hostname
            and not (url.username or url.password or url.query or url.fragment)
            and (
                url.scheme == "https"
                or self.work_floorplan_url == "relay://work"
                or (
                    self.app_env in {"development", "test"}
                    and url.scheme == "http"
                    and url.hostname in {"localhost", "127.0.0.1", "::1"}
                )
            )
            and self.work_floorplan_token != self.work_floorplan_signing_key
            and all(
                len(value) >= 32
                and value.isascii()
                and value.isprintable()
                and not any(c.isspace() for c in value)
                for value in (
                    self.work_floorplan_token,
                    self.work_floorplan_signing_key,
                )
            )
        )

    # 워크의 고객 공개 지역 준비사항 조회(POST {url}/api/jippin/district-guide).
    # 둘 다 있어야 에이전트가 조회 도구를 갖는다. 토큰은 워크 JIPPIN_GUIDE_TOKEN 과 같은 값.
    work_guide_url: str = ""
    work_guide_token: str = Field(default="", repr=False)

    @property
    def work_guide_enabled(self) -> bool:
        url = urlparse(self.work_guide_url)
        token = self.work_guide_token
        return bool(
            url.hostname
            and not (url.username or url.password or url.query or url.fragment)
            and (
                url.scheme == "https"
                or (
                    self.app_env in {"development", "test"}
                    and url.scheme == "http"
                    and url.hostname in {"localhost", "127.0.0.1", "::1"}
                )
            )
            and len(token) >= 32
            and token.isascii()
            and token.isprintable()
            and not any(c.isspace() for c in token)
        )

    # 상담 리드(consultation leads) — CMP-DIRECT.
    # 도로명주소 API 승인키(business.juso.go.kr). 미설정 시 주소 검색 endpoint 가 503.
    juso_confm_key: str | None = Field(default=None)
    juso_api_url: str = Field(
        default="https://business.juso.go.kr/addrlink/addrLinkApi.do"
    )
    # 평면도 첨부 Supabase Storage 버킷명 (migration 0009 와 정합).
    lead_floorplan_bucket: str = Field(default="lead-floorplans")
    # 사전검토 세션 도면 업로드 Supabase Storage 버킷명. 운영자가 버킷 생성 + PUT CORS
    # 설정 필요(인프라 선행). 세그멘테이션은 이 버킷의 서명 URL 만 사용한다.
    session_floorplan_bucket: str = Field(default="session-floorplans")

    # 우리집 체크(home-check) — CODEF 세움터 집합건축물대장 전유부+표제부 조회.
    # 결정 정본: docs/adr/0008-home-check-building-register.md.
    # 인증 = loginType=1 (서비스 소유 단일 세움터 계정). id/password·RSA키·세움터
    # 자격증명은 전부 서버 전용 시크릿(프론트 비노출). 미설정 시 home-check 503.
    codef_client_id: str | None = Field(default=None)
    codef_client_secret: str | None = Field(default=None)
    # CODEF RSA 공개키(PEM 또는 Base64) — password 암호화용(cryptography PKCS1 v1.5).
    codef_public_key: str | None = Field(default=None)
    codef_oauth_url: str = Field(default="https://oauth.codef.io/oauth/token")
    # 정식 base. demo(development.codef.io)는 codef_use_demo=true 로만 전환.
    codef_api_base_url: str = Field(default="https://api.codef.io")
    codef_demo_base_url: str = Field(default="https://development.codef.io")
    codef_use_demo: bool = Field(default=False)
    # 전유부/표제부 공통 기관코드(고정 0008).
    codef_organization: str = Field(default="0008")
    # 서비스 소유 세움터 계정(loginType=1). password 는 RSA 암호화 후 전송 즉시 폐기.
    seumter_id: str | None = Field(default=None)
    seumter_password: str | None = Field(default=None)
    # OAuth access_token 캐시 Redis. 미설정 시 redis_url 공유(OAuth state 패턴과 동일).
    codef_token_redis_url: str | None = Field(default=None)
    # 스크래핑 응답이 느려 1차 300s / 2차(추가인증) 170s 까지 허용.
    codef_request_timeout_first_seconds: int = Field(default=300)
    codef_request_timeout_two_way_seconds: int = Field(default=170)
    # 단일 세움터 계정 보호 서킷브레이커(자격증명/계정잠금 오류 누적 시 차단).
    codef_breaker_error_threshold: int = Field(default=5)
    codef_breaker_window_seconds: int = Field(default=300)
    codef_breaker_open_seconds: int = Field(default=600)
    # 발급 PDF 보관 Supabase Storage 버킷명 (migration 0014 와 정합).
    home_check_doc_bucket: str = Field(default="home-check-docs")

    # 세움터 직결 내재화 (CODEF 대체, ADR-0009). seumteo_enabled=true 면 home-check 가
    # CODEF 대신 세움터 워커(apps/seumteo-worker, Flycast 사설망)를 호출한다. 워커가
    # 로그인·발급·CLIP 리포트 추출·PDF 를 수행하고 CODEF 동형 결과를 돌려준다.
    # 세움터 자격증명(seumter_id/password)은 이 프로세스가 아니라 워커(Fly secrets)에 있다.
    seumteo_enabled: bool = Field(default=False)
    # Flycast URL은 scale-to-zero worker를 깨우는 health probe 전용이다. 긴 발급 요청은
    # ready 확인 후 .internal로 직결해 Flycast 프록시의 요청 상한을 피한다.
    seumteo_worker_url: str | None = Field(
        default="http://jippin-seumteo-worker.flycast"
    )
    # 미설정이면 기존 SEUMTEO_WORKER_URL로 발급까지 수행해 기존 로컬/비-Fly 환경을 보존한다.
    # Fly scale-to-zero 운영은 환경변수로 .internal 직결 URL을 명시한다.
    seumteo_worker_job_url: str | None = Field(default=None)
    seumteo_worker_token: str | None = Field(default=None)
    # 워커 잡 상한(콜드스타트+발급). 워커 job_deadline_ms 보다 넉넉히.
    seumteo_worker_timeout_seconds: int = Field(default=180)
    # 화면 진입 warm-up과 실제 조회 전 ready 가드의 총 대기 예산/폴링 간격.
    # Fly cold-start(Chromium) 뒤 실제 세움터 로그인까지 readiness 가 보장하므로, 둘의 합산
    # 상한을 둔다. 랜딩에서 비동기로 먼저 시작해 정상 UX에서는 이 시간을 기다리지 않는다.
    seumteo_worker_warmup_timeout_seconds: int = Field(default=120)
    seumteo_worker_warmup_poll_seconds: float = Field(default=2.0)
    # 전유부+표제부 통합 잡(/jobs/building-register-bundle) 사용 여부. 워커에 bundle
    # 엔드포인트가 배포된 뒤 수동 검증을 거쳐 켠다(구 워커면 클라이언트가 404 를 보고
    # 기존 2회 순차 호출로 내부 폴백하므로 켜져 있어도 안전).
    seumteo_bundle_enabled: bool = Field(default=False)
    # 통합 잡 HTTP 상한 — 워커 bundle_deadline_ms(180s)보다 넉넉히.
    seumteo_worker_bundle_timeout_seconds: int = Field(default=240)

    # 파트너(서버 간) 건축물대장 발급 API 토큰 (ADR-0012). 사내 업무 시스템 "워크"가
    # /partner/building-registers 를 Bearer 로 호출한다. 미설정이면 해당 라우트 전체가 503.
    partner_api_token: str | None = Field(default=None)

    # 사전검토 PDF 리포트 보관 Supabase Storage 버킷명. 운영자가 버킷 생성 필요
    # (인프라 선행). 발부된 PDF 는 이 버킷에 service-role 로 업로드되고 단기 서명
    # URL 로만 다운로드된다(브라우저에 직접 노출 안 됨).
    session_report_bucket: str = Field(default="session-reports")

    # CMP-609 Phase A 라우터 (sessions/floorplans/chat) 의 운영 노출 가드.
    # `services.main_flow` 는 DB-backed (CMP-608 상당) 로 전환되어 세션 유실
    # 위험은 없지만, Phase A 기능 자체가 미공개 상태이므로 운영 default 는
    # 계속 False 다. 테스트/로컬 dev 만 명시적으로 활성화하고, 출시 시점에
    # 별도 이슈로 켠다.
    phase_a_skeleton_enabled: bool = Field(default=False)

    # ── 에이전트 세션 (사전검토 대화형 에이전트) — CMP-DIRECT ────────────────
    # deepagents(LangGraph) 런타임. 운영 default 는 False — main.py 가
    # agent_enabled 단독으로 agent 라우터를 등록한다(구 phase_a 선행 요구는
    # _validate_agent_checkpointer_url 에서 제거됨 — #stale-phase-prereq).
    # LLM/추적/HF 시크릿은 Fly secrets 로 주입한다(.env.example 의 agent 섹션 참조).
    agent_enabled: bool = Field(default=False)
    # 대화형 에이전트 모델. 2026-08-19 gpt-5.4-mini → gpt-5.6-luna 로 상향(VLM 과 동일
    # 모델이지만 설정은 vlm_model 과 분리 유지 — 독립적으로 되돌릴 수 있게).
    agent_model: str = Field(default="openai:gpt-5.6-luna")
    # ADR-0013. 신규 대화만 분할하며 VLM·확장 판정이 상속하는 agent_model은 바꾸지 않는다.
    agent_sol_percent: int = Field(default=0, ge=0, le=100)
    # 단일 런 wall-clock 상한 — 초과 시 done/error 로 마감하고 체크포인터에 보존.
    # GPU 전환(2026-08-26) 후 세그멘테이션은 콜드스타트 폴링 ≤60s + 추론 ≤60s 로 줄었지만,
    # VLM(60s)·에이전트 왕복·멀티턴 여유로 1200s 를 유지한다 — 바깥 예산이 안쪽 대기
    # (콜드스타트/추론)보다 짧으면 아직 기다릴 수 있는 작업을 런너가 먼저 끊는다.
    agent_run_wallclock_timeout_seconds: int = Field(default=1200)
    # 평면도를 이미 가진 고객에게 주소 찾기 없이 올리는 칸부터 여는 카드(#photo-first).
    # 준공도면 조회가 켜진 환경에서만 의미가 있다. 화면(FloorplanRequestCard)이 카드의
    # ``direct_upload`` 를 읽어 올리는 칸을 열도록 배포된 뒤에 켠다 — 그 전에 켜면
    # 에이전트는 "사진을 올려 주세요"라고 하는데 화면은 주소 찾기를 보여 준다.
    floorplan_direct_upload_enabled: bool = Field(default=False)

    # AI-002 VLM 도면 문맥 해석(SDD §4.4). Mask2Former 레이블을 OpenAI Vision 으로 보완·
    # 정합성 검증한다. 키는 agent 와 공유(openai_api_key). 비활성/실패 시 세그멘테이션
    # 단독으로 degrade(VLM_TIMEOUT). 0.6 미만 신뢰도는 ANALYSIS_LOW_CONFIDENCE 로 재업로드 권장.
    vlm_floorplan_enabled: bool = Field(default=True)
    vlm_floorplan_timeout_seconds: int = Field(default=60)
    # VLM 전용 override(2026-08-19 부터 agent_model 과 분리) — 미설정/빈 문자열이면
    # agent_model 을 상속한다. 독립 조정이 필요할 때만 같은 "openai:<model>" 형식으로
    # 명시한다. effective 기본은 agent_model 과 같은 gpt-5.6-luna.
    vlm_model: str | None = Field(default=None)

    # 우리집 체크 — 신고 확장 ↔ 대장 변동사항 LLM 대조 판정(home_check_extension). 운영 default
    # 는 False — 켜지 않으면 판정을 건너뛰어 리포트에 extension_check 가 없고 OpenAI 의존이
    # 생기지 않는다. 모델/키는 agent 와 공유(agent_model/openai_api_key). 실패는 uncertain degrade.
    extension_judge_enabled: bool = Field(default=False)
    extension_judge_timeout_seconds: int = Field(default=20)

    openai_api_key: str | None = Field(default=None)

    # OpenAI Platform 저장(store=True) — 완성본/이미지를 프로바이더 Logs 에 보관해 평가·
    # 디버깅에 쓴다. 프리체크 대화는 전체 주소·도면 파생 정보를 담을 수 있어 **기본 미저장**
    # (프로덕션 보호). 관측이 필요한 비프로덕션에서만 명시적으로 켠다.
    openai_store_logs: bool = Field(default=False)

    # LangSmith 트레이싱 — env-var 자동 계측. langchain_tracing_v2=true 일 때만 동작.
    langchain_tracing_v2: bool = Field(
        default=False,
        validation_alias=AliasChoices("LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING"),
    )
    langsmith_api_key: str | None = Field(default=None)
    langsmith_project: str = Field(default="jippin-agent")
    langsmith_endpoint: str = Field(default="https://api.smith.langchain.com")

    # LangGraph 체크포인터 — 전용 langgraph 스키마(migration 0015). 체크포인터는
    # psycopg prepared statement 때문에 트랜잭션 풀러(6543)에서 깨지므로 direct
    # (5432) database_url 을 쓴다(아래 _validate_agent_checkpointer_url).
    langgraph_db_schema: str = Field(default="langgraph")
    checkpointer_pool_min_size: int = Field(default=1)
    checkpointer_pool_max_size: int = Field(default=5)

    # HuggingFace 평면도 세그멘테이션 엣지 엔드포인트. 미설정/미배포 시 도구가
    # SEGMENTATION_ENDPOINT_UNAVAILABLE 로 degrade 한다(에이전트 흐름은 유지).
    hf_segmentation_endpoint_url: str | None = Field(default=None)
    hf_segmentation_token: str | None = Field(default=None)
    # 2026-08-26 GPU(nvidia-l4) 전환 — URL·인증·요청 스키마는 CPU 시절과 동일. 웜 상태
    # 추론은 도면 1장에 서버 5~6초, 12타일급 대형 도면도 10초를 조금 넘기는 수준이라
    # CPU 시절 상한(600s)을 60s 로 되돌린다. 엔드포인트를 CPU 로 되돌리면(비상 롤백)
    # 도면당 수 분이 될 수 있으니 이 값도 같이 되올려야 한다.
    hf_segmentation_timeout_seconds: int = Field(default=60)
    # scale-to-zero(15분)에서 깨어나는 동안 추론 POST 는 대기 없이 **즉시 503** 을
    # 돌려주고, 서빙 가능까지 약 26초 걸린다(실측). 세션 시작 웨이크업 핑(agent/warmup.py)
    # 이후 26초가 지나기 전에 도면이 제출되는 창을 3초 간격 폴링으로 흡수한다 — 재시도
    # 예산은 첫 503 부터 **wall-clock 60초**(26초 웨이크의 2배 여유). Retry-After/
    # estimated_time 힌트가 오면 폴링 간격 대신 그 값을 따른다(상한 캡).
    hf_segmentation_cold_start_max_wait_seconds: int = Field(default=120)
    hf_segmentation_cold_start_poll_seconds: int = Field(default=3)
    # 배포된 엔드포인트가 서빙하는 모델의 어휘 세대(3|4). **요청 파라미터는 응답을 보기
    # 전에 정해야 하므로**, 응답으로 어휘를 판별하는 것만으로는 threshold 를 맞출 수 없다
    # (#threshold-cutover). 엔드포인트 모델 교체는 앱 배포와 별개의 수동 작업이라, 교체와
    # **같이 뒤집는 스위치**를 설정으로 둔다. 운영 엔드포인트가 v4 로 교체되었으므로 기본도 4.
    # 응답 어휘가 이 값과 다르면 도구가 경고 로그를 남긴다(뒤집기를 잊어도 드러나게).
    hf_segmentation_expected_vocab_version: int = Field(default=4)
    # 추론 파라미터. 리사이즈 파라미터는 두지 않는다 — v4 는 원본 픽셀 타일 추론이 전제라
    # 입력을 축소하면 성능이 붕괴한다(도구가 threshold/mask_threshold/max_tiles 만 넘긴다).
    # threshold 는 None 이면 어휘 세대 기본값을 쓴다: v3=0.5(기존 운영값), v4=0.35 — v4 의
    # 비내력 계열은 점수가 낮게 나와 0.5 에서 상당수가 걸러진다(모델 평가도 0.35 축).
    # 숫자를 넣으면 세대와 무관하게 그 값으로 고정한다(운영 튜닝용).
    hf_segmentation_threshold: float | None = Field(default=None)
    hf_segmentation_mask_threshold: float = Field(default=0.5)
    # 타일 수 상한 — 원본 해상도를 그대로 보내는 만큼 **작업량 상한을 우리가 명시**한다.
    # 업로드 게이트는 content-type(image/*) + 인코딩 크기(50MiB)만 보므로, 고압축 이미지가
    # 디코드 후 거대한 픽셀로 펼쳐지면(decompression bomb) 타일 루프가 무한정 늘어난다.
    # 이 값을 넘으면 핸들러가 추론 전에 400 으로 거절해 CPU/메모리 소모를 끊는다
    # (#tile-budget). 4963×3509 기준 약 12타일이라 80 은 정상 도면에 충분한 여유다.
    hf_segmentation_max_tiles: int = Field(default=80)
    # 세그멘테이션에 넘길 이미지 URL 의 허용 호스트(스토리지 서명 URL 호스트). 비우면
    # SSRF 가드(https + 사설/로컬/메타데이터 차단)만 적용하고 공개 https 는 허용한다.
    # 운영에서는 스토리지 호스트로 채워 세션 경계를 강제하길 권장한다. (콤마 구분)
    # NoDecode: 콤마 문자열(또는 빈 문자열)을 pydantic-settings 의 JSON 디코딩 전에
    # _parse_comma_list 가 받도록 한다 — list[str] 기본 동작은 env 값을 JSON 으로 파싱해
    # `HOSTS=` 빈 문자열에서 settings 생성이 실패한다(#empty-list-env).
    hf_segmentation_allowed_image_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=list
    )
    # AV 스캔 파이프라인이 아직 없으므로, 엣지 검증(업로드 시 content-type=image/* +
    # owner-folder + 서명 URL 만 사용)을 거친 pending 도면을 기본 허용한다. 그렇지 않으면
    # 모든 업로드가 SEGMENTATION_NOT_SCANNED 로 막혀 분석/리포트가 불가능하다(#unblock-
    # analysis). 단 infected/failed/rejected 는 항상 차단한다. AV 스캔이 붙으면 운영자가
    # False 로 좁혀 'clean'/'not_required' 만 분석하도록 강제할 수 있다.
    agent_allow_unscanned_floorplans: bool = Field(default=True)

    oauth_state_redis_url: str | None = Field(default=None)
    auth_oauth_state_ttl_seconds: int = Field(
        default=600,
        validation_alias=AliasChoices(
            "AUTH_OAUTH_STATE_TTL_SECONDS",
            "OAUTH_STATE_TTL_SECONDS",
        ),
    )
    kakao_rest_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("KAKAO_REST_API_KEY", "OAUTH_KAKAO_CLIENT_ID"),
    )
    kakao_client_secret: str | None = Field(default=None)
    kakao_redirect_uri: str | None = Field(
        default=None,
        validation_alias=AliasChoices("KAKAO_REDIRECT_URI", "OAUTH_KAKAO_REDIRECT_URI"),
    )
    google_oauth_client_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "GOOGLE_OAUTH_CLIENT_ID", "OAUTH_GOOGLE_CLIENT_ID"
        ),
    )
    google_oauth_client_secret: str | None = Field(default=None)
    google_oauth_redirect_uri: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "GOOGLE_OAUTH_REDIRECT_URI", "OAUTH_GOOGLE_REDIRECT_URI"
        ),
    )
    naver_oauth_client_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("NAVER_OAUTH_CLIENT_ID", "OAUTH_NAVER_CLIENT_ID"),
    )
    naver_oauth_client_secret: str | None = Field(default=None)
    naver_oauth_redirect_uri: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "NAVER_OAUTH_REDIRECT_URI", "OAUTH_NAVER_REDIRECT_URI"
        ),
    )
    # Derivation primitives (CMP-DIRECT). Most per-environment URLs are pure
    # functions of {Supabase project ref, public web origin}; instead of hand-
    # filling each one per environment, set these two and let _derive_from_
    # primitives() fill the rest. Any explicit env value still wins (escape
    # hatch) — derivation only fills fields the operator did not provide.
    #   - supabase_ref      -> supabase_jwks_url, supabase_jwt_issuer, supabase_url
    #   - public_web_origin -> frontend_auth_{success,failure,terms}_url, cors
    # NB: DATABASE_*_URL is intentionally NOT derived — it carries a secret
    # password and the pooler shard host is not a pure function of the ref.
    supabase_ref: str | None = Field(default=None)
    public_web_origin: str | None = Field(default=None)

    frontend_auth_success_url: str = Field(default="http://localhost:3000/auth/success")
    frontend_auth_failure_url: str = Field(default="http://localhost:3000/auth/failure")
    frontend_auth_terms_url: str = Field(default="http://localhost:3000/auth/terms")

    auth_jwt_secret: str | None = Field(default=None)
    auth_jwt_alg: str = Field(default="HS256")
    auth_session_ttl_days: int = Field(default=14)
    auth_cookie_name: str = Field(default="jippin_session")
    auth_cookie_domain: str | None = Field(default=None)
    auth_cookie_secure: bool | None = Field(default=None)

    supabase_jwt_issuer: str | None = Field(default=None)
    supabase_jwks_url: str | None = Field(default=None)
    supabase_jwt_secret: str | None = Field(default=None)
    supabase_jwt_audience: str = Field(default="authenticated")

    # 이메일/비밀번호 회원가입 — Supabase Auth GoTrue admin API 호출용 (CMP-DIRECT).
    # 비밀번호는 auth.users 가 단독 관리한다(우리 테이블에 password 컬럼 없음 — AGENTS §4.7 #3).
    # admin base 는 supabase_jwt_issuer(=https://<ref>.supabase.co/auth/v1)에서 파생한다.
    supabase_url: str | None = Field(default=None)
    supabase_service_role_key: str | None = Field(default=None)
    # 비밀번호 변경 시 현재 비밀번호 검증(GoTrue password grant)용 anon/publishable 키.
    supabase_publishable_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_PUBLISHABLE_KEY", "SUPABASE_ANON_KEY"),
    )
    # 회원가입 비밀번호 정책 (Supabase 콘솔 설정과 정합: 최소 6자, 영문+숫자).
    signup_min_password_length: int = Field(default=6)
    # 가입 시 이메일 자동 확인 여부. True 면 휴대폰 인증만으로 이메일을 confirmed 처리한다
    # (이메일 소유 미검증 — squatting 위험 존재). False 로 두려면 Supabase SMTP + 이메일
    # 확인 플로우가 필요하다. 보안 강화 시 False 권장(단, 가입 후 자동 로그인은 불가).
    signup_auto_confirm_email: bool = Field(default=True)

    # SOLAPI 문자 인증 (CMP-DIRECT). 발신번호는 SOLAPI 콘솔에 사전 등록된 번호여야 한다.
    solapi_api_key: str | None = Field(default=None)
    solapi_api_secret: str | None = Field(default=None)
    solapi_sender_phone: str | None = Field(default=None)
    solapi_api_url: str = Field(default="https://api.solapi.com")
    # 카카오 알림톡 채널 ID(pfId) — SOLAPI 콘솔에 연동된 카카오 비즈니스 채널. 미설정 시
    # 알림톡 발송이 비활성화된다(상담 접수 알림은 skip, 직접 발송은 503).
    solapi_channel_id: str | None = Field(default=None)
    # 알림톡 템플릿 ID — SOLAPI 콘솔에 등록·검수 승인된 것만 발송된다. 기본값은 현재
    # 승인본이며, 콘솔에서 템플릿을 재등록(ID 변경)하면 코드 배포 없이 환경변수로 교체한다.
    # 변수 목록이 달라지면 services/alimtalk.py 의 variables 도 함께 맞춰야 한다.
    # 빈 문자열 override(예: `SOLAPI_TEMPLATE_...=`)는 기본값으로 되돌린다(아래 validator).
    solapi_template_expert_lead_received: str = Field(
        default=_DEFAULT_SOLAPI_TEMPLATE_EXPERT_LEAD_RECEIVED  # 전문가 상담 접수
    )
    solapi_template_quick_lead_received: str = Field(
        default=_DEFAULT_SOLAPI_TEMPLATE_QUICK_LEAD_RECEIVED  # 빠른 상담 접수
    )
    solapi_template_assignee_assigned: str = Field(
        default=_DEFAULT_SOLAPI_TEMPLATE_ASSIGNEE_ASSIGNED  # 담당자 배정
    )

    # 휴대폰 OTP — Redis 저장. OAuth state store 와 같은 Redis 를 공유한다.
    phone_otp_code_length: int = Field(default=6)
    phone_otp_ttl_seconds: int = Field(default=180)
    # 인증 성공 후 가입/찾기/재설정 단계에서 쓰는 단기 검증 토큰의 수명.
    phone_otp_token_ttl_seconds: int = Field(default=600)
    phone_otp_max_attempts: int = Field(default=5)
    phone_otp_resend_cooldown_seconds: int = Field(default=30)
    phone_otp_daily_send_limit: int = Field(default=10)
    # 번호 회전 남용 방지 — 발송 전에 IP/글로벌 시간당 한도를 함께 적용한다(SMS 비용/스팸 가드).
    phone_otp_ip_hourly_limit: int = Field(default=20)
    phone_otp_global_hourly_limit: int = Field(default=300)
    # IP 한도의 신뢰 가능한 출처 헤더. 프록시(Fly)가 설정하는 헤더만 신뢰한다 — 클라이언트가
    # 위조 가능한 X-Forwarded-For 는 쓰지 않는다. 빈 값이면 소켓 peer(request.client.host)만 사용.
    phone_otp_trusted_ip_header: str = Field(default="fly-client-ip")
    # NoDecode: 콤마 문자열을 JSON 디코딩 전에 _parse_comma_list 가 받도록 한다.
    kakao_sync_required_term_tags: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["service_terms", "privacy_policy"]
    )

    cors_allow_origins: list[str] = Field(default_factory=lambda: ["*"])

    @field_validator("app_env", mode="before")
    @classmethod
    def _validate_app_env(cls, v: object) -> str:
        if not isinstance(v, str):
            raise ValueError(
                f"APP_ENV must be a string, got {type(v).__name__}. "
                f"Allowed: {sorted(ALLOWED_APP_ENVS)}."
            )
        normalized = v.strip().lower()
        if normalized not in ALLOWED_APP_ENVS:
            raise ValueError(
                f"APP_ENV={v!r} is not one of {sorted(ALLOWED_APP_ENVS)}. "
                "See AGENTS.md §4.4 and docs/runbooks/supabase-branching.md."
            )
        return normalized

    @field_validator(
        "solapi_template_expert_lead_received",
        "solapi_template_quick_lead_received",
        "solapi_template_assignee_assigned",
        mode="before",
    )
    @classmethod
    def _blank_template_to_default(cls, v: object, info: ValidationInfo) -> object:
        # 빈/공백 override 는 미설정과 동일하게 취급해 승인본 기본값으로 되돌린다.
        # (빈 template_id 로 발송하면 SOLAPI 가 전건 거부한다.)
        if v is None or (isinstance(v, str) and not v.strip()):
            return cls.model_fields[info.field_name].default
        return v

    @field_validator("hf_segmentation_threshold", mode="before")
    @classmethod
    def _blank_threshold_to_none(cls, v: object) -> object:
        # 빈 문자열은 '미지정'(=어휘 세대 기본값)으로 취급한다. compose 는 미설정 변수를
        # `${VAR:-}` 로 빈 문자열 주입하는데, float | None 은 ""를 파싱하지 못해
        # **기본 `docker compose up` 이 부팅 단계에서 죽는다**(#blank-threshold-env).
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("auth_oauth_state_ttl_seconds")
    @classmethod
    def _validate_oauth_state_ttl(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("AUTH_OAUTH_STATE_TTL_SECONDS must be positive.")
        return v

    @field_validator(
        "frontend_auth_success_url",
        "frontend_auth_failure_url",
        "frontend_auth_terms_url",
    )
    @classmethod
    def _validate_frontend_auth_url(cls, v: str) -> str:
        parsed = urlparse(v)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Frontend auth URLs must be absolute http(s) URLs.")
        return v

    @field_validator("auth_session_ttl_days")
    @classmethod
    def _validate_auth_session_ttl_days(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("AUTH_SESSION_TTL_DAYS must be positive.")
        return v

    @field_validator("auth_cookie_domain", "auth_cookie_secure", mode="before")
    @classmethod
    def _empty_cookie_settings_are_none(cls, v: object) -> object:
        if v == "":
            return None
        return v

    @field_validator(
        "kakao_sync_required_term_tags",
        "hf_segmentation_allowed_image_hosts",
        mode="before",
    )
    @classmethod
    def _parse_comma_list(cls, v: object) -> object:
        if isinstance(v, str):
            return [item.strip() for item in v.split(",") if item.strip()]
        return v

    @field_validator(
        "supabase_jwks_url", "supabase_jwt_issuer", "supabase_url", mode="before"
    )
    @classmethod
    def _blank_supabase_url_is_none(cls, v: object) -> object:
        # A `.env` copied from `.env.example` carries `SUPABASE_JWKS_URL=` (empty
        # string), which pydantic would otherwise treat as a provided value and
        # block derivation from SUPABASE_REF. Normalize blank -> unset.
        if v == "":
            return None
        return v

    @field_validator("public_web_origin", mode="before")
    @classmethod
    def _validate_public_web_origin(cls, v: object) -> object:
        if v is None or v == "":
            return None
        if not isinstance(v, str):
            raise ValueError("PUBLIC_WEB_ORIGIN must be a string.")
        origin = v.rstrip("/")
        parsed = urlparse(origin)
        # Derived into cors_allow_origins, which Starlette compares against the
        # browser Origin header by exact string (scheme + host[:port], never a
        # path). Reject any path/query/fragment so a base-URL form like
        # https://dev.jippin.ai/app can't silently produce a CORS entry that
        # blocks every real browser call.
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.path not in ("", "/")
            or parsed.params
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "PUBLIC_WEB_ORIGIN must be a bare origin (scheme + host[:port]) "
                "with no path/query/fragment, e.g. https://dev.jippin.ai."
            )
        return origin

    @model_validator(mode="after")
    def _derive_from_primitives(self) -> "Settings":
        """Fill per-environment URLs from {supabase_ref, public_web_origin}.

        Only fields the operator did NOT pass explicitly are derived — an env
        value always wins. This collapses the secrets surface to the irreducible
        inputs while keeping every field individually overridable (12-factor
        escape hatch).

        Supabase URLs derive whenever they are falsy (None / blank), so the
        documented "leave blank and set SUPABASE_REF" path works even when a
        copied `.env` provides them as empty strings. Fields with concrete
        defaults (frontend URLs, CORS) use ``model_fields_set`` so their
        defaults are not mistaken for an explicit override.
        """
        provided = self.model_fields_set
        if self.supabase_ref:
            project_url = f"https://{self.supabase_ref}.supabase.co"
            base = f"{project_url}/auth/v1"
            if not self.supabase_jwks_url:
                self.supabase_jwks_url = f"{base}/.well-known/jwks.json"
            if not self.supabase_jwt_issuer:
                self.supabase_jwt_issuer = base
            # Storage 서명/HEAD(storage.py, home_check.py)는 supabase_url 을 단독으로
            # 요구한다 — auth 처럼 issuer 로 폴백하지 않으므로 ref 에서 함께 파생해야
            # 시크릿 하나(SUPABASE_REF)로 Storage 까지 동작한다. project root 형태
            # (suffix 없음)로 채운다 — storage 는 `/storage/v1`, admin 은 `/auth/v1`
            # 를 각자 붙인다.
            if not self.supabase_url:
                self.supabase_url = project_url
        if self.public_web_origin:
            origin = self.public_web_origin
            if "frontend_auth_success_url" not in provided:
                self.frontend_auth_success_url = f"{origin}/auth/success"
            if "frontend_auth_failure_url" not in provided:
                self.frontend_auth_failure_url = f"{origin}/auth/failure"
            if "frontend_auth_terms_url" not in provided:
                self.frontend_auth_terms_url = f"{origin}/auth/terms"
            if "cors_allow_origins" not in provided:
                self.cors_allow_origins = [origin]
        return self

    @model_validator(mode="after")
    def _validate_agent_checkpointer_url(self) -> "Settings":
        """fail-safe: agent 활성화 시 체크포인터는 direct(:5432) DATABASE_URL 만 허용.

        LangGraph Postgres 체크포인터(psycopg)는 prepared statement 를 쓰므로
        Supabase 트랜잭션 풀러(:6543)에서 ``prepared statement already exists`` 로
        깨진다. 운영 사고를 부팅 시점에 차단한다 — pooler URL 로 agent 를 켜면 boot
        실패가 정상 동작이다.
        """

        # agent 라우터는 이제 phase_a 와 무관하게 agent_enabled 만으로 등록된다(main.py).
        # 따라서 과거의 phase_a_skeleton_enabled 선행 요구는 제거한다 — AGENT_ENABLED 만
        # 켠 배포가 settings 생성 단계에서 깨지지 않도록(#stale-phase-prereq).
        if self.agent_enabled and self.database_url and ":6543" in self.database_url:
            raise ValueError(
                "AGENT_ENABLED=true 는 LangGraph 체크포인터용 direct(:5432) "
                "DATABASE_URL 을 요구한다. 트랜잭션 풀러(:6543)는 psycopg prepared "
                "statement 를 깨뜨린다. DATABASE_URL 을 direct 연결로 설정하라."
            )
        # OpenAI 모델인데 키가 없으면 모든 런이 _build_agent 에서 깨진다 — 사용자가
        # 깨진 채팅을 보는 대신 부팅 시점에 차단한다(서비스는 unavailable 로 유지).
        if self.agent_sol_percent and not self.agent_model.startswith("openai:"):
            raise ValueError("AGENT_SOL_PERCENT requires an OpenAI AGENT_MODEL.")
        if (
            self.agent_enabled
            and self.agent_model.startswith("openai")
            and not self.openai_api_key
        ):
            raise ValueError(
                "AGENT_ENABLED=true + OpenAI 모델은 OPENAI_API_KEY 를 요구한다. "
                "키를 설정하거나 AGENT_ENABLED 를 끈다."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
