# 집핀 (Jippin)

> **공동주택 비내력벽 철거(발코니 확장 등) 행위허가의 사전검토를 AI 로 자동화하는 B2C 무료 웹앱.**
> 비전문 사용자가 주소·도면만으로 철거 가능 여부·필요 방화시설·법령 근거를 한 번의 채팅 세션 안에서 확인하고, 상담·행위허가 의뢰로 자연스럽게 전환되도록 만든다.

> ⚠️ **법적 효력 없음 — 본 서비스는 AI 기반 사전 검토 시스템입니다. 최종 행위허가 여부는 관할 행정기관 판단에 따라 달라질 수 있습니다.** (요구사항 §2 NFR-LEGAL-001 / 기능 §FR-REPORT-009)

---

## 1. 프로젝트 상태

현재 단계: **MVP 운영 중 (배포 라이브)**. 통합 브랜치는 `dev`, 배포 토폴로지는 ADR-0006(분리형, [`DEPLOYMENT.md`](DEPLOYMENT.md)) 기준이다.

사용자가 쓰는 기능은 모두 DB-backed 실 기능이다.

| 기능 | 하는 일 | 주요 코드 |
|---|---|---|
| **사전검토** (`/sessions`, 베타) | 대화로 주소를 정하고 도면을 찾거나 올리면, 도면을 판독해 철거할 벽·창호를 고르게 하고 판정·예상 견적·PDF 리포트를 준다 | `apps/web/components/agent` · `apps/api/src/agent` |
| **등록된 안내로 답하기** | 절차·비용·서류 질문은 공개 FAQ와 서비스 안내 지식에서, 지역별 조건은 사내 업무 시스템 "워크"의 고객 공개 항목에서 찾아 답한다 | `apps/api/src/agent/knowledge.py` · `services/work_guide.py` |
| **준공도면 검색** | 확정한 주소·동·호수로 워크에 보관된 준공도면을 찾아 고르게 한다. 표제란·개인정보·치수는 가린 도면만 받는다 | `apps/api/src/services/work_floorplans.py` · `tools/work-floorplans` |
| **우리집 체크** (`/home-check`) | 건축물대장으로 위반건축물 표시와 확장 등재 여부를 셀프 진단한다 | `apps/api/src/services/home_check.py` · `apps/seumteo-worker` |
| **상담·가격·자주묻는질문** | 비회원도 상담을 신청할 수 있고, 진행 현황은 마이페이지에서 본다 | `apps/web/app/(app)` |
| **관리자 콘솔** | 상담·회원·사전검토 세션·업로드 도면 관리 | `apps/admin` |

- 요구·기능·기술·SDD 정본: [`docs/명세서/`](docs/명세서/) (Word/Excel)
- 정본 텍스트 캐시(Office 미설치 환경용): [`docs/_extracted/`](docs/_extracted/)
- 초기 범위·인도물·금지사항: [`docs/brief/CEO_PROJECT_BRIEF.md`](docs/brief/CEO_PROJECT_BRIEF.md)
- 에이전트 · 사람 공통 작업 가이드: [`AGENTS.md`](AGENTS.md)
- 디자인·브랜드 정본 (UI/문구/리포트 작업 전 통독): [`docs/design/DESIGN.md`](docs/design/DESIGN.md) — 진입점. 하위 정본 [`BRAND.md`](docs/design/BRAND.md) · [`COLOR_SYSTEM.md`](docs/design/COLOR_SYSTEM.md) · [`TYPOGRAPHY.md`](docs/design/TYPOGRAPHY.md).

### 1.1 브랜드 방향 요약

집핀의 시각 정체성은 **Urban Teal (`#147A73`) 을 기본**으로, **Blueprint Navy (`#153B5C`) 를 리포트·도면 분석·관리자 전문 영역의 보조 축**으로 사용한다. 가능/불가/보류 상태색은 브랜드 컬러와 분리된 별도 기능 토큰(`status.*`) 으로 운용한다. 자세한 토큰·접근성 기준·문체 규칙은 디자인 SSOT 4종 참조.

---

## 2. 모노레포 구조 (현행)

