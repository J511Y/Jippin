/**
 * 대화 스크롤 판단 — 화면(DOM)과 떼어 단위 테스트할 수 있게 숫자만 받는다.
 *
 * 값은 모두 스크롤 영역 안의 세로 위치(px)다.
 *  - end: 대화 본문이 끝나는 위치. 그 아래 놓인 모바일 사업자·법적 고지는 포함하지 않는다.
 *  - anchorTop: 방금 도착한 질문·결과 카드의 머리 위치. 없으면 null.
 */

/** 이만큼 안쪽이면 '맨 아래'로 본다. 버튼 깜빡임을 막는 여유다. */
export const NEAR_END_PX = 80;

export type ScrollView = {
  scrollTop: number;
  clientHeight: number;
  end: number;
};

export function distanceToEnd({ scrollTop, clientHeight, end }: ScrollView): number {
  return Math.max(0, end - clientHeight - scrollTop);
}

export function isNearEnd(view: ScrollView): boolean {
  return distanceToEnd(view) < NEAR_END_PX;
}

/**
 * 대화를 따라가는 중일 때 옮겨 갈 scrollTop.
 * 새 카드가 대화 끝까지 한 화면에 들어오면 맨 아래에 맞추고, 화면보다 길면 카드 머리를
 * 위에 맞춘다 — 끝에만 맞추면 정작 질문과 결론이 화면 위로 잘린다.
 */
export function followTop(
  view: Pick<ScrollView, 'clientHeight' | 'end'>,
  anchorTop: number | null,
  inset = 0
): number {
  const bottom = Math.max(0, view.end - view.clientHeight);
  if (anchorTop === null) return bottom;
  return Math.max(0, Math.min(bottom, anchorTop - inset));
}

/**
 * 스크롤 이벤트 뒤에도 대화를 따라갈지.
 * 우리가 옮긴 자리(expectedTop)에 그대로 있으면 고객이 움직인 것이 아니다 — 그사이 본문이
 * 길어져 끝에서 멀어졌더라도 따라가기를 끄지 않는다. 고객이 직접 움직였을 때만 끝에
 * 가까운지로 다시 정한다.
 */
export function followAfterScroll(
  following: boolean,
  view: ScrollView,
  expectedTop: number | null
): boolean {
  if (expectedTop !== null && Math.abs(view.scrollTop - expectedTop) <= 1) return following;
  return isNearEnd(view);
}
