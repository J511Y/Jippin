function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

/** 선택 순서를 보존한 선택 id 목록(벽체 → 창호) — PDF `selected_wall_entries` 와 동일 규칙. */
export function selectedIdsOf(judgment: unknown): string[] {
  if (!isRecord(judgment)) return [];
  const ids: string[] = [];
  for (const key of ['selected_walls', 'selected_windows'] as const) {
    const arr = judgment[key];
    if (!Array.isArray(arr)) continue;
    for (const v of arr) if (typeof v === 'string' && !ids.includes(v)) ids.push(v);
  }
  return ids;
}

export type PlanRegion = { region_id: string; class_name?: string; polygon: number[] };

/** 점이 도형 안에 있는지(짝홀 규칙). 경계 위의 점은 어느 쪽으로든 판정될 수 있다. */
export function pointInPolygon(pts: readonly number[], x: number, y: number): boolean {
  let inside = false;
  for (let i = 0, j = pts.length - 2; i + 1 < pts.length; j = i, i += 2) {
    const xi = pts[i]!;
    const yi = pts[i + 1]!;
    const xj = pts[j]!;
    const yj = pts[j + 1]!;
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

/** 점에서 도형까지의 거리(도면 좌표). 도형 안이면 0. */
export function distanceToPolygon(pts: readonly number[], x: number, y: number): number {
  if (pointInPolygon(pts, x, y)) return 0;
  let distance = Infinity;
  for (let i = 0, j = pts.length - 2; i + 1 < pts.length; j = i, i += 2) {
    const ax = pts[j]!;
    const ay = pts[j + 1]!;
    const dx = pts[i]! - ax;
    const dy = pts[i + 1]! - ay;
    const squared = dx * dx + dy * dy;
    const t = squared ? Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / squared)) : 0;
    distance = Math.min(distance, Math.hypot(x - ax - t * dx, y - ay - t * dy));
  }
  return distance;
}

function boundsOf(pts: readonly number[]) {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (let i = 0; i + 1 < pts.length; i += 2) {
    minX = Math.min(minX, pts[i]!);
    maxX = Math.max(maxX, pts[i]!);
    minY = Math.min(minY, pts[i + 1]!);
    maxY = Math.max(maxY, pts[i + 1]!);
  }
  return { minX, minY, maxX, maxY };
}

/**
 * 도형 넓이 가운데 다른 도형들(내력벽 후보)이 덮은 비율(0~1).
 * 격자 표본으로 어림한다 — 얇은 벽도 표본이 모자라지 않게 가로·세로를 따로 나눈다.
 */
export function coveredShare(polygon: readonly number[], covers: readonly (readonly number[])[]): number {
  const box = boundsOf(polygon);
  const near = covers
    .map((pts) => ({ pts, box: boundsOf(pts) }))
    .filter((c) => c.box.minX <= box.maxX && c.box.maxX >= box.minX && c.box.minY <= box.maxY && c.box.maxY >= box.minY);
  if (!near.length || !(box.maxX > box.minX) || !(box.maxY > box.minY)) return 0;
  for (const cells of [24, 72]) {
    let inside = 0;
    let covered = 0;
    for (let ix = 0; ix < cells; ix++) {
      const x = box.minX + ((ix + 0.5) * (box.maxX - box.minX)) / cells;
      for (let iy = 0; iy < cells; iy++) {
        const y = box.minY + ((iy + 0.5) * (box.maxY - box.minY)) / cells;
        if (!pointInPolygon(polygon, x, y)) continue;
        inside += 1;
        if (near.some((c) => x >= c.box.minX && x <= c.box.maxX && y >= c.box.minY && y <= c.box.maxY &&
            pointInPolygon(c.pts, x, y))) covered += 1;
      }
    }
    // 대각선으로 가는 얇은 도형은 표본이 적다. 한 번 더 촘촘히 센다.
    if (inside >= 40 || cells === 72) return inside ? covered / inside : 0;
  }
  return 0;
}

/** 내력벽 후보가 이만큼 덮은 곳은 고를 대상에서 뺀다(내력 우선). */
export const COVERED_BY_BEARING = 0.9;

/** 내력벽 후보에 (거의) 다 덮여 고를 수 없는 곳의 id. */
export function coveredPlanTargets(
  targets: readonly PlanRegion[],
  bearing: readonly PlanRegion[]
): Set<string> {
  const covers = bearing.map((r) => r.polygon);
  const hidden = new Set<string>();
  if (!covers.length) return hidden;
  for (const target of targets) {
    if (coveredShare(target.polygon, covers) >= COVERED_BY_BEARING) hidden.add(target.region_id);
  }
  return hidden;
}