```
jippin/
├── apps/
│   ├── web/                 # Presentation 레이어 (Next.js 16.2 LTS · React 19 · Node 22 · pnpm 9)
│   ├── api/                 # Application 레이어 (FastAPI 0.115 · Python 3.13 · uv)
│   ├── admin/               # 관리자 콘솔 (별도 Next.js 앱 — 대시보드·상담·회원·사전검토)
│   └── seumteo-worker/      # 세움터 건축물대장 발급 워커 (Playwright, 별개 Fly 앱 — ADR-0009)
├── packages/
│   └── contracts/           # 공통 컨트랙트 (언어 중립 JSON 스키마 + 생성된 TS/Python 타입)
├── supabase/
│   ├── config.toml          # Supabase 프로젝트·Auth 설정
│   └── migrations/          # forward schema SSOT (*.sql) — Supabase GitHub Integration 이 적용
├── infra/
│   ├── docker/              # nginx.conf (앱 Dockerfile 은 각 apps/*/Dockerfile)
│   └── compose/             # docker-compose.yml + override 예시 (로컬 3-컨테이너)
├── docs/
│   ├── 명세서/              # 정본 4종 + 참고 이미지 (read-only)
│   ├── _extracted/          # 정본 텍스트 캐시 (tooling/extract_specs.py 산출물)
│   ├── brief/               # CEO 프로젝트 브리프
│   ├── adr/                 # 아키텍처 결정 기록 (0001~)
│   ├── design/              # 디자인·브랜드 SSOT + decisions/ 결정 기록
│   ├── plans/ · qa/         # 설계 초안 · 화면 QA 기록
│   └── runbooks/            # 운영 런북 (Supabase·Fly 배포·워크 연동·체크포인트 복구 등)
├── tools/                   # secret-scan · admin 계정 시드 · work-floorplans(준공도면 조회 서비스)
└── tooling/                 # extract_specs.py · validate_commit_msg.py
```

---

## 3. 기술 스택

| 영역 | 채택 | 비고 |
|---|---|---|
| 웹 프론트엔드 | **Next.js 16.2 LTS (App Router)** · React 19 · Mantine 9 · Node 22 · pnpm 9 | ADR-0001 봉인 |
| 관리자 콘솔 | Next.js 16 · Tailwind 4 · shadcn/ui | Supabase 를 직접 사용 |
| 백엔드 API | **FastAPI 0.115** · Python 3.13 · uv | ADR-0001 봉인 |
| 공통 컨트랙트 | JSON 스키마 정본 → TypeScript / Python 타입 자동 생성 | [`packages/contracts/`](packages/contracts/README.md) |
| DB · Auth · 파일 | **Supabase Postgres + Supabase Auth + Supabase Storage** | `supabase/migrations/*.sql` 이 forward schema SSOT (ADR-0004 · 0007) |
| 세션·캐시 | Redis 7 (로컬 compose / 운영 managed 도쿄) | ADR-0006 |
| 도면 판독 | **Mask2Former** (HF Inference Endpoint) + VLM | ADR-0010 |
| 대화형 에이전트 | deepagents / LangGraph + OpenAI `gpt-5.6-luna` | ADR-0011. 신규 세션 일부에 다른 모델을 쓰는 설정은 ADR-0013 (기본 0%) |
| 건축물대장 | **세움터 직결 워커** (`apps/seumteo-worker`) | ADR-0009. 우리집 체크·사전검토·워크 파트너 API(ADR-0012)가 함께 쓴다 |
| 로컬 오케스트레이션 | **docker-compose 3-컨테이너** (web + api + redis) | DB 는 외부 Supabase 원격 |
| 배포 토폴로지 | **분리형 (라이브)**: web=Vercel(jippin.ai) · api=Fly.io 도쿄(api.jippin.ai) · 세움터 워커=별개 Fly 앱 · redis=managed 도쿄 · DB=Supabase | ADR-0006 (문서 상태는 Proposed 잔존). ADR-0002(단일 VM) supersede |

---

## 4. 빠른 시작 (Getting Started)

### 4.1 사전 요구사항

- Docker 24+, Docker Compose v2
- Node.js 22 LTS (web·admin 로컬 개발 시 — `.nvmrc`), pnpm 9 (corepack)
- Python 3.13 (api 로컬 개발 시 — `.python-version`), uv 0.5+
- Supabase project connection string (direct 5432 + pooler 6543)

### 4.2 환경 변수

실행 방식에 따라 읽는 파일이 다르다.

