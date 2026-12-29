import { describe, expect, it } from 'vitest';

import { overlayObjectsOf } from '@/components/report/ReportFloorplan';

import sample from './__fixtures__/overlay-sample-plan-1.json';
import {
  coveredPlanTargets,
  coveredShare,
  distanceToPolygon,
  planPlaceOf,
  pointInPolygon,
  resolvePlanTap,
  placeNameOf,
  selectedTargetsOf,
  type PlanRegion
} from './plan-selection';

const SELECTABLE = ['wall_nonbearing', 'wall_other', 'wall_unknown', 'window'];
const regions = sample.regions as PlanRegion[];
const bearing = regions.filter((r) => r.class_name === 'wall_reinforced_concrete');
const candidates = regions.filter((r) => SELECTABLE.includes(r.class_name ?? ''));

/** 도형의 눈에 보이는 한가운데 — 경계에서 가장 먼 안쪽 점(운영 점검이 누른 자리와 같은 기준). */
function visualCentre(polygon: number[]) {
  const xs = polygon.filter((_, i) => i % 2 === 0);
  const ys = polygon.filter((_, i) => i % 2 === 1);
  const [minX, maxX, minY, maxY] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  let best = { x: (minX + maxX) / 2, y: (minY + maxY) / 2, depth: -1 };
  const outline = [...polygon, polygon[0]!, polygon[1]!];
  for (let ix = 0; ix < 40; ix++) {
    for (let iy = 0; iy < 40; iy++) {
      const x = minX + ((ix + 0.5) * (maxX - minX)) / 40;
      const y = minY + ((iy + 0.5) * (maxY - minY)) / 40;
      if (!pointInPolygon(polygon, x, y)) continue;
      let depth = Infinity;
      for (let i = 0; i + 3 < outline.length; i += 2) {
        const [ax, ay, bx, by] = [outline[i]!, outline[i + 1]!, outline[i + 2]!, outline[i + 3]!];
        const len = (bx - ax) ** 2 + (by - ay) ** 2;
        const t = len ? Math.max(0, Math.min(1, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / len)) : 0;
        depth = Math.min(depth, Math.hypot(x - ax - t * (bx - ax), y - ay - t * (by - ay)));
      }
      if (depth > best.depth) best = { x, y, depth };
    }
  }
  return best;
}

