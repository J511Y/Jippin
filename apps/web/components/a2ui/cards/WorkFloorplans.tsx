'use client';

import { Button, Stack, Text, Title } from '@mantine/core';
import { useEffect, useState } from 'react';
import { useChatActions } from '@/components/agent/chat-actions';
import { PlanAddressLookup } from '@/components/agent/PlanAddressLookup';
import { UnitDetails } from '@/components/agent/UnitDetails';
import { isAxiosError } from 'axios';
import { PlanSearchProgress } from './PlanSearchProgress';
import { WorkPlanChoices } from './WorkPlanChoices';

import {
  isStaleFloorplan,
  searchWorkFloorplans,
  type WorkSearchResult
} from '@/lib/sessions/work-floorplans';

type SearchStatus = WorkSearchResult['status'] | 'stale' | 'expired' | 'failed' | 'offline' | 'slow' | 'interrupted';
const guidance = {
  not_indexed: '도면 등록 여부를 확인하지 못했어요. 입력하신 주소는 그대로 있으니 다시 찾아 주세요.',
  unverified: '이 도면은 자동으로 분석하기 어려워요. 전문가가 도면을 직접 보고 알려 드려요.',
  unavailable: '지금 준공도면 조회가 늦어지고 있어요. 잠시 뒤 다시 찾거나 평면도를 직접 올려 주세요.',
  disabled: '지금은 준공도면 조회를 이용할 수 없어요. 입력한 주소로 전문가에게 물어보세요.',
  interrupted: '준공도면을 확인하지 못했어요. 주소는 그대로 있으니 다시 찾아 주세요.',
  expired: '도면 미리보기는 일정 시간이 지나면 닫혀요. 다시 불러오면 이어서 볼 수 있어요.',
  failed: '연결이 잠깐 끊겨 첨부가 끝났는지 확인하지 못했어요. 고른 도면은 그대로 있어요.',
  offline: '인터넷 연결이 끊겼어요. 지금까지 한 내용은 그대로 있으니 연결되면 이어서 확인해 주세요.'
} as const;

// 먼저 준비된 도면은 빨리 보여 주고, 2분 뒤부터는 사용자 요청에만 다시 확인한다.
const pollSeconds = [5, 10, 15, 15, 15, 15, 15, 15, 15] as const;

type Props = {
  sessionId: string;
  revision: string;
  addressOptions?: { road_address: string; apartment_name?: string; buildings?: string }[];
  disabled: boolean;
  selecting: boolean;
  onConfirm: (token: string) => Promise<void>;
  onCheckAttachment: () => Promise<'attached' | 'empty' | 'changed'>;
  onUpload?: () => void;
};

/** 서버가 제공한 미리보기끼리 비교한다. 실제 도면은 사용자가 구조를 확인한 뒤에만 연결한다. */
/** 올릴 도면이 없는 고객이 상담으로 가는 말. 조회 실패 화면과 올리기 화면이 같이 쓴다. */
export const NO_PLAN_HELP_MESSAGE = '직접 올릴 평면도가 없어요. 도면 없이 상담하는 방법을 알려 주세요.';

