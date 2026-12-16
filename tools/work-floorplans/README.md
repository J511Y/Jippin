# 워크 내부 도면 조회 서비스

검수본을 만들 때는 [로컬 치수 자동 가림과 검수 방법](MASKING.md)을 참고한다.

워크 호스트에서 기존 파일 색인을 읽고, 사용자가 선택한 **마스킹 검수본 또는 AI 참고도**를 집핀 API에 전달한다. 조회 경로에서는 워크 DB와 공유폴더에 쓰지 않는다. 신규 완료 처리와 외부 연결은 [운영 안내](../../docs/runbooks/work-floorplans.md)를 따른다. 야간 색인 전에도 동작하되 누락된 자료는 찾을 수 없다.

## 실행 환경

Python 3.13 및 기존 apps/api/uv.lock의 FastAPI, Uvicorn, psycopg, Pydantic, Pillow를 사용한다. 다음은 이 디렉터리에서 실행하는 예다. 실제 자격증명은 워크 서버에서만 주입한다.

| 변수 | 값 |
| --- | --- |
| WORK_FLOORPLANS_DSN | sh_erp 전용 읽기 계정의 연결 문자열. lookup.sql이 조회하는 cases, services, files 열만 SELECT 허용 |
| WORK_FLOORPLANS_TOKEN | 집핀 서버와만 공유하는 전용 무작위 ASCII 토큰 32자 이상 |
| CASE_FOLDER_ROOT | 워크에 설정한 UNC 루트 |
| CASE_FOLDER_STORAGE_ROOT | 동일 폴더의 절대 마운트 경로. 서비스에는 읽기만 허용 |
| WORK_FLOORPLANS_APPROVALS | 공유폴더 외부, 워크 운영자 전용 디렉터리 안에 있는 UTF-8 JSON 절대 경로. 최초 내용은 빈 객체 `{}` |

```sh
uv sync --project ../../apps/api --frozen
uv run --project ../../apps/api --no-sync python -m uvicorn bridge:app --host 127.0.0.1 --port 8041 --no-access-log
```

위는 직접 연결 예시다. 운영 환경의 인바운드 포트 없는 연결은 [커넥터 안내](../../docs/runbooks/work-floorplans.md)를 따른다. 직접 연결 시 워크 호스트 내부에서만 포트를 열고 집핀 API 서버가 접근할 수 있는 인증된 사설 TLS 경로로 연결한다. 요청 본문, 인증 헤더, 응답을 프록시 로그에 남기지 않는다. 서비스 계정은 승인 디렉터리도 읽기 전용이다. 주소 입력과 승인 쓰기 작업은 별도 운영자 계정으로 한다. HTTP 요청마다 승인 파일을 다시 읽으므로 재기동 없이 철회할 수 있다.

## 야간 색인 완료 후 원본 중복 실측

워크 호스트에서 읽기 전용 DB와 두 폴더 경로만 설정하고 실행한다. 승인·마스킹 전 원본을 읽으며 파일이나 워크 색인을 변경하지 않는다.

```sh
python duplicate_audit.py
python duplicate_audit.py --full
```

기본 실행은 주소·파일 ID 순 첫 100행으로 연결과 판독을 확인한다. 대표 표본은 아니다. 전수 모드는 활성 의뢰의 공유폴더 색인 중 두 파일명에 정확히 일치하는 모든 행을 대상으로 한다. 삭제·누락 표시된 행과 취소 의뢰는 제외한다. 단일 실행에서 32행씩 가져와 파일 한 개씩 50ms 간격으로 읽는다. 중간에 중단하면 결과를 집계하지 않는다. 출력은 최종 집계 JSON 한 줄이다.

- indexed 중 unreadable은 경로·크기·판독 실패를 포함한다. 나머지 readable만 중복을 비교한다. 단일 파일은 32 MiB, 2,400만 픽셀까지 읽는다.
- exact_unique는 주소를 가리지 않고 바이트가 다른 원본 수다. exact_duplicate_groups는 동일 바이트가 둘 이상인 묶음 수, exact_duplicate_files는 각 묶음에서 대표 한 장을 뺀 나머지 합계다. 무작위 값을 섞은 SHA-256과 횟수만 임시 SQLite에 기록하고 종료 시 폐기한다.
- visual_groups는 같은 주소 안에서 아래의 RGB 비교를 거쳐 남은 대표 수다. 주소는 정규 도로명, 도로명, 지번 순으로 택한 문자열 기준이며 서로 다른 표기는 별도로 계산한다. 주소 없는 no_address는 시각 비교에서 뺀다. 주소별 최대 64개 대표까지만 유지하고 이후 어느 대표와도 맞지 않으면 visual_unclassified로 분리한다.
- visual_duplicate_groups와 visual_duplicate_files는 같은 주소 안에서 시각적으로 겹친 묶음 수와 대표를 뺀 수다. 바이트 중복과 겹칠 수 있어 두 수치를 더하지 않는다. 어느 값도 실제 고유 평면 수나 삭제 기준을 뜻하지 않는다.

