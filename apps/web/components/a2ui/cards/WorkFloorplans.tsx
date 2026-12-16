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

type SearchStatus = WorkSearchResult['status'] | 'stale' | 'expired' | 'failed';
const guidance = {
  no_match: '이 동·라인에 맞는 준공도면이 없어요. 평면도를 직접 올려 주세요.',
  not_indexed: '이 동·라인은 아직 도면 등록이 끝나지 않았어요.',
  preparing: '준공도면을 준비 중이에요. 준비되면 여기에 표시돼요.',
  unverified: '도면 확인이 더 필요해요. 잠시 후 다시 시도해 주세요.',
  unavailable: '준공도면 조회가 원활하지 않아요.',
  disabled: '지금은 준공도면을 조회할 수 없어요.',
  expired: '미리보기가 만료됐어요. 다시 찾아 주세요.',
  failed: '첨부 여부를 확인하지 못했어요. 대화를 다시 열어 주세요.'
} as const;

type Props = {
  sessionId: string;
  revision: string;
  disabled: boolean;
  selecting: boolean;
  onConfirm: (token: string) => Promise<void>;
  onMissing?: (revision: string | null) => void;
};

/** 서버가 제공한 미리보기끼리 비교한다. 실제 도면은 사용자가 구조를 확인한 뒤에만 연결한다. */
export function WorkFloorplans({ sessionId, revision, disabled, selecting, onConfirm, onMissing }: Props) {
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
        setResult(row);
        onMissing?.(row.status === 'no_match' ? revision : null);
        if (row.status === 'preparing' && polls++ < 8) timer = window.setTimeout(load, 15_000);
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
  const correction = (
    <Button variant="subtle" mih={44} disabled={disabled} onClick={() => {
      setChangeUnit(true);
      onMissing?.(null);
    }}>동·호수 수정</Button>
  );
  if (status === 'needs_address' || status === 'stale') {
    return session?.work_detail_revision ? correctUnit : lookup;
  }
  if (status !== 'found') {
    const error = status === 'failed' || status === 'unavailable';
    return (
      <Stack gap="xs">
        {location && <Text fw={600}>{location}</Text>}
        {error ? (
          <Alert role="alert" color="danger" icon={<IconAlertCircle size={18} aria-hidden />}>
            {guidance[status]}
          </Alert>
        ) : (
          <Text role="status" c="var(--jippin-brand-ink)">{guidance[status]}</Text>
        )}
        <Group gap="xs">
          {status !== 'no_match' && (
            <Button size="sm" variant="light" mih={44} disabled={disabled} onClick={() => {
              setResult(null);
              setAttempt((a) => a + 1);
            }}>{status === 'preparing' ? '준비 상태 확인' : '다시 찾기'}</Button>
          )}
          {correction}
          {status !== 'no_match' && status !== 'preparing' && (
            <Button variant="subtle" mih={44} disabled={locked}
              onClick={() => void actions?.sendMessage('전문가 확인을 받고 싶어요.')}>
              전문가 상담
            </Button>
          )}
        </Group>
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
      <Text role="status">
        {location && <strong>{location} · </strong>}준공도면 {candidates.length}장을 찾았어요.
      </Text>
      <div className="chat-plan__previews">
        {candidates.map((item, i) => (
          <button
            key={i}
            type="button"
            className="a2ui-sample"
            aria-label={`${label(i)} 비교하기`}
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
            <Text component="span" size="sm" fw={600}>{label(i)}</Text>
          </button>
        ))}
      </div>
      <Group gap="xs">{correction}</Group>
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
