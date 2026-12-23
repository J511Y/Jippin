# 워크 지역 준비사항 조회 (에이전트 `get_district_guide`)

사전검토 에이전트가 "우리 구는 뭐가 필요해요" 같은 지역 조건 질문에 답할 때, 워크가 관리하는
지자체 특이사항 가운데 **고객 공개로 표시한 항목만** 받아 온다. 워크 쪽 정본은 워크 저장소
`docs/ERP-인계/03-결정사항.md` C12-3 이다.

## 흐름

```
에이전트 get_district_guide ──▶ apps/api/src/services/work_guide.py
        └─ POST {WORK_GUIDE_URL}/api/jippin/district-guide   (Authorization: Bearer WORK_GUIDE_TOKEN)
              본문: {"site": {"sido", "sigungu", "eupmyeondong"}}
              응답: {ok, region, available, items[{stage, text, effectiveFrom}], updatedAt, needRegion}
```

- **보내는 것은 행정구역뿐이다.** 세션 주소(`region_of`)든 고객이 말한 지역(`spoken_region`)이든
  시도·시군구·읍면동으로 읽힌 조각만 구조화해서 보낸다. 자유 문장은 보내지 않는다 — 도로명·번지·
  건물명·동·호와 사용자 식별자는 워크로 가지 않고, 행정구역을 읽지 못하면 워크를 부르지 않는다.
- **받는 것은 고객 공개 항목뿐이다.** 워크가 지자체를 확실히 가리지 못하면 `available:false`이고,
  에이전트는 지역 조건을 추정하지 않고 "접수 후 담당자 확인"으로 안내한다.
- 같은 지역의 응답은 프로세스 메모리에 10분 둔다. 실패는 캐시하지 않는다.
- 진행 상황·입금·서류처럼 의뢰에 묶인 워크 조회는 이 경로에 없다(본인 확인이 없는 화면이다).

## 켜는 법 (운영자)

두 값이 모두 있어야 도구가 등록된다(`Settings.work_guide_enabled`). 하나라도 비면 에이전트는
이 도구를 갖지 않고, 프롬프트에도 지역 조회 지침이 붙지 않는다.

| 위치 | 이름 | 값 |
|---|---|---|
| 워크 맥미니 `.env` | `JIPPIN_GUIDE_TOKEN` | 32자 이상 난수 (`openssl rand -base64 32`) |
| 집핀 Fly secret | `WORK_GUIDE_TOKEN` | 위와 같은 값 |
| 집핀 Fly secret | `WORK_GUIDE_URL` | 워크 공개 주소 (`https://…`, 경로 없이) |

순서: 워크에 토큰을 넣고 배포 → 집핀 secret 등록 → 집핀 API 재시작. 다른 토큰
(`PARTNER_API_TOKEN`, `WORK_FLOORPLAN_TOKEN`, 워크의 `ALF_API_TOKEN`)을 재사용하지 않는다.

## 확인

- 워크: 토큰 없이 부르면 401, 토큰과 `{"site":{"sigungu":"수원시 영통구"}}`로 부르면 `available:true`.
- 집핀: 대화에서 "분당구는 준비할 게 따로 있나요?"라고 물으면 진행 표시에 "이 지역의 준비사항을
  확인하고 있어요"가 뜬다. API 로그에 `work_guide_unavailable`이 찍히면 주소·토큰을 확인한다.

## 끄는 법

집핀 secret `WORK_GUIDE_URL` 또는 `WORK_GUIDE_TOKEN`을 비우고 재시작한다. 워크 쪽은
`JIPPIN_GUIDE_TOKEN`을 비우면 라우트가 401 로 닫힌다.