## 중복 검토와 승인

워크 운영자 전용 디렉터리의 address.json에 한 주소를 넣는다. 예를 들어 `{"road_address":"서울 강서구 가상로 12","building_dong":"101","unit_ho":"402"}` 형식이다. 주소를 셸 명령행에 직접 넣지 않는다. 아래 명령은 위의 Python 환경을 활성화하고 실행한다.

```sh
python review.py list /private/address.json
python review.py approve /private/address.json "$FILE_UUID" "$SOURCE_SHA256" /private/reviewed.jpg --confirm-reviewed
python review.py revoke "$FILE_UUID"
```

1. 목록에서 워크 파일 ID, 원본 SHA-256, 바이트 중복 여부, 유사 이미지 그룹을 확인한다. 이 명령은 해당 주소의 원본을 읽는다. 현장명이나 주소, 파일 경로는 출력하지 않는다.
2. 각 그룹의 대표 도면을 워크에서 열어 실제 평면과 방향, 버전, 공개 권한을 확인한다. [로컬 검수 화면](MASKING.md)에서 치수를 자동으로 가린 뒤 이름, 동호수, 연락처와 개인정보, 남은 도면 수치 등을 직접 확인하고 수정한 JPEG를 별도로 준비한다. 검수자가 해당 원본과 검수본이 정확히 대응하며 집핀 분석과 미리보기에 제공 가능함을 확인한 경우에만 approve를 실행한다. 자동 승인은 없으며 원본과 동일한 바이트는 거부한다.
3. 승인 시 의뢰 ID·파일 ID·원본 및 검수본 SHA-256을 연결한다. 검수본만 승인 파일 옆 masked 디렉터리에 보관한다. 동시에 여러 승인 작업을 수행하지 않는다. revoke는 연결을 철회한다. 다른 승인이 참조할 수 있어 검수본 자체는 삭제하지 않는다. 두 파일과 주소 입력, 승인 명단은 모두 저장소 외부에 둔다.

## 검색과 선택

두 POST 요청 모두 Authorization Bearer 인증을 사용한다. 호출 주체는 집핀 API다. 집핀에서 사용자와 세션 소유권을 확인하고 확정 주소를 구성하며, 사용자에게 내부 토큰이나 원본을 노출하지 않는다.

- /v1/floorplans/search 에서 road_address, jibun_address, apartment_name, building_dong, unit_ho를 받는다. 각 값은 문자열 또는 null이다. found 응답의 candidates에는 sha256, kind(as_built, before 또는 layout), preview_base64(JPEG 최대 160 KiB)만 포함한다.
- /v1/floorplans/select 에는 위 필드와 sha256을 보낸다. 같은 조회와 검증을 반복하여 검수본은 분석용 JPEG로 최대 10 MiB, layout은 새로 그린 JPEG와 도형 좌표를 포함한 layout-v1 JSON으로 반환한다. 사내 발신 연결은 응답당 1,400,000바이트로 제한한다. 바뀐 후보는 409, 서비스 장애는 503이다.
- 주소가 부족하거나 상충하면 needs_address, 현재 조회 범위에 의뢰가 없으면 no_match, 대상 파일 행이 없으면 not_indexed, 승인·자동 검증이 불충분하면 unverified, DB 장애나 과부하면 unavailable로 구분한다. 어떤 상태도 실제 미보유를 확정하지 않는다.

도로명 또는 지번이 일치해야 하며 시도 약칭을 함께 비교한다. 단지명과 행정구역만으로는 이미지를 내보내지 않는다. 취소·삭제·누락, 기존 보관소와 0바이트·판독 실패 자료를 제외한다. 연결 폴더 내 준공도면.jpg와 변경전-모형.jpg만 허용한다. 동호 일치, 동 일치, 준공도면, 최근 확인 순으로 최대 257행에서 승인된 자료를 12건까지 읽는다.

검수본 해시와 분석 JPEG 해시로 같은 파일을 묶는다. 종횡비 차이가 0.3% 이내인 경우에만 256픽셀 정사각형 RGB 이미지의 전체·구역별 차이를 비교한다. 재압축된 유사본을 줄이기 위한 기준이며 같은 평면임을 보증하지 않는다. 회전·반전 정합을 하지 않는다. 미세한 수정본이 합쳐지거나 크게 잘라낸 중복본이 남을 수 있다. 중복 제거 후 최대 4건을 제시한다. 실제 파일의 품질과 중복률은 검수 표본에서 별도 측정한다.

## 로컬 검증

```sh
python -m pytest -q test_bridge.py
node test_lookup.cjs /path/to/installed/@electric-sql/pglite
```

첫 검증은 가상 이미지와 요청으로 인증·중복·철회·경로·선택을 검사한다. 두 번째는 PGlite의 일회용 테이블에서 실제 조회 SQL을 실행한다. 운영 DB나 공유폴더에 연결하지 않는다.