```bash
# docker compose 로 전체를 띄울 때
cp infra/compose/.env.example infra/compose/.env

# 앱을 하나씩 띄울 때
cp apps/api/.env.example apps/api/.env
cp apps/web/.env.example apps/web/.env.local
cp apps/admin/.env.example apps/admin/.env.local
```

루트 [`.env.example`](.env.example) 은 자주 쓰는 키를 모은 인덱스다. 앱별 정본은 각 앱의 `.env.example` 이다.

> 실제 자격 증명은 절대 커밋하지 않는다. 자세한 정책은 [`AGENTS.md §4.4`](AGENTS.md) 참조.

### 4.3 부팅

```bash
# 전체 부팅 (web + api + redis, Postgres 는 Supabase 원격)
make doctor                               # docker · .env 사전 점검
make up                                   # Windows 등 make 가 없으면 infra/compose/README.md §3 의 원시 명령

# 헬스 체크
curl http://localhost:3000/healthz       # web
curl http://localhost:8000/healthz       # api
```

모듈별 로컬 개발·테스트 명령은 각 앱의 README 가 정본이다 (루트 공통 명령은 [`AGENTS.md §6`](AGENTS.md)). DB 스키마는 `supabase/migrations/*.sql` 로만 바꾼다. `Makefile` 의 `make migrate` / `make migration` 은 Alembic 시절 명령이라 쓰지 않는다.

---

## 5. 개발 규칙 요약

전체 규칙은 [`AGENTS.md`](AGENTS.md) 가 정본이며, 본 README 는 한 줄 요약만 둔다. 브랜치·커밋·PR 절차는 [`docs/CONTRIBUTING.md`](docs/CONTRIBUTING.md) 에 순서대로 있다.

- **브랜치 전략**: `main ← dev ← feature/*`. `main`/`dev` 직접 푸시 금지, 일반 작업 PR base 는 `dev`, `main` PR 은 `dev` 승격 또는 CTO/DevOps 승인 핫픽스만 허용.
- **커밋 메시지**: gitmoji (`✨ feat:`, `🐛 fix:`, `📝 docs:`, `♻️ refactor:`, `✅ test:`, `🔧 chore:`, `🚀 perf:`, `🔒 security:`, `🚧 wip:`, `🔖 release:`).
- **PR 본문**: 영향 모듈 명시. 관련 이슈가 있으면 식별자를 적어도 좋으나 `CMP-###` 표기는 더 이상 필수가 아니다. 체크리스트는 [`AGENTS.md §4.3`](AGENTS.md).
- **에러·응답 포맷**: `{ "error": { "code", "message", "request_id", "timestamp" } }` 통일 (자세한 정의는 [`AGENTS.md §4.5`](AGENTS.md)).
- **법적 고지**: 모든 결과 화면·다운로드 산출물에 위 ⚠️ 문구 필수 — 누락 시 머지 거부 ([`AGENTS.md §4.6`](AGENTS.md)).
- **디자인 SSOT 우선**: UI/문구/리포트 작업 전에 [`docs/design/DESIGN.md`](docs/design/DESIGN.md) 통독. 브랜드 색·상태 색·법적 고지 문구·폰트·문체를 코드에서 임의 변경 금지 (자세한 정책은 [`AGENTS.md §4.8`](AGENTS.md)).

### 5.1 UI 작업 전 사전 체크 (로컬 개발자)

`apps/web` 에서 UI 변경을 시작하기 전에 다음 디자인 정본을 확인한다. 화면 작업 체크리스트는 [`AGENTS.md §4.8.1`](AGENTS.md) 이다.

- [ ] [`docs/design/DESIGN.md`](docs/design/DESIGN.md) — 디자인 원칙·인덱스
- [ ] [`docs/design/BRAND.md`](docs/design/BRAND.md) — 톤앤매너 / 금지 톤
- [ ] [`docs/design/COLOR_SYSTEM.md`](docs/design/COLOR_SYSTEM.md) — 토큰 표 / WCAG 기준
- [ ] [`docs/design/TYPOGRAPHY.md`](docs/design/TYPOGRAPHY.md) — 폰트 스택 / 문체 좋은 예/나쁜 예

---

## 6. 문서 지도

