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

/** 화면의 얇은 선에 44px 누름 영역을 준다. 실제 도형이 눌린 경우에는 이 보정을 거치지 않는다. */
export function nearestPlanTarget(
  regions: readonly { region_id: string; polygon: number[] }[],
  x: number,
  y: number,
  unitsPerPixel: number
): string | null {
  if (!(unitsPerPixel > 0 && Number.isFinite(unitsPerPixel))) return null;
  let target: string | null = null;
  let best = Infinity;
  let next = Infinity;
  for (const { region_id: id, polygon: pts } of regions) {
    let distance = Infinity;
    for (let i = 0, j = pts.length - 2; i < pts.length; j = i, i += 2) {
      const ax = pts[j]!;
      const ay = pts[j + 1]!;
      const dx = pts[i]! - ax;
      const dy = pts[i + 1]! - ay;
      const squared = dx * dx + dy * dy;
      const t = squared ? Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / squared)) : 0;
      distance = Math.min(distance, Math.hypot(x - ax - t * dx, y - ay - t * dy));
    }
    if (distance < best) {
      next = best;
      best = distance;
      target = id;
    } else {
      next = Math.min(next, distance);
    }
  }
  // 두 후보 사이 한 픽셀 이내의 모호한 탭은 순서로 추측하지 않는다.
  return best <= 22 * unitsPerPixel && next - best > unitsPerPixel ? target : null;
}

export type PlanTarget = {
  id?: string;
  detail?: string;
  number: number;
  kind: 'wall' | 'window';
  label: string;
};

/** 선택 id를 현재 도면과 대조한다. 부분 복구로 번호가 달라지거나 분류가 바뀌는 일을 막는다. */
export function selectedTargetsOf(judgment: unknown, evidence?: Record<string, { model_score?: number; model_location?: string }>): PlanTarget[] {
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
    const detail = [region?.model_location && '도면 판독 위치 · ' + region.model_location,
      region?.model_score != null && '모델 분류 점수 ' + region.model_score.toFixed(2)].filter(Boolean).join(' · ');
    targets.push({ id, ...(detail && { detail }), number: targets.length + 1, kind: isWindow ? 'window' : 'wall', label });
  }
  return targets;
}
