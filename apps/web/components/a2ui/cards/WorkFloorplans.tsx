'use client';

import { Alert, Button, Group, Loader, Modal, Stack, Text, TextInput, UnstyledButton } from '@mantine/core';
import { IconAlertCircle, IconZoomIn, IconZoomOut } from '@tabler/icons-react';
import { useEffect, useState } from 'react';
import { useChatActions } from '@/components/agent/chat-actions';
import { searchAddress, type AddressItem } from '@/lib/leads/api';

import {
  isStaleFloorplan,
  searchWorkFloorplans,
  type WorkSearchResult
} from '@/lib/sessions/work-floorplans';

type SearchStatus = WorkSearchResult['status'] | 'stale' | 'expired' | 'failed';
const guidance = {
  no_match: '이 주소로 바로 보여 드릴 평면도를 찾지 못했어요. 다른 주소로 찾아보거나 직접 올려 주세요.',
  not_indexed: '이 주소는 아직 검색할 수 있는 평면도가 등록되지 않았어요. 가지고 계신 평면도가 있으면 직접 올려 주세요.',
  unverified: '지금 바로 보여 드릴 수 있는 평면도가 없어요. 나중에 다시 찾거나 가지고 계신 평면도를 올려 주세요.',
  needs_address: '같은 이름의 단지가 있을 수 있어요. 주소를 찾아 선택하거나 채팅에 도로명주소를 알려 주세요.',
  unavailable: '지금은 평면도를 불러오기 어려워요. 잠시 후 다시 찾거나 직접 올려 주세요.',
  stale: '주소가 바뀌었거나 이전 검색이 만료됐어요. 주소를 다시 찾아 주세요.',
  expired: '이 도면을 지금 사용할 수 없어요. 다시 찾거나 직접 올려 주세요.',
  failed: '평면도 선택을 확인하지 못했어요. 대화를 새로 열어 첨부 여부를 확인해 주세요.'
} as const;

type Props = {
  sessionId: string;
  revision: string;
  disabled: boolean;
  selecting: boolean;
  onConfirm: (token: string) => Promise<void>;
};

function AddressLookup({ disabled }: { disabled: boolean }) {
  const actions = useChatActions();
  const [keyword, setKeyword] = useState('');
  const [items, setItems] = useState<AddressItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState('');
  const locked = !actions || disabled || loading;
  async function lookup() {
    const query = keyword.trim();
    if (locked || query.length < 2) return;
    setLoading(true);
    setItems([]);
    setNotice('');
    try {
      const result = await searchAddress(query);
      const valid = result.items.filter((item) => item.road_addr_part1?.trim());
      setItems(valid.slice(0, 5));
      if (!valid.length) setNotice('검색 결과가 없어요. 지역과 아파트 이름을 함께 적어 주세요.');
      else if (result.total_count > 5) setNotice('처음 5곳을 보여 드려요. 동네 이름을 더하면 결과를 좁힐 수 있어요.');
    } catch {
      setNotice('지금은 주소 검색이 어려워요. 채팅에 주소를 직접 적어 주세요.');
    } finally {
      setLoading(false);
    }
  }
  return (
    <Stack gap="xs">
      <form onSubmit={(event) => { event.preventDefault(); void lookup(); }}>
        <Group wrap="nowrap" align="flex-end" gap="xs">
          <TextInput
            label="지역과 아파트 이름"
            placeholder="예) 송파구 파크리오"
            autoComplete="off"
            value={keyword}
            size="md"
            style={{ flex: 1, minWidth: 0 }}
            styles={{ input: { minHeight: 44 } }}
            disabled={locked}
            onChange={(event) => {
              setKeyword(event.currentTarget.value);
              setItems([]);
              setNotice('');
            }}
          />
          <Button type="submit" variant="light" mih={44} loading={loading}
            disabled={locked || keyword.trim().length < 2}>주소 찾기</Button>
        </Group>
      </form>
      {notice && <Text size="sm" role="status">{notice}</Text>}
      {items.map((item, i) => (
        <UnstyledButton key={i} type="button" className="a2ui-option" mih={44}
          disabled={locked}
          onClick={() => {
            const road = item.road_addr_part1.trim();
            const name = item.bd_nm?.trim();
            const label = name ? ` (${name})` : '';
            void actions?.sendMessage(`이 주소로 평면도를 찾아 주세요. ${road}${label}`, undefined, {
              road_address: road,
              ...(name ? { apartment_name: name } : {})
            });
          }}>
          <span>{item.road_addr_part1}{item.bd_nm ? ` (${item.bd_nm})` : ''}</span>
        </UnstyledButton>
      ))}
    </Stack>
  );
}

/** 서버가 제공한 미리보기끼리 비교한다. 실제 도면은 사용자가 구조를 확인한 뒤에만 연결한다. */
export function WorkFloorplans({ sessionId, revision, disabled, selecting, onConfirm }: Props) {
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
    return (
      <Stack gap="xs">
      <Alert
        role={error ? 'alert' : 'status'}
        color={error ? 'danger' : 'info'}
        icon={<IconAlertCircle size={18} aria-hidden />}
      >
        {status === 'needs_address' && revision !== 'needs_address'
          ? '이 주소와 일치하는 평면도를 확인하지 못했어요. 다른 주소를 찾거나 직접 올려 주세요.'
          : guidance[status]}
        {retry && (
          <Button
            mt="xs"
            size="sm"
            variant="light"
            color="jippin"
            mih={44}
            fullWidth
            disabled={disabled}
            onClick={() => {
              setResult(null);
              setAttempt((a) => a + 1);
            }}
          >
            다시 찾기
          </Button>
        )}
      </Alert>
      {['needs_address', 'no_match', 'not_indexed', 'unverified', 'stale'].includes(status) && <AddressLookup disabled={disabled} />}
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
      <Text size="sm" role="status">
        평면도 {candidates.length}개를 찾았어요. 눌러서 우리 집과 비교해 보세요.
      </Text>
      <div className="a2ui-samples__grid" style={candidates.length === 1 ? { gridTemplateColumns: '1fr', maxWidth: 320 } : undefined}>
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
            <span className="a2ui-sample__frame" style={{ width: '100%' }}>
              {/* eslint-disable-next-line @next/next/no-img-element -- 세션 전용 인라인 JPEG */}
              <img
                className="a2ui-sample__img"
                style={{ objectFit: 'contain' }}
                src={`data:image/jpeg;base64,${item.preview_base64}`}
                alt=""
              />
              <span className="a2ui-sample__zoom" aria-hidden><IconZoomIn size={14} /></span>
            </span>
            <Text component="span" size="xs">{label(i)}</Text>
          </button>
        ))}
      </div>
      <Text size="xs" c="var(--jippin-brand-copy)">
        우리 집과 다르거나 잘 모르겠다면 아래에서 직접 올려 주세요.
      </Text>
      <Modal
        opened={!!current}
        onClose={() => { if (!selecting) setIndex(null); }}
        title={index === null ? '' : label(index)}
        size="lg"
        centered
        closeButtonProps={{ 'aria-label': '닫기', disabled: selecting, size: 44 }}
      >
        {current && index !== null && (
          <Stack gap="sm">
            <Text style={{ wordBreak: 'keep-all' }}>
              {current.kind === 'layout' && 'AI가 벽과 문, 창을 다시 그린 참고도예요. 실제와 다른 부분이 있으면 선택하지 마세요. '}
              현관과 방, 발코니 위치가 우리 집과 같은가요? 좌우 방향도 확인해 주세요.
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
          </Stack>
        )}
      </Modal>
    </Stack>
  );
}