export function WorkFloorplans({ sessionId, revision, addressOptions, disabled, selecting, onConfirm, onCheckAttachment, onUpload }: Props) {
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
  const [delayed, setDelayed] = useState(false);
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<{
    status: SearchStatus;
    delay_reason?: WorkSearchResult['delay_reason'];
    retry_after_seconds?: number | null;
    typical_wait_seconds?: number | null;
    wait_sample_count?: number | null;
    pendingChoice?: number;
    candidates: WorkSearchResult['candidates'];
  } | null>(null);

  useEffect(() => {
    if (needsAddress || needsUnit || changeUnit) return;
    const controller = new AbortController();
    const { signal } = controller;
    let polls = 0;
    // 첫 두 재조회(5초 + 10초) 뒤에는 준비 중이더라도 고객이 직접 올릴 수 있다.
    const delay = window.setTimeout(() => setDelayed(true), (pollSeconds[0] + pollSeconds[1]) * 1000);
    async function load() {
      try {
        const row = await searchWorkFloorplans(sessionId, revision, signal);
        if (signal.aborted) return;
        if (row.status !== 'preparing') window.clearTimeout(delay);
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
        window.clearTimeout(delay);
        const timedOut = isAxiosError(error) && (error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT');
        setResult({
          status: isStaleFloorplan(error) ? 'stale' : timedOut ? 'slow' : 'interrupted',
          candidates: []
        });
      }
    }
    let timer = window.setTimeout(load, 0);
    return () => { window.clearTimeout(delay); window.clearTimeout(timer); controller.abort(); };
  }, [sessionId, revision, attempt, needsAddress, needsUnit, changeUnit]);

  function resumeLookup() {
    setDelayed(false);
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
    <Stack className="chat-plan__lookup" gap="xs">
      <Title order={2}>동·호수를 다시 확인해 주세요</Title>
      {correctUnit}
      <button type="button" className="chat-inline-link" disabled={locked} onClick={resumeLookup}>
        검색으로 돌아가기
      </button>
    </Stack>
  );
  const register = session?.register_state;
  const dong = address?.building_dong?.replace(/동$/, '');
  const line = address?.building_identity?.unit_line || address?.unit_ho?.replace(/호$/, '').slice(-2);
  const target = [dong && dong + '동', line && line + '라인'].filter(Boolean).join(' ') || '우리 집';

  if (!result || result.status === 'preparing') {
    return (
      <PlanSearchProgress
        target={target}
        typicalWait={result?.typical_wait_seconds}
        sampleCount={result?.wait_sample_count}
        noDong={address?.building_identity?.dong_absent === true}
        unitKnown={Boolean(address?.unit_ho)}
        register={register}
        delayed={delayed}
        locked={locked}
        onUpload={onUpload}
        onWait={() => setDelayed(false)}
      />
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
  }
  function requestHelp() {
    void actions?.sendMessage('전문가 확인을 받고 싶어요.');
  }
  function retrySearch() {
    setDelayed(false);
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
      setResult((row) => row && ({ ...row, status: 'offline' }));
    } finally {
      setChecking(false);
    }
  }
  if (status === 'failed' || status === 'offline') {
    return (
      <Stack gap="md" className="chat-plan__lookup" data-plan-result>
        <Title order={2}>첨부 상태를 확인해 주세요</Title>
        {result.pendingChoice ? <Text fw={600}>선택한 도면 {result.pendingChoice}</Text> : null}
        <Text role="alert">{guidance[status]}</Text>
        <Button disabled={locked || checking} loading={checking} size="md" mih={48} onClick={verifyAttachment}>
          {status === 'offline' ? '다시 확인' : '첨부 상태 다시 확인'}
        </Button>
      </Stack>
    );
  }
  if (status !== 'found') {
    const missing = status === 'no_match';
    const delayedSearch = status === 'slow' || status === 'unavailable';
    const ask = status === 'disabled' || status === 'unverified';
    const cause = result.delay_reason && ({
      rate_limited: result.retry_after_seconds != null ? `조회 횟수가 많아요. ${result.retry_after_seconds}초 뒤 다시 찾거나 지금 도면을 올려 주세요.` : guidance.unavailable,
      timeout: '도면 조회 응답이 늦어요. 다시 찾거나 직접 올려 주세요.',
      connector_offline: '도면 저장소 연결이 끊겼어요. 잠시 뒤 다시 찾거나 직접 올려 주세요.',
      connector_busy: '도면 저장소에 요청이 밀렸어요. 잠시 뒤 다시 찾거나 직접 올려 주세요.',
      preparing: guidance.unavailable
    })[result.delay_reason];
    // 결과를 제목에서 먼저 말하고, 다음에 할 일을 본문에 둔다. 제목이 '올릴까요?'로 시작하면
    // 조회가 끝났는지, 도면이 없다는 것인지 알 수 없다.
    const message = missing
      ? '갖고 계신 평면도 사진을 올리면 바로 이어서 검토할 수 있어요.'
      : delayedSearch
        ? cause || guidance.unavailable
        : guidance[status];
    const heading = missing ? target + ' 준공도면은 아직 등록돼 있지 않아요' : ask ? '전문가에게 물어볼까요?'
      : delayedSearch ? '다시 찾거나 직접 올려 주세요'
        : status === 'expired' ? '미리보기를 다시 열어 주세요' : '준공도면을 다시 찾아 주세요';
    return (
      <Stack className="chat-plan__lookup" gap="md" data-plan-result>
        <Title order={2}>{heading}</Title>
        <Text role={missing ? 'status' : 'alert'}>{message}</Text>
        <div className="chat-plan__answers">
          {missing && onUpload ? (
            <Button size="md" mih={48} disabled={locked} onClick={onUpload}>평면도 올리기</Button>
          ) : ask ? (
            <Button size="md" mih={48} disabled={locked} onClick={requestHelp}>전문가에게 물어보기</Button>
          ) : (
            <Button size="md" mih={48} disabled={locked} onClick={retrySearch}>
              {status === 'expired' ? '도면 다시 불러오기' : '다시 찾기'}
            </Button>
          )}
          {delayedSearch && onUpload && (
            <Button variant="outline" size="md" mih={48} disabled={locked} onClick={onUpload}>평면도 올리기</Button>
          )}
          {missing && (
            <Button variant="outline" size="md" mih={48} disabled={locked} onClick={editUnit}>동·호수 다시 확인</Button>
          )}
        </div>
        {missing ? (
          // 도면이 없어서 주소로 찾은 고객이다. 올리기 화면까지 들어가야 보이던 길을 여기서도 연다.
          <button type="button" className="chat-inline-link" data-flush disabled={locked}
            onClick={() => void actions?.sendMessage(NO_PLAN_HELP_MESSAGE)}>
            평면도가 없어요 — 전문가에게 물어보기
          </button>
        ) : (
          <button type="button" className="chat-inline-link" data-flush disabled={locked} onClick={editUnit}>동·호수 수정</button>
        )}
      </Stack>
    );
  }

  return (
    <>
    <span hidden data-plan-result />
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
          setResult(isStaleFloorplan(error)
            ? { status: 'expired', candidates: [] }
            : { status: 'failed', candidates, pendingChoice: candidates.findIndex((c) => c.token === token) + 1 });
        }
      }}
    />
    </>
  );
}
