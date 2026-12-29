'use client';

/**
 * A2UI `judgment-summary` 카드 — 최종 판단 결과 (CMP-DIRECT).
 *
 * 에이전트가 최종 판단을 정리해 보여 줄 때 방출한다. decision 별 상태색/아이콘으로
 * 판정 띠를 두고 현재 선택과 일치하는 근거·추가 확인 항목을 표시한다.
 *
 * payload: { decision: 'possible'|'conditional'|'not_possible'|'needs_expert';
 *            title: string; summary: string; risks?: string[] }
 *
 * 법적 단정 톤 회피: 결론 라벨은 "가능/조건부/어려움/전문가 확인 권장" 등 보조적
 * 안내 느낌으로 둔다. 알 수 없는 decision 은 'needs_expert' 로 안전 폴백.
 *
 * 보안/검증: payload 가 객체이고 decision/title/summary 가 string 인지 검증한다.
 * risks 는 string 배열일 때만 채택. 형태가 어긋나면 null 반환 → JSON fallback.
 */

import { Button, Stack, Text, Title } from '@mantine/core';
import {
  IconArrowRight,
  IconCircleCheck,
  IconCircleX,
  IconHeadset,
  IconInfoCircle,
  IconUserSearch
} from '@tabler/icons-react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import {
  useContext,
  useEffect,
  useId,
  useMemo,
  useState,
  type CSSProperties,
  type ReactNode
} from 'react';

import { LEGAL_NOTICE_TEXT } from '@/components/LegalNotice';
import { leadAddressOf } from '@/components/agent/ConversationContext';
import { PastTurn, useChatActions } from '@/components/agent/chat-actions';
import { ConsultationReceipt, type Receipt } from '@/components/leads/ConsultationReceipt';
import { QuickPrecheckConsultForm } from '@/components/leads/QuickPrecheckConsultForm';
import { getSession, getSessionReport, type SessionReportResponse } from '@/lib/sessions/api';
import { selectedTargetsOf, type PlanTarget } from '@/lib/sessions/plan-selection';

import { type CardAccent, CardShell } from './CardShell';

export type JudgmentDecision =
  | 'possible'
  | 'conditional'
  | 'not_possible'
  | 'needs_expert';

export type JudgmentSummaryPayload = {
  decision: JudgmentDecision;
  title: string;
  summary: string;
  risks?: string[];
  /** true 면 룰엔진(evaluate_rules) 판정 기반, false/미지정이면 규칙 평가 전 예비 결과. */
  rule_backed?: boolean;
  /** 하단 상담 CTA → 빠른 상담폼 prefill 용. */
  session_id?: string;
  prefill_address?: string;
  /** 이 결과가 유래한 도면 asset(서버 스탬프) — 도면이 교체되면 '이전 도면 기준
   *  결과'로 표시하고 상담 CTA 를 막는다(#judgment-asset-stamp). 구 카드는 미지정. */
  asset_id?: string;
  /** 이 결과가 근거한 선택 지문(서버 스탬프, `selectionKeyOf` 와 같은 형식) — 같은
   *  도면에서 벽/창호를 다시 골라 verdict 가 무효화되면 '이전 선택 기준'으로 표시하고
   *  상담 CTA 를 막는다(#judgment-selection-stamp). 구 카드는 미지정. */
  selection_key?: string;
};

/**
 * 세션의 선택 지문 — 서버 `main_flow.judgment_selection_key` 와 동일 형식
 * (`정렬 selected_walls|정렬 selected_windows#verdict_revision`). 리비전은 세션 응답의
 * `verdict_revision`(영속 verdict 의 epoch ms, 없으면 빈 문자열) — 같은 선택으로 재분석·
 * 재평가돼도 옛 결과 카드가 통과하지 않게 한다. 형식이 어긋나면 모든 카드가 stale 로
 * 보이므로 양쪽을 함께 바꿔야 한다.
 */
export function selectionKeyOf(
  judgmentSchema: unknown,
  verdictRevision?: number | null
): string {
  const ids = (key: string): string[] => {
    if (typeof judgmentSchema !== 'object' || judgmentSchema === null) return [];
    const raw = (judgmentSchema as Record<string, unknown>)[key];
    return Array.isArray(raw)
      ? raw.filter((x): x is string => typeof x === 'string').sort()
      : [];
  };
  const rev =
    typeof verdictRevision === 'number' && Number.isFinite(verdictRevision)
      ? String(verdictRevision)
      : '';
  return `${ids('selected_walls').join(',')}|${ids('selected_windows').join(',')}#${rev}`;
}

