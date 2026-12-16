'use client';

import { Alert, Button, Group, Loader, Modal, Stack, Text } from '@mantine/core';
import { IconAlertCircle, IconZoomIn, IconZoomOut } from '@tabler/icons-react';
import { useEffect, useState } from 'react';
import { useChatActions } from '@/components/agent/chat-actions';
import { PlanAddressLookup } from '@/components/agent/PlanAddressLookup';

import {
  isStaleFloorplan,
  searchWorkFloorplans,
  type WorkSearchResult
} from '@/lib/sessions/work-floorplans';

type SearchStatus = WorkSearchResult['status'] | 'stale' | 'expired' | 'failed';
const guidance = {
  no_match: '일치하는 평면도가 없어요. 다른 주소로 찾거나 직접 올려 주세요.',
  not_indexed: '등록된 평면도가 없어요. 직접 올려 주세요.',
  unverified: '아직 준비된 평면도가 없어요. 직접 올리거나 나중에 다시 찾아보세요.',
  needs_address: '지역과 아파트 이름만 적어 주세요. 동·호수는 필요 없어요.',
  unavailable: '평면도를 불러오지 못했어요. 다시 찾거나 직접 올려 주세요.',
  stale: '주소를 다시 선택해 주세요.',
  expired: '도면이 만료됐어요. 다시 찾거나 직접 올려 주세요.',
  failed: '선택을 확인하지 못했어요. 대화를 다시 열어 첨부 여부를 확인해 주세요.'
} as const;

type Props = {
  sessionId: string;
  revision: string;
  disabled: boolean;
  selecting: boolean;
  onConfirm: (token: string) => Promise<void>;
};

/** 서버가 제공한 미리보기끼리 비교한다. 실제 도면은 사용자가 구조를 확인한 뒤에만 연결한다. */
export function WorkFloorplans({ sessionId, revision, disabled, selecting, onConfirm }: Props) {
  const actions = useChatActions();
  const [changeAddress, setChangeAddress] = useState(false);
  const lookup = (
    <PlanAddressLookup disabled={!actions || disabled} onPick={(text, choice) => {
      void actions?.sendMessage(text, undefined, choice);
    }} />
  );
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{
    status: SearchStatus;
    candidates: WorkSearchResult['candidates'];
  } | null>(revision === 'needs_address' ? { status: 'needs_address', candidates: [] } : null);
  const [index, setIndex] = useState<number | null>(null);
  const [zoom, setZoom] = useState(false);
  const [imageState, setImageState] = useState<'loading' | 'ready' | 'error'>('loading');

  useEffect(() => {
    if (revision === 'needs_address') return;
    const controller = new AbortController();
    const { signal } = controller;
    // StrictMode의 가짜 마운트에서 같은 주소로 중복 호출하지 않는다.
    const timer = window.setTimeout(async () => {
      try {
        const row = await searchWorkFloorplans(sessionId, revision, signal);
        if (!signal.aborted) setResult(row);
      } catch (error) {
        if (!signal.aborted) {
          setResult({ status: isStaleFloorplan(error) ? 'stale' : 'unavailable', candidates: [] });
        }
      }
    }, 0);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [sessionId, revision, attempt]);

  if (!result) {
    return (
      <Group gap="xs" role="status" wrap="nowrap">
        <Loader size="xs" />
        <Text size="sm">입력한 주소로 평면도를 찾고 있어요.</Text>
      </Group>
    );
  }
  const { status, candidates } = result;
  if (status === 'disabled') return null;
  if (status !== 'found') {
    const retry = status === 'unavailable' || status === 'expired' || status === 'unverified';
    const error = status === 'failed' || status === 'unavailable';
    const message = status === 'needs_address' && revision !== 'needs_address'
      ? guidance.no_match
      : guidance[status];
    return (
      <Stack gap="sm">
        {error ? (
          <Alert role="alert" color="danger" icon={<IconAlertCircle size={18} aria-hidden />}>
            {message}
          </Alert>
        ) : (
          <Text role="status" c="var(--jippin-brand-copy)">{message}</Text>
        )}
        {retry && (
          <Button
            size="sm"
            variant="light"
            color="jippin"
            mih={44}
            style={{ alignSelf: 'flex-start' }}
            disabled={disabled}
            onClick={() => {
              setResult(null);
              setAttempt((a) => a + 1);
            }}
          >
            다시 찾기
          </Button>
        )}
        {['needs_address', 'no_match', 'not_indexed', 'unverified', 'stale'].includes(status) && lookup}
      </Stack>
    );
  }

  const current = index === null ? undefined : candidates[index];
  const label = (i: number) =>
    `평면도 ${i + 1} · ${candidates[i]?.kind === 'layout' ? 'AI 참고도' : candidates[i]?.kind === 'as_built' ? '준공 당시' : '공사 전'}`;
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
        평면도 {candidates.length}개를 찾았어요. 우리 집과 비교해 보세요.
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
      <Group gap="xs">
        <Button
          variant="subtle"
          mih={44}
          disabled={disabled}
          aria-expanded={changeAddress}
          onClick={() => setChangeAddress((open) => !open)}
        >
          {changeAddress ? '주소 찾기 닫기' : '다른 주소로 찾기'}
        </Button>
      </Group>
      {changeAddress && lookup}
      <Modal
        opened={!!current}
        onClose={() => { if (!selecting) setIndex(null); }}
        title={index === null ? '' : label(index)}
        size="xl"
        classNames={{ title: 'chat-plan-dialog__title', body: 'chat-plan-dialog__body' }}
        centered
        closeButtonProps={{ 'aria-label': '닫기', disabled: selecting, size: 44 }}
      >
        {current && index !== null && (
          <Stack gap="sm">
            <Text style={{ wordBreak: 'keep-all' }}>
              {current.kind === 'layout' && 'AI가 다시 그린 참고도예요. '}
              현관·방·발코니 위치와 좌우 방향을 확인하세요. 다르거나 확실하지 않으면 선택하지 마세요.
            </Text>
            {imageState === 'error' ? (
              <Alert color="danger" icon={<IconAlertCircle size={18} aria-hidden />}>
                미리보기를 열지 못했어요. 다른 평면도를 확인하거나 직접 올려 주세요.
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