export type PlanTap =
  /** 누른 자리에서 고를 수 있는 곳. 둘 이상이면 고객에게 물어본다(가까운 순). */
  | { kind: 'targets'; ids: string[] }
  /** 내력벽 후보를 눌렀다. 고를 수 없다고 알려 준다. */
  | { kind: 'bearing' }
  | { kind: 'none' };

/**
 * 누른 자리가 가리키는 곳을 **그려진 순서가 아니라 도형 위치로** 정한다.
 *
 * - 누른 점을 담고 있는 고를 수 있는 곳은 모두 후보다(같은 자리를 벽·창호로 겹쳐 읽은 경우).
 * - 얇은 선을 손가락으로 누를 수 있게 `slopPx` 안의 가장 가까운 곳도 받아 주되, 그와
 *   `tiePx` 이내로 비슷하게 가까운 곳이 있으면 함께 후보로 돌려준다 — 조용히 하나를 고르지 않는다.
 * - 고를 수 있는 곳 밖에서 내력벽 후보를 눌렀거나 내력벽 후보가 뚜렷이 더 가까우면 `bearing`.
 */
export function resolvePlanTap(
  targets: readonly PlanRegion[],
  bearing: readonly PlanRegion[],
  x: number,
  y: number,
  unitsPerPixel: number,
  { slopPx = 22, tiePx = 6 }: { slopPx?: number; tiePx?: number } = {}
): PlanTap {
  if (!(unitsPerPixel > 0 && Number.isFinite(unitsPerPixel)) || !Number.isFinite(x) || !Number.isFinite(y)) {
    return { kind: 'none' };
  }
  const scored = targets.map((r) => {
    const box = boundsOf(r.polygon);
    return {
      id: r.region_id,
      px: distanceToPolygon(r.polygon, x, y) / unitsPerPixel,
      size: (box.maxX - box.minX) * (box.maxY - box.minY)
    };
  });
  const best = Math.min(Infinity, ...scored.map((s) => s.px));
  const wall = Math.min(Infinity, ...bearing.map((r) => distanceToPolygon(r.polygon, x, y) / unitsPerPixel));
  if (best > 0 && (wall === 0 || (wall <= slopPx && wall + tiePx < best))) return { kind: 'bearing' };
  if (best > slopPx) return { kind: 'none' };
  const ids = scored
    .filter((s) => s.px === 0 || s.px <= best + tiePx)
    // 가까운 순, 같은 거리면 작은 것부터 — 큰 도형에 묻힌 작은 곳이 목록 위에 온다.
    .sort((a, b) => a.px - b.px || a.size - b.size)
    .map((s) => s.id);
  return ids.length ? { kind: 'targets', ids } : { kind: 'none' };
}

const SPACE_NAMES: Record<string, string> = {
  space_living_room: '거실',
  space_kitchen: '주방',
  space_bedroom: '침실',
  space_bathroom: '욕실',
  space_balcony: '발코니',
  space_entrance: '현관',
  space_dress_room: '드레스룸',
  space_multipurpose: '다용도실',
  space_ac_room: '실외기실',
  space_stairwell: '계단실',
  space_elevator_hall: '엘리베이터 홀',
  space_elevator: '엘리베이터'
};

/**
 * 고른 곳이 도면 어디인지 짧게 적는다. 판독된 공간(거실·침실…)에 닿아 있으면 그 이름을,
 * 아니면 도면 안의 대략적인 자리를 쓴다. 판정이 아니라 위치 안내다.
 */
export function planPlaceOf(
  region: PlanRegion,
  regions: readonly PlanRegion[],
  frame: { x: number; y: number; w: number; h: number }
): string {
  const pts = region.polygon;
  const reach = Math.hypot(frame.w, frame.h) * 0.015;
  const rooms = new Map<string, number>();
  for (const space of regions) {
    const name = SPACE_NAMES[space.class_name ?? ''];
    if (!name) continue;
    let touches = 0;
    for (let i = 0; i + 1 < pts.length; i += 2) {
      if (distanceToPolygon(space.polygon, pts[i]!, pts[i + 1]!) <= reach) touches += 1;
    }
    if (touches) rooms.set(name, Math.max(rooms.get(name) ?? 0, touches));
  }
  const names = [...rooms].sort((a, b) => b[1] - a[1]).slice(0, 2).map(([name]) => name);
  if (names.length === 2) return `${names[0]}·${names[1]} 사이`;
  if (names.length === 1) return `${names[0]} 쪽`;

  const box = boundsOf(pts);
  const cx = ((box.minX + box.maxX) / 2 - frame.x) / frame.w;
  const cy = ((box.minY + box.maxY) / 2 - frame.y) / frame.h;
  const side = cx < 1 / 3 ? '왼쪽' : cx > 2 / 3 ? '오른쪽' : '';
  const level = cy < 1 / 3 ? '위' : cy > 2 / 3 ? '아래' : '';
  if (!side && !level) return '도면 가운데';
  return side ? `도면 ${side}${level ? ' ' + level : ''}` : `도면 ${level}쪽`;
}

