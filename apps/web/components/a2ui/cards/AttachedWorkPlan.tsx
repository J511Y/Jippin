'use client';

import { ActionIcon, Button, Group, Loader, Modal, Stack, Text } from '@mantine/core';
import { IconMinus, IconPlus, IconZoomReset } from '@tabler/icons-react';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';

import { getFloorplanAssetSignedUrl } from '@/lib/sessions/api';

type Plan = { sessionId: string; assetId: string };

/** 현재 세션에 연결된 준공도면만 읽는다. 닫으면 임시 URL과 확대 상태를 버린다. */
export function AttachedWorkPlan({ sessionId, assetId }: Plan) {
  const [opened, setOpened] = useState(false);
  const [attempt, setAttempt] = useState(0);
  return (
    <>
      <Button
        variant="light" size="sm" px="sm" mih={44} style={{ flexShrink: 0 }}
        aria-haspopup="dialog" onClick={() => setOpened(true)}
      >
        도면 보기
      </Button>
      <Modal
        opened={opened}
        onClose={() => setOpened(false)}
        title="첨부한 준공도면"
        size="xl"
        centered
        classNames={{ title: 'chat-plan-dialog__title', body: 'chat-plan-dialog__body' }}
        transitionProps={{ duration: 0, exitDuration: 0 }}
        closeButtonProps={{ 'aria-label': '닫기', size: 44 }}
      >
        {opened && (
          <Drawing key={attempt} sessionId={sessionId} assetId={assetId}
            onRetry={() => setAttempt((n) => n + 1)} />
        )}
      </Modal>
    </>
  );
}

function Drawing({ sessionId, assetId, onRetry }: Plan & { onRetry: () => void }) {
  const [url, setUrl] = useState<string>();
  const [failed, setFailed] = useState(false);
  const [ratio, setRatio] = useState(0);
  const [zoom, setZoom] = useState(1);
  const frame = useRef<HTMLDivElement>(null);
  const center = useRef<[number, number] | null>(null);
  const drag = useRef<{ id: number; x: number; y: number } | null>(null);

  useEffect(() => {
    let active = true;
    void getFloorplanAssetSignedUrl(sessionId, assetId).then(
      (src) => {
        if (!active) return;
        if (src) setUrl(src);
        else setFailed(true);
      },
      () => { if (active) setFailed(true); }
    );
    return () => { active = false; };
  }, [sessionId, assetId]);

  useEffect(() => {
    if (ratio || failed) return;
    const timer = setTimeout(() => setFailed(true), 25000);
    return () => clearTimeout(timer);
  }, [ratio, failed]);

  // 확대 후에도 보던 위치를 유지한다. 스크롤은 확대창 안에서만 바뀐다.
  function changeZoom(next: number) {
    const el = frame.current;
    if (!el || zoom === next) return;
    center.current = [
      (el.scrollLeft + el.clientWidth / 2) / Math.max(1, el.scrollWidth),
      (el.scrollTop + el.clientHeight / 2) / Math.max(1, el.scrollHeight)
    ];
    setZoom(next);
  }

  useLayoutEffect(() => {
    const el = frame.current;
    if (!el || !center.current) return;
    const [x, y] = center.current;
    center.current = null;
    el.scrollLeft = x * el.scrollWidth - el.clientWidth / 2;
    el.scrollTop = y * el.scrollHeight - el.clientHeight / 2;
  }, [zoom]);

  if (failed) return (
    <Stack gap="sm" align="flex-start">
      <Text role="alert">도면을 불러오지 못했어요.</Text>
      <Button variant="light" mih={44} onClick={onRetry}>도면 다시 불러오기</Button>
    </Stack>
  );

  return (
    <Stack gap="xs">
      {!ratio && (
        <Group role="status" gap="xs" wrap="nowrap">
          <Loader size="xs" />
          <Text>도면을 불러오고 있어요.</Text>
        </Group>
      )}
      <div
        ref={frame}
        hidden={!ratio}
        role="region"
        aria-label="준공도면 확대 영역"
        tabIndex={zoom > 1 ? 0 : undefined}
        className={zoom > 1 ? 'chat-plan-pan' : undefined}
        style={{ overflow: 'auto', maxHeight: '62dvh', overscrollBehavior: 'contain' }}
        onPointerDown={(event) => {
          // 터치는 기본 스크롤을 유지하고 마우스로는 도면을 직접 잡아 움직인다.
          if (zoom === 1 || event.pointerType !== 'mouse' || event.button !== 0) return;
          const el = event.currentTarget;
          el.setPointerCapture(event.pointerId);
          drag.current = { id: event.pointerId, x: el.scrollLeft + event.clientX, y: el.scrollTop + event.clientY };
        }}
        onPointerMove={(event) => {
          const origin = drag.current;
          if (!origin || origin.id !== event.pointerId) return;
          event.currentTarget.scrollLeft = origin.x - event.clientX;
          event.currentTarget.scrollTop = origin.y - event.clientY;
        }}
        onLostPointerCapture={() => { drag.current = null; }}
      >
        {url && (
          // eslint-disable-next-line @next/next/no-img-element -- 비공개 도면을 Next 이미지 캐시에 전달하지 않는다.
          <img
            draggable={false}
            src={url}
            referrerPolicy="no-referrer"
            alt="첨부한 준공도면"
            onError={() => setFailed(true)}
            onLoad={({ currentTarget: img }) => {
              if (img.naturalHeight && img.naturalWidth) setRatio(img.naturalWidth / img.naturalHeight);
              else setFailed(true);
            }}
            style={{
              display: 'block', marginInline: 'auto', height: 'auto', maxWidth: 'none',
              width: `min(${100 * zoom}%, ${62 * ratio * zoom}dvh)`
            }}
          />
        )}
      </div>
      {ratio > 0 && (
        <Group gap={0} wrap="nowrap">
          <Text size="sm" mr="auto" aria-live="polite">{zoom * 100}%</Text>
          <ActionIcon variant="subtle" size={44} aria-label="축소" disabled={zoom === 1}
            onClick={() => changeZoom(zoom / 2)}>
            <IconMinus size={18} />
          </ActionIcon>
          <ActionIcon variant="subtle" size={44} aria-label="확대" disabled={zoom === 8}
            onClick={() => changeZoom(zoom * 2)}>
            <IconPlus size={18} />
          </ActionIcon>
          <ActionIcon variant="subtle" size={44} aria-label="원래 크기로"
            onClick={() => changeZoom(1)}>
            <IconZoomReset size={18} />
          </ActionIcon>
        </Group>
      )}
    </Stack>
  );
}
