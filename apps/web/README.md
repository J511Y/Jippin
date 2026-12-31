# apps/web — 집핀 프론트엔드 (Next.js 16.2 LTS)

Next.js 16.2 LTS · React 19 · Node 22 LTS · pnpm 9 으로 구성된 집핀의 Presentation tier 입니다. 운영은 Vercel(`jippin.ai`)에서 돕니다.
스택은 ADR-0001 §2 ([`docs/adr/0001-stack-reevaluation.md`](../../docs/adr/0001-stack-reevaluation.md)) 가 봉인합니다.

## 개발 명령

```bash
nvm use                          # .nvmrc -> 22
corepack pnpm@9 install
cp .env.example .env.local

corepack pnpm@9 dev              # http://localhost:3000
corepack pnpm@9 typecheck
corepack pnpm@9 lint
corepack pnpm@9 test             # vitest unit (watch 는 test:watch)
corepack pnpm@9 build
corepack pnpm@9 start
```

전역 pnpm 버전과 무관하게 `corepack pnpm@9` 로 부릅니다 (`engines.pnpm` 이 10 미만으로 제한). CI 는 typecheck · lint · test 를 돌립니다.

환경변수 정본은 [`.env.example`](.env.example) 입니다. 실제 값은 `.env.local` 또는 운영 시크릿 매니저에만 보관합니다. 자주 확인하는 것:

- `NEXT_PUBLIC_AGENT_ENABLED` — `true` 가 아니면 `/sessions` 대화 화면 대신 준비 중 안내와 상담 링크가 보입니다. api 의 `AGENT_ENABLED` 와 짝을 맞춥니다.
- `NEXT_PUBLIC_API_BASE_URL` / `API_INTERNAL_BASE_URL` — 브라우저용 / 서버·rewrite(`/api/*`)용 API 주소.
- `NEXT_PUBLIC_SUPABASE_*`, `SUPABASE_FLOW_COOKIE_SECRET` — Supabase Auth.
- `S3_*`, `LEAD_FLOORPLAN_BUCKET`, `SESSION_FLOORPLAN_BUCKET` — 도면 업로드 서명 URL 발급.
- `NEXT_PUBLIC_JUSO_POPUP_KEY` / `NEXT_PUBLIC_JUSO_POPUP_MOBILE_KEY` — 도로명주소 팝업.

## 헬스체크

- `GET http://localhost:3000/healthz` -> `{ "status": "ok", "service": "jippin-web", ... }`

## 디렉터리

