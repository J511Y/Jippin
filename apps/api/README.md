# `apps/api` — Jippin FastAPI Backend

FastAPI 0.115 / Python 3.13 / `uv` 패키지 매니저. 운영은 Fly.io 도쿄의 `jippin` 앱(`api.jippin.ai`)이다.
외부 managed Postgres (psycopg3 async) — **Supabase Postgres + Supabase Auth** — 위에서 집핀의 전 도메인 API 를 제공한다:

- **인증/계정** — Supabase Auth JWT 검증(JWKS — RS256/ES256 전용)·세션 브리지, 이메일+비밀번호 가입, SOLAPI 문자(OTP) 인증, 아이디/비번 찾기, 회원 탈퇴 (`/auth/*`)
- **상담 리드** — 익명 허용 상담 신청 + 도로명주소(JUSO) 프록시 + 담당자 알림톡 (`/leads*`)
- **자주묻는질문·퀴즈** — DB-backed 공개 콘텐츠 (`/faqs*`, `/quizzes`)
- **우리집 체크** — 집합건축물대장 전유부/표제부 발급(세움터 직결 워커 또는 CODEF)·위반/확장 판정·비동기 잡 (`/home-check*`, ADR-0008/0009)
- **사전검토 세션** — 세션·주소·도면 업로드/세그멘테이션(HF Mask2Former)·벽/창호 선택·상태 전이 머신·리포트/PDF(WeasyPrint) (`/sessions*`)
- **대화형 에이전트** — deepagents(LangGraph) 기반 사전검토 에이전트, SSE 런 스트림·resume/interrupt, LangGraph Postgres 체크포인터 (`/sessions/{id}/agent/*`)
- **워크 연동** — 사내 업무 시스템 "워크"와 주고받는 세 가지. 토큰은 서로 재사용하지 않는다.
  - 준공도면 검색 (`WORK_FLOORPLAN_*`, `/internal/work-plans*`) — [`work-floorplans.md`](../../docs/runbooks/work-floorplans.md)
  - 지역 준비사항 조회 (`WORK_GUIDE_*`) — [`work-district-guide.md`](../../docs/runbooks/work-district-guide.md)
  - 건축물대장 발급 파트너 API (`PARTNER_API_TOKEN`, `/partner/building-registers`) — [ADR-0012](../../docs/adr/0012-partner-building-register-api.md)

공통 기반: structlog JSON 로깅, `request_id` 컨텍스트, AGENTS.md §4.5 에러 봉투, `/healthz`, 요청 로그 미들웨어.

> **DB / Auth SSOT**: forward schema 정본은 `supabase/migrations/*.sql` 이고 Supabase GitHub Integration 이 적용한다. Alembic (`apps/api/migrations/`) 은 historical reference 로만 남아 있다. Supabase JWT `sub` 가 곧 `auth.users.id` 이며, `public.users` 는 앱 프로필, `public.terms_consents` 는 약관 동의 audit 테이블이다.

---

## 1. 사전 요구

