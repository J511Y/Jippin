'use client';

import { ActionIcon, Button, Group, Modal, Stack, Text, Title } from '@mantine/core';
import { IconCheck, IconChevronLeft, IconChevronRight, IconPhotoOff, IconZoomIn, IconZoomOut } from '@tabler/icons-react';
import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';

import type { WorkSearchResult } from '@/lib/sessions/work-floorplans';

type Props = {
  candidates: WorkSearchResult['candidates'];
  location: string;
  locked: boolean;
  selecting: boolean;
  onEdit: () => void;
  onHelp: () => void;
  onRetry: () => void;
  onConfirm: (token: string) => Promise<void>;
};

const label = (index: number) => '도면 ' + (index + 1);
const source = (image: string) => 'data:image/jpeg;base64,' + image;

/** 확대는 선택을 바꾸지 않는다. 카드에서 확인한 도면만 명시적으로 첨부한다. */
export function WorkPlanChoices({
  candidates, location, locked, selecting, onEdit, onHelp, onRetry, onConfirm
}: Props) {
  const compare = candidates.length > 1;
  const [selected, setSelected] = useState<number | null>(compare ? null : 0);
  const [preview, setPreview] = useState<number | null>(null);
  const [zoom, setZoom] = useState(false);
  const [help, setHelp] = useState(false);
  const [notice, setNotice] = useState('');
  const [images, setImages] = useState<Record<number, 'ready' | 'failed'>>({});
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  const edit = useRef<HTMLButtonElement>(null);
  const wasHelping = useRef(false);
  const note = useId();
  const title = useId();
  const previewItem = preview === null ? undefined : candidates[preview];

  useLayoutEffect(() => {
    if (help) edit.current?.focus();
    else if (wasHelping.current) buttons.current[selected ?? 0]?.focus();
    wasHelping.current = help;
  }, [help, selected]);

  function choose(i: number) {
    setSelected(i);
    setNotice('');
  }

  function move(event: KeyboardEvent, i: number) {
    const count = candidates.length;
    let next: number;
    switch (event.key) {
      case 'ArrowLeft': case 'ArrowUp': next = (i + count - 1) % count; break;
      case 'ArrowRight': case 'ArrowDown': next = (i + 1) % count; break;
      case 'Home': next = 0; break;
      case 'End': next = count - 1; break;
      default: return;
    }
    event.preventDefault();
    choose(next);
    buttons.current[next]?.focus();
  }

  function show(i: number) {
    setPreview(i);
    setZoom(false);
  }

  function confirm() {
    if (locked) return;
    if (selected === null) {
      setNotice('우리 집과 같은 도면을 하나 골라 주세요.');
      buttons.current[0]?.focus();
      return;
    }
    const item = candidates[selected];
    if (!item || images[selected] !== 'ready') {
      setNotice('도면이 보이면 구조를 확인하고 다시 눌러 주세요.');
      buttons.current[selected]?.focus();
      return;
    }
    void onConfirm(item.token);
  }

  if (help) {
    return (
      <Stack className="chat-plan__decision" gap="sm">
        <Text size="sm" c="var(--jippin-brand-copy)">{location}</Text>
        <Title order={2}>주소와 세대 정보를 다시 확인해 주세요</Title>
        <Text>도면을 첨부하지 않았어요. 주소가 맞다면 전문가와 확인할 수 있어요.</Text>
        <Group gap="xs">
          <Button ref={edit} size="md" mih={48} disabled={locked} onClick={onEdit}>동·호수 수정</Button>
          <Button size="md" mih={48} variant="outline" disabled={locked} onClick={onHelp}>전문가 상담</Button>
          <button className="chat-inline-link" type="button" disabled={locked}
            onClick={() => { setNotice(''); setHelp(false); }}>도면 다시 보기</button>
        </Group>
      </Stack>
    );
  }

  function drawing(index: number) {
    const item = candidates[index];
    if (!item) return null;
    const metadata = [item.exclusive_area_m2 && '전용 ' + item.exclusive_area_m2 + '㎡', item.size_type].filter(Boolean).join(' · ');
    const checked = selected === index;
    const failed = images[index] === 'failed';
    const image = (
      <span className="chat-plan__picture" aria-hidden>
        {failed ? <IconPhotoOff size={24} /> : (
          /* eslint-disable-next-line @next/next/no-img-element -- 세션에만 제공된 인라인 미리보기 */
          <img alt="" src={source(item.preview_base64)}
            onLoad={() => setImages((old) => ({ ...old, [index]: 'ready' }))}
            onError={() => setImages((old) => ({ ...old, [index]: 'failed' }))} />
        )}
      </span>
    );
    if (!compare) {
      return (
        <button className="chat-plan__single" type="button" aria-haspopup="dialog"
          ref={(el) => { buttons.current[index] = el; }} aria-label="도면 크게 보기"
          disabled={locked} onClick={() => show(index)}>
          {image}
          {metadata && <span className="chat-plan__caption">{metadata}</span>}
          <span className="chat-plan__enlarge"><IconZoomIn size={19} aria-hidden />크게 보기</span>
        </button>
      );
    }
    return (
      <div className="chat-plan__choice" key={index}>
        <button type="button" role="radio" aria-checked={checked} aria-label={label(index)}
          ref={(el) => { buttons.current[index] = el; }} tabIndex={(selected ?? 0) === index ? 0 : -1}
          disabled={locked} onClick={() => choose(index)} onKeyDown={(event) => move(event, index)}>
          {image}
          <span className="chat-plan__caption">
            <span aria-hidden>{checked && <IconCheck size={16} stroke={3} />}</span>
            {label(index)}{metadata && ' · ' + metadata}
          </span>
        </button>
        <button type="button" className="chat-plan__enlarge" aria-haspopup="dialog"
          aria-label={label(index) + ' 크게 보기'} disabled={locked} onClick={() => show(index)}>
          <IconZoomIn size={20} aria-hidden />
        </button>
      </div>
    );
  }

  const broken = selected !== null && images[selected] === 'failed';
  const primary = !compare ? '같아요, 이 도면으로 분석' : selected === null ? '선택한 도면으로 분석'
    : label(selected) + (selected === 2 ? '으로 분석' : '로 분석');
  const actions = (
    <>
      {broken ? (
        <Text c="danger.7" role="alert" size="sm">미리보기를 열지 못해 도면을 첨부하지 않았어요. 다시 불러와 주세요.</Text>
      ) : notice && <Text c="danger.7" role="alert" id={note} size="sm">{notice}</Text>}
      <div className="chat-plan__answers">
        <Button size="md" mih={48} disabled={locked} aria-describedby={notice && !broken ? note : undefined}
          onClick={broken ? onRetry : confirm}>
          {broken ? '도면 다시 불러오기' : selecting ? '도면을 연결하고 있어요' : primary}
        </Button>
        {compare ? (
          <button type="button" className="chat-inline-link" disabled={locked} onClick={() => setHelp(true)}>
            {candidates.length === 2 ? '둘 다 우리 집과 달라요' : '우리 집과 같은 도면이 없어요'}
          </button>
        ) : (
          <Button variant="outline" size="md" mih={48} disabled={locked}
            onClick={() => setHelp(true)}>우리 집과 달라요</Button>
        )}
      </div>
    </>
  );

  return (
    <div className="chat-plan__decision">
      {compare ? (
        <Stack gap="md">
          <div>
            <Title order={2} id={title}>우리 집과 같은 도면을 골라 주세요</Title>
            <Text role="status" c="var(--jippin-brand-copy)" size="sm">
              {location} · 준공도면 {candidates.length}장을 찾았어요.
            </Text>
          </div>
          <div className="chat-plan__choices" role="radiogroup" aria-labelledby={title}>
            {candidates.map((_, i) => drawing(i))}
          </div>
          {actions}
        </Stack>
      ) : (
        <div className="chat-plan__match">
          <div className="chat-plan__identity">
            <Text size="xs" c="var(--jippin-brand-copy)" className="chat-plan__home">{location}</Text>
            <Title order={2}>이 도면이 우리 집과 같은가요?</Title>
          </div>
          {drawing(0)}
          <div className="chat-plan__checks">
            <ul>
              <li>현관에서 본 거실 방향</li>
              <li>방 개수와 발코니 위치</li>
              <li>좌우가 뒤집혀 있지 않은지</li>
            </ul>
            {actions}
          </div>
        </div>
      )}

      <Modal opened={!!previewItem} onClose={() => setPreview(null)} size="xl" centered
        title={preview === null ? '' : '준공' + label(preview) + (compare ? ' / ' + candidates.length : '')}
        classNames={{ title: 'chat-plan-dialog__title', body: 'chat-plan-dialog__body' }}
        transitionProps={{ duration: 0, exitDuration: 0 }} closeButtonProps={{ 'aria-label': '닫기', size: 44 }}>
        {preview !== null && previewItem && (
          <Stack gap="xs">
            {images[preview] === 'failed' ? (
              <Text role="alert">미리보기를 열지 못했어요. 닫고 도면을 다시 불러와 주세요.</Text>
            ) : (
              <div key={preview} className="chat-plan__viewer" tabIndex={zoom ? 0 : undefined}
                role="region" aria-label="평면도 미리보기">
                {/* eslint-disable-next-line @next/next/no-img-element -- 확대창에서도 세션 전용 이미지만 사용 */}
                <img alt={'준공' + label(preview) + ' 미리보기'} src={source(previewItem.preview_base64)}
                  data-zoom={zoom || undefined} onError={() => setImages((old) => ({ ...old, [preview]: 'failed' }))} />
              </div>
            )}
            <Group justify={compare ? 'space-between' : 'center'} gap={0} wrap="nowrap">
              {compare && <ActionIcon size={44} variant="subtle" aria-label="이전 도면"
                onClick={() => show((preview + candidates.length - 1) % candidates.length)}>
                <IconChevronLeft size={20} />
              </ActionIcon>}
              {images[preview] !== 'failed' && (
                <Button size="sm" mih={44} variant="subtle" px="xs"
                  leftSection={zoom ? <IconZoomOut size={18} /> : <IconZoomIn size={18} />}
                  onClick={() => setZoom(!zoom)}>{zoom ? '한눈에 보기' : '확대해서 보기'}</Button>
              )}
              {compare && <ActionIcon size={44} variant="subtle" aria-label="다음 도면"
                onClick={() => show((preview + 1) % candidates.length)}>
                <IconChevronRight size={20} />
              </ActionIcon>}
            </Group>
          </Stack>
        )}
      </Modal>
    </div>
  );
}
