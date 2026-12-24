import { isAxiosError } from 'axios';
import { z } from 'zod';

import { apiClient } from '@/lib/api-client';
import type { FloorplanAssetResponse } from './api';

type BuildingChoice =
  | { building_dong: string; dong_absent?: never }
  | { dong_absent: true; building_dong?: never };
type UnitChoice = { address_revision: string } & BuildingChoice &
  ({ unit_ho: string; unit_line?: never } | { unit_line: string; unit_ho?: never });

// Each automatic action must match the choices in the resident's visible message.
export type WorkAddressChoice =
  | { road_address: string; apartment_name?: string }
  | { reply_to_address: string }
  | { awaiting_address: true }
  | UnitChoice
  | { register_skip: true; address_revision?: string }
  | { review: { revision: string; answers: Record<string, string>; written?: Record<string, string> } };

// 도면 검색 응답은 메모리에서만 쓴다. 미리보기와 선택 토큰은 채팅이나 URL로 보내지 않는다.
const searchResult = z.object({
  delay_reason: z.enum(['preparing', 'rate_limited', 'timeout', 'connector_offline', 'connector_busy']).nullish(),
  typical_wait_seconds: z.number().int().positive().nullish(),
  wait_sample_count: z.number().int().positive().nullish(),
  retry_after_seconds: z.number().int().nonnegative().nullish(),
  status: z.enum(['disabled', 'preparing', 'found', 'no_match', 'not_indexed', 'unverified', 'needs_address', 'unavailable']),
  candidates: z.array(z.object({
    kind: z.literal('as_built'),
    exclusive_area_m2: z.number().positive().nullish(),
    size_type: z.string().nullish(),
    token: z.string().min(1),
    preview_base64: z.string().min(1)
  })).max(4)
});

export type WorkSearchResult = z.infer<typeof searchResult>;

export function isStaleFloorplan(error: unknown) {
  return isAxiosError(error) && error.response?.status === 409;
}

export async function searchWorkFloorplans(
  sessionId: string,
  revision: string,
  signal: AbortSignal
): Promise<WorkSearchResult> {
  const { data } = await apiClient.post<unknown>(
    `/sessions/${sessionId}/work-floorplans/search`,
    { address_revision: revision },
    { signal }
  );
  const result = searchResult.parse(data);
  if (result.status !== 'found' && result.candidates.length > 0) {
    // 보유 도면과 미보유 신호가 충돌하면 업로드를 열지 않는다.
    throw new Error('Inconsistent work search result');
  }
  if (result.status !== 'found') return result;

  // 서버의 원본 중복 제거에 더해 완전히 같은 미리보기·토큰은 한 번만 노출한다.
  const candidates = result.candidates.filter((candidate, i, all) =>
    all.findIndex((other) => other.token === candidate.token ||
      other.preview_base64 === candidate.preview_base64) === i
  );
  return { status: candidates.length ? 'found' : 'unverified', candidates };
}

export async function selectWorkFloorplan(sessionId: string, token: string) {
  const { data } = await apiClient.post<FloorplanAssetResponse>(
    `/sessions/${sessionId}/work-floorplans/select`,
    { token },
    // 파일 버전 재확인과 세션 저장소 업로드가 끝날 때까지 기다린다.
    { timeout: 55_000 }
  );
  return data;
}