describe('도형 위치로 누른 곳 찾기', () => {
  const square = (x: number, y: number, size: number) => [x, y, x + size, y, x + size, y + size, x, y + size];

  it('점이 도형 안이면 거리 0, 밖이면 가장 가까운 변까지의 거리', () => {
    expect(pointInPolygon(square(0, 0, 10), 5, 5)).toBe(true);
    expect(pointInPolygon(square(0, 0, 10), 15, 5)).toBe(false);
    expect(distanceToPolygon(square(0, 0, 10), 5, 5)).toBe(0);
    expect(distanceToPolygon(square(0, 0, 10), 13, 5)).toBe(3);
    expect(distanceToPolygon(square(0, 0, 10), 13, 14)).toBe(5);
  });

  it('얇은 선은 22px 안에서 가까운 곳을 받아 주고, 비슷하게 가까운 곳은 함께 돌려준다', () => {
    const targets = [
      { region_id: 'first', polygon: [0, 0, 2, 0, 2, 100, 0, 100] },
      { region_id: 'second', polygon: [40, 0, 42, 0, 42, 100, 40, 100] }
    ];
    expect(resolvePlanTap(targets, [], -22, 50, 1)).toEqual({ kind: 'targets', ids: ['first'] });
    expect(resolvePlanTap(targets, [], -23, 50, 1)).toEqual({ kind: 'none' });
    expect(resolvePlanTap(targets, [], -23, 50, 2)).toEqual({ kind: 'targets', ids: ['first'] });
    expect(resolvePlanTap(targets, [], 30, 50, 1)).toEqual({ kind: 'targets', ids: ['second'] });
    // 두 곳 사이 한가운데 — 예전에는 아무 일도 없었다. 이제 둘 다 후보로 물어본다.
    expect(resolvePlanTap(targets, [], 21, 50, 1)).toEqual({ kind: 'targets', ids: ['first', 'second'] });
    expect(resolvePlanTap(targets, [], 1, 50, 0)).toEqual({ kind: 'none' });
  });

  it('겹친 곳은 그려진 순서와 상관없이 모두 후보로 돌려주고 작은 곳을 먼저 둔다', () => {
    const wall = { region_id: 'wall', class_name: 'wall_nonbearing', polygon: square(10, 10, 10) };
    const cover = { region_id: 'cover', class_name: 'wall_unknown', polygon: square(0, 0, 40) };
    for (const order of [[wall, cover], [cover, wall]]) {
      expect(resolvePlanTap(order, [], 15, 15, 1)).toEqual({ kind: 'targets', ids: ['wall', 'cover'] });
      expect(resolvePlanTap(order, [], 35, 35, 1, { tiePx: 3 })).toEqual({ kind: 'targets', ids: ['cover'] });
    }
  });

  it('내력벽 후보를 누르면 근처의 고를 수 있는 곳으로 새지 않는다', () => {
    const wall = [{ region_id: 'wall', polygon: square(0, 0, 10) }];
    const rc = [{ region_id: 'rc', polygon: square(12, 0, 10) }];
    expect(resolvePlanTap(wall, rc, 17, 5, 1)).toEqual({ kind: 'bearing' });
    // 내력벽 후보 바로 옆(1px)이고 고를 수 있는 곳은 10px 넘게 떨어져 있다.
    expect(resolvePlanTap(wall, rc, 23, 5, 1)).toEqual({ kind: 'bearing' });
    expect(resolvePlanTap(wall, rc, 5, 5, 1)).toEqual({ kind: 'targets', ids: ['wall'] });
    // 고를 수 있는 곳과 내력벽 후보가 겹친 자리는 눈에 보이는 고를 수 있는 곳이 우선한다.
    expect(resolvePlanTap(wall, [{ region_id: 'rc', polygon: square(5, 0, 10) }], 7, 5, 1))
      .toEqual({ kind: 'targets', ids: ['wall'] });
    expect(resolvePlanTap(wall, rc, 80, 80, 1)).toEqual({ kind: 'none' });
  });

  it('내력벽 후보가 거의 다 덮은 곳만 고를 대상에서 뺀다', () => {
    const rc = [{ region_id: 'rc', polygon: square(0, 0, 100) }];
    expect(coveredShare(square(10, 10, 20), [square(0, 0, 100)])).toBe(1);
    expect(coveredShare(square(90, 0, 20), [square(0, 0, 100)])).toBeCloseTo(0.5, 1);
    expect(coveredShare(square(200, 0, 20), [square(0, 0, 100)])).toBe(0);
    const hidden = coveredPlanTargets([
      { region_id: 'inside', polygon: square(10, 10, 20) },
      { region_id: 'mostly', polygon: [92, 0, 192, 0, 192, 10, 92, 10] },
      { region_id: 'edge', polygon: [0, 40, 108, 40, 108, 50, 0, 50] }
    ], rc);
    expect([...hidden]).toEqual(['inside', 'edge']);
  });
});

