'use client';

/**
 * A2UI `FloorplanOverlay` 카드 — 도면 위 분석 영역 오버레이 + 비내력벽 선택 (CMP-DIRECT).
 *
 * 기능명세서 §2.5 OVERLAY-001/002, SDD §4.5 OVERLAY 모듈의 프론트 정본.
 * - OVERLAY-001: AI 분석 결과(폴리곤/클래스)를 평면도 위에 반투명 색상 + 레이블 + 범례로
 *   오버레이. SVG 기반(폴리곤=DOM 요소 → 클릭/키보드/접근성 용이, 의존성 0). 핀치/휠 줌·
 *   드래그/스와이프 팬. stroke 는 non-scaling 이라 줌 무관 일정 두께(149개에서도 안 뭉갬).
 *   내력벽 후보(wall_reinforced_concrete)도 **표시-전용(빨강, 선택 불가)**으로 함께 그려
 *   비내력 후보와 한눈에 대비되게 한다(2026-08-19 모델 레포 인계 — #rc-priority 짝).
 * - OVERLAY-002: 비내력벽 후보(wall_nonbearing)와 창호(window)를 클릭/키보드로 단일·복수
 *   선택 → selected_walls/selected_windows 로 판단스키마에 기록. 창호는 거실-발코니 통합
 *   (경계 창호 철거) 검토용 — 외기 접촉 여부 판정은 에이전트(LLM)가 대화·도면 관찰로 내린다.
 *
 * 색·접근성: 클래스 색은 전부 CSS 토큰(`--floorplan-*`). "선택 가능/불가"를 색만이 아니라
 * **선 모양**(파선·점선·이중선·실선)과 **범례 라벨**(선택 가능/불가), 번호로도 인코딩해
 * 적록색맹·오독을 방지한다(WCAG 1.4.1).
 *
 * 안전 어휘(모델 카드 + BRAND): '후보/추정/검토 필요'만, '철거 가능 확정/내력벽 확정' 금지.
 */

import { ActionIcon, Box, Button, Group, Loader, Stack, Text, VisuallyHidden } from '@mantine/core';
import { useElementSize } from '@mantine/hooks';
import {
  IconX,
  IconMaximize,
  IconMinimize,
  IconMinus,
  IconPhotoExclamation,
  IconPlus,
  IconVectorTriangle,
  IconZoomReset
} from '@tabler/icons-react';
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';

import { distinctOverlayRegions, overlayKey, savedWorkOverlay } from '@/components/a2ui/work-overlay';
import { hasNoPlanTargets, isSessionSnapshot, useChatActions } from '@/components/agent/chat-actions';
import {
  trackPrecheckOverlayView,
  trackPrecheckWallSelect
} from '@/lib/analytics/sessions-funnel';
import { parseApiError } from '@/lib/api/error';
import {
  getFloorplanAssetSignedUrl,
  getSession,
  updateSelectedWalls
} from '@/lib/sessions/api';

import { nearestPlanTarget, selectedIdsOf } from '@/lib/sessions/plan-selection';

import { CardHeader, CardShell } from './CardShell';

export type OverlayRegion = {
  region_id: string;
  class_name: string;
  polygon: number[];
  bbox?: number[];
  score?: number;
  requires_hitl?: boolean;
};

export type CropFrame = { x: number; y: number; w: number; h: number };

export type FloorplanOverlayPayload = {
  asset_id?: string;
  image?: { width?: number; height?: number };
  /** 검출 엔티티를 감싼 크롭 프레임(원본 픽셀). viewBox 로 써서 여백을 잘라낸다(MASK 대체). */
  crop?: CropFrame;
  regions?: OverlayRegion[];
  /** 벽 어휘 버전(서버 주입). 없으면 v3 — 아래 normalizeLegacyRegions 참고. */
  vocab_version?: number;
  /**
   * 재제공 카드 머리말(서버 주입, #overlay-reshow). 에이전트가 show_floorplan_overlay 로
   * 같은 도면 카드를 다시 띄울 때만 실린다 — 있으면 **재선택 모드**: 저장된 선택을 복원하되
   * '제출됨'으로 잠그지 않아 사용자가 더 고르거나 바꿔서 바로 다시 제출할 수 있다.
   */
  reason?: string;
};

/**
 * 저장된 v3 카드를 v4 어휘로 옮긴다 — 옛 세션을 다시 열었을 때의 의미 보존이 핵심.
 *
 * v3 에서는 `wall_other` 가 초록 '비내력벽 후보'로 그려졌고 `wall_unknown` 이 회색이었다.
 * v4 는 `wall_nonbearing`=확정 비내력, `wall_other`=미확정으로 의미가 갈렸다. 그래서
 * `chat_messages.ui_components` 에 남아 있는 v3 payload 를 그대로 새 규칙으로 읽으면,
 * **사용자가 이미 '비내력벽'으로 안내받고 골랐던 벽이 '미확정 벽'으로 뒤바뀌어** 보인다.
 * 그 세션의 `judgment_schema.wall_objects` 는 NON_LOAD_BEARING 으로 굳어 있어 리포트와도
 * 어긋난다. 판별자(`vocab_version`)가 없는 payload 는 v3 로 보고 옛 의미대로 매핑한다.
 */
