'use client';

/**
 * A2UI `ConsultationHandoff` 카드 — 사전검토 상담 전환 인입 (CMP-DIRECT).
 *
 * 사전검토가 리포트까지 가지 못하고 실패/보류(HOLD_OR_HANDOFF)했을 때 백엔드가 방출한다.
 * 도면 확보 실패·분석 실패·저신뢰·판단값 수집 실패·자동 판단 불가 등 여러 실패 지점이
 * 모두 set_completion_decision('HOLD_OR_HANDOFF') 으로 모여, 그 시점에 이 카드가 뜬다.
 *
 * 안내 문구(reason) + **상담 신청 폼을 그대로 인라인 렌더**해 전문가 상담으로 이어 준다.
 * 사전검토에서 확정한 주소(prefill_address)는 상담 내용에 맥락으로 미리 담는다.
 *
 * payload: { reason?: string; prefill_address?: string; from_session?: string }
 */

import { Stack, Text } from '@mantine/core';
import { IconHeadset } from '@tabler/icons-react';
import { useId, useState } from 'react';

import { useChatActions } from '@/components/agent/chat-actions';
import { ConsultationReceipt, type Receipt } from '@/components/leads/ConsultationReceipt';
import { QuickPrecheckConsultForm } from '@/components/leads/QuickPrecheckConsultForm';
import { selectedTargetsOf } from '@/lib/sessions/plan-selection';

import { CardHeader, CardShell } from './CardShell';
import { selectionKeyOf } from './JudgmentSummaryCard';

export type ConsultationHandoffPayload = {
  reason?: string;
  prefill_address?: string;
  from_session?: string;
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function isConsultationHandoffPayload(
  payload: unknown
): payload is ConsultationHandoffPayload {
  return isPlainObject(payload);
}

export function ConsultationHandoffCard({
  payload
}: {
  payload: ConsultationHandoffPayload;
}) {
  const titleId = useId();
  const actions = useChatActions();
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [editing, setEditing] = useState(false);
  // 뒤늦게 세션 조회가 도착해도 작성 중인 입력은 유지한다.
  const prior = actions?.hasConsultation && actions.sessionId === payload.from_session && !editing;

  const reason =
    typeof payload.reason === 'string' && payload.reason.trim().length > 0
      ? payload.reason.trim()
      : null;
  const address =
    typeof payload.prefill_address === 'string' ? payload.prefill_address : undefined;

  const linked = typeof payload.from_session === 'string' ? payload.from_session : undefined;
  const row = linked && actions?.session?.id === linked ? actions.session : undefined;
  // 세션을 열어 둔 채 주소를 바꾼 경우에는 이전 주소를 새 도면과 함께 접수하지 않는다.
  // 현재 주소 표기는 leads.session_address_display와 같은 우선순위다.
  const home = row?.address;
  const currentAddress = home
    ? home.road_address?.trim() || home.jibun_address?.trim() ||
      [home.apartment_name, home.building_dong, home.unit_ho].map((part) => part?.trim()).filter(Boolean).join(' ')
    : undefined;
  const asset = row?.selected_floorplan_asset_id ?? undefined;
  const targets = asset ? selectedTargetsOf(row?.judgment_schema) : [];
  const again = (
    <button type="button" className="chat-inline-link" onClick={() => {
      setEditing(true);
      setReceipt(null);
    }}>
      다른 내용으로 상담 신청하기
    </button>
  );
  return (
    <CardShell accent="primary" labelledBy={titleId}>
      {receipt ? (
        <div>
          <ConsultationReceipt receipt={receipt} titleId={titleId} />
          {again}
        </div>
      ) : (
        <>
          <CardHeader
            icon={<IconHeadset size={17} aria-hidden />}
            title={prior ? '이 대화에서 상담을 신청한 기록이 있어요' : '전문가에게 물어보기'}
            titleId={titleId}
          />
          {prior ? (
            <Stack gap="xs" align="flex-start">
              <Text size="sm">같은 내용이라면 다시 신청하지 않으셔도 돼요.</Text>
              {again}
            </Stack>
          ) : (
            <Stack gap="sm" onChange={() => setEditing(true)}>
              {reason && !['신청 내용을 확인해 주세요.', '도면과 함께 전문가에게 물어볼 수 있어요.'].includes(reason)
                && <Text size="sm">{reason}</Text>}
              <QuickPrecheckConsultForm
                prefillAddress={currentAddress ?? address}
                fromSession={linked}
                expectedFloorplanAssetId={asset}
                expectedSelectionKey={asset
                  ? selectionKeyOf(row?.judgment_schema, row?.verdict_revision)
                  : undefined}
                context={{ targets }}
                ctaId="precheck_handoff"
                onSubmitted={(result) => {
                  setReceipt(result);
                  void actions?.refreshSession?.();
                }}
              />
            </Stack>
          )}
        </>
      )}
    </CardShell>
  );
}