```
apps/web/
├── app/
│   ├── (app)/                 # 공통 SiteShell(헤더)이 감싸는 route group
│   │   ├── page.tsx           # / (랜딩)
│   │   ├── sessions/          # (workflow)/ 대화·리포트, landing/ 소개, new/ 리다이렉트, upload-url/
│   │   ├── home-check/        # 우리집 체크 — 인트로, new/, [checkId]/
│   │   ├── leads/             # 상담 신청 — new/, juso-callback/, upload-url/
│   │   ├── faq/               # 자주묻는질문 목록·상세
│   │   ├── contacts/          # → /mypage 리다이렉트 (링크 호환)
│   │   └── mypage/ · prices/ · terms/ · privacy/
│   ├── (auth)/                # /login, /signup, /find-email, /find-password
│   ├── auth/                  # Supabase OAuth·세션 쿠키 Route Handler + 약관 화면 (shell 밖)
│   ├── healthz/route.ts       # 헬스 핸들러
│   ├── a2ui-preview/ · preview/   # 백엔드 없이 카드·우리집 체크 화면을 보는 개발용 미리보기
│   ├── robots.ts · sitemap.ts
│   ├── layout.tsx             # 루트 레이아웃 + LegalNotice 강제 노출 (AGENTS.md §4.6)
│   └── globals.css
├── components/
│   ├── agent/                 # 사전검토 대화 화면 (SessionChat·MessageThread·PlanPanel·ReviewPanel …)
│   ├── a2ui/                  # 에이전트 카드 렌더 계층 (A2uiSurface·jsonrender·cards/)
│   ├── report/                # 리포트 화면의 도면 표시
│   ├── home-check/            # 우리집 체크 퍼널 (주소 검색·진행 폴링·대기 퀴즈·판정 결과)
│   ├── faq/ · leads/ · landing/ · inputs/ · auth/ · analytics/
│   ├── ui/                    # Mantine re-export + PageColumn·PageHeader·CtaButton
│   ├── SiteShell.tsx          # 공통 헤더 + 모바일 Drawer + 로그인/마이페이지
│   ├── LegalNotice.tsx        # 푸터(약관·개인정보·자주묻는질문 링크 + 법적 고지)
│   ├── MobileLegalFooter.tsx  # 모바일 축약 고지 (채팅 화면에서는 숨김 — Drawer 에 전체 고지)
│   └── GridParallax.tsx       # 제도 격자 캔버스 패럴랙스 (DESIGN.md §4.9 도면 모티프)
├── lib/
│   ├── agent/                 # SSE 파싱·스트림 훅·도구 이름표·시작 질문
│   ├── sessions/ · home-check/ · leads/   # 도메인별 API 호출·업로드
│   ├── supabase/ · auth/ · oauth-providers/   # Supabase 클라이언트·provider 매핑·계정 API
│   ├── api-client.ts · api-base-url.ts · auth-token.ts
│   ├── faq.ts · faq-fallback.ts · quiz.ts · quiz-fallback.ts   # 백엔드 콘텐츠 + 정적 폴백
│   ├── site.ts                # 도메인·메타데이터(SEO) 정본
│   └── mantine-theme.ts       # docs/design 토큰 -> Mantine theme/CSS variables
├── proxy.ts                   # Supabase 세션 갱신 + 로그인 필요 경로 확인
├── next.config.mjs            # /api/* rewrite 등
├── Dockerfile                 # Node 22 alpine multi-stage (로컬 compose 용)
└── package.json
```

공통 컨트랙트 타입은 `tsconfig.json` 의 `@contracts/*` 별칭으로 [`packages/contracts`](../../packages/contracts/README.md) 에서 가져옵니다.

## 정보구조 (IA) / 라우트

공통 `SiteShell` 이 `app/(app)` route group 을 감쌉니다. 헤더 메뉴는 **사전검토(베타) / 우리집 체크 / 가격 / 자주묻는질문** 이고, 우측에 로그인/마이페이지 진입을 둡니다. 정본은 `components/SiteShell.tsx` 의 `NAV_ITEMS` 입니다. `/leads/new` 는 메뉴에 넣지 않고 CTA 로만 진입합니다. `/auth/*` 는 shell 바깥(root layout)에 위치해 OAuth 콜백/익명 가입 흐름과 충돌하지 않습니다.

