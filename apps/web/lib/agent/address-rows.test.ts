import { describe, expect, it } from 'vitest';

import { buildingsLine, distinguishingLine, repeatedNames } from './address-rows';

describe('주소 후보 구분 줄', () => {
  it('동 목록을 읽기 좋게 줄인다', () => {
    expect(buildingsLine('101동,102동')).toBe('101동 · 102동');
    expect(buildingsLine('101동, 102동, 103동, 104동, 105동, 106동')).toBe('101동 · 102동 · 103동 · 104동 외 2개 동');
    expect(buildingsLine(' , ')).toBe('');
    expect(buildingsLine(null)).toBe('');
  });

  it('동 목록이 있으면 동 목록을, 없으면 지번을 쓴다', () => {
    expect(distinguishingLine({ buildings: '201동,202동', jibun: '서울 송파구 신천동 17' })).toBe('201동 · 202동');
    expect(distinguishingLine({ jibun: ' 서울 송파구 신천동 17 ' })).toBe('지번 서울 송파구 신천동 17');
    expect(distinguishingLine({})).toBe('');
  });

  it('두 번 이상 나오는 이름만 고른다', () => {
    expect([...repeatedNames(['파크리오', '파크리오 ', '잠실엘스', null, ''])]).toEqual(['파크리오']);
  });
});
