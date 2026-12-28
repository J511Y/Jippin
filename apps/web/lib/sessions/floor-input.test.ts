import { describe, expect, it } from 'vitest';

import { checkFloor, floorOfUnit } from './floor-input';

describe('floorOfUnit', () => {
  it('호수 앞자리에서 층을 읽는다', () => {
    expect(floorOfUnit('1203')).toBe(12);
    expect(floorOfUnit('302호')).toBe(3);
    expect(floorOfUnit('10104')).toBe(101);
  });

  it('층을 알 수 없는 호수는 읽지 않는다', () => {
    expect(floorOfUnit('12')).toBeNull();
    expect(floorOfUnit('B101')).toBeNull();
    expect(floorOfUnit(null)).toBeNull();
  });
});

describe('checkFloor', () => {
  it('보통 층은 그대로 받는다', () => {
    expect(checkFloor('1')).toEqual({ ok: true });
    expect(checkFloor('12')).toEqual({ ok: true });
    expect(checkFloor('60')).toEqual({ ok: true });
  });

  it.each(['', '0', '012', '1.5', '-3', '12층', '201', '1000'])('숫자가 아니거나 범위를 벗어난 %s 는 받지 않는다', (input) => {
    const check = checkFloor(input);
    expect(check).toMatchObject({ ok: false, confirm: false });
    expect(check.ok ? '' : check.message).toContain('1부터 200');
  });

  it('드물게 높은 층은 막지 않고 한 번 되묻는다', () => {
    expect(checkFloor('99')).toEqual({
      ok: false, confirm: true,
      message: '99층이 맞나요? 우리 집이 있는 층만 적어 주세요. 맞으면 다음을 한 번 더 눌러 주세요.'
    });
    expect(checkFloor('61')).toMatchObject({ ok: false, confirm: true });
  });

  it('입력한 호수와 층이 다르면 호수의 층을 알려 준다', () => {
    expect(checkFloor('21', '1203')).toEqual({
      ok: false, confirm: true,
      message: '입력한 호수는 12층으로 보여요. 21층이 맞으면 다음을 한 번 더 눌러 주세요.'
    });
    expect(checkFloor('12', '1203호')).toEqual({ ok: true });
  });

  it('호수와 맞는 높은 층은 되묻지 않는다', () => {
    expect(checkFloor('72', '7203')).toEqual({ ok: true });
  });

  it('서버가 보낸 범위가 있으면 그 범위와 서버의 안내 문구를 쓴다', () => {
    const range = { min: 1, max: 90 };
    expect(checkFloor('90', null, range)).toMatchObject({ ok: false, confirm: true });
    expect(checkFloor('99', null, range)).toEqual({
      ok: false, confirm: false,
      message: '층수는 1부터 90 사이 숫자로 입력해 주세요. 지하층이거나 층을 모르면 ‘잘 모르겠어요’를 골라 주세요.'
    });
    expect(checkFloor('12', null, range)).toEqual({ ok: true });
  });

  it('범위가 이상하면 종전 범위로 확인한다', () => {
    expect(checkFloor('150', '15003', { min: 5, max: 0 })).toEqual({ ok: true });
    expect(checkFloor('150', '15003', { max: 900 })).toEqual({ ok: true });
  });
});