/** 분류 점수가 이보다 낮으면 판독이 뚜렷하지 않다고 본다(세그멘테이션 채택 하한 0.35 와 확신 구간 사이). */
const UNCLEAR_READING = 0.5;

export type PlanTarget = {
  id?: string;
  detail?: string;
  number: number;
  kind: 'wall' | 'window';
  label: string;
};

/** 선택 id를 현재 도면과 대조한다. 부분 복구로 번호가 달라지거나 분류가 바뀌는 일을 막는다. */
export type RegionEvidence = { model_score?: number; model_location?: string; place?: string };

/**
 * 고른 곳을 부르는 이름. 고를 때 목록에 보였던 이름(place)을 먼저 쓰고, 그 이름이 없는 옛
 * 세션에서만 VLM 이 읽은 위치 설명으로 물러난다 — 단계마다 이름이 달라지지 않게.
 */
export function placeNameOf(evidence?: RegionEvidence): string {
  return evidence?.place?.trim() || evidence?.model_location?.trim() || '';
}

export function selectedTargetsOf(judgment: unknown, evidence?: Record<string, RegionEvidence>): PlanTarget[] {
  if (!isRecord(judgment)) return [];
  const targets: PlanTarget[] = [];
  const ids = selectedIdsOf(judgment);
  const walls = Array.isArray(judgment.wall_objects) ? judgment.wall_objects : [];
  const windows = Array.isArray(judgment.window_objects) ? judgment.window_objects : [];
  for (const id of ids) {
    const wall = walls.filter((r) => isRecord(r) && r.id === id);
    const window = windows.filter((r) => isRecord(r) && r.id === id);
    const isWall = Array.isArray(judgment.selected_walls) && judgment.selected_walls.includes(id);
    const isWindow = Array.isArray(judgment.selected_windows) && judgment.selected_windows.includes(id);
    if (!id || isWall === isWindow || wall.length + window.length !== 1 || isWindow !== (window.length === 1)) {
      return [];
    }
    const label = isWindow ? '창호'
      : wall[0]?.wall_type === 'NON_LOAD_BEARING' ? '비내력벽 후보'
      : wall[0]?.wall_type === 'LOAD_BEARING' ? '내력벽 후보' : '미확정 벽';
    const region = evidence?.[id];
    // 분류 점수는 숫자로 보이지 않는다 — 고객이 '허가 확률'로 읽는다. 판독이 뚜렷하지
    // 않을 때만 그 사실을 말로 알린다.
    const location = placeNameOf(region);
    const unclear = typeof region?.model_score === 'number' && region.model_score < UNCLEAR_READING;
    const detail = [location && '도면 판독 위치 · ' + location,
      unclear && '도면에서 또렷하게 읽히지 않아 추가 확인이 필요해요'].filter(Boolean).join(' · ');
    targets.push({ id, ...(detail && { detail }), number: targets.length + 1, kind: isWindow ? 'window' : 'wall', label });
  }
  return targets;
}

/**
 * 비내력벽 후보 가운데 도면 판독이 달리 봐서, 고르면 전문가 확인으로 보류될 벽의 id.
 * 서버 `expert_check_walls` 와 같은 판정이다 — 고르기 화면과 리포트 도면이 같은 벽을
 * 같은 종류(미확정 벽)로 보여 주게 한다.
 */
export function expertCheckWallIds(judgment: unknown): Set<string> {
  const out = new Set<string>();
  if (typeof judgment !== 'object' || judgment === null) return out;
  const { wall_objects: walls, vlm_supplement: vlm } = judgment as Record<string, unknown>;
  const items = (vlm as { region_assessments?: unknown } | null | undefined)?.region_assessments;
  if (!Array.isArray(walls) || !Array.isArray(items)) return out;
  const doubted = new Set<string>();
  for (const a of items) {
    if (a && typeof a.region_id === 'string' &&
        (a.assessment === 'LOAD_BEARING' || a.assessment === 'UNCERTAIN')) doubted.add(a.region_id);
  }
  for (const w of walls) {
    if (w && typeof w.id === 'string' && w.wall_type === 'NON_LOAD_BEARING' && doubted.has(w.id)) out.add(w.id);
  }
  return out;
}
