import { describe, expect, it } from 'vitest';

import { distanceToEnd, endPinAfterScroll, followAfterScroll, followTop, isNearEnd } from './chat-scroll';

describe('followTop', () => {
  it('새 카드가 없으면 대화 끝에 맞춘다', () => {
    expect(followTop({ clientHeight: 500, end: 1800 }, null)).toBe(1300);
  });

  it('카드가 대화 끝까지 한 화면에 들어오면 끝에 맞춘다', () => {
    expect(followTop({ clientHeight: 500, end: 1800 }, 1450, 16)).toBe(1300);
  });

  it('카드가 화면보다 길면 카드 머리를 위에 맞춘다', () => {
    // 카드 머리 1100 → 끝 1800: 700px. 화면 500px 에 다 들어오지 않는다.
    expect(followTop({ clientHeight: 500, end: 1800 }, 1100, 16)).toBe(1084);
  });

  it('본문이 화면보다 짧으면 움직이지 않는다', () => {
    expect(followTop({ clientHeight: 500, end: 300 }, 40, 16)).toBe(0);
    expect(followTop({ clientHeight: 500, end: 300 }, null)).toBe(0);
  });
});

describe('isNearEnd', () => {
  it('끝에서 80px 안쪽이면 맨 아래로 본다', () => {
    expect(isNearEnd({ scrollTop: 1230, clientHeight: 500, end: 1800 })).toBe(true);
    expect(isNearEnd({ scrollTop: 1200, clientHeight: 500, end: 1800 })).toBe(false);
  });

  it('대화 아래 고지 영역까지 내려가도 맨 아래다', () => {
    expect(distanceToEnd({ scrollTop: 1420, clientHeight: 500, end: 1800 })).toBe(0);
  });
});

describe('endPinAfterScroll', () => {
  it('고객이 긴 카드의 끝으로 내려오면 그 카드를 끝에 둔 것으로 기억한다', () => {
    expect(endPinAfterScroll(null, true, true, 'card')).toBe('card');
  });

  it('우리가 옮긴 스크롤은 기억을 바꾸지 않는다', () => {
    expect(endPinAfterScroll('card', false, false, 'card')).toBe('card');
    expect(endPinAfterScroll(null, false, true, 'card')).toBeNull();
  });

  it('고객이 다시 위로 올리면 잊는다', () => {
    expect(endPinAfterScroll('card', true, false, 'card')).toBeNull();
  });

  it('끝에 둔 카드는 머리가 아니라 끝에 맞추고, 새 카드는 다시 머리에 맞춘다', () => {
    const view = { clientHeight: 500, end: 1800 };
    const top = (pinned: string | null, anchor: string) =>
      followTop(view, pinned === anchor ? null : 1100, 16);
    expect(top('card', 'card')).toBe(1300);
    expect(top('card', 'next')).toBe(1084);
  });
});

describe('followAfterScroll', () => {
  const grown = { scrollTop: 1300, clientHeight: 500, end: 2400 };

  it('우리가 옮긴 자리 그대로면 본문이 길어져도 따라가기를 유지한다', () => {
    // 끝까지 내린 직후 결과 카드가 붙어 600px 길어졌다. 고객은 움직이지 않았다.
    expect(followAfterScroll(true, grown, 1300)).toBe(true);
  });

  it('고객이 위로 올리면 따라가기를 끈다', () => {
    expect(followAfterScroll(true, { ...grown, scrollTop: 900 }, 1300)).toBe(false);
  });

  it('고객이 끝으로 돌아오면 다시 따라간다', () => {
    expect(followAfterScroll(false, { ...grown, scrollTop: 1880 }, 1300)).toBe(true);
  });

  it('카드 머리에 맞춘 뒤 고객이 카드 안에서 내려 읽으면 끌어올리지 않는다', () => {
    expect(followAfterScroll(true, { scrollTop: 1250, clientHeight: 500, end: 2400 }, 1084)).toBe(false);
  });

  it('옮긴 적이 없으면 위치로만 정한다', () => {
    expect(followAfterScroll(true, grown, null)).toBe(false);
  });
});