| Route | 역할 | 헤더 메뉴 |
|---|---|---|
| `/` | 랜딩. 서비스 이해 + 사전검토 시작 CTA. | — (로고) |
| `/sessions` | 새 사전검토 대화. `?topic=` 으로 시작 질문을 넘길 수 있고, 첫 메시지를 보내면 주소가 `/sessions/:sessionId` 로 바뀝니다. | 사전검토 |
| `/sessions/new` | `/sessions` 로 영구 리다이렉트 (링크 호환용). | — |
| `/sessions/landing` | 검색 노출용 사전검토 소개 페이지 (sitemap 포함). | — |
| `/sessions/:sessionId` | 진행 중인 대화. 본인 세션인지 확인한 뒤 채팅을 띄웁니다. | 사전검토 |
| `/sessions/:sessionId/report` | 판정·예상 견적·도면 + inline `LegalNotice` + 상담 CTA + PDF 다운로드(`POST /sessions/{id}/report/pdf`). | 사전검토 |
| `/home-check` | 우리집 체크 인트로 — 위반건축물·확장 등재 셀프 진단 진입. | 우리집 체크 |
| `/home-check/new` | 주소(도로명 팝업)·동/호 입력 → `POST /home-check` (202 + 잡 폴링). | 우리집 체크 |
| `/home-check/:checkId` | 발급 진행/판정 결과 + 상담 전환 CTA. 추가인증 시 `POST …/continue`. | 우리집 체크 |
| `/leads`, `/leads/new` | 상담 신청 진입 / 신청 폼. 로그인 없이 신청할 수 있습니다. | — |
| `/faq`, `/faq/:faqId` | 자주묻는질문 목록 / 상세(마크다운 답변). | 자주묻는질문 |
| `/prices` | 가격/상품 소개. | 가격 |
| `/mypage` | 프로필, 상담 현황, 비밀번호 변경, 회원 탈퇴. 로그인 필요. | — |
| `/contacts`, `/contacts/:contactId` | (이전 상담 현황) → `/mypage` 로 리다이렉트. 링크 호환용. | — |
| `/login`, `/signup` | 이메일/비밀번호 로그인·가입(휴대폰 문자 인증) + 카카오 간편 로그인. | — |
| `/find-email`, `/find-password` | 아이디 찾기 / 비밀번호 찾기 (휴대폰 문자 인증). | — |
| `/terms`, `/privacy` | 이용약관 / 개인정보처리방침 (시행 중인 문서 — 내용을 바꾸면 개정 이력을 남깁니다). | — |
| `/auth/callback` | Supabase OAuth callback. **shell 밖 (root layout)** — 변경 금지. | — |
| `/auth/password-login`, `/auth/logout` | 이메일 로그인/로그아웃 세션 쿠키 Route Handler. | — |

세부 제품 판단:

