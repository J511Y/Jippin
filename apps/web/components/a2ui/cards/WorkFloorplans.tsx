'use client';

import { Alert, Button, Group, Loader, Modal, Stack, Text } from '@mantine/core';
import { IconAlertCircle, IconZoomIn, IconZoomOut } from '@tabler/icons-react';
import { useEffect, useState } from 'react';
import { useChatActions } from '@/components/agent/chat-actions';
import { PlanAddressLookup } from '@/components/agent/PlanAddressLookup';
import { UnitDetails } from '@/components/agent/UnitDetails';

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
  disabled: boolean;
  selecting: boolean;
  onConfirm: (token: string) => Promise<void>;
  onCheckAttachment: () => Promise<'attached' | 'empty' | 'changed'>;
  onMissing?: (revision: string | null) => void;
};

/** 서버가 제공한 미리보기끼리 비교한다. 실제 도면은 사용자가 구조를 확인한 뒤에만 연결한다. */
export function WorkFloorplans({ sessionId, revision, disabled, selecting, onConfirm, onCheckAttachment, onMissing }: Props) {
  const actions = useChatActions();
  const [changeUnit, setChangeUnit] = useState(false);
  const session = actions?.session;
  const address = session?.address;
  const location = address ? [
    address.apartment_name,
    address.building_dong?.replace(/동$/, '') && address.building_dong.replace(/동$/, '') + '동',
    address.unit_ho ? address.unit_ho.replace(/호$/, '') + '호'
      : address.building_identity?.unit_line ? address.building_identity.unit_line + '라인' : null
  ].filter(Boolean).join(' ') : null;
  const locked = !actions || disabled;
  const unitRevision = revision.startsWith('unit:') ? revision.slice(5) : session?.work_detail_revision;
  const needsUnit = revision.startsWith('unit:') ||
    (revision !== 'needs_address' && session?.work_can_search === false && !!unitRevision);
  const needsAddress = revision === 'needs_address' ||
    (session?.work_can_search === false && !unitRevision);
  const lookup = (
    <PlanAddressLookup disabled={locked} onPick={(text, choice) => {
      void actions?.sendMessage(text, undefined, choice);
    }} />
  );
  const [attempt, setAttempt] = useState(0);
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<{
    status: SearchStatus;
    candidates: WorkSearchResult['candidates'];
  } | null>(null);
  const [index, setIndex] = useState<number | null>(null);
  const [zoom, setZoom] = useState(false);
  const [imageState, setImageState] = useState<'loading' | 'ready' | 'error'>('loading');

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
    <UnitDetails key={unitRevision || revision} revision={unitRevision || revision} disabled={locked}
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
  const addressRow = (
    <Group gap="xs" justify="space-between" wrap="nowrap">
      <Text fw={600} style={{ minWidth: 0, overflowWrap: 'anywhere' }}>{location || '입력한 주소'}</Text>
      <Button variant="subtle" size="sm" px="xs" mih={44} style={{ flexShrink: 0 }}
        disabled={locked} onClick={() => {
          setChangeUnit(true);
          onMissing?.(null);
        }}>동·호수 수정</Button>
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
            <Button variant={canRetry ? 'subtle' : 'filled'} mih={44} disabled={locked}
              onClick={() => void actions?.sendMessage('전문가 확인을 받고 싶어요.')}>
              전문가 상담
            </Button>
          </Group>
        )}
      </Stack>
    );
  }

  const current = index === null ? undefined : candidates[index];
  const label = (i: number) => `준공도면 ${i + 1}`;
  async function confirm() {
    if (!current || imageState !== 'ready' || disabled) return;
    try {
      await onConfirm(current.token);
    } catch (error) {
      setIndex(null);
      // 선택 요청은 쓰기 동작이므로 응답을 놓쳐도 자동 재전송하지 않는다.
      setResult({ status: isStaleFloorplan(error) ? 'expired' : 'failed', candidates: [] });
    }
  }

  return (
    <Stack gap="xs">
      {addressRow}
      <Text role="status">준공도면 {candidates.length}장을 찾았어요.</Text>
      <div className="chat-plan__previews">
        {candidates.map((item, i) => (
          <button
            key={i}
            type="button"
            className="a2ui-sample"
            aria-haspopup="dialog"
            disabled={disabled}
            onClick={() => {
              setZoom(false);
              setImageState('loading');
              setIndex(i);
            }}
          >
            <span className="a2ui-sample__frame">
              {/* eslint-disable-next-line @next/next/no-img-element -- 세션 전용 인라인 JPEG */}
              <img
                className="a2ui-sample__img"
                style={{ objectFit: 'contain' }}
                src={`data:image/jpeg;base64,${item.preview_base64}`}
                alt=""
              />
              <span className="a2ui-sample__zoom" aria-hidden><IconZoomIn size={14} /></span>
            </span>
            <Text component="span" size="sm" fw={600}>
              {candidates.length === 1 ? '도면 크게 보기' : label(i) + ' 비교하기'}
            </Text>
          </button>
        ))}
      </div>
      <Modal
        opened={!!current}
        onClose={() => { if (!selecting) setIndex(null); }}
        title={index === null ? '' : label(index)}
        size="xl"
        classNames={{ title: 'chat-plan-dialog__title', body: 'chat-plan-dialog__body' }}
        centered
        transitionProps={{ duration: 0, exitDuration: 0 }}
        closeButtonProps={{ 'aria-label': '닫기', disabled: selecting, size: 44 }}
      >
        {current && index !== null && (
          <Stack gap="sm">
            <Text style={{ wordBreak: 'keep-all' }}>
              현관·방·발코니 배치와 좌우 방향이 같을 때만 선택하세요.
            </Text>
            {imageState === 'error' ? (
              <Alert color="danger" icon={<IconAlertCircle size={18} aria-hidden />}>
                미리보기를 열지 못했어요. 잠시 후 다시 확인해 주세요.
              </Alert>
            ) : (
              <>
                <div
                  style={{ overflow: 'auto', maxHeight: '44dvh' }}
                  tabIndex={zoom ? 0 : undefined}
                  role="region"
                  aria-label="평면도 미리보기"
                >
                  {/* eslint-disable-next-line @next/next/no-img-element -- 원격 이미지 최적화·캐시를 사용하지 않는다 */}
                  <img
                    style={{ display: 'block', width: zoom ? '200%' : '100%', maxWidth: 'none', maxHeight: zoom ? undefined : '44dvh', objectFit: 'contain' }}
                    src={`data:image/jpeg;base64,${current.preview_base64}`}
                    alt={`${label(index)} 미리보기`}
                    onLoad={() => setImageState('ready')}
                    onError={() => setImageState('error')}
                  />
                </div>
                <Button
                  size="sm"
                  mih={44}
                  variant="subtle"
                  leftSection={zoom ? <IconZoomOut size={18} /> : <IconZoomIn size={18} />}
                  onClick={() => setZoom(!zoom)}
                >
                  {zoom ? '한눈에 보기' : '확대해서 보기'}
                </Button>
              </>
            )}
            <div className="chat-plan-dialog__actions">
              <Button
                color="jippin"
                size="md"
                mih={44}
                disabled={disabled || imageState !== 'ready'}
                onClick={confirm}
              >
                {selecting ? '도면을 연결하고 있어요' : '같은 구조예요. 분석하기'}
              </Button>
              <Button variant="light" size="md" mih={44} disabled={selecting} onClick={() => setIndex(null)}>
                돌아가기
              </Button>
            </div>
          </Stack>
        )}
      </Modal>
    </Stack>
  );
}
