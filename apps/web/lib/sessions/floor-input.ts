/**
 * 세대 층 입력 확인. 서버는 1~200 을 받지만, 그 범위 안에서도 오타는 흔하다(12 → 122,
 * 9 → 99). 틀렸다고 단정할 수 없는 값은 막지 않고 한 번만 되묻는다 — 층에 따라
 * 스프링클러 등 확인 항목이 달라져, 잘못 적힌 층은 리포트 결론을 바꾼다.
 */

/** 이보다 높은 층은 드물다(국내 아파트 최고층이 80층대). 넘으면 한 번 되묻는다. */
export const RARE_FLOOR = 60;
const MAX_FLOOR = 200;

export type FloorCheck =
  | { ok: true }
  /** confirm: 같은 값을 다시 내면 그대로 받는다. */
  | { ok: false; message: string; confirm: boolean };

/** 호수에서 층을 읽는다. 1203호 → 12, 302호 → 3. 읽을 수 없으면 null. */
export function floorOfUnit(unitHo: string | null | undefined): number | null {
  const digits = unitHo?.trim().replace(/호$/, '') ?? '';
  if (!/^[1-9]\d{2,4}$/.test(digits)) return null;
  const floor = Number(digits.slice(0, -2));
  return floor >= 1 && floor <= MAX_FLOOR ? floor : null;
}

/**
 * range — 서버가 층 질문에 실어 보낸 범위(min/max). 있으면 그 범위와 서버의 안내 문구를 쓴다.
 * 구 서버는 보내지 않으므로 그때는 종전 범위(1~200)로 확인한다.
 */
export function checkFloor(
  input: string, unitHo?: string | null, range?: { min?: number; max?: number }
): FloorCheck {
  const whole = (n: unknown): n is number => typeof n === 'number' && Number.isInteger(n) && n >= 1 && n <= MAX_FLOOR;
  const max = whole(range?.max) ? range.max : MAX_FLOOR;
  const min = whole(range?.min) && range.min <= max ? range.min : 1;
  if (!/^[1-9]\d{0,2}$/.test(input) || Number(input) > max || Number(input) < min) {
    return {
      ok: false, confirm: false,
      // 서버 review.py FLOOR_RANGE_MESSAGE 와 같은 문구다.
      message: whole(range?.max)
        ? `층수는 ${min}부터 ${max} 사이 숫자로 입력해 주세요. 지하층이거나 층을 모르면 ‘잘 모르겠어요’를 골라 주세요.`
        : '층을 확인하지 못했어요. 1부터 200까지 숫자로 적어 주세요.'
    };
  }
  const floor = Number(input);
  const fromUnit = floorOfUnit(unitHo);
  if (fromUnit !== null && fromUnit !== floor) {
    return {
      ok: false, confirm: true,
      message: `입력한 호수는 ${fromUnit}층으로 보여요. ${floor}층이 맞으면 다음을 한 번 더 눌러 주세요.`
    };
  }
  if (fromUnit === null && floor > RARE_FLOOR) {
    return {
      ok: false, confirm: true,
      message: `${floor}층이 맞나요? 우리 집이 있는 층만 적어 주세요. 맞으면 다음을 한 번 더 눌러 주세요.`
    };
  }
  return { ok: true };
}
