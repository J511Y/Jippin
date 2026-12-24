# Jippin — 로컬 단일 인스턴스 오케스트레이션 (CMP-530)

`docker compose up` 한 번으로 **web + api + redis** 가 부팅되고 `/healthz` 200 이 반환되는 단일 인스턴스 구성. CEO 브리프 §2 D2 의 산출물이며, 지금은 **로컬 개발용**이다. 운영은 분리형 토폴로지(Vercel + Fly.io, ADR-0006)로 돌고 이 구성을 쓰지 않는다.

봉인 (반드시 준수):

- 단일 호스트 1대 가정. k8s / ECS 매니페스트 금지.
- Postgres 컨테이너 금지 — 외부 managed Postgres (`DATABASE_URL` / `DATABASE_POOL_URL`) 직결. SSOT 는 **Supabase project**. `docker compose up` 은 DB migration 을 실행하지 않는다.
- 모델 가중치 / 대용량 바이너리는 이미지에 포함하지 않는다 (런타임 볼륨 마운트).
- 시크릿은 `infra/compose/.env` 로컬에서만 읽고 커밋 금지 (AGENTS.md §4.4).

> 신규 개발자는 **§2 → §3 → §4** 순서로 30분 내 부팅을 목표로 한다 (CEO §10 #3).

---

## §1. 구성

| 서비스 | 이미지 / 빌드 컨텍스트 | 호스트 포트 | 헬스체크 | 의존성 |
|---|---|---|---|---|
| `web` | `apps/web/Dockerfile` (Next.js 16.2 LTS `next start` + Supabase Auth SSR) | 3000 → 3000 | `wget /healthz` 30s | `api` healthy |
| `api` | `apps/api/Dockerfile` (FastAPI + Supabase Postgres) | 8000 → 8000 | `urlopen /healthz` 30s | `redis` healthy |
| `redis` | `redis:7-alpine` | 6379 → 6379 | `redis-cli ping` 10s | — |
| `nginx` (옵션) | `nginx:1.27-alpine` + `infra/docker/nginx.conf` | 80 → 80 | — | `web`+`api` healthy |

세움터 워커(`apps/seumteo-worker`)와 관리자 콘솔(`apps/admin`)은 compose 에 없다. 각 README 대로 따로 띄운다.

네트워크: 단일 브리지 `jippin`. 컨테이너 간 통신은 서비스명(`web`/`api`/`redis`)으로.
볼륨: `jippin-redis-data` (redis AOF 영속).

`nginx` 는 `profiles: ["edge"]` 로 묶여 있어 기본 `up` 에서는 기동되지 않는다. CEO §1.2 단일 진입점이 필요한 환경에서만 `--profile edge` 또는 `make up-edge` 로 활성화한다.

---

## §2. 사전 요구사항

1. Docker Engine 24+ / Docker Compose v2 (`docker compose version` 확인).
2. 외부 managed Postgres 두 URL — `DATABASE_URL` (non-pooler, 에이전트 체크포인터·DDL) / `DATABASE_POOL_URL` (pooler, 요청 경로). 둘 다 Supabase project 가 발급한 값이다.
3. Supabase Auth 환경변수.
   - `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `SUPABASE_FLOW_COOKIE_SECRET` — 비면 `docker-compose.yml` 의 `${...:?}` 가드가 부팅을 막는다 (위 DB URL 둘도 같다).
   - `SUPABASE_REF`, 또는 `SUPABASE_JWT_ISSUER` + `SUPABASE_JWKS_URL` — 가드가 없어 컨테이너는 뜨지만, 비면 로그인이 필요한 API 가 503 `AUTH_SESSION_CONFIG_MISSING` 을 낸다. 직접 지정한 값이 파생값보다 우선하므로, `SUPABASE_REF` 만 쓸 때는 예시에서 복사된 `SUPABASE_JWT_ISSUER`·`SUPABASE_JWKS_URL` 자리표시자를 비운다.
   - `SUPABASE_JWT_SECRET` 은 legacy 라 채우지 않아도 된다.
4. (선택) GNU make. Windows 사용자는 §3 의 원시 명령을 직접 사용해도 동일하다.

```bash
cp infra/compose/.env.example infra/compose/.env
$EDITOR infra/compose/.env       # DATABASE_URL, DATABASE_POOL_URL, NEXT_PUBLIC_SUPABASE_*, SUPABASE_FLOW_COOKIE_SECRET, SUPABASE_REF 등 채워넣기
```

`.env` 는 `.gitignore` 차단되어 커밋되지 않는다. `.env.example` 만 트래킹된다.

알아 둘 것:

- api 컨테이너는 `docker-compose.yml` 의 `environment:` 에 적힌 변수만 받는다. 주소 검색·문자·우리집 체크·워크 연동 키는 전달하지 않으므로 그 기능은 compose 에서 꺼져 있다. 필요하면 api 를 직접 띄운다 ([`apps/api/README.md`](../../apps/api/README.md)).
- 사전검토 대화를 켜려면 `AGENT_ENABLED=true` + `OPENAI_API_KEY` + direct(5432) `DATABASE_URL` 이 필요하다. 화면 쪽 `NEXT_PUBLIC_AGENT_ENABLED` 도 함께 켠다 — 빌드할 때 박히는 값이라 바꾸면 web 이미지를 다시 빌드한다.

---

## §3. 단축 ↔ 원시 명령 대조표

루트 `Makefile` 이 모든 단축 명령을 제공한다. `make` 가 없는 환경(특히 Windows)에서는 우측의 원시 `docker compose` 명령을 그대로 사용한다.

| 의도 | 단축 (Makefile) | 원시 (docker compose) |
|---|---|---|
| 포그라운드 부팅 | `make up` | `docker compose --env-file infra/compose/.env -f infra/compose/docker-compose.yml [-f infra/compose/docker-compose.override.yml] up --build` |
| 백그라운드 부팅 | `make up-detach` | `... up --build -d` |
| prod 부팅 (override 무시) | `make up-prod` | `docker compose --env-file infra/compose/.env -f infra/compose/docker-compose.yml up --build -d` |
| nginx 동반 | `make up-edge` | `... --profile edge up --build -d` |
| 정지 | `make down` | `... down` |
| 정지 + 볼륨 폐기 | `make down-clean` | `... down -v` |
| 단일 서비스 로그 | `make logs SVC=api` | `... logs -f --tail=200 api` |
| 컨테이너 상태 | `make ps` | `... ps` |
| 단일 서비스 재기동 | `make restart SVC=web` | `... restart web` |
| 컨테이너 내부 명령 | `make exec SVC=api CMD="ls src"` | `... exec api sh -lc "ls src"` |
| 파싱 검증 | `make config` | `... config --quiet` |
| 사전 점검 | `make doctor` | (없음 — Makefile 전용) |

DB migration 은 `supabase/migrations/*.sql` + Supabase GitHub Integration 이 담당한다. 로컬 `up` 경로는 마이그레이션을 실행하지 않는다. `Makefile` 의 `make migrate` / `make migration` 은 Alembic 시절 명령이라 쓰지 않는다.

원시 명령에서 `[-f ... override.yml]` 은 그 파일이 존재할 때만 붙인다 (§4 참조).

---

## §4. 개발자 hot-reload 오버레이 (override) 활성화

`docker compose` 는 cwd 의 `docker-compose.override.yml` 을 **자동으로 머지**한다. 본 레포는 봉인된 이미지가 호스트 소스로 덮어쓰이는 사고를 피하기 위해 오버레이를 `*.example.yml` 로 트래킹하고, 활성화는 명시적 1회 cp 로만 허용한다.

```bash
# 활성화 (개발자 본인의 머신에서만)
cp infra/compose/docker-compose.override.example.yml \
   infra/compose/docker-compose.override.yml

# api 의 command 를 src.main:app 으로 고친다 (아래 주의)
make up         # 자동으로 override 가 머지된다

# 비활성화 (= prod 부팅으로 복귀)
rm infra/compose/docker-compose.override.yml
```

> **주의**: 예시 파일의 api command 는 `app.main:app` 으로 적혀 있는데 실제 모듈은 `src.main:app` 이다. 복사한 `docker-compose.override.yml` 에서 고친 뒤 띄운다.

오버레이가 활성화되면:

- `web` — `apps/web` 이 컨테이너 `/app` 으로 마운트되고 `next dev` 가 변경을 감지한다 (`CHOKIDAR_USEPOLLING=1`).
- `api` — `apps/api/src` 가 컨테이너 `/app/src` 로 마운트되고 `uvicorn --reload` 가 감지한다 (`WATCHFILES_FORCE_POLLING=1`).
- 두 서비스의 헬스체크는 dev 모드에서 비활성화되어 watcher 콜드스타트와 경합하지 않는다.

활성화된 override 는 `.gitignore` 차단되어 절대 커밋되지 않는다.

---

## §5. 헬스체크 & 완료 정의

부팅 후 60초 이내에 모든 서비스가 healthy 상태여야 한다.

```bash
make ps           # STATUS 컬럼에 (healthy) 가 표시되는지 확인
curl -sf http://localhost:8000/healthz | jq .     # 200 + DB SELECT 1 응답 (Supabase)
curl -sf http://localhost:3000/healthz | jq .     # 200 + Next.js BFF 응답
curl -s  http://localhost:3000 | head -20         # Next.js 랜딩
```

완료 정의:

- `docker compose up --build` 후 60초 이내 web/api/redis 가 healthy.
- `curl http://localhost:8000/healthz` 200 + 외부 Supabase Postgres SELECT 1 성공.
- `curl http://localhost:3000` 가 Next.js 랜딩 반환.
- 본 README 만 보고 신규 개발자가 30분 이내 로컬 부팅 가능.

---

## §6. 시크릿 봉인

| 자산 | 위치 | 트래킹 | 가드 |
|---|---|---|---|
| 자리표시자 | `infra/compose/.env.example` | ✅ | 자리표시자만 |
| 실제 값 | `infra/compose/.env` | ❌ (`.gitignore`) | 로컬 전용 |
| dev 오버레이 (활성) | `infra/compose/docker-compose.override.yml` | ❌ (`.gitignore`) | 활성화 시 호스트만 |
| dev 오버레이 (예시) | `infra/compose/docker-compose.override.example.yml` | ✅ | — |

`docker-compose.yml` 의 `${...:?}` 가드(§2 의 필수 다섯 개)가 부재 시 부팅을 차단한다.

```bash
# .env 가 없거나 키가 비어 있을 때
docker compose -f infra/compose/docker-compose.yml config
# → error: required variable DATABASE_URL is missing a value:
#   DATABASE_URL must be set (non-pooler / direct port)
```

---

## §7. 일부 서비스만 띄우기

`web` 은 `api` 가, `api` 는 `redis` 가 healthy 가 되어야 기동된다 (`depends_on`). 필요한 서비스만 고르면 앞단까지 함께 뜬다.

```bash
# api + redis 만 (web 은 apps/web 에서 직접 개발 서버로)
docker compose --env-file infra/compose/.env \
  -f infra/compose/docker-compose.yml up --build api
```

---

## §8. nginx 단일 진입점 (옵션 / 스텁)

CEO §1.2 의 단일 진입점은 `nginx` 서비스로 스텁되어 있다. 기본 부팅에서는 비활성, `make up-edge` 또는 `--profile edge` 로만 기동된다. 운영 진입점은 아니다.

- 설정 파일: `infra/docker/nginx.conf` (`/api/*` → api, `/*` → web).
- TLS / 도메인 / rate-limit 설정은 들어 있지 않다.
- 외부 80 노출과 충돌하는 호스트(예: 다른 nginx 가 이미 80 점유)에서는 활성화하지 않는다.

---

## §9. 빠른 트러블슈팅

| 증상 | 원인 / 조치 |
|---|---|
| `required variable DATABASE_URL is missing` | `infra/compose/.env` 생성 / 값 채워넣기. `make doctor` 로 사전 점검. |
| 로그인 뒤 API 가 503 `AUTH_SESSION_CONFIG_MISSING` | `.env` 의 `SUPABASE_REF` (또는 `SUPABASE_JWT_ISSUER` + `SUPABASE_JWKS_URL`) 와 `AUTH_JWT_SECRET` 을 채운다. |
| `/sessions` 에 준비 중 안내만 보임 | `NEXT_PUBLIC_AGENT_ENABLED=true` 로 두고 web 이미지를 다시 빌드한다. |
| `api` 가 `unhealthy` 로 떨어짐 | `make logs SVC=api` 로 DB 연결/SSL 메시지 확인. `DATABASE_URL` 에 `sslmode=require` 포함 필수 (Supabase). |
| `web` 가 `api` 를 못 부름 | Browser 경로는 `NEXT_PUBLIC_API_BASE_URL=/api`, server/rewrite 경로는 `API_INTERNAL_BASE_URL=http://api:8000` 확인. |
| Windows 에서 dev hot-reload 미동작 | override 의 `WATCHFILES_FORCE_POLLING=1` / `CHOKIDAR_USEPOLLING=1` 확인. |
| `make up` 직후 web 만 떨어짐 | `depends_on: api.healthy` — api 가 healthy 가 될 때까지 web 은 대기. `make ps` 로 진행 확인. |
| 포트 충돌 (3000/8000/6379/80) | 호스트의 기존 프로세스 종료 또는 compose 의 ports 매핑 조정 (커밋 금지 — 로컬 fork). |

---

## §10. 참조

- CEO 브리프 §2 D2 (오케스트레이션 산출물), §10 #3 (30분 부팅).
- AGENTS.md §2 (모노레포 구조), §4.4 (환경변수 / 시크릿), §5.9 (CI/CD 워크플로우).
- ADR-0001 §5 (컨테이너 런타임 결정), §9 (이미지 봉인).
- ADR-0004 (Supabase 전환) · `docs/runbooks/supabase-branching.md` · `docs/runbooks/supabase-migration-plan.md`.
- 운영 배포: [`DEPLOYMENT.md`](../../DEPLOYMENT.md) §5 · ADR-0006 · `docs/runbooks/fly-api-deploy.md`.