describe('운영 샘플 도면 1 (비내력벽 후보 20 · 미확정 벽 18 · 창호 15 · 내력벽 후보 21)', () => {
  const hidden = coveredPlanTargets(candidates, bearing);
  const shown = candidates.filter((r) => !hidden.has(r.region_id));
  // 운영 점검 때의 화면 폭 — 모바일 322px, 데스크톱 467px(고치기 전)·700px(고친 뒤).
  const widths = [322, 467, 700];

  it('내력벽 후보가 90% 넘게 덮은 곳은 고를 대상에서 빠진다', () => {
    expect(candidates).toHaveLength(53);
    // 이 도면의 넓이 기준 집계는 4곳(창호 1 · 미확정 벽 3)이다. 운영 점검의 '누를 수 없는 6곳'은
    // 두 샘플 도면을 화면에서 눌러 센 값이라 그대로 맞추지 않는다.
    expect(hidden.size).toBe(4);
    for (const id of hidden) {
      const region = candidates.find((r) => r.region_id === id)!;
      expect(coveredShare(region.polygon, bearing.map((r) => r.polygon))).toBeGreaterThanOrEqual(0.9);
    }
  });

  it.each(widths)('폭 %ipx — 보이는 모든 곳은 한가운데를 누르면 그곳이 골라지거나 선택지에 든다', (width) => {
    const unitsPerPixel = sample.crop.w / width;
    const wrong: string[] = [];
    let asked = 0;
    for (const region of shown) {
      const centre = visualCentre(region.polygon);
      const tap = resolvePlanTap(shown, bearing, centre.x, centre.y, unitsPerPixel, { tiePx: width < 400 ? 8 : 3 });
      if (tap.kind !== 'targets' || !tap.ids.includes(region.region_id)) {
        wrong.push(`${region.region_id}:${tap.kind}`);
      } else if (tap.ids.length > 1) {
        asked += 1;
      }
    }
    // 예전: 모바일 34/53, 데스크톱 37/53 만 맞았다(나머지는 겹친 다른 곳이 골라지거나 무반응).
    expect(wrong).toEqual([]);
    // 조용히 다른 곳을 고르는 일은 없고, 겹친 곳에서만 물어본다.
    expect(asked).toBeGreaterThan(0);
    expect(asked).toBeLessThan(shown.length);
  });

  it('완전히 겹친 판독(비내력벽 후보 ⊂ 미확정 벽, 미확정 벽 ⊂ 창호)은 둘 다 선택지에 나온다', () => {
    const covers = (inner: PlanRegion, outer: PlanRegion) =>
      inner.region_id !== outer.region_id && coveredShare(inner.polygon, [outer.polygon]) >= 0.99;
    const pairs = shown.flatMap((inner) => shown.filter((outer) => covers(inner, outer)).map((outer) => [inner, outer] as const));
    expect(pairs.some(([inner, outer]) => inner.class_name === 'wall_nonbearing' && outer.class_name === 'wall_unknown')).toBe(true);
    expect(pairs.some(([inner, outer]) => inner.class_name === 'wall_unknown' && outer.class_name === 'window')).toBe(true);
    for (const [inner, outer] of pairs) {
      const centre = visualCentre(inner.polygon);
      const tap = resolvePlanTap(shown, bearing, centre.x, centre.y, sample.crop.w / 322, { tiePx: 0 });
      expect(tap.kind === 'targets' && tap.ids).toEqual(expect.arrayContaining([inner.region_id, outer.region_id]));
    }
  });

  it('내력벽 후보의 한가운데를 누르면 고를 수 없다고 알린다', () => {
    let told = 0;
    for (const wall of bearing) {
      const centre = visualCentre(wall.polygon);
      const tap = resolvePlanTap(shown, bearing, centre.x, centre.y, sample.crop.w / 322, { tiePx: 8 });
      if (tap.kind === 'bearing') told += 1;
      // 덮여서 뺀 곳이 내력벽 후보 자리에서 되살아나지 않는다.
      if (tap.kind === 'targets') expect(tap.ids.some((id) => hidden.has(id))).toBe(false);
    }
    expect(told).toBeGreaterThanOrEqual(Math.ceil(bearing.length * 0.8));
  });

  it('고른 곳의 위치를 판독된 공간이나 도면 안의 자리로 적는다', () => {
    const places = shown.map((r) => planPlaceOf(r, regions, sample.crop));
    expect(places.every((place) => /(쪽|사이|도면 가운데|도면 (왼쪽|오른쪽)( (위|아래))?)$/.test(place))).toBe(true);
    expect(places.some((place) => /(거실|침실|주방|발코니|욕실)/.test(place))).toBe(true);
    // 공간 판독이 없는 카드(저장분 복원)는 도면 안의 자리로 적는다.
    const alone = { region_id: 'a', polygon: [212, 156, 232, 156, 232, 176, 212, 176] };
    expect(planPlaceOf(alone, [alone], sample.crop)).toBe('도면 왼쪽 위');
    const middle = { region_id: 'm', polygon: [700, 520, 720, 520, 720, 540, 700, 540] };
    expect(planPlaceOf(middle, [middle], sample.crop)).toBe('도면 가운데');
  });
});

