/**
 * 주소 후보의 구분 줄 — 같은 단지 이름이 여러 줄일 때 무엇으로 가려낼지.
 * 서버가 그 주소에 속한 동 목록(juso detBdNmList, "101동,102동")을 주면 그것을 쓰고,
 * 없으면 지번을 쓴다. 둘 다 없으면 빈 문자열.
 */

const SHOWN = 4;

/** "101동,102동,103동,104동,105동" → "101동 · 102동 · 103동 · 104동 외 1개 동" */
export function buildingsLine(raw: string | null | undefined): string {
  const names = [...new Set((raw ?? '').split(/[,·]/).map((name) => name.trim()).filter(Boolean))];
  if (!names.length) return '';
  const head = names.slice(0, SHOWN).join(' · ');
  return names.length > SHOWN ? `${head} 외 ${names.length - SHOWN}개 동` : head;
}

export function distinguishingLine(row: { buildings?: string | null; jibun?: string | null }): string {
  const buildings = buildingsLine(row.buildings);
  if (buildings) return buildings;
  const jibun = row.jibun?.trim();
  return jibun ? `지번 ${jibun}` : '';
}

/** 목록에서 두 번 이상 나오는 이름. 이 이름의 줄에만 구분 줄을 붙인다. */
export function repeatedNames(names: (string | null | undefined)[]): Set<string> {
  const clean = names.map((name) => name?.trim() || '');
  return new Set(clean.filter((name, index) => name && clean.indexOf(name) !== index));
}
