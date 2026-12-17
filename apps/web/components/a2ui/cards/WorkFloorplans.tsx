'use client';

import { Button, Group, Loader, Stack, Text } from '@mantine/core';
import { useEffect, useState } from 'react';
import { useChatActions } from '@/components/agent/chat-actions';
import { PlanAddressLookup } from '@/components/agent/PlanAddressLookup';
import { UnitDetails } from '@/components/agent/UnitDetails';
import { WorkPlanChoices } from './WorkPlanChoices';

import {
  isStaleFloorplan,
  searchWorkFloorplans,
  type WorkSearchResult
} from '@/lib/sessions/work-floorplans';

type SearchStatus = WorkSearchResult['status'] | 'stale' | 'expired' | 'failed' | 'offline' | 'slow';
const guidance = {
  no_match: '이 동·라인에 맞는 준공도면이 없어요.',
  not_indexed: '도면 등록 여부를 확인하지 못했어요.',
  preparing: '준공도면을 준비하고 있어요.',
  slow: '도면 준비가 늦어지고 있어요.',
  unverified: '이 도면은 전문가 확인이 필요해요.',
  unavailable: '준공도면 조회가 원활하지 않아요.',
  disabled: '지금은 준공도면을 조회할 수 없어요.',
  expired: '미리보기가 만료됐어요.',
  failed: '도면이 첨부됐는지 알 수 없어요.',
  offline: '첨부 상태를 확인하지 못했어요. 연결을 확인해 주세요.'
} as const;

// 먼저 준비된 도면은 빨리 보여 주고, 2분 뒤부터는 사용자 요청에만 다시 확인한다.
const pollSeconds = [5, 10, 15, 15, 15, 15, 15, 15, 15] as const;

type Props = {
  sessionId: string;
  revision: string;
  addressOptions?: { road_address: string; apartment_name?: string }[];
  disabled: boolean;
  selecting: boolean;
  onConfirm: (token: string) => Promise<void>;
  onCheckAttachment: () => Promise<'attached' | 'empty' | 'changed'>;
  onMissing?: (revision: string | null) => void;
};