- 사전검토 대화 화면(`sessions/(workflow)`)은 `noindex` 이고, 검색 유입은 `/sessions/landing` 이 받습니다.
- 신청한 상담의 진행 현황은 **마이페이지(`/mypage`)** 에서 관리합니다. 헤더 메뉴에 '상담' 항목은 두지 않습니다.
- `/faq` 는 백엔드 `GET /faqs` 에서 공개 FAQ 전체를 받아 클라이언트에서 카테고리 필터·질문 검색(하이라이팅)·페이징을 처리하고, 상세는 `GET /faqs/{faqId}` 를 씁니다(서버 컴포넌트 + ISR 5분). DB 정본은 `faqs` 테이블(`supabase/migrations/`)이며, 카테고리 슬러그↔한국어 라벨/순서는 `lib/faq.ts`, API 미연결 시 폴백은 `lib/faq-fallback.ts` 가 소유합니다. 시드 마이그레이션으로 문답을 바꾸면 폴백도 같은 내용·id 로 맞춥니다.
- 로그인/회원가입: 이메일+비밀번호와 카카오 OAuth 를 함께 제공합니다. 비밀번호는 Supabase Auth(auth.users)가 단독 관리하며 우리 테이블에는 저장하지 않습니다(AGENTS §4.7 #3). 휴대폰 본인확인은 SOLAPI 문자 인증(백엔드)으로 처리합니다.
- `/sessions/:sessionId/report` 는 AI 사전검토 → 상담 전환의 중심이므로 항상 inline `LegalNotice` 를 노출합니다. (AGENTS.md §4.6 정본 문구)
- 모든 화면은 root layout 의 `LegalNotice` 푸터를 가집니다. 모바일은 축약 고지를 쓰고, 화면 높이를 꽉 채우는 채팅에서는 햄버거 Drawer 안에 전체 고지를 둡니다.

## 인증 전략 (Supabase Auth SSOT)

CMP-603/CMP-604 이후 웹 인증의 정본은 **Supabase Auth** 입니다. 기존 `localStorage.jippin_anonymous_user_id` + `/auth/anonymous-users` dual-write 경로는 제거되었고, 남은 route/helper 는 accidental call 을 410/throw 로 실패시킵니다.

- 설계 정본: [`docs/runbooks/supabase-web-auth.md`](../../docs/runbooks/supabase-web-auth.md).
- 클라이언트: `@supabase/supabase-js` + `@supabase/ssr` 도입 (Next.js 16 App Router · Edge proxy / Route Handler / Server Component cookie 통합).
- 비회원 흐름: `supabase.auth.signInAnonymously()` 로 익명 세션 발급. 도면/리포트 ownership 은 Supabase `auth.users.id` 를 사용한다.
- 전환 시점: 익명 user 는 `supabase.auth.linkIdentity({ provider })`, 신규 로그인은 `supabase.auth.signInWithOAuth({ provider })`. `linkIdentity` 실패 시 "익명 데이터 이전" 모달 ladder 로 fallback (runbook §4.2.2). provider 화이트리스트는 `google | kakao | naver` (ADR-0003 봉인). SDK 에 넘기는 식별자는 `lib/supabase/providers.ts` 매핑을 거치며 Naver 는 `custom:naver`.
- **MVP linking 정책 (CMP-572 CEO 결정)** — Manual identity linking only. 동일 verified email 자동 link 는 Supabase 콘솔에서 OFF 봉인. 이미 다른 user 에 연결된 provider identity 의 익명 세션 연결 시도는 §4.2.2 fallback ladder (기존 계정 로그인 + 데이터 이관 분기) 로만 처리하며 자동 병합 금지. 상세는 runbook §0.0.
- OAuth callback: `/auth/callback?next=<원래 목적지>` Route Handler 가 `exchangeCodeForSession` 으로 세션 쿠키를 저장한 뒤 `next` 로 302. Supabase 콘솔 redirect allow list 도 `/auth/callback` 기준 (runbook §4.7).
- Kakao Sync 동의 audit: callback Route Handler 가 `POST /auth/terms/kakao-sync` 를 호출 → 백엔드가 `terms_consents(source='kakao_sync')` 단일 트랜잭션 insert (runbook §4.5.2).
- FastAPI 호출: `Authorization: Bearer <session.access_token>` 헤더를 사용한다. `x-jippin-anon-id` legacy header 는 더 이상 전송하지 않는다.
- 익명 사용 범위: 상담 신청(`POST /leads`)·우리집 체크·사전검토 세션·리포트/PDF 는 익명 세션으로도 됩니다(ADR-0007 등). 회원 전용 목록(`GET /leads/mine`, `GET /home-check/mine`)은 403 `AUTH_ANONYMOUS_TOKEN_NOT_ALLOWED` 로 거부합니다. runbook §4.4 의 conversion-only 표는 이 결정 이전 기준입니다.
- 익명으로 신청한 상담은 로그인 뒤 `POST /auth/claim-anonymous-leads` 로 새 계정에 옮깁니다 (`components/AnonymousLeadClaimer.tsx`).

## A2UI / 에이전트 채팅

- `components/agent/SessionChat.tsx` — 사전검토 대화의 본체. `MessageThread`(대화), `MessageComposer`(입력), `PlanPanel`(도면), `ReviewPanel`(검토 진행), `ActivitySteps`(도구 진행 표시), `FollowUpQuestions`(추천 질문)로 나뉩니다.
- `lib/agent/` — `POST /sessions/{id}/agent/runs` 의 SSE 를 `fetch` 스트림으로 읽습니다. `NEXT_PUBLIC_AGENT_BASE_URL`(`.env.example` 에는 없음) 이 있으면 그 주소로 직접 부르고(프록시 버퍼링을 피하려는 것 — api 의 CORS 허용 필요), 없으면 `NEXT_PUBLIC_API_BASE_URL` 을 씁니다.
- `components/a2ui/` — 에이전트가 내려주는 `{ kind, payload }` 스펙을 카드로 렌더하는 계층입니다. `jsonrender.tsx` 가 카탈로그(json-render + Zod 검증), `cards/` 가 주소 후보·도면 요청·도면 확인·벽/창호 오버레이·준공도면 선택·판정 요약·상담 연결 카드입니다.
- 카드가 어떻게 보이는지는 `/a2ui-preview` 에서 백엔드 없이 확인합니다.

이벤트·요청·상태의 정본 스키마는 `packages/contracts` 의 `agent-sse-event` · `agent-run-request` · `agent-run-status` 입니다.

## 컴포넌트 / 디자인 규칙

새 화면 체크리스트 정본은 [`AGENTS.md §4.8.1`](../../AGENTS.md) 과 [`docs/design/DESIGN.md §4.5~§4.9`](../../docs/design/DESIGN.md) 입니다. 요약:

- 기본 UI 베이스는 Mantine입니다. 새 화면은 `@mantine/core`, `@mantine/form`, `@mantine/modals`, `@mantine/notifications`, `@mantine/dates` 를 우선 사용합니다.
- `components/ui/index.ts` 는 Mantine re-export + **디자인 시스템 표준 컴포넌트**의 단일 표면입니다:
  - `PageColumn` — 페이지 내부 콘텐츠 폭(`prose` 720 / `form` 560 / `funnel` 460). 바깥 Container 는 `SiteShell` 이 전 페이지 `lg` 로 고정하므로, 좁힘은 항상 이 컴포넌트로.
  - `PageHeader` — 페이지 타이틀(h1)+부제 표준 블록. 페이지별 `fz` 오버라이드 금지.
  - `CtaButton` — 전환(상담·견적·다운로드) CTA 표준(coral, 화면당 1회). 기능 진입·폼 제출은 `Button color="jippin" variant="filled"`.
- 집핀 토큰은 `lib/mantine-theme.ts` 에서 Mantine theme/CSS variables로 노출합니다(타입스케일·coral 램프·`--jippin-fz-*`·격자 토큰 포함). 색·폰트·법적 고지 문구 변경은 `docs/design/DESIGN.md` 하위 정본과 함께 갱신합니다.
- 페이지 배경은 **흰 캔버스 + 제도 격자**(`app/globals.css body::before` — 가독성 마스크·`GridParallax` 0.22× 패럴랙스)입니다. 회색 배경(`#F8F9FA` 류) 하드코딩 금지 — 표면은 카드 또는 `--jippin-brand-surface` 틴트로.
- Server Component 에서 Mantine `component={Link}` 금지(SSG prerender 파괴) — `component="a"` + 왜-주석 또는 'use client' 분리(`LeadCtaButton`·`HeroStartCta` 패턴).
- 모바일: 터치 타깃 ≥44px, 하단 고정 요소(채팅·퍼널 도크)는 safe-area 여백. 내비게이션은 우상단 햄버거+`Drawer` 단일 패턴입니다(하단 탭바 없음). Drawer 는 하단 bottom sheet 를 기본으로 검토하고, 짧은 확인·다운로드만 full-screen Modal 을 사용합니다.

## 컨테이너

운영 배포는 Vercel 이고, 이미지는 로컬 compose([`infra/compose`](../../infra/compose/README.md))에서 씁니다. `NEXT_PUBLIC_*` 와 `API_INTERNAL_BASE_URL` 은 빌드할 때 번들에 박히므로 실행할 때 `-e` 로 넘겨도 바뀌지 않습니다. 빌드 인자로 넘깁니다.

```bash
docker build -t jippin/web -f apps/web/Dockerfile \
  --build-arg NEXT_PUBLIC_API_BASE_URL=/api \
  --build-arg API_INTERNAL_BASE_URL=http://host.docker.internal:8000 \
  --build-arg NEXT_PUBLIC_SUPABASE_URL="$NEXT_PUBLIC_SUPABASE_URL" \
  --build-arg NEXT_PUBLIC_SUPABASE_ANON_KEY="$NEXT_PUBLIC_SUPABASE_ANON_KEY" \
  --build-arg NEXT_PUBLIC_AGENT_ENABLED=true \
  apps/web
docker run --rm -p 3000:3000 -e SUPABASE_FLOW_COOKIE_SECRET jippin/web
```
