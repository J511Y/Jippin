import type { SessionResponse } from '@/lib/sessions/api';
import { expertCheckWallIds } from '@/lib/sessions/plan-selection';

import type { FloorplanOverlayPayload, OverlayRegion } from './cards/FloorplanOverlayCard';

// A multipart detection can repeat the very same region. Keep differing
// coordinates or classes with the same ID so overlayKey rejects that collision.
export function distinctOverlayRegions(regions: OverlayRegion[]) {
  const first = new Map<string, OverlayRegion>();
  return regions.filter(region => {
    if (!region || !Array.isArray(region.polygon)) return true;
    const previous = first.get(region.region_id);
    if (!previous) first.set(region.region_id, region);
    return !previous || previous.class_name !== region.class_name ||
      previous.polygon.length !== region.polygon.length ||
      !region.polygon.every((point, index) => point === previous.polygon[index]);
  });
}

/** 같은 도면을 재분석해도 pred:1 같은 번호가 다시 쓰인다. 크기, 분류, 좌표까지 비교한다. */
export function overlayKey(overlay: FloorplanOverlayPayload) {
  const { asset_id, image, regions, vocab_version = 3 } = overlay;
  if (!asset_id || !Array.isArray(regions)) return null;
  const marks = new Map<string, [string, number[]]>();
  for (const r of distinctOverlayRegions(regions)) {
    if (!r || typeof r !== 'object') return null;
    let kind = r.class_name;
    if (kind === 'wall_other') kind = vocab_version >= 4 ? 'wall_unknown' : 'wall_nonbearing';
    if (!['wall_nonbearing', 'wall_unknown', 'wall_reinforced_concrete', 'window'].includes(kind)) continue;
    if (marks.has(r.region_id) || !Array.isArray(r.polygon)) return null;
    marks.set(r.region_id, [kind, r.polygon]);
  }
  return JSON.stringify([asset_id, image?.width, image?.height,
    [...marks].sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)]);
}

/**
 * 분석 저장 후 카드 전송이 끊겨도 원래 좌표로 복원한다. 판단이나 좌표를 추정하지 않는다.
 * 서버의 build_judgment_objects 역변환으로, 실물 이미지는 기존 소유자 확인을 거쳐 별도로 받는다.
 */
export function savedWorkOverlay(session?: SessionResponse | null): FloorplanOverlayPayload | null {
  const asset = session?.selected_floorplan_asset_id;
  const size = session?.work_plan_size;
  const schema = session?.judgment_schema;
  if (!session?.work_attached || !asset || session.floorplan_needs_refresh ||
      !Array.isArray(size) || size.length !== 2 || !size.every((n) => Number.isSafeInteger(n) && n > 0) ||
      !Array.isArray(schema?.wall_objects) || !Array.isArray(schema.window_objects)) return null;

  const [width, height] = size;
  const regions: OverlayRegion[] = [];
  const doubted = expertCheckWallIds(schema);
  for (const [group, objects] of [['wall', schema.wall_objects], ['window', schema.window_objects]] as const) {
    for (const object of objects) {
      const kind = group === 'window' ? 'window'
        : object?.wall_type === 'NON_LOAD_BEARING' ? 'wall_nonbearing'
        : object?.wall_type === 'LOAD_BEARING' ? 'wall_reinforced_concrete'
        : object?.wall_type === 'UNKNOWN' ? 'wall_unknown' : null;
      if (!kind || typeof object?.id !== 'string' || !object.id ||
          !Array.isArray(object.coords) || object.coords.length < 3) return null;
      const polygon: number[] = [];
      for (const point of object.coords) {
        if (!Number.isFinite(point?.x) || !Number.isFinite(point?.y) ||
            point.x < 0 || point.y < 0 || point.x > width || point.y > height) return null;
        polygon.push(point.x, point.y);
      }
      regions.push({
        region_id: object.id, class_name: kind, polygon,
        ...(doubted.has(object.id) ? { needs_expert: true } : {})
      });
    }
  }
  if (!regions.length) return null;
  const payload = { asset_id: asset, image: { width, height }, regions: distinctOverlayRegions(regions), vocab_version: 4 };
  return overlayKey(payload) ? payload : null;
}