export function normalizeLegacyRegions(
  regions: OverlayRegion[],
  vocabVersion: number
): OverlayRegion[] {
  if (vocabVersion >= 4) return regions;
  return regions.map((r) =>
    r.class_name === 'wall_other' ? { ...r, class_name: 'wall_nonbearing' } : r
  );
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

/** payload.regions 를 방어적으로 정규화 — polygon 이 짝수 좌표(>=6)인 것만 채택. */
function normalizeRegions(raw: unknown): OverlayRegion[] {
  if (!Array.isArray(raw)) return [];
  const out: OverlayRegion[] = [];
  for (const item of raw) {
    if (!isPlainObject(item)) continue;
    const poly = item.polygon;
    const cls = item.class_name;
    const rid = item.region_id;
    if (typeof cls !== 'string' || typeof rid !== 'string') continue;
    if (
      !Array.isArray(poly) ||
      poly.length < 6 ||
      poly.length % 2 !== 0 ||
      !poly.every((n) => typeof n === 'number' && Number.isFinite(n))
    ) {
      continue;
    }
    out.push({
      region_id: rid,
      class_name: cls,
      polygon: poly as number[],
      score: typeof item.score === 'number' ? item.score : undefined,
      requires_hitl: item.requires_hitl === true
    });
  }
  return out;
}

/** flat [x1,y1,...] → SVG points "x1,y1 x2,y2". */
function toPoints(poly: number[]): string {
  const parts: string[] = [];
  for (let i = 0; i + 1 < poly.length; i += 2) {
    parts.push(`${poly[i]},${poly[i + 1]}`);
  }
  return parts.join(' ');
}

/** 폴리곤 무게중심(좌표 평균) — 선택 핀을 꽂을 위치. */
function centroidOf(poly: number[]): { x: number; y: number } {
  let sx = 0;
  let sy = 0;
  let n = 0;
  for (let i = 0; i + 1 < poly.length; i += 2) {
    sx += poly[i] ?? 0;
    sy += poly[i + 1] ?? 0;
    n += 1;
  }
  return n > 0 ? { x: sx / n, y: sy / n } : { x: 0, y: 0 };
}

type ViewBox = { x: number; y: number; w: number; h: number };

type PinCenter = { x: number; y: number };

/** 화면 픽셀에서 가까운 번호를 벌리고 실제 대상까지 가는 선을 남긴다. */
function markerCenter(anchor: PinCenter, width: number, height: number, placed: PinCenter[]) {
  const clamp = (value: number, limit: number) => Math.max(14, Math.min(limit - 14, value));
  let best: PinCenter = anchor;
  let bestGap = 0;
  for (const radius of [0, 30, 45, 60]) {
    for (let step = 0; step < (radius ? 8 : 1); step++) {
      const angle = Math.PI * step / 4;
      const x = clamp(anchor.x + Math.sin(angle) * radius, width);
      const y = clamp(anchor.y - Math.cos(angle) * radius, height);
      const gap = Math.min(...placed.map((p) => Math.hypot(x - p.x, y - p.y)));
      if (gap >= 29) return { x, y };
      if (gap > bestGap) {
        bestGap = gap;
        best = { x, y };
      }
    }
  }
  return best;
}

function PlanMarkers({ regions, view, numbers }: {
  regions: OverlayRegion[];
  view: ViewBox;
  numbers: ReadonlyMap<string, number>;
}) {
  const { ref, width, height } = useElementSize<HTMLDivElement>();
  const placed: PinCenter[] = [];
  const marks = regions.flatMap((region) => {
    const number = numbers.get(region.region_id);
    if (!number) return [];
    const c = centroidOf(region.polygon);
    const x = (c.x - view.x) / view.w;
    const y = (c.y - view.y) / view.h;
    if (x < 0 || x > 1 || y < 0 || y > 1) return [];
    const anchor = { x: x * width, y: y * height };
    const point = markerCenter(anchor, width, height, placed);
    placed.push(point);
    return [{ id: region.region_id, anchor, point, number }];
  });
  return (
    <div className="plan-selection__markers" aria-hidden ref={ref}>
      {marks.map(({ id, anchor, point }) => {
        const dx = point.x - anchor.x;
        const dy = point.y - anchor.y;
        const length = Math.hypot(dx, dy);
        if (length <= 1) return null;
        return (
          <i key={id} style={{
            left: anchor.x, top: anchor.y, width: length,
            transform: `rotate(${Math.atan2(dy, dx)}rad)`
          }} />
        );
      })}
      {marks.map(({ id, number, point }) => (
        <span className="plan-number" key={id} style={{ left: point.x, top: point.y }}>
          {number}
        </span>
      ))}
    </div>
  );
}

const MIN_ZOOM = 1;
const MAX_ZOOM = 8;

/** A2UI가 같은 payload를 새 객체로 만들더라도 데이터 의미가 같으면 같은 키를 낸다. */
export function selectableRegionSignature(regions: readonly OverlayRegion[]): string {
  return JSON.stringify(regions.map((region) => region.region_id).sort());
}

function sameOrder(left: ReadonlySet<string>, right: ReadonlySet<string>): boolean {
  if (left.size !== right.size) return false;
  const ids = [...right];
  return [...left].every((id, i) => id === ids[i]);
}

export function FloorplanOverlayCard({
  payload: original, fromSaved = false
}: { payload: FloorplanOverlayPayload; fromSaved?: boolean }) {
  const actions = useChatActions();
  const [attempt, setAttempt] = useState(0);
  const payload = useMemo(() => Array.isArray(original.regions)
    ? { ...original, regions: distinctOverlayRegions(original.regions) }
    : original, [original]);
  const broadcast = actions?.selectedFloorplanAssetId;
  const replaced = broadcast !== undefined && broadcast !== payload.asset_id;
  const current = useMemo(() => savedWorkOverlay(actions?.session), [actions?.session]);
  const signature = useMemo(() => overlayKey(payload), [payload]);
  // 재분석으로 후보가 사라지거나 같은 번호의 위치·분류가 바뀐 이전 카드도 숨긴다.
  if (!actions?.simulateUploads && broadcast && !replaced &&
      (hasNoPlanTargets(actions?.session) || (current && overlayKey(current) !== signature))) {
    return null;
  }
  // 도면이 바뀌거나 읽기를 재시도할 때 직전 이미지와 선택 상태를 재사용하지 않는다.
  return (
    <FloorplanSelection
      key={JSON.stringify([actions?.sessionId, actions?.simulateUploads, payload.asset_id, replaced, attempt])}
      payload={payload}
      signature={signature}
      verifySaved={fromSaved}
      replaced={replaced}
      onRetry={() => setAttempt((n) => n + 1)}
    />
  );
}

type LegendItem = {
  kind: 'wall' | 'uncertain' | 'window' | 'bearing';
  label: string;
  count: number;
};

function PlanLegend({ title, items }: { title: string; items: LegendItem[] }) {
  const kinds = items.filter((item) => item.count > 0);
  if (!kinds.length) return null;
  return (
    <div className="plan-selection__key">
      <Text size="sm" fw={600}>{title}</Text>
      <ul className="plan-selection__legend" aria-label={title}>
        {kinds.map(({ kind, label, count }) => (
          <li key={kind}>
            <i data-kind={kind} aria-hidden />
            <span>{label}</span>
            {kind === 'uncertain' && <span className="wide-detail">· 추가 확인</span>}
            <b>{count}<VisuallyHidden>곳</VisuallyHidden></b>
          </li>
        ))}
      </ul>
    </div>
  );
}

function FloorplanSelection({
  payload,
  signature,
  verifySaved,
  replaced,
  onRetry
}: {
  payload: FloorplanOverlayPayload;
  signature: string | null;
  verifySaved: boolean;
  replaced: boolean;
  onRetry: () => void;
}) {
  const actions = useChatActions();
  const preview = actions?.simulateUploads === true;
  const titleId = useId();
  const hintId = useId();
  const focusFirst = useRef(false);
  const removeIndex = useRef<number | null>(null);
  const sessionId = actions?.sessionId;
  const assetId = typeof payload.asset_id === 'string' ? payload.asset_id : undefined;
  // 재선택 모드 — 서버가 reason 을 실어 보낸 재제공 카드. 안내 문구·머리말이 바뀌고, 복원된
  // 선택이 '제출됨'으로 잠기지 않는다(#overlay-reshow).
  const reselectReason =
    typeof payload.reason === 'string' && payload.reason.trim().length > 0
      ? payload.reason.trim()
      : null;
  const reselect = reselectReason !== null;

  // v3 카드(vocab_version 없음)는 옛 어휘 의미로 되살린 뒤 v4 규칙 하나로만 렌더한다.
  const regions = useMemo(
    () =>
      normalizeLegacyRegions(
        normalizeRegions(payload.regions),
        typeof payload.vocab_version === 'number' ? payload.vocab_version : 3
      ),
    [payload.regions, payload.vocab_version]
  );

  // 원본 이미지 크기 — <image> 가 이 좌표계로 그려진다. payload.image 우선, 없으면
  // 폴리곤 bbox 로 추정.
  const imgDims = useMemo(() => {
    const w = payload.image?.width;
    const h = payload.image?.height;
    if (typeof w === 'number' && typeof h === 'number' && w > 0 && h > 0) {
      return { w, h };
    }
    let maxX = 1;
    let maxY = 1;
    for (const r of regions) {
      for (let i = 0; i + 1 < r.polygon.length; i += 2) {
        maxX = Math.max(maxX, r.polygon[i] ?? 0);
        maxY = Math.max(maxY, r.polygon[i + 1] ?? 0);
      }
    }
    return { w: Math.ceil(maxX), h: Math.ceil(maxY) };
  }, [payload.image, regions]);

  // 표시 프레임 — 검출 엔티티를 감싼 크롭(서버 계산). viewBox 로 써서 도면 외곽 여백
  // (치수·표제란)을 잘라낸 채 같은 비율로 확대 표시한다(MASK 대체). 좌표 변환은 없다 —
  // 이미지와 폴리곤이 같은 원본 좌표계라 viewBox 만 좁히면 둘 다 같은 비율로 커진다.
  const frame = useMemo<CropFrame>(() => {
    const c = payload.crop;
    if (
      isPlainObject(c) &&
      typeof c.x === 'number' &&
      typeof c.y === 'number' &&
      typeof c.w === 'number' &&
      typeof c.h === 'number' &&
      Number.isFinite(c.x) &&
      Number.isFinite(c.y) &&
      c.w > 0 &&
      c.h > 0
    ) {
      return { x: c.x, y: c.y, w: c.w, h: c.h };
    }
    return { x: 0, y: 0, w: imgDims.w, h: imgDims.h };
  }, [payload.crop, imgDims]);

  // 선택 대상은 비내력벽 후보(wall_nonbearing) + 미확정 벽(wall_other/wall_unknown) +
  // 창호(window) — 나머지 벽/공간은 도면 이미지에 이미 보이므로 겹치지 않는다(선택 대상이
  // 한눈에 또렷해진다). 미확정 벽도 철거 희망 대상일 수 있어 선택은 허용하되, 선택 시
  // 에이전트가 '확인 필요' 흐름을 탄다(내력 단정 금지). 창호는 거실-발코니 사이 경계
  // 창호 철거(공간 통합) 검토용으로 함께 노출한다 — 외창/내창 구분은 여기서 하지 않고
  // 에이전트가 판단한다(#window-boundary-llm).
  //
  // 비내력 후보군 = wall_nonbearing ∪ wall_other 지만 **신뢰 등급이 다르다**(모델 v4):
  // wall_nonbearing 은 전문가가 확정한 비내력 패턴, wall_other 는 도면만으로 판단을
  // 보류한 벽이다. 확정분만 초록(선택 권장)으로 두고 보류분은 회색으로 분리해, 사용자가
  // 무엇이 확실하고 무엇이 확인 대상인지 색으로 구분하게 한다. wall_unknown 은 v3 이하
  // 과거 세션 데이터 호환용으로 같은 회색에 묶는다.
  const wallRegions = useMemo(
    () => regions.filter((r) => r.class_name === 'wall_nonbearing'),
    [regions]
  );
  // 내력벽 후보 — **표시 전용**(선택 불가). 서버가 RC 와 겹친 비내력 판정을 이미 걷어냈고
  // (#rc-priority), 여기서는 철거 불가 벽이 어디인지 사용자가 함께 보도록 빨강으로 그린다.
  const bearingWallRegions = useMemo(
    () => regions.filter((r) => r.class_name === 'wall_reinforced_concrete'),
    [regions]
  );
  const uncertainWallRegions = useMemo(
    () =>
      regions.filter(
        (r) => r.class_name === 'wall_other' || r.class_name === 'wall_unknown'
      ),
    [regions]
  );
  const windowRegions = useMemo(
    () => regions.filter((r) => r.class_name === 'window'),
    [regions]
  );
  const selectableRegions = useMemo(
    () => [...wallRegions, ...uncertainWallRegions, ...windowRegions],
    [wallRegions, uncertainWallRegions, windowRegions]
  );
  const windowIds = useMemo(
    () => new Set(windowRegions.map((r) => r.region_id)),
    [windowRegions]
  );
  const uncertainWallIds = useMemo(
    () => new Set(uncertainWallRegions.map((r) => r.region_id)),
    [uncertainWallRegions]
  );
  // json-render는 상위 채팅 상태가 바뀔 때 같은 카드 props를 새 객체로 구성할 수 있다.
  // Set 객체가 아니라 안정적인 값 키를 effect 의존성으로 써 signed URL/session 재조회 폭주를 막는다.
  const selectableIdsSignature = selectableRegionSignature(selectableRegions);
  const selectableIds = useMemo(
    () => new Set<string>(JSON.parse(selectableIdsSignature) as string[]),
    [selectableIdsSignature]
  );

  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [imageFailed, setImageFailed] = useState(false);
  // 개발용 카드 미리보기 외에는 서명 URL 발급과 SVG 이미지 로드가 모두 필요하다.
  const [loadedUrl, setLoadedUrl] = useState<string | null>(null);
  const imageReady = preview || (!!imageUrl && loadedUrl === imageUrl);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [submitting, setSubmitting] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [previousPick, setPreviousPick] = useState<Set<string> | null>(null);
  const backToSummary = useRef(false);
  const editButton = useRef<HTMLButtonElement>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const submitArea = useRef<HTMLDivElement>(null);
  const revealFirstPick = useRef(false);
  // 서버가 409 로 거절했거나(SELECTION_STALE/ANALYSIS_INPUT_STALE) 복원 시점에 도면
  // 교체가 확인된 카드 — 대체된 옛 분석 결과다.
  const [stale, setStale] = useState(false);

  // 도면 교체 감지(렌더 파생) — 이 카드가 유래한 asset(서버 스탬프)과 현재 선택
  // asset(컨텍스트 브로드캐스트, #floorplan-cards-broadcast)이 다르면 이 오버레이는
  // 이전 도면의 분석이다. region id(pred:N)는 도면이 달라도 재사용되므로 제출뿐
  // 아니라 선택 표시도 신뢰할 수 없다(#overlay-asset-fingerprint 의 복원 짝).
  // 도면을 식별할 수 없는 예전 카드도 새 도면의 선택을 복원하지 않는다.
  const effectiveStale = stale || (!preview && (!sessionId || !assetId || replaced || !signature));
  const canUsePlan = imageReady && !imageFailed && !effectiveStale;

  const expand = actions?.setExpandedPlan;
  const large = actions?.expandedPlan === titleId;
  const setDraft = actions?.setSelectionDraft;
  const editing = previousPick !== null || (canUsePlan && (!submitted || submitting));
  useLayoutEffect(() => {
    if (!setDraft || !assetId || !editing || !selectableRegions.length) return;
    setDraft({ asset: assetId, count: selected.size });
    return () => setDraft(null);
  }, [setDraft, assetId, editing, selected.size, selectableRegions.length]);
  useLayoutEffect(() => {
    if (!large || !expand) return;
    if (!editing) expand(null);
    return () => expand(null);
  }, [expand, large, editing]);

  useLayoutEffect(() => {
    if (!submitted || !backToSummary.current) return;
    backToSummary.current = false;
    editButton.current?.focus();
  }, [submitted]);

  const interactive = actions !== null;
  const streaming = actions?.busy ?? false;

  // 노출 분석 이벤트 — 카드가 처음 렌더될 때 1회. wall_nonbearing_count 는 비내력벽 지표
  // 정본이라 창호를 섞지 않고 window_count 로 따로 집계한다(#wall-metric-purity).
  const viewedRef = useRef(false);
  useEffect(() => {
    if (viewedRef.current || !canUsePlan || preview) return;
    viewedRef.current = true;
    trackPrecheckOverlayView(
      wallRegions.length,
      windowRegions.length,
      uncertainWallRegions.length
    );
  }, [canUsePlan, preview, wallRegions.length, windowRegions.length, uncertainWallRegions.length]);

  useEffect(() => {
    if (effectiveStale || imageReady || imageFailed) return;
    const timeout = setTimeout(() => setImageFailed(true), 25000);
    return () => clearTimeout(timeout);
  }, [effectiveStale, imageReady, imageFailed]);

  // 표시용 서명 URL 발급 + 기존 선택 복원(judgment_schema.selected_walls/windows).
  useEffect(() => {
    if (preview || !sessionId || !assetId || effectiveStale || imageFailed) return;
    let ignore = false;
    void (async () => {
      try {
        const [url, session] = await Promise.all([
          getFloorplanAssetSignedUrl(sessionId, assetId).catch(() => null),
          getSession(sessionId).catch(() => null)
        ]);
        if (ignore) return;
        // 선택이 해제·교체된 뒤 같은 region id를 새 도면과 혼동하지 않는다.
        if (!session || !isSessionSnapshot(session, sessionId)) {
          setImageFailed(true);
          return;
        }
        const saved = savedWorkOverlay(session);
        if (session.selected_floorplan_asset_id !== assetId || hasNoPlanTargets(session) ||
            (saved ? overlayKey(saved) !== signature : verifySaved)) {
          setStale(true);
          return;
        }
        if (!url) {
          setImageFailed(true);
          return;
        }
        setImageUrl(url);
        const prevWalls = session?.judgment_schema?.selected_walls;
        const prevWindows = session?.judgment_schema?.selected_windows;
        // 이 카드에 실제로 존재하는 선택 가능 영역만 복원한다 — 재분석으로 id 가 바뀐
        // 옛 선택(서버가 프루닝하기 전에 저장된 데이터 포함)이 유령 선택으로 남아
        // '제출됨' 상태를 잘못 복원하지 않게(#stale-selection-prune 의 프론트 방어).
        const restored = [
          ...(Array.isArray(prevWalls) ? prevWalls : []),
          ...(Array.isArray(prevWindows) ? prevWindows : [])
        ]
          .filter((x): x is string => typeof x === 'string')
          .filter((id) => selectableIds.has(id));
        const restoredSet = new Set(restored);
        setSelected((current) =>
          sameOrder(current, restoredSet) ? current : restoredSet
        );
        // 이미 제출된 선택 복원. 재선택 모드에선 잠그지 않는다 — 이 카드의 목적이
        // '더 고르거나 바꿔서 다시 제출'이라 같은 선택 그대로도 재제출을 허용한다.
        setSubmitted(!reselect && restoredSet.size > 0);
      } catch {
        if (!ignore) setImageFailed(true);
      }
    })();
    return () => {
      ignore = true;
    };
  }, [sessionId, assetId, selectableIds, reselect, preview, effectiveStale, imageFailed, signature, verifySaved]);

  // 토글은 **로컬 상태만** 바꾼다(자동 저장 안 함) — 아래 '제출' 버튼으로 확정한다.
  const toggle = useCallback((regionId: string) => {
    if (inFlight.current || !canUsePlan) return;
    revealFirstPick.current = selected.size === 0;
    setSubmitError(null);
    setSubmitted(false);
    setSelected((cur) => {
      const next = new Set(cur);
      if (next.has(regionId)) next.delete(regionId);
      else next.add(regionId);
      return next;
    });
  }, [canUsePlan, selected.size]);

  // 작은 화면에서 직접 첫 위치를 골랐을 때만 가려진 버튼을 드러낸다.
  // 도면이 잘리거나 선택을 복원하는 경우, 추가 선택과 스크롤 중에는 이동하지 않는다.
  useLayoutEffect(() => {
    if (!revealFirstPick.current) return;
    revealFirstPick.current = false;
    if (effectiveStale || selected.size !== 1) return;
    const panel = submitArea.current;
    const scroll = panel?.closest<HTMLElement>('.chat-scroll');
    const drawing = panel?.parentElement?.querySelector('.plan-selection__drawing');
    if (!panel || !scroll || !drawing) return;
    const viewport = scroll.getBoundingClientRect();
    const dy = Math.ceil(panel.getBoundingClientRect().bottom - viewport.bottom);
    if (dy > 0 && drawing.getBoundingClientRect().top - dy >= viewport.top) {
      scroll.scrollTop += dy;
    }
  }, [effectiveStale, selected]);

  // 항목을 뺀 뒤에는 다음 빼기 버튼, 마지막 하나를 뺐다면 도면으로 돌아간다.
  useLayoutEffect(() => {
    if (!canUsePlan || submitted) return;
    const root = submitArea.current?.parentElement;
    if (!root) return;
    if (removeIndex.current !== null) {
      const buttons = root.querySelectorAll<HTMLButtonElement>('.plan-selection__list button');
      const next = buttons[Math.min(buttons.length - 1, removeIndex.current)];
      removeIndex.current = null;
      if (next) {
        next.focus();
        return;
      }
      focusFirst.current = true;
    }
    if (focusFirst.current) {
      focusFirst.current = false;
      root.querySelector<SVGPolygonElement>('.fp-poly-selectable')?.focus();
    }
  }, [canUsePlan, submitted, selected]);

  // 리포트 및 PDF에도 동일한 번호가 나오도록 벽을 먼저, 같은 종류 안에서는 고른 순서대로.
  const picked = selectedIdsOf({
    selected_walls: [...selected].filter((id) => !windowIds.has(id)),
    selected_windows: [...selected].filter((id) => windowIds.has(id))
  });
  const uncertainCount = picked.filter((id) => uncertainWallIds.has(id)).length;
  const windowCount = picked.filter((id) => windowIds.has(id)).length;
  const candidateCount = picked.length - uncertainCount - windowCount;
  const selection = [
    candidateCount > 0 && `비내력벽 후보 ${candidateCount}곳`,
    uncertainCount > 0 && `미확정 벽 ${uncertainCount}곳`,
    windowCount > 0 && `창호 ${windowCount}곳`
  ].filter(Boolean).join(', ');

  // 저장이 확인된 선택만 대화에 보낸다. 실패 시 선택은 남겨 같은 자리에서 재시도한다.
  const submit = useCallback(async () => {
    if (!actions || inFlight.current || streaming || !canUsePlan) return;
    if (!selected.size) {
      setSubmitError('고른 곳이 없어요. 도면에서 검토할 곳을 눌러 주세요.');
      submitArea.current?.parentElement?.querySelector<SVGPolygonElement>('.fp-poly-selectable')?.focus();
      return;
    }
    inFlight.current = true;
    setSubmitting(true);
    setSubmitError(null);
    try {
      const wallIds = [...selected].filter((id) => !windowIds.has(id));
      const winIds = [...selected].filter((id) => windowIds.has(id));
      if (sessionId && !actions.simulateUploads) {
        try {
          // 카드가 유래한 asset 지문을 함께 보낸다 — 도면 교체 뒤 이 옛 카드의 제출이
          // 재사용된 region id(pred:N)로 새 도면의 엉뚱한 벽을 선택하지 않게 서버가
          // 거절한다(#overlay-asset-fingerprint).
          const saved = await updateSelectedWalls(sessionId, wallIds, winIds, assetId);
          const matches = (ids: string[], actual: string[]) =>
            ids.length === actual.length && ids.every((id, index) => actual[index] === id);
          if (!matches(wallIds, saved.selected_walls) || !matches(winIds, saved.selected_windows)) {
            setSubmitError('저장된 위치와 고른 곳이 달라요. 번호를 확인하고 다시 시도해 주세요.');
            return;
          }
        } catch (err) {
          // 옛 분석 카드 제출(409 SELECTION_STALE: 재분석으로 id 무효 /
          // ANALYSIS_INPUT_STALE: 도면 교체로 asset 지문 불일치): 서버가 세션을
          // 바꾸지 않았다 — 여기서 성공한 척 메시지를 보내면 에이전트가 실제 저장
          // 상태(비었거나 더 새로운 선택)와 어긋난 채 진행한다. 카드를 만료 표시하고
          // 최신 카드로 유도하며, 메시지는 발화하지 않는다(#stale-overlay-submission).
          const code = parseApiError(err).code;
          if (code === 'SELECTION_STALE' || code === 'ANALYSIS_INPUT_STALE') {
            setStale(true);
            return;
          }
          setSubmitError('저장 여부를 확인하지 못했어요. 고른 곳은 그대로이니 다시 시도해 주세요.');
          return;
        }
      }
      // 저장 뒤에는 이전 값으로 표시만 되돌릴 수 없다.
      setPreviousPick(null);
      if (large) expand?.(null);
      trackPrecheckWallSelect(selected.size);
      const onFailure = () => {
        setSubmitted(false);
        setSubmitError('검토가 끝나지 않았어요. 고른 곳은 그대로이니 다시 요청해 주세요.');
      };
      try {
        setSubmitted(true);
        await actions.sendMessage(
          `도면에서 고른 ${selection}의 철거 가능성을 검토해 주세요.`,
          onFailure
        );
      } catch {
        onFailure();
      }
    } finally {
      inFlight.current = false;
      setSubmitting(false);
    }
  }, [actions, sessionId, assetId, selected, windowIds, selection, canUsePlan, streaming, large, expand]);

  if (effectiveStale || imageFailed) {
    return (
      <CardShell accent="blueprint" labelledBy={titleId}>
        <CardHeader
          icon={<IconPhotoExclamation size={17} aria-hidden />}
          title={effectiveStale ? '이전 도면이에요' : '도면을 불러오지 못했어요'}
          titleId={titleId}
        />
        {effectiveStale ? (
          <Text size="sm">이전 선택은 적용되지 않아요. 최신 도면에서 다시 골라 주세요.</Text>
        ) : (
          <>
            <Text size="sm">첨부한 도면을 다시 불러와 주세요.</Text>
            <Button size="md" h={48} onClick={onRetry}>도면 다시 불러오기</Button>
          </>
        )}
      </CardShell>
    );
  }

  const hasSelectable = selectableRegions.length > 0;
  const canPickWall = wallRegions.length + uncertainWallRegions.length > 0;
  const target = canPickWall ? (windowRegions.length ? '곳을' : '벽을') : '창호를';
  const title = hasSelectable
    ? `철거하고 싶은 ${target} ${reselect ? '다시 ' : ''}눌러 주세요`
    : bearingWallRegions.length
      ? '내력벽 후보만 표시됐어요'
      : '벽과 창호를 구분하기 어려워요';
  // 실물 준공도면을 선택한 고객에게도 보이는 카드다. 재첨부는 요청하지 않는다.
  const guide = !hasSelectable
    ? '철거 여부는 전문가 확인이 필요해요.'
    : !canPickWall ? '벽은 전문가 확인이 필요해요.' : null;
  const session = actions?.session;
  const offerHelp =
    !hasSelectable && actions && !preview &&
    !actions.hasReport && !actions.hasConsultation &&
    session?.completion_decision !== 'HOLD_OR_HANDOFF' &&
    session?.review_form?.status !== 'hold' &&
    session?.register_state?.status !== 'failed' &&
    session?.register_state?.status !== 'needs_input';
  const submitLabel = submitting
    ? `${selected.size}곳을 검토하고 있어요…`
    : submitError && selected.size
      ? '다시 시도'
      : selected.size ? `${selected.size}곳 철거 검토하기` : '철거 검토하기';

  const kindOf = (id: string) =>
    windowIds.has(id) ? '창호' : uncertainWallIds.has(id) ? '미확정 벽' : '비내력벽 후보';

  if (imageReady && submitted && !submitting) {
    return (
      <div className="plan-selection__done">
        <Text size="sm" role="status">{selected.size}곳 검토를 요청했어요.</Text>
        <button ref={editButton} type="button" className="chat-inline-link" disabled={streaming} onClick={() => {
          setPreviousPick(selected);
          setLoadedUrl(null);
          setSubmitted(false);
          focusFirst.current = true;
        }}>
          고른 곳 바꾸기
        </button>
      </div>
    );
  }

  return (
    <CardShell accent="blueprint" labelledBy={titleId}>
      <div className="plan-selection__head">
        <CardHeader
          icon={<IconVectorTriangle size={17} aria-hidden />}
          title={imageReady ? title : '도면을 불러오고 있어요'}
          titleId={titleId}
        />
        {imageReady && expand && (
          <button
            type="button" className="chat-inline-link"
            data-autofocus={large || undefined} data-close-plan={large || undefined}
            aria-haspopup={large ? undefined : 'dialog'}
            onClick={() => expand(large ? null : titleId)}
          >
            {large ? <IconMinimize size={17} aria-hidden /> : <IconMaximize size={17} aria-hidden />}
            {large ? '작게 보기' : '크게 보기'}
          </button>
        )}
      </div>

      <div className="plan-selection" data-empty-error={!!submitError && !selected.size || undefined}>
        {imageReady && (
          <Stack className="plan-selection__guide" gap="xs">
            {reselectReason && <Text fw={600}>{reselectReason}</Text>}
            {guide && <Text size="sm">{guide}</Text>}
            <PlanLegend
              title="고를 수 있어요"
              items={[
                { kind: 'wall', label: '비내력벽 후보', count: wallRegions.length },
                { kind: 'uncertain', label: '미확정 벽', count: uncertainWallRegions.length },
                { kind: 'window', label: '창호', count: windowRegions.length }
              ]}
            />
            <PlanLegend
              title="고를 수 없어요"
              items={[{ kind: 'bearing', label: '내력벽 후보', count: bearingWallRegions.length }]}
            />
            {windowRegions.length > 0 && (
              <Text className="plan-selection__window" size="xs">
                바깥 공기와 바로 닿는 창은 철거할 수 없어요.
              </Text>
            )}
          </Stack>
        )}

        <div
          className="plan-selection__drawing"
          style={{
            maxWidth: large
              ? `min(100%, calc(${frame.w / frame.h} * max(48dvh, 100cqh - 48px - 44px - var(--mantine-spacing-xl))))`
              : `min(100%, ${(frame.w / frame.h) * 48}dvh)`
          }}
        >
          {!imageUrl && !preview ? (
            <div
              className="fp-skeleton"
              style={{ aspectRatio: `${frame.w} / ${frame.h}` }}
              role="status"
              aria-label="도면을 불러오는 중"
            />
          ) : (
            <OverlayCanvas
              key={`${frame.x},${frame.y},${frame.w},${frame.h}:${selectableRegions.length}:${bearingWallRegions.length}`}
              frame={frame}
              imgDims={imgDims}
              regions={imageReady ? selectableRegions : []}
              bearingRegions={imageReady ? bearingWallRegions : []}
              imageUrl={imageUrl}
              imageReady={imageReady}
              onImageLoad={() => setLoadedUrl(imageUrl)}
              picked={picked}
              hintId={selected.size ? undefined : hintId}
              locked={submitting || !canUsePlan}
              onToggle={toggle}
              onImageError={() => setImageFailed(true)}
            />
          )}
        </div>

        {imageReady && hasSelectable && (
          <div className="plan-selection__selection">
            <VisuallyHidden role="status">{selection}</VisuallyHidden>
            {/* 카드 제목과 같은 안내라 화면에는 반복하지 않고, 도면 영역의 설명으로만 잇는다. */}
            {!submitError && !selected.size && (
              <VisuallyHidden id={hintId}>도면에서 표시된 곳을 눌러 주세요.</VisuallyHidden>
            )}
            {previousPick && (
              <button type="button" className="chat-inline-link" disabled={submitting || streaming}
                onClick={() => {
                  if (large) expand?.(null);
                  backToSummary.current = true;
                  setSelected(previousPick);
                  setPreviousPick(null);
                  setSubmitError(null);
                  setSubmitted(true);
                }}>
                바꾸기 취소
              </button>
            )}
            {picked.length > 0 && (
              <>
                <Text size="sm" fw={600}>고른 곳 {picked.length}</Text>
                <ol className="plan-selection__list" aria-label="고른 곳">
                  {picked.map((id, index) => (
                    <li key={id}>
                      <span className="plan-number" aria-hidden>{index + 1}</span>
                      <span>{kindOf(id)}{kindOf(id) === '미확정 벽' && ' · 추가 확인'}</span>
                      <ActionIcon
                        variant="subtle"
                        radius="xl"
                        c="var(--jippin-brand-copy)"
                        size={44}
                        aria-label={`${index + 1}번 ${kindOf(id)} 빼기`}
                        disabled={submitting}
                        onClick={() => {
                          removeIndex.current = index;
                          toggle(id);
                        }}
                      >
                        <IconX size={17} aria-hidden />
                      </ActionIcon>
                    </li>
                  ))}
                </ol>
              </>
            )}
          </div>
        )}
        {imageReady && (
          <Stack ref={submitArea} className="plan-selection__submit" gap="xs">
            {offerHelp && (
              <Button
                variant="outline"
                size="md"
                h={48}
                disabled={streaming}
                onClick={() => void actions.sendMessage('전문가 확인을 받고 싶어요.')}
              >
                전문가에게 물어보기
              </Button>
            )}
            {submitError && (
              <Text role="alert" size="sm" id={hintId} c="var(--mantine-color-danger-8)">
                {submitError}
              </Text>
            )}
            {hasSelectable && interactive && (
              <Button
                color="jippin"
                size="md"
                h={48}
                fullWidth
                disabled={submitting || streaming}
                onClick={submit}
                leftSection={submitting ? <Loader size={16} color="white" /> : null}
              >
                {submitLabel}
              </Button>
            )}
          </Stack>
        )}
      </div>
    </CardShell>
  );
}

/** SVG 오버레이 + 줌/팬. viewBox 를 조작해 휠/핀치 줌, 드래그/스와이프 팬을 지원한다.
 *
 * ``frame`` 은 표시 프레임(크롭 영역, 원본 좌표계), ``imgDims`` 는 이미지 자연 크기다.
 * 이미지는 (0,0,imgDims) 로 그대로 그리고 viewBox 만 frame 으로 좁혀, 도면 여백을 잘라낸
 * 채 이미지와 오버레이를 같은 비율로 확대 표시한다(MASK 대체 — 좌표 변환 없음). */
function OverlayCanvas({
  frame,
  imgDims,
  regions,
  bearingRegions,
  imageUrl,
  imageReady,
  onImageLoad,
  picked,
  hintId,
  locked,
  onToggle,
  onImageError
}: {
  frame: ViewBox;
  imgDims: { w: number; h: number };
  regions: OverlayRegion[];
  /** 내력벽 후보(wall_reinforced_concrete) — 표시 전용, 클릭/포커스 없음. */
  bearingRegions: OverlayRegion[];
  imageUrl: string | null;
  imageReady: boolean;
  onImageLoad: () => void;
  picked: string[];
  hintId: string | undefined;
  locked: boolean;
  onToggle: (regionId: string) => void;
  onImageError: () => void;
}) {
  // 부모가 frame/regions 변화 시 key 로 remount 하므로 view 초기값을 crop 프레임으로 두면
  // 충분하다. 줌/팬 클램프 경계도 이 프레임 기준이다(이미지 전체가 아니라 크롭 영역).
  const full: ViewBox = useMemo(
    () => ({ x: frame.x, y: frame.y, w: frame.w, h: frame.h }),
    [frame]
  );
  const [view, setView] = useState<ViewBox>(full);
  const [activeIndex, setActiveIndex] = useState(0);
  const navId = useId();

  const svgRef = useRef<SVGSVGElement | null>(null);
  const pointers = useRef<Map<number, { x: number; y: number }>>(new Map());
  const pinchPrev = useRef<number | null>(null);
  const panMoved = useRef(false);

  // 진입 펄스 힌트(선택 가능 벽 강조) — 1회, 모션 비선호 시 CSS 가 생략.
  const [hint, setHint] = useState(true);
  useEffect(() => {
    const t = setTimeout(() => setHint(false), 2600);
    return () => clearTimeout(t);
  }, []);

  const zoom = full.w / view.w;
  const numbers = new Map(picked.map((id, index) => [id, index + 1]));

  const clampView = useCallback(
    (v: ViewBox): ViewBox => {
      const w = Math.min(full.w, Math.max(full.w / MAX_ZOOM, v.w));
      const h = w * (full.h / full.w);
      // 크롭 프레임 원점(full.x/full.y) 기준으로 클램프 — 0 이 아니라 프레임 안으로 가둔다.
      const x = Math.min(Math.max(full.x, v.x), full.x + full.w - w);
      const y = Math.min(Math.max(full.y, v.y), full.y + full.h - h);
      return { x, y, w, h };
    },
    [full]
  );

  const zoomAt = useCallback(
    (clientX: number, clientY: number, factor: number) => {
      setView((v) => {
        const rect = svgRef.current?.getBoundingClientRect();
        if (!rect) return v;
        const px = (clientX - rect.left) / rect.width;
        const py = (clientY - rect.top) / rect.height;
        const focusX = v.x + px * v.w;
        const focusY = v.y + py * v.h;
        const nextZoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, (full.w / v.w) * factor));
        const nw = full.w / nextZoom;
        const nh = nw * (full.h / full.w);
        return clampView({ x: focusX - px * nw, y: focusY - py * nh, w: nw, h: nh });
      });
    },
    [clampView, full.h, full.w]
  );

  // 버튼 줌은 화면 중앙 기준(좌상단 기준이 부자연스럽다는 리뷰 반영).
  const zoomCenter = useCallback(
    (factor: number) => {
      const rect = svgRef.current?.getBoundingClientRect();
      if (!rect) return;
      zoomAt(rect.left + rect.width / 2, rect.top + rect.height / 2, factor);
    },
    [zoomAt]
  );

  // 휠 줌은 네이티브 non-passive 리스너로 단다 — React 의 onWheel 은 passive 라
  // preventDefault 가 무시돼 부모(채팅 스크롤)가 함께 스크롤된다(#scroll-chain).
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const handler = (e: WheelEvent) => {
      e.preventDefault();
      zoomAt(e.clientX, e.clientY, e.deltaY < 0 ? 1.15 : 1 / 1.15);
    };
    el.addEventListener('wheel', handler, { passive: false });
    return () => el.removeEventListener('wheel', handler);
  }, [zoomAt]);

  const onPointerDown = useCallback((e: React.PointerEvent<SVGSVGElement>) => {
    (e.target as Element).setPointerCapture?.(e.pointerId);
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    panMoved.current = false;
    pinchPrev.current = null;
  }, []);

  const onPointerMove = useCallback(
    (e: React.PointerEvent<SVGSVGElement>) => {
      const pts = pointers.current;
      if (!pts.has(e.pointerId)) return;
      const prev = pts.get(e.pointerId)!;
      const dx = e.clientX - prev.x;
      const dy = e.clientY - prev.y;
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });

      if (pts.size >= 2) {
        const [a, b] = [...pts.values()];
        if (a && b) {
          const dist = Math.hypot(a.x - b.x, a.y - b.y);
          if (pinchPrev.current != null && pinchPrev.current > 0) {
            zoomAt((a.x + b.x) / 2, (a.y + b.y) / 2, dist / pinchPrev.current);
          }
          pinchPrev.current = dist;
        }
        panMoved.current = true;
        return;
      }
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) panMoved.current = true;
      setView((v) => {
        const rect = svgRef.current?.getBoundingClientRect();
        if (!rect) return v;
        return clampView({
          ...v,
          x: v.x - (dx / rect.width) * v.w,
          y: v.y - (dy / rect.height) * v.h
        });
      });
    },
    [clampView, zoomAt]
  );

  const onPointerUp = useCallback((e: React.PointerEvent<SVGSVGElement>) => {
    pointers.current.delete(e.pointerId);
    if (pointers.current.size < 2) pinchPrev.current = null;
  }, []);

  return (
    <Box
      className="fp-overlay"
      data-hint={hint ? '1' : '0'}
    >
      <svg
        ref={svgRef}
        viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
        role="group"
        aria-label="도면 분석 오버레이"
        aria-busy={!imageReady}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        style={{
          display: 'block',
          width: '100%',
          aspectRatio: `${full.w} / ${full.h}`,
          touchAction: 'none',
          cursor: zoom > 1 ? 'grab' : 'default',
          // 캔버스 배경은 흰 표면 — 옛 회색(#f8f9fa)은 격자 캔버스 위에서 회색 섬이 된다.
          background: 'var(--mantine-color-white)'
        }}
      >
        {imageUrl ? (
          <image
            href={imageUrl}
            x={0}
            y={0}
            width={imgDims.w}
            height={imgDims.h}
            preserveAspectRatio="xMidYMid meet"
            onLoad={onImageLoad}
            onError={onImageError}
          />
        ) : null}

        {/* 44px 누름 영역은 실제 도형 뒤에만 둔다. 내력벽 위에서는 보정하지 않는다. */}
        {regions.map((r) => (
          <polygon
            key={`tap-${r.region_id}`}
            className="fp-touch"
            points={toPoints(r.polygon)}
            stroke="transparent"
            strokeWidth={44}
            strokeLinejoin="round"
            vectorEffect="non-scaling-stroke"
            fill="none"
            pointerEvents="stroke"
            aria-hidden
            onClick={(event) => {
              if (locked || panMoved.current) return;
              const rect = svgRef.current?.getBoundingClientRect();
              if (!rect?.width || !rect.height) return;
              const id = nearestPlanTarget(
                regions,
                view.x + (event.clientX - rect.left) * view.w / rect.width,
                view.y + (event.clientY - rect.top) * view.h / rect.height,
                view.w / rect.width
              );
              if (id) onToggle(id);
            }}
          />
        ))}

        {regions.map((r, index) => {
          // 부모가 선택 가능 영역(wall_nonbearing 비내력벽 후보 + wall_other/wall_unknown
          // 미확정 벽 + window 창호)만 넘긴다.
          const number = numbers.get(r.region_id);
          const isSel = number !== undefined;
          const isWindow = r.class_name === 'window';
          const isUncertainWall =
            r.class_name === 'wall_other' || r.class_name === 'wall_unknown';
          const color = isWindow
            ? 'var(--floorplan-window)'
            : isUncertainWall
              ? 'var(--floorplan-wall-uncertain)'
              : 'var(--floorplan-wall-nonload)';
          const kindLabel = isWindow
            ? '창호'
            : isUncertainWall
              ? '미확정 벽'
              : '비내력벽 후보';
          return (
            <g key={r.region_id}>
              <polygon
                className="fp-poly fp-poly-selectable"
                data-selected={isSel ? '1' : '0'}
                points={toPoints(r.polygon)}
                vectorEffect="non-scaling-stroke"
                fill={isSel ? 'var(--jippin-brand-primary)' : color}
                fillOpacity={isSel ? 0.5 : 0.22}
                stroke={isSel ? 'var(--jippin-brand-primary)' : color}
                strokeOpacity={0.95}
                strokeWidth={isSel ? 3 : isWindow ? 5 : 2}
                strokeLinejoin="round"
                strokeDasharray={isSel || isWindow ? undefined : isUncertainWall ? '2 3' : '6 4'}
                tabIndex={locked || activeIndex !== index ? -1 : 0}
                role="button"
                aria-disabled={locked || undefined}
                aria-pressed={isSel}
                aria-describedby={[hintId, navId].filter(Boolean).join(' ')}
                aria-label={`${kindLabel}, 누르면 철거 검토 대상으로 ${isSel ? '해제' : '선택'}${number ? ' · ' + number + '번' : ''}`}
                onClick={() => {
                  if (locked || panMoved.current) return;
                  onToggle(r.region_id);
                }}
                onFocus={(e) => {
                  setActiveIndex(index);
                  if (!e.currentTarget.matches(':focus-visible') || zoom === 1) return;
                  // 확대 상태에서 키보드로 다음 후보를 골라도 도면 밖에서 선택하지 않는다.
                  const center = centroidOf(r.polygon);
                  setView((v) => clampView({
                    ...v, x: center.x - v.w / 2, y: center.y - v.h / 2
                  }));
                }}
                onKeyDown={(e) => {
                  if (locked) return;
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    if (!e.repeat) onToggle(r.region_id);
                    return;
                  }
                  const next = e.key === 'Home' ? 0 : e.key === 'End' ? regions.length - 1
                    : e.key === 'ArrowRight' || e.key === 'ArrowDown' ? index + 1
                    : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? index - 1 : null;
                  if (next === null) return;
                  e.preventDefault();
                  const items = svgRef.current?.querySelectorAll<SVGPolygonElement>('.fp-poly-selectable');
                  items?.[(next + regions.length) % regions.length]?.focus({ preventScroll: true });
                }}
              >
                <title>
                  {isSel
                    ? '철거 검토 대상으로 선택됨 — 누르면 해제'
                    : `${kindLabel} — 누르면 철거 검토 대상으로 선택`}
                </title>
              </polygon>
              {isWindow && !isSel && (
                <polygon
                  points={toPoints(r.polygon)}
                  vectorEffect="non-scaling-stroke"
                  fill="none"
                  stroke="var(--mantine-color-white)"
                  strokeWidth={1.5}
                  pointerEvents="none"
                  aria-hidden
                />
              )}
            </g>
          );
        })}
        {/* 내력벽 후보는 선택 대상이 아니다. 배경의 투명 누름 영역으로 탭이 새지 않게 막는다. */}
        {bearingRegions.map((r) => (
          <polygon
            key={r.region_id}
            className="fp-poly"
            points={toPoints(r.polygon)}
            vectorEffect="non-scaling-stroke"
            fill="var(--floorplan-wall-load)"
            fillOpacity={0.2}
            stroke="var(--floorplan-wall-load)"
            strokeOpacity={0.85}
            strokeWidth={1.4}
            pointerEvents="all"
            aria-hidden
          />
        ))}
      </svg>
      <PlanMarkers regions={regions} view={view} numbers={numbers} />

      {imageReady && (
        <Group className="plan-selection__toolbar" gap={0} wrap="nowrap">
          <VisuallyHidden id={navId}>방향키로 이동하고 Enter나 스페이스로 고르거나 뺄 수 있어요.</VisuallyHidden>
          <Text size="sm" c="var(--jippin-brand-copy)" mr="auto" pl="sm" aria-live="polite">
            {Math.round(zoom * 100)}%
          </Text>
          <ActionIcon
            variant="subtle"
            size={44}
            aria-label="축소"
            disabled={zoom <= MIN_ZOOM}
            onClick={() => zoomCenter(1 / 1.4)}
          >
            <IconMinus size={18} />
          </ActionIcon>
          <ActionIcon
            variant="subtle"
            size={44}
            aria-label="확대"
            disabled={zoom >= MAX_ZOOM}
            onClick={() => zoomCenter(1.4)}
          >
            <IconPlus size={18} />
          </ActionIcon>
          <ActionIcon
            variant="subtle"
            size={44}
            aria-label="원래 크기로"
            // 누르면 스스로 꺼지는 버튼이라, 초점을 잃지 않게 disabled 대신 aria-disabled 를 쓴다.
            aria-disabled={zoom <= MIN_ZOOM || undefined}
            data-disabled={zoom <= MIN_ZOOM || undefined}
            onClick={() => { if (zoom > MIN_ZOOM) setView(full); }}
          >
            <IconZoomReset size={18} />
          </ActionIcon>
        </Group>
      )}
    </Box>
  );
}