/** 서버가 제공한 미리보기끼리 비교한다. 실제 도면은 사용자가 구조를 확인한 뒤에만 연결한다. */
export function WorkFloorplans({ sessionId, revision, addressOptions, disabled, selecting, onConfirm, onCheckAttachment, onMissing }: Props) {
  const actions = useChatActions();
  const [changeUnit, setChangeUnit] = useState(false);
  const session = actions?.session;
  const address = session?.address;
  const location = address ? [
    address.apartment_name,
    address.building_dong?.replace(/동$/, '') ? address.building_dong.replace(/동$/, '') + '동'
      : address.building_identity?.dong_absent ? '동 구분 없음' : null,
    address.unit_ho ? address.unit_ho.replace(/호$/, '') + '호'
      : address.building_identity?.unit_line ? address.building_identity.unit_line + '라인' : null
  ].filter(Boolean).join(' ') : null;
  const locked = !actions || disabled || selecting;
  // The card can arrive before the refreshed address. Key the form and sign its
  // submission with the same snapshot that supplied its initial field values.
  const unitRevision = session?.work_detail_revision ||
    (revision.startsWith('unit:') ? revision.slice(5) : null);
  const needsUnit = revision.startsWith('unit:') ||
    (revision !== 'needs_address' && session?.work_can_search === false && !!unitRevision);
  const needsAddress = revision === 'needs_address' ||
    (session?.work_can_search === false && !unitRevision);
  const lookup = (
    <PlanAddressLookup initialOptions={addressOptions} disabled={locked} onPick={(text, choice) => {
      void actions?.sendMessage(text, undefined, choice);
    }} />
  );
  const [attempt, setAttempt] = useState(0);
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<{
    status: SearchStatus;
    candidates: WorkSearchResult['candidates'];
  } | null>(null);

  useEffect(() => {
    if (needsAddress || needsUnit || changeUnit) return;
    const controller = new AbortController();
    const { signal } = controller;
    let polls = 0;
    async function load() {
      try {
        const row = await searchWorkFloorplans(sessionId, revision, signal);
        if (signal.aborted) return;
        onMissing?.(row.status === 'no_match' ? revision : null);
        if (row.status === 'preparing') {
          const interval = pollSeconds[polls++];
          if (interval === undefined) {
            setResult({ status: 'slow', candidates: [] });
            return;
          }
          timer = window.setTimeout(load, interval * 1000);
        }
        setResult(row);
      } catch (error) {
        if (signal.aborted) return;
        onMissing?.(null);
        setResult({ status: isStaleFloorplan(error) ? 'stale' : 'unavailable', candidates: [] });
      }
    }
    let timer = window.setTimeout(load, 0);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [sessionId, revision, attempt, needsAddress, needsUnit, changeUnit, onMissing]);

  function resumeLookup() {
    setResult(null);
    setChangeUnit(false);
  }
  const correctUnit = (
    <UnitDetails key={session?.work_detail_revision || revision} revision={unitRevision || revision} disabled={locked}
      onUnchanged={changeUnit ? resumeLookup : undefined} />
  );
  if (needsAddress) return lookup;
  if (needsUnit) return correctUnit;
  if (changeUnit) return (
    <Stack gap="xs">
      {correctUnit}
      <Group>
        <Button variant="light" size="sm" mih={44} disabled={locked}
          onClick={resumeLookup}>검색으로 돌아가기</Button>
      </Group>
    </Stack>
  );
  if (!result) {
    return (
      <Group gap="xs" role="status" wrap="nowrap">
        <Loader size="xs" />
        <Text>같은 동·라인의 준공도면을 찾고 있어요.</Text>
      </Group>
    );
  }
  const { status, candidates } = result;
  if (status === 'stale' || status === 'needs_address') {
    // 같은 동·호수를 다시 보내도 해결되지 않는 주소 충돌과 만료된 서명을 구분한다.
    return status === 'needs_address' && session?.work_detail_revision && !session.work_can_search
      ? correctUnit : lookup;
  }
  function editUnit() {
    setChangeUnit(true);
    onMissing?.(null);
  }
  function requestHelp() {
    void actions?.sendMessage('전문가 확인을 받고 싶어요.');
  }
  const changeAddress = (
    <Button variant="subtle" size="sm" px="xs" mih={44} style={{ flexShrink: 0 }}
      disabled={locked} onClick={editUnit}>동·호수 수정</Button>
  );
  const addressRow = (
    <Group gap="xs" justify="space-between" wrap="nowrap">
      <Text fw={600} style={{ minWidth: 0, overflowWrap: 'anywhere' }}>{location || '입력한 주소'}</Text>
      {changeAddress}
    </Group>
  );
  function retrySearch() {
    setResult(null);
    setAttempt((a) => a + 1);
  }
  async function verifyAttachment() {
    if (checking || locked) return;
    setChecking(true);
    try {
      // 응답만 유실될 수 있다. 저장 여부를 읽기 전에 선택 요청을 되풀이하지 않는다.
      const state = await onCheckAttachment();
      if (state === 'empty') retrySearch();
      if (state === 'changed') setResult({ status: 'stale', candidates: [] });
    } catch {
      setResult({ status: 'offline', candidates: [] });
    } finally {
      setChecking(false);
    }
  }
  if (status === 'failed' || status === 'offline') {
    return (
      <Stack gap="xs" align="flex-start">
        <Text role="alert">{guidance[status]}</Text>
        <Button disabled={locked} loading={checking} mih={44} onClick={verifyAttachment}>
          첨부 상태 확인
        </Button>
      </Stack>
    );
  }
  if (status !== 'found') {
    const waiting = status === 'preparing';
    const canRetry = status === 'unavailable' || status === 'expired' ||
      status === 'slow' || status === 'not_indexed';
    return (
      <Stack gap="xs">
        {addressRow}
        <Group gap="xs" role={status === 'unavailable' ? 'alert' : 'status'} wrap="nowrap">
          {waiting && <Loader size="xs" aria-hidden />}
          <Text c="var(--jippin-brand-ink)">{guidance[status]}</Text>
        </Group>
        {!waiting && status !== 'no_match' && (
          <Group gap="xs">
            {canRetry && (
              <Button variant="light" mih={44} disabled={locked} onClick={retrySearch}>
                {status === 'slow' ? '준비 상태 확인' : '다시 찾기'}
              </Button>
            )}
            <Button variant={canRetry ? 'subtle' : 'filled'} mih={44} disabled={locked} onClick={requestHelp}>
              전문가 상담
            </Button>
          </Group>
        )}
      </Stack>
    );
  }

  return (
    <WorkPlanChoices
      candidates={candidates}
      location={location || address?.road_address || address?.jibun_address || '입력한 주소'}
      locked={locked}
      selecting={selecting}
      onEdit={editUnit}
      onHelp={requestHelp}
      onRetry={retrySearch}
      onConfirm={async (token) => {
        try {
          await onConfirm(token);
        } catch (error) {
          // 저장됐을 수도 있으므로 첨부를 자동으로 반복하지 않는다.
          setResult({ status: isStaleFloorplan(error) ? 'expired' : 'failed', candidates: [] });
        }
      }}
    />
  );
}
