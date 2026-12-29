# 디자인 결정 0003 — 컨트롤 외곽선 색 토큰 `form.controlBorder`(#768891)

- **상태**: **Proposed (2026-12-28)** — 사전검토 대화 화면 사용성 점검에서 나온 수정. 운영자 확인 전이다.
- **관련**: [`COLOR_SYSTEM.md §3.1`](../COLOR_SYSTEM.md), `apps/web/lib/mantine-theme.ts`(`jippinTokens.form.controlBorder`, `--jippin-form-control-border`), `apps/web/app/globals.css`(`.chat-composer`, `.chat-address`, `.chat-unit__fields`, `.chat-review`).
- **영향 범위**: `DESIGN` · `DOCS` · `WEB`.

## 배경 / 문제

사전검토 대화의 입력창, 주소 입력, 동·호수 입력, 확인 질문의 선택 줄은 외곽선으로 `brand.border #D9E3E1` 을 썼다.
이 색은 흰 바탕 대비가 1.31:1 이다. 카드 테두리나 구분선으로는 충분하지만, 입력란의 경계로는 어디를 눌러야 하는지
알아보기 어렵고 WCAG 1.4.11(비텍스트 대비 3:1)에 못 미친다.

기존 토큰 중에는 맞는 값이 없다. `brand.copy #48606A`(6.6:1)는 본문 글자색이라 선으로 쓰면 입력란이 본문보다
도드라지고, `brand.primary` 는 포커스·선택 상태의 색이라 평소 외곽선에 쓰면 상태 구분이 사라진다.

## 결정

| 항목 | 결정 |
|---|---|
| 토큰 | `form.controlBorder` = `#768891` → CSS 변수 `--jippin-form-control-border` |
| 의미 | **조작하는 컨트롤(입력란·선택 줄)의 평소 외곽선.** `brand.border` 와 같은 청록 회색 계열에서 명도만 낮췄다 |
| 대비 | 흰색 위 3.68:1 · `brand.surface #F7FBFA` 위 3.53:1 · `jippin.0 #E7F5F4` 위 3.29:1 |
| 용도 | 사전검토 대화의 입력창·주소 입력·동·호수 입력·확인 질문 선택 줄과 입력란, 입력창 옆 보조 버튼의 외곽선 |
| 쓰지 않는 곳 | 카드 테두리·구분선·장식 경계(계속 `brand.border`), 글자색, 배경 |
| 상태 우선순위 | 오류는 `status.danger`, 포커스·선택은 `brand.primary` 가 이 색을 덮는다 |

## 검토한 대안

- **`brand.border` 를 전역에서 진하게** — 카드와 구분선까지 모두 진해져 화면 전체의 선이 무거워진다. 범위가 넓어 기각.
- **`brand.copy` 재사용** — 대비는 넉넉하지만 본문 글자색과 같아 입력란이 과하게 도드라진다. 기각.
- **Mantine `gray.6 #868E96`** — 흰색 위 3.32:1 로 통과하지만 `brand.surface` 위에서는 3.18:1 로 여유가 적고, 중립 회색이라 청록 계열 경계선들과 어긋난다. 기각.

## 후속

- 다른 화면(상담 신청·회원가입·우리집 체크)의 입력란은 이 PR 에서 바꾸지 않았다. 같은 문제가 있으므로 범위를 넓힐지는 운영자 확인 뒤 정한다.
- 상태를 Accepted 로 바꾸는 일은 운영자 확인 뒤에 한다.