- Python 3.13 (`.python-version=3.13`)
- [uv](https://docs.astral.sh/uv/) 0.5+
- (옵션) Docker — `docker compose up api` 실행 시
- Supabase project connection string 또는 `TEST_MODE=true` (DB 없이 부팅)
- (Supabase Auth 검증/세션 브리지를 시험할 때만) Supabase project 의 `SUPABASE_JWT_ISSUER` + `SUPABASE_JWKS_URL` (또는 `SUPABASE_REF` 로 파생) — **필수**, HS256 폴백 없음. 자세한 변수는 `.env.example` AUTH/Supabase 절 참조.

---

## 2. 로컬 실행

```bash
cd apps/api
cp .env.example .env        # 값 채우기. Supabase DB 자격증명 또는 TEST_MODE=true.
uv sync                     # 가상환경 + 의존성 설치
uv run uvicorn src.main:app --reload --port 8000
```

헬스 체크:

```bash
curl http://localhost:8000/healthz
# → { "status": "ok", "db": { "ok": true, "select_1": 1 }, "version": "0.1.0", "request_id": "..." }
```

---

## 3. 환경 변수

| 키 | 기본값 | 용도 |
|---|---|---|
| `APP_ENV` | `development` | 런타임 모드 (`development|test|staging|production`) |
| `LOG_LEVEL` | `INFO` | `DEBUG|INFO|WARNING|ERROR` |
| `API_PORT` | `8000` | uvicorn/gunicorn 바인드 포트 |
| `REQUEST_ID_HEADER` | `x-request-id` | request_id 미들웨어 헤더명 |
| `TEST_MODE` | `false` | true 시 `/healthz` 가 DB 호출 없이 `db.ok=true` 반환 (테스트·오프라인 부팅) |
| `DATABASE_POOL_URL` | — | Supabase pooler URL (port 6543). **요청 경로** 쿼리. (`postgresql+psycopg://`) |
| `DATABASE_URL` | — | Supabase direct URL (port 5432). **DDL·롱 트랜잭션·에이전트 체크포인터.** |
| `SUPABASE_JWT_SECRET` | — | **legacy — 현행 코드 미사용** (HS256 폴백 미구현). 기존 배포 형상 호환용 이름만 잔존. |
| `SUPABASE_JWT_AUDIENCE` | `authenticated` | Supabase JWT 검증 시 허용 audience. |
| `SUPABASE_JWT_ISSUER` | — | Supabase JWT issuer (`https://<project-ref>.supabase.co/auth/v1`). bearer 검증 **필수** (`SUPABASE_REF` 로 파생 가능). |
| `SUPABASE_JWKS_URL` | — | (ADR-0004 §2.3 rev5+) JWKS — bearer 검증 **필수** (RS256/ES256 전용, `SUPABASE_REF` 로 파생 가능). 미설정 시 503(AUTH_SESSION_CONFIG_MISSING). |
| `CORS_ALLOW_ORIGINS` | `["*"]` | JSON 리스트. 개발 외 환경에서는 좁힌다. |

위 표는 코어 부팅 변수만이다. **전체 정본은 `.env.example`** — 주요 그룹:

- **파생 프리미티브**: `SUPABASE_REF`, `PUBLIC_WEB_ORIGIN` (여러 URL 을 부팅 시 파생 — `config.py::_derive_from_primitives`)
- **리드/주소/스토리지**: `JUSO_CONFM_KEY`, `LEAD_FLOORPLAN_BUCKET`, `SESSION_FLOORPLAN_BUCKET`, `SESSION_REPORT_BUCKET`
- **우리집 체크**: `CODEF_*`, `SEUMTER_ID/PASSWORD`, `HOME_CHECK_DOC_BUCKET`, `EXTENSION_JUDGE_ENABLED`, `SEUMTEO_ENABLED`, `SEUMTEO_WORKER_URL/TOKEN`, `SEUMTEO_WORKER_JOB_URL`, `SEUMTEO_BUNDLE_ENABLED` (세움터 워커 스위치 — ADR-0009)
- **에이전트/LLM**: `AGENT_ENABLED`, `AGENT_MODEL` (기본 `openai:gpt-5.6-luna`), `VLM_MODEL` (도면 VLM 전용 override, 미설정 시 `AGENT_MODEL` 상속), `OPENAI_API_KEY`, `LANGCHAIN_TRACING_V2`, `LANGSMITH_*`. 에이전트 체크포인터는 **direct `:5432` `DATABASE_URL` 필수** (`config.py::_validate_agent_checkpointer_url` 이 부팅 차단)
- **대화 모델 시험**은 [ADR 0013](../../docs/adr/0013-agent-sol-canary.md)에 따라 `AGENT_SOL_PERCENT`로 신규 세션의 0~100%에서 `openai:gpt-6.2-sol`을 사용한다. 기본값 0은 기존 모델을 유지한다. 도면 해석과 확장 판정은 이 비율의 영향을 받지 않는다.
- **도면 세그멘테이션**: `HF_SEGMENTATION_ENDPOINT_URL/TOKEN` (+ 타임아웃/재시도/threshold/타일 수·기대 어휘 버전 — private endpoint, scale-to-zero 콜드스타트 유의, ADR-0010)
- **워크 연동**: `WORK_FLOORPLAN_URL/TOKEN/SIGNING_KEY` (+ 중계 설정), `WORK_GUIDE_URL/TOKEN`, `PARTNER_API_TOKEN`. 비어 있거나 형식이 맞지 않으면 해당 기능만 꺼진다 (파트너 API 는 503)
- **OAuth/가입/SMS**: `KAKAO_*`, `GOOGLE_OAUTH_*`, `NAVER_OAUTH_*`, `OAUTH_STATE_REDIS_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SOLAPI_*`, `PHONE_OTP_*`

시크릿은 절대 커밋하지 않는다 (AGENTS.md §4.4).

---

## 4. 모듈 구성

```
apps/api/
├── pyproject.toml            # 의존성: fastapi·sqlalchemy·langchain/langgraph/deepagents·weasyprint·shapely·solapi 등
├── .python-version           # 3.13
├── Dockerfile                # multi-stage (uv builder → non-root runtime + WeasyPrint 시스템 라이브러리 + fonts-nanum)
├── fly.toml                  # 운영 Fly 앱 설정
├── alembic.ini               # Historical reference only; forward SSOT is supabase/migrations
├── .env.example              # 환경변수 정본 (§3)
├── src/
│   ├── main.py               # create_app() + lifespan(체크포인터 스키마 검증·에이전트 예열) + 미들웨어
│   ├── config.py             # Pydantic Settings (+ 파생 프리미티브 · 에이전트 체크포인터 URL 가드)
│   ├── gunicorn_config.py    # 운영 프로세스 설정
│   ├── db.py                 # SQLAlchemy async (psycopg3) — pool / non-pool engine + 체크포인터 풀
│   ├── logging.py            # structlog JSON + RequestIDMiddleware
│   ├── errors.py             # ZippinException + AGENTS.md §4.5 핸들러
│   ├── agent/                # 대화형 에이전트 런타임 (아래 §4.2)
│   ├── auth/                 # JWKS·Supabase JWT·세션·providers(google/kakao/naver)·state_store
│   ├── middleware/           # request_log · request_log_redaction · selective_gzip
│   ├── models/               # ORM — 테이블 변경은 supabase/migrations 와 같은 PR 에서 (CI migrate-check)
│   ├── schemas/              # Pydantic 요청/응답 계약
│   ├── services/             # 비즈니스 로직 — 리드·계정·우리집 체크·세션 흐름·견적·룰엔진·리포트/PDF·스토리지·문자/알림톡·워크 연동·codef/·seumteo/
│   └── routers/              # HTTP 라우터 (agent 만 AGENT_ENABLED 게이트)
│       ├── healthz.py        # GET /healthz
│       ├── auth.py           # Supabase 세션 브리지 · 약관 · linking (`/auth/*`)
│       ├── account.py        # 회원가입 · 문자인증 · 아이디/비번 찾기 · 회원탈퇴 · 익명 상담 이관 (`/auth/*`)
│       ├── leads.py          # POST /leads · GET /leads/mine · 주소검색 프록시 · 알림톡
│       ├── faq.py · quiz.py  # GET /faqs · GET /faqs/{faq_id} · GET /quizzes
│       ├── home_check.py     # POST /home-check(202) · warmup · mine · {id} · {id}/continue(추가인증)
│       ├── partner_building_register.py   # 파트너 건축물대장 발급 (ADR-0012)
│       ├── sessions.py       # 세션 CRUD · 주소 · 검토 질문 답변 · 리포트 · POST {id}/report/pdf
│       ├── floorplans.py     # 도면 업로드/에셋/서명URL · 준공도면 검색/선택 · PATCH selected-walls(벽+창호)
│       ├── work_relay.py     # 워크 쪽 조회 서비스와의 중계 (`/internal/work-plans*`)
│       ├── chat.py           # POST /sessions/{id}/chat/messages
│       └── agent.py          # SSE 런 · resume/interrupt · messages · steps · warmup (AGENT_ENABLED)
├── migrations/               # Historical Alembic scripts; do not add forward revisions
└── tests/                    # pytest — 라우터·서비스·룰엔진·에이전트·세움터/CODEF·PDF·상태머신 등
```

---

## 4.1 마이그레이션 (Supabase SQL SSOT)

Forward schema source of truth is `supabase/migrations/*.sql`. Supabase GitHub Integration applies migrations on `dev` and `main` pushes. Do not create new Alembic revisions for forward schema changes; `apps/api/migrations/` is historical reference only.

`docker compose up` does not run database migrations. Local compose only starts application services against the already-migrated Supabase branch selected by `DATABASE_URL` / `DATABASE_POOL_URL`.

```bash
# 새 forward migration 생성
supabase migration new <slug>
# 생성된 supabase/migrations/<timestamp>_<slug>.sql 을 사람 리뷰 후 PR 에 포함
```

봉인:

- **콘솔 직접 수정 금지.** repo migration 파일과 remote schema 가 어긋나면 `supabase db pull` / `supabase migration repair` 절차가 필요하다.
- **운영 DB 수동 SQL 금지.** roll-forward only — 잘못된 리비전은 보상 SQL migration 으로 되돌린다.

## 4.2 에이전트 (`src/agent/`)

- 대화 상태의 정본은 LangGraph Postgres 체크포인터다 (ADR-0011). 부팅할 때 체크포인터 스키마를 확인하고, 없으면 에이전트 라우트만 503 을 낸다.
- 화면으로 나가는 이벤트(`events.py`)는 `packages/contracts` 의 `agent-sse-event` 계약을 따른다.
- 도구는 `tools/` 에 있다 — 주소·건축물대장·도면 판독·룰 평가·카드 표시·판정 요약·견적과, 등록된 안내 검색(`search_knowledge`: 공개 FAQ + `service_knowledge.json`), 지역 준비사항 조회(`get_district_guide`: `WORK_GUIDE_*` 가 있을 때만).
- 깨진 대화 기록은 `python -m src.agent.checkpoint_repair <session-uuid>` 로 복구한다. 절차는 [`agent-checkpoint-repair.md`](../../docs/runbooks/agent-checkpoint-repair.md).

---

## 5. 테스트

```bash
cd apps/api
uv sync --group dev
uv run pytest                                      # apps/api/tests
uv run pytest tests ../../tools/work-floorplans    # CI 와 같은 범위
uv run ruff check . && uv run ruff format --check .
```

테스트는 `TEST_MODE=true` 로 동작 — Supabase DB 자격증명 없이도 패스한다.

---

## 6. Docker

```bash
docker build -t jippin-api:dev apps/api
docker run --rm -p 8000:8000 --env-file apps/api/.env jippin-api:dev
```

`docker compose` 오케스트레이션은 `infra/compose/README.md` 참고. Dockerfile runtime 스테이지는 WeasyPrint 시스템 라이브러리(pango/gdk-pixbuf/ffi — cairo 는 쓰지 않아 뺐다)와 한글 폰트(`fonts-nanum`)를 설치한다 — PDF 리포트 발부의 전제이며, 제거 시 `POST /sessions/{id}/report/pdf` 가 깨진다.

운영 배포는 운영자가 `fly deploy` 로 한다. 절차와 시크릿은 [`fly-api-deploy.md`](../../docs/runbooks/fly-api-deploy.md).

---

## 7. 로그

stdout JSON, 모든 라인에 `request_id` 자동 주입:

```json
{"event":"api_start","env":"development","version":"0.1.0","level":"info","request_id":"-","timestamp":"2026-05-28T05:00:00Z"}
{"event":"healthz_db_failed","error":"connection refused","level":"warning","request_id":"7f6c…","timestamp":"2026-05-28T05:00:01Z"}
```

---

## 8. 표준 에러 응답 (AGENTS.md §4.5)

```json
{
  "error": {
    "code": "INSUFFICIENT_DATA",
    "message": "도면 마스킹 결과가 비어 있습니다.",
    "request_id": "7f6c1c3a-...",
    "timestamp": "2026-05-28T05:00:00Z"
  }
}
```

비즈니스 예외는 `ZippinException` 을 상속 또는 `code`/`http_status` 지정하여 raise → 공통 핸들러가 변환. 파트너 건축물대장 API 만 `{ "detail": ... }` 본문을 쓴다 (ADR-0012).

---

## 9. 참고

- ADR-0001 §3 (백엔드), §4 (DB 클라이언트 — ADR-0004 가 Supabase 로 부분 supersede)
- ADR-0004 (Supabase 전환) · ADR-0007 (Supabase Storage + 익명 리드)
- ADR-0008 (우리집 체크 — 건축물대장 전유부+표제부) · ADR-0009 (세움터 직결 내재화 — CODEF 대체, `apps/seumteo-worker`) · ADR-0012 (파트너 건축물대장 API)
- ADR-0010 (세그멘테이션 v4) · ADR-0011 (LLM 모델·체크포인터) · ADR-0013 (대화 모델 점진 전환)
- AGENTS.md §4.4 (시크릿/환경변수), §4.5 (에러·응답 표준), §4.7 (사용자 식별 정책)
- `docs/runbooks/supabase-migration-plan.md`, `docs/runbooks/supabase-auth-poc.md`, `docs/runbooks/supabase-session-bridge.md`, `docs/runbooks/fly-api-deploy.md`
- `packages/contracts/` — 판단·룰·견적·에이전트 SSE·우리집 체크·세그멘테이션 스키마 정본 (관련 작업 전 선독)
- SDD v1.9 §6 (모듈 구성), §8.2 (에러 코드)