const KNOWN_DECISIONS: readonly JudgmentDecision[] = [
  'possible',
  'conditional',
  'not_possible',
  'needs_expert'
];

type DecisionStyle = {
  /** 카드 강조색과 제목 아이콘. */
  accent: CardAccent;
  /** 결론 라벨(생활어·보조적 안내 톤). */
  label: string;
  icon: ReactNode;
  /** verdict 배너 색 — globals.css `.a2ui-verdict` 가 읽는 CSS 변수. 전부 토큰. */
  verdictVars: VerdictVars;
};

type VerdictVars = CSSProperties & {
  '--a2ui-verdict-fg': string;
};

/** 상태별 결론 라벨과 아이콘의 글자색. */
function verdictVars(tone: 'success' | 'warning' | 'danger' | 'blueprint'): VerdictVars {
  return {
    '--a2ui-verdict-fg': `var(--mantine-color-${tone}-7)`
  };
}

const DECISION_STYLES: Record<JudgmentDecision, DecisionStyle> = {
  possible: {
    accent: 'success',
    label: '가능성 있음',
    icon: <IconCircleCheck size={24} aria-hidden />,
    verdictVars: verdictVars('success')
  },
  conditional: {
    accent: 'warning',
    label: '조건부 가능',
    icon: <IconInfoCircle size={24} aria-hidden />,
    verdictVars: verdictVars('warning')
  },
  not_possible: {
    accent: 'danger',
    label: '어려움',
    icon: <IconCircleX size={24} aria-hidden />,
    verdictVars: verdictVars('danger')
  },
  needs_expert: {
    accent: 'blueprint',
    label: '전문가 확인 권장',
    icon: <IconUserSearch size={24} aria-hidden />,
    verdictVars: verdictVars('blueprint')
  }
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function isJudgmentSummaryPayload(
  payload: unknown
): payload is JudgmentSummaryPayload {
  if (!isPlainObject(payload)) {
    return false;
  }
  if (typeof payload.decision !== 'string') {
    return false;
  }
  if (typeof payload.title !== 'string' || payload.title.length === 0) {
    return false;
  }
  if (typeof payload.summary !== 'string' || payload.summary.length === 0) {
    return false;
  }
  if (
    payload.risks !== undefined &&
    !(
      Array.isArray(payload.risks) &&
      payload.risks.every((r) => typeof r === 'string')
    )
  ) {
    return false;
  }
  return true;
}

/** 알 수 없는 decision 은 안전하게 needs_expert 로 폴백한다. */
function normalizeDecision(value: string): JudgmentDecision {
  return (KNOWN_DECISIONS as readonly string[]).includes(value)
    ? (value as JudgmentDecision)
    : 'needs_expert';
}

type VerdictInfo = {
  criteria: string[];
  reason: string | null;
  /** 리포트의 '추가 확인'과 같은 목록·같은 순서. 건수가 리포트와 어긋나지 않게 한다. */
  checks: string[];
  facilities: string[];
  /** 리포트 예상 견적의 합계 한 줄. 견적이 없거나 어려움 판정이면 null. */
  estimate: string | null;
};

function won(amount: number) {
  return amount >= 10000 && amount % 10000 === 0
    ? `${(amount / 10000).toLocaleString('ko-KR')}만원` : `${amount.toLocaleString('ko-KR')}원`;
}

/** 리포트의 '예상 합계'와 같은 값. 별도 견적 항목이 있으면 리포트처럼 소계임을 밝힌다. */
export function estimateLine(report: Pick<SessionReportResponse, 'estimate'>, verdict: unknown): string | null {
  const estimate = report.estimate;
  const total = estimate?.total_range;
  if (!estimate || verdict === 'DENY' || !total || !(total.max > 0)) return null;
  const partial = (estimate.items ?? []).some((item) => item.amount_min == null);
  const range = total.max > total.min ? `${won(total.min)}~${won(total.max)}` : won(total.min);
  return `예상 견적 ${range}${partial ? ' (별도 견적 항목 제외)' : ''}`;
}

const RULE: Record<JudgmentDecision, string> = {
  possible: 'ALLOW', conditional: 'WARN', not_possible: 'DENY', needs_expert: 'HOLD'
};

function readable(lines: unknown): string[] {
  return Array.isArray(lines)
    ? lines.flatMap((line) => typeof line === 'string' && line.trim() ? [line.trim()] : [])
    : [];
}

/** 선택 지문이 같아도 다른 시점·다른 판정의 근거를 붙이지 않는다. */
function verdictInfo(
  report: SessionReportResponse, sessionId: string, revision: number, decision: JudgmentDecision
): VerdictInfo | null {
  const result = report.rule_eval_result;
  const time = report.evaluated_at && Date.parse(report.evaluated_at);
  // 리포트 화면 sameVerdictSnapshot과 같은 ms 오차. 두 값이 없으면 보강하지 않는다.
  if (report.session_id !== sessionId || typeof time !== 'number' || !Number.isFinite(time) ||
      Math.abs(time - revision) > 2 || !isPlainObject(result) || result.verdict !== RULE[decision]) return null;

  // 카탈로그 순서이지 판정에 영향을 준 정도가 아니다. 첫 조항을 단일 사유로 추정하지 않는다.
  const criteria = Array.isArray(result.legal_basis)
    ? readable(result.legal_basis.map((entry) => isPlainObject(entry) ? entry.summary : null))
    : [];
  const facilities = Array.isArray(result.required_facilities)
    ? readable(result.required_facilities.map((entry) => isPlainObject(entry) ? entry.label : null))
    : [];
  return {
    criteria: [...new Set([...readable(result.reasons), ...criteria])],
    reason: typeof result.user_message === 'string' && result.user_message.includes('확인되지 않아')
      ? result.user_message : null,
    checks: [...new Set(readable(result.additional_checks))],
    facilities: [...new Set(facilities)],
    estimate: estimateLine(report, result.verdict)
  };
}

function BeforeWork({ checks, loading }: { checks: string[]; loading: boolean }) {
  // 리포트의 목록을 받는 동안에는 자리만 잡아 둔다. 카드에 실린 일부 목록을 먼저 보여 주면
  // 잠시 뒤 건수와 순서가 바뀌어 리포트와 다른 내용처럼 보인다.
  if (loading) return (
    <div className="verdict-checks" aria-busy="true">
      <Text fw={600} size="md">시공 전에 확인할 일</Text>
      <Text size="sm" c="var(--jippin-brand-copy)" role="status">확인할 일을 정리하고 있어요.</Text>
    </div>
  );
  if (!checks.length) return null;
  return (
    <div className="verdict-checks">
      <Text fw={600} size="md">시공 전에 확인할 일 {checks.length}건</Text>
      <ol>
        {checks.slice(0, 3).map((check) => <li key={check}>{check}</li>)}
      </ol>
      {checks.length > 3 && (
        <details>
          <summary>확인할 일 {checks.length - 3}개 더 보기</summary>
          <ol start={4}>
            {checks.slice(3).map((check) => <li key={check}>{check}</li>)}
          </ol>
        </details>
      )}
    </div>
  );
}

export function JudgmentSummaryCard({
  payload
}: {
  payload: JudgmentSummaryPayload;
}) {
  const key = JSON.stringify([payload.session_id, payload.asset_id, payload.selection_key, payload.decision]);
  return <Judgment key={key} payload={payload} />;
}

function Judgment({ payload }: { payload: JudgmentSummaryPayload }) {
  const decision = normalizeDecision(payload.decision);
  const style = DECISION_STYLES[decision];
  const router = useRouter();
  const titleId = useId();
  const [showConsult, setShowConsult] = useState(false);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const past = useContext(PastTurn);
  const [reopen, setReopen] = useState(false);
  const folded = past && !reopen && (!showConsult || !!receipt);
  const originalAddress =
    typeof payload.prefill_address === 'string' ? payload.prefill_address : undefined;
  // 도면 교체 감지 — 이 결과가 유래한 asset(서버 스탬프)과 현재 선택 asset(컨텍스트
  // 브로드캐스트, #floorplan-cards-broadcast)이 다르면 '이전 도면 기준 결과'다. 이때
  // 상담 CTA 를 막아, A 도면의 결론에 B 도면이 자동 첨부되어 나가는 상담 인입을
  // 차단한다(#judgment-asset-stamp). 둘 중 하나라도 모르면(구 카드/브로드캐스트 부재)
  // 종전 동작 유지. 브로드캐스트는 같은 탭의 교체만 보므로, **다른 탭**의 교체는 CTA
  // 클릭 시점의 신선한 재검증(staleOverride)이 잡는다(#judgment-cta-revalidate).
  const actions = useChatActions();
  const currentAssetId = actions?.selectedFloorplanAssetId;
  const [staleOverride, setStaleOverride] = useState(false);
  const [checkingConsult, setCheckingConsult] = useState(false);
  // 레거시(스탬프 없는) 카드가 게이트를 통과한 시점의 현재 선택 도면 — 폼의 서버측
  // stale 재검증 지문으로 쓴다(#legacy-judgment-freshness).
  const [legacyExpectedAssetId, setLegacyExpectedAssetId] = useState<
    string | undefined
  >(undefined);
  const staleFloorplan =
    staleOverride ||
    Boolean(payload.session_id && actions?.sessionId && payload.session_id !== actions.sessionId) ||
    (typeof payload.asset_id === 'string' &&
      currentAssetId !== undefined &&
      currentAssetId !== payload.asset_id);

  // 재선택 감지(#judgment-selection-stamp) — 같은 도면에서 벽/창호를 다시 골라 제출하면
  // 서버가 옛 verdict 를 지우지만, 이 카드는 도면 스탬프만으로는 현재처럼 보인다. 선택
  // 지문이 스탬프된 카드는 마운트 시 한 번 세션의 현재 선택과 대조해 다르면 '이전 선택
  // 기준'으로 표시하고 CTA 를 막는다(클릭 시점에도 다시 대조). 스탬프 없는 구 카드는
  // 종전 동작. 조회 실패는 통과(best-effort).
  const sessionIdForKey =
    actions?.sessionId ??
    (typeof payload.session_id === 'string' ? payload.session_id : undefined);
  const stampedSelectionKey =
    typeof payload.selection_key === 'string' ? payload.selection_key : undefined;
  const [staleSelection, setStaleSelection] = useState(false);
  const [verified, setVerified] = useState<{
    targets: PlanTarget[];
    info: VerdictInfo | null;
  } | null>(null);
  // 리포트 보강을 시도해 끝냈는지(성공·실패 모두). 끝나기 전에는 확인할 일의 자리만 잡는다.
  const [settled, setSettled] = useState(false);
  const snapshot = actions?.session;
  const prefillAddress = leadAddressOf(snapshot && snapshot.id === sessionIdForKey ? snapshot.address : undefined)
    ?? originalAddress;
  const snapshotKey = snapshot && selectionKeyOf(snapshot.judgment_schema, snapshot.verdict_revision);
  const selectionChanged = stampedSelectionKey !== undefined && snapshotKey !== undefined &&
    snapshotKey !== stampedSelectionKey;
  const preview = actions?.simulateUploads;
  useEffect(() => {
    if (folded || preview || staleFloorplan || !sessionIdForKey || stampedSelectionKey === undefined) return;
    let ignore = false;
    void (async () => {
      try {
        const row = await getSession(sessionIdForKey);
        if (ignore) return;
        if ((row.id && row.id !== sessionIdForKey) ||
            (payload.asset_id && row.selected_floorplan_asset_id !== undefined &&
              row.selected_floorplan_asset_id !== payload.asset_id) ||
            row.floorplan_needs_refresh) {
          setStaleOverride(true);
          return;
        }
        if (selectionKeyOf(row.judgment_schema, row.verdict_revision) !== stampedSelectionKey) {
          setStaleSelection(true);
          return;
        }
        const revision = row.verdict_revision;
        if (!payload.rule_backed || !payload.asset_id || !row.has_report || row.id !== sessionIdForKey ||
            row.selected_floorplan_asset_id !== payload.asset_id || selectionChanged ||
            typeof revision !== 'number' || !Number.isFinite(revision)) return;
        const targets = selectedTargetsOf(row.judgment_schema, row.selected_region_evidence);
        if (!targets.length) return;
        setVerified({ targets, info: null });
        const report = await getSessionReport(sessionIdForKey);
        if (ignore) return;
        const info = verdictInfo(report, sessionIdForKey, revision, decision);
        if (info) setVerified({ targets, info });
      } catch {
        /* 부가 정보 조회 실패 시 카드 원문을 유지한다. 클릭 시 최신 선택을 다시 확인한다. */
      } finally {
        if (!ignore) setSettled(true);
      }
    })();
    return () => {
      ignore = true;
    };
  }, [decision, folded, payload.asset_id, payload.rule_backed, preview, selectionChanged,
    sessionIdForKey, staleFloorplan, stampedSelectionKey]);
  const stale = staleFloorplan || staleSelection || selectionChanged;
  // 호스트가 가진 세션이 이 카드와 같은 선택·같은 도면이면 검토한 곳을 첫 화면부터 보여 준다.
  // 카드가 뜬 뒤 세션을 다시 읽어 오는 동안 위치가 비어 보이던 것을 막는다.
  const known = useMemo(() => !snapshot || snapshot.id !== sessionIdForKey || !payload.rule_backed ||
    stampedSelectionKey === undefined || snapshotKey !== stampedSelectionKey || snapshot.floorplan_needs_refresh ||
    !payload.asset_id || snapshot.selected_floorplan_asset_id !== payload.asset_id
    ? [] : selectedTargetsOf(snapshot.judgment_schema, snapshot.selected_region_evidence),
  [snapshot, sessionIdForKey, payload.rule_backed, payload.asset_id, stampedSelectionKey, snapshotKey]);
  const current = stale ? null : verified ?? (known.length ? { targets: known, info: null } : null);
  const criteria = current?.info?.criteria ?? [];
  // 리포트를 읽었으면 리포트의 '추가 확인'을 그대로 쓴다(같은 건수·같은 순서). 카드에 실려 온
  // 목록(payload.risks)은 리포트를 읽지 못했을 때만 쓴다 — 둘을 합치면 리포트보다 많아진다.
  const checks = current?.info ? current.info.checks : [...new Set(readable(payload.risks))];
  const facilities = current?.info?.facilities ?? [];
  const awaitingChecks = !stale && !settled && !current?.info && !folded && !preview &&
    payload.rule_backed === true && !!payload.asset_id && !!sessionIdForKey && stampedSelectionKey !== undefined;
  const reason = decision === 'conditional' &&
    payload.summary === '공사 전 필요한 조치와 예상 견적을 리포트에서 확인해 주세요.'
    ? current?.info?.reason ?? payload.summary : payload.summary;

  // 리포트 진입(2026-09 감사, 1차 액션) — 판정이 영속돼 리포트가 준비됐을 때만 띄운다.
  // 호스트 브로드캐스트(has_report)가 정본, 없으면 payload.rule_backed 로 폴백. 도면·선택이
  // 바뀐 옛 카드에서는 상담과 같은 이유로 막는다(현재 리포트는 새 결론이라 카드와 어긋남).
  const reportReady = actions?.hasReport ?? payload.rule_backed === true;
  // 레거시(스탬프 없는) 카드는 도면 교체를 스스로 감지하지 못한다 — 상담 경로가 클릭 시점에
  // 세션의 교체 이력(floorplan_replaced)으로 차단하듯, 리포트 링크는 호스트가 브로드캐스트한
  // 교체 이력(#legacy-judgment-freshness)이 '없음'으로 확인될 때만 띄운다(마운트 시 조회를
  // 늘리지 않기 위해 브로드캐스트를 쓴다). 스탬프 카드는 위 stale 검사가 담당.
  const legacyCard =
    typeof payload.asset_id !== 'string' && stampedSelectionKey === undefined;
  const legacyFresh = !legacyCard || actions?.floorplanReplaced === false;
  const reportHref =
    reportReady && !stale && legacyFresh && sessionIdForKey
      ? `/sessions/${sessionIdForKey}/report`
      : null;

  // 리포트 링크 클릭 시점 재검증 — 마운트 후 다른 탭에서 벽을 다시 고르거나 도면을 바꿔
  // 새 판정이 생기면 이 카드는 그대로인데 링크는 새 리포트를 연다. 상담과 같은 규칙으로
  // 세션을 새로 읽어 스탬프(선택 지문·도면)와 대조하고, 어긋나면 이동 대신 '이전 기준'
  // 표시로 바꾼다. 조회 실패는 이동을 막지 않는다(best-effort).
  const [checkingReport, setCheckingReport] = useState(false);
  async function handleReportClick(e: React.MouseEvent<HTMLAnchorElement>) {
    if (!reportHref || !sessionIdForKey) return;
    e.preventDefault();
    setCheckingReport(true);
    try {
      const row = await getSession(sessionIdForKey);
      if (
        stampedSelectionKey !== undefined &&
        selectionKeyOf(row.judgment_schema, row.verdict_revision) !== stampedSelectionKey
      ) {
        setStaleSelection(true);
        return;
      }
      if (typeof payload.asset_id === 'string') {
        const live = row.selected_floorplan_asset_id;
        if (row.floorplan_needs_refresh || (live !== undefined && live !== payload.asset_id)) {
          setStaleOverride(true);
          return;
        }
      } else if (row.floorplan_replaced === true) {
        setStaleOverride(true);
        return;
      }
    } catch {
      /* 조회 실패 — 이동 진행(서버 리포트가 정본) */
    } finally {
      setCheckingReport(false);
    }
    router.push(reportHref);
  }

  // CTA 클릭 시점 재검증 — 서버의 현재 세션을 새로 읽어 이 결과가 아직 유효한지
  // 확인한다. 확인 실패(네트워크)나 응답 필드 부재는 상담을 막지 않는다(전환 크리티컬
  // CTA, best-effort 가드 — 확실한 stale 증거가 있을 때만 차단).
  async function handleConsultClick() {
    const sid =
      actions?.sessionId ??
      (typeof payload.session_id === 'string' ? payload.session_id : undefined);
    if (sid) {
      setCheckingConsult(true);
      try {
        const row = await getSession(sid);
        // 선택 지문 대조 — 재선택으로 무효화된 결과면 폼을 열지 않는다.
        if (
          stampedSelectionKey !== undefined &&
          selectionKeyOf(row.judgment_schema, row.verdict_revision) !== stampedSelectionKey
        ) {
          setStaleSelection(true);
          return;
        }
        if (typeof payload.asset_id === 'string') {
          // 스탬프 카드 — 현재 선택 도면과 대조(#judgment-cta-revalidate).
          const live = row.selected_floorplan_asset_id;
          if (row.floorplan_needs_refresh || (live !== undefined && live !== payload.asset_id)) {
            setStaleOverride(true);
            return;
          }
        } else {
          // 레거시(스탬프 없는) 결과 카드 — 세션에 도면 교체 이력이 있으면 이 카드는
          // 그 이전 결론일 수 있어 보수적으로 차단한다(#legacy-judgment-freshness).
          // 교체 이력은 새 도면의 분석·판정이 **완료돼도 되돌아가지 않는 단조 신호**라,
          // has_report/분석 키처럼 재검토 뒤 옛 카드가 다시 통과하는 구멍이 없다.
          // 도면 없이 발행되는 LLM-only 예비 결과(분석 키 부재가 정상)도 교체 이력이
          // 없으면 종전대로 상담을 연다. 필드 부재(구 API·테스트)는 통과(best-effort).
          if (row.floorplan_replaced === true) {
            setStaleOverride(true);
            return;
          }
          // 통과한 레거시 카드도 클릭 시점의 현재 도면을 지문으로 폼에 실어, 폼 작성
          // 중 교체를 서버가 409(LEAD_FLOORPLAN_STALE)로 잡게 한다 — 스탬프 카드와
          // 같은 마감. 도면 없는 세션(LLM-only)은 실을 지문이 없어 종전 동작.
          const live = row.selected_floorplan_asset_id;
          if (typeof live === 'string') {
            setLegacyExpectedAssetId(live);
          }
        }
      } catch {
        /* 확인 실패 — 진행(브로드캐스트/서버측 세션 상태가 최종 방어선) */
      } finally {
        setCheckingConsult(false);
      }
    }
    setShowConsult(true);
  }

  if (folded) {
    return (
      <div className="chat-complete">
        <span>{receipt ? '상담을 신청했어요' : stale ? '이전 사전검토' : '사전검토 결과'}</span>
        <button type="button" className="chat-inline-link" onClick={() => setReopen(true)}>
          {receipt ? '접수 내용 보기' : '결과 보기'}
        </button>
      </div>
    );
  }
  return (
    <CardShell accent={stale ? 'neutral' : style.accent} labelledBy={titleId}>
      <div className="a2ui-verdict" role="status" style={stale ? undefined : style.verdictVars}>
        <span className="a2ui-verdict__icon">{style.icon}</span>
        <div>
          <Text size="sm" fw={600}>
            {staleFloorplan
              ? '이전에 올렸던 도면 기준'
              : stale
                ? '이전에 고른 벽·창호 기준'
                : payload.rule_backed
                  ? '사전검토 결과 · 법령 기준'
                  : '자동 분석만 거친 예비 결과예요.'}
          </Text>
          <Title order={2} id={titleId}>{style.label}</Title>
        </div>
      </div>
      <div className="verdict-content">
        {current && (
          <ol className="verdict-targets" aria-label="검토한 곳">
            {current.targets.map(({ label, number, detail }) => (
              <li key={number} className="plan-target">
                <span className="plan-number">{number}</span>
                {/* 이름은 한 덩어리로 둔다 — 좁은 화면에서 '창호'가 한 글자씩 꺾였다. */}
                <span className="verdict-targets__name">{label}</span>
                {detail && <small>{detail}</small>}
              </li>
            ))}
          </ol>
        )}

        <div>
          <Text>{reason}</Text>
          {criteria.length > 0 && (
            <details>
              <summary>검토 기준 {criteria.length}개 보기</summary>
              <ul>
                {criteria.map((criterion) => <li key={criterion}>{criterion}</li>)}
              </ul>
            </details>
          )}
        </div>
        {!stale && <BeforeWork checks={checks} loading={awaitingChecks} />}
        {!stale && facilities.length > 0 && (
          <Text size="sm" className="verdict-facilities">
            <strong>필요 시설</strong> <span>{facilities.join(' · ')}</span>
          </Text>
        )}
        {!stale && reportHref && current?.info?.estimate && (
          // 금액은 리포트의 합계 그대로다. 항목과 전제는 리포트에 있다.
          <Text size="sm" className="verdict-estimate">
            {current.info.estimate} · 참고용이에요.{' '}
            <Link href={reportHref} onClick={(e) => void handleReportClick(e)}>리포트에서 항목 보기</Link>
          </Text>
        )}

        {stale ? (
          <Text size="sm" c="var(--jippin-brand-copy)">
            {staleFloorplan
              ? '새 도면 검토 후 상담을 신청해 주세요.'
              : '바뀐 선택으로 다시 검토한 뒤 상담을 신청해 주세요.'}
          </Text>
        ) : (
          <div className="verdict-actions">
            {receipt && <ConsultationReceipt receipt={receipt} />}
            {reportHref && (!showConsult || receipt) && (
              <Button
                component={Link}
                href={reportHref}
                data-inline-report
                onClick={(e: React.MouseEvent<HTMLAnchorElement>) => void handleReportClick(e)}
                loading={checkingReport}
                h={48}
                size="md"
                color="jippin"
                rightSection={<IconArrowRight size={16} aria-hidden />}
              >
                자세한 리포트 보기
              </Button>
            )}
            {!receipt && (showConsult ? (
              <Stack gap="xs">
                <Text fw={600}>어디로 연락드릴까요?</Text>
                <QuickPrecheckConsultForm
                  prefillAddress={prefillAddress}
                  fromSession={sessionIdForKey}
                  expectedFloorplanAssetId={
                    typeof payload.asset_id === 'string'
                      ? payload.asset_id
                      : legacyExpectedAssetId
                  }
                  expectedSelectionKey={stampedSelectionKey}
                  ctaId="precheck_report"
                  context={current ? { targets: current.targets, verdict: style.label } : undefined}
                  onSubmitted={(result) => {
                    setReceipt(result);
                    void actions?.refreshSession?.();
                  }}
                />
              </Stack>
            ) : (
              <Button
                h={48}
                size="md"
                variant="outline"
                color="jippin"
                leftSection={<IconHeadset size={18} aria-hidden />}
                onClick={() => void handleConsultClick()}
                loading={checkingConsult}
              >
                전문가에게 물어보기
              </Button>
            ))}
          </div>
        )}
        {past && (!showConsult || receipt) && (
          <button type="button" className="chat-inline-link" data-flush onClick={() => setReopen(false)}>접기</button>
        )}
        <Text className="a2ui-legal">{LEGAL_NOTICE_TEXT}</Text>
      </div>
    </CardShell>
  );
}