| 문서 | 무엇이 정본인지 | 누가 변경하는가 |
|---|---|---|
| [`docs/명세서/`](docs/명세서/) | 요구·기능·기술·SDD (외부 합의) | PM/이해관계자 |
| [`docs/_extracted/`](docs/_extracted/) | 위 정본의 텍스트 캐시 | `tooling/extract_specs.py` 산출물 |
| [`docs/명세서-모순.md`](docs/명세서-모순.md) | 명세 간 모순·대체 기록 | 발견한 사람이 추가 |
| [`docs/brief/CEO_PROJECT_BRIEF.md`](docs/brief/CEO_PROJECT_BRIEF.md) | 초기 범위·인도물·종결 조건 | CEO |
| [`AGENTS.md`](AGENTS.md) | 에이전트·사람 공통 작업 가이드 | CEO(§1·§3·§4 봉인), CTO·라인 리드(§2·§5·§6) |
| [`docs/CONTRIBUTING.md`](docs/CONTRIBUTING.md) | 브랜치·커밋·PR 절차 | DevOps Lead (§1·§2 는 AGENTS.md 와 동기) |
| [`docs/design/DESIGN.md`](docs/design/DESIGN.md) | 디자인 원칙·SSOT 진입점 | Frontend Lead |
| [`docs/design/BRAND.md`](docs/design/BRAND.md) | 브랜드 약속·톤앤매너·금지 톤 | Frontend Lead + CEO 봉인(§1·§5·§6) |
| [`docs/design/COLOR_SYSTEM.md`](docs/design/COLOR_SYSTEM.md) | 컬러 토큰·상태색·법적/오류 색·WCAG 기준 | Frontend Lead |
| [`docs/design/TYPOGRAPHY.md`](docs/design/TYPOGRAPHY.md) | 폰트 스택·타입스케일·문체 가이드 | Frontend Lead |
| [`docs/adr/`](docs/adr/) | 기술 채택 결정 기록 | CTO·라인 리드 |
| [`docs/runbooks/`](docs/runbooks/) | 운영 절차 (Supabase·Fly·워크 연동·체크포인트 복구·보안) | 해당 영역 담당 |
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | 배포 토폴로지·운영 원칙 (§1~§4 는 Neon 시절 기록) | DevOps·운영자 |
| 모듈 `README.md` ([`apps/web`](apps/web/README.md) · [`apps/api`](apps/api/README.md) · [`apps/admin`](apps/admin/README.md) · [`apps/seumteo-worker`](apps/seumteo-worker/README.md) · [`packages/contracts`](packages/contracts/README.md) · [`infra/compose`](infra/compose/README.md) · [`tools/secret-scan`](tools/secret-scan/README.md) · [`tools/work-floorplans`](tools/work-floorplans/README.md)) | 모듈별 로컬 개발·테스트 명령 정본 | 해당 모듈 라인 리드 |

명세 4종 사이에 모순이 있으면 다음 우선순위를 따른다:
**(이슈 본문) > (CEO 브리프) > (SDD) > (기술명세서) > (기능명세서) > (요구사항)**.
모순 자체는 PR 또는 후속 이슈로 보고한다.

---

## 7. 이슈 트래커 · 자동화 에이전트

**Paperclip 보드 운용은 중단되었다** (2026-06-30). 현재 작업 지시는 운영자가 직접 에이전트에게 전달한다.

에이전트 작업 원칙 (보드 유무와 무관하게 유지):
- 한 번에 하나의 작업만 처리한다. (단일 활성 작업)
- 작업 범위를 벗어나는 발견은 별도 작업으로 분리해 보고한다.
- 코드·문서 변경은 이슈/작업별 독립 git worktree 에서 수행한다 ([`AGENTS.md §5.7`](AGENTS.md)).

Paperclip 보드 시절의 wake payload·디스포지션 프로토콜은 [`AGENTS.md §5`](AGENTS.md) 에 보존되어 있다 (보드 재가동 시 참조).

---

## 8. 라이선스

미정.

---

## 9. 보안 · 시크릿 신고

- 시크릿·자격 증명이 코드/이슈/문서에 평문 노출된 경우 즉시 회전 + Security Lead 에 신고. 회전 절차와 정책은 [`docs/runbooks/security-policy.md`](docs/runbooks/security-policy.md) 를 따른다.
- 커밋 전에 시크릿 스캐너 훅을 설치한다 ([`tools/secret-scan/README.md`](tools/secret-scan/README.md)).