describe('고른 곳 설명', () => {
  const judgment = {
    selected_walls: ['w1', 'w2'],
    selected_windows: [],
    wall_objects: [{ id: 'w1', wall_type: 'NON_LOAD_BEARING' }, { id: 'w2', wall_type: 'UNKNOWN' }],
    window_objects: []
  };

  it('고를 때 보였던 이름을 검토 뒤에도 쓴다 — 판독 위치 설명은 그 이름이 없을 때만 쓴다', () => {
    const targets = selectedTargetsOf(judgment, {
      w1: { place: '발코니·현관 사이', model_location: '상부 중앙의 실내 칸막이' },
      w2: { model_location: '거실 쪽 벽' }
    });
    expect(targets[0]?.detail).toBe('도면 판독 위치 · 발코니·현관 사이');
    expect(targets[1]?.detail).toBe('도면 판독 위치 · 거실 쪽 벽');
    expect(placeNameOf({ place: '  ', model_location: ' 거실 쪽 ' })).toBe('거실 쪽');
    expect(placeNameOf(undefined)).toBe('');
  });

  it('분류 점수를 숫자로 보여 주지 않고, 판독이 뚜렷하지 않을 때만 말로 알린다', () => {
    const targets = selectedTargetsOf(judgment, {
      w1: { model_score: 0.75, model_location: '거실과 주방 사이' },
      w2: { model_score: 0.41 }
    });
    expect(targets.map((t) => t.label)).toEqual(['비내력벽 후보', '미확정 벽']);
    expect(targets[0]?.detail).toBe('도면 판독 위치 · 거실과 주방 사이');
    expect(targets[1]?.detail).toBe('도면에서 또렷하게 읽히지 않아 추가 확인이 필요해요');
    expect(JSON.stringify(targets)).not.toMatch(/점수|0\.\d/);
  });
});

describe('expertCheckWallIds', () => {
  const judgment = {
    wall_objects: [
      { id: 'sure', wall_type: 'NON_LOAD_BEARING' },
      { id: 'doubt', wall_type: 'NON_LOAD_BEARING' },
      { id: 'rc', wall_type: 'LOAD_BEARING' },
      { id: 'unread', wall_type: 'NON_LOAD_BEARING' }
    ],
    vlm_supplement: {
      region_assessments: [
        { region_id: 'sure', assessment: 'NON_LOAD_BEARING' },
        { region_id: 'doubt', assessment: 'UNCERTAIN' },
        { region_id: 'rc', assessment: 'LOAD_BEARING' }
      ]
    }
  };

  it('판독이 달리 본 비내력벽 후보만 고른다 — 판독이 없는 후보와 내력벽 후보는 그대로다', async () => {
    const { expertCheckWallIds } = await import('./plan-selection');
    expect([...expertCheckWallIds(judgment)]).toEqual(['doubt']);
    expect(expertCheckWallIds({ ...judgment, vlm_supplement: null }).size).toBe(0);
    expect(expertCheckWallIds(null).size).toBe(0);
  });

  it('리포트 도면도 그 벽을 미확정 벽으로 그린다', () => {
    const pts = [{ x: 1, y: 1 }, { x: 2, y: 2 }];
    const withCoords = { ...judgment, wall_objects: judgment.wall_objects.map((w) => ({ ...w, coords: pts })) };
    expect(Object.fromEntries(overlayObjectsOf(withCoords).map((o) => [o.id, o.wallType]))).toEqual({
      sure: 'NON_LOAD_BEARING', doubt: 'UNKNOWN', rc: 'LOAD_BEARING', unread: 'NON_LOAD_BEARING'
    });
  });
});
