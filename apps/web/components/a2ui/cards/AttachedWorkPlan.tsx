'use client';

import { Text, VisuallyHidden } from '@mantine/core';
import { useEffect, useRef, useState } from 'react';

import { getFloorplanAssetSignedUrl } from '@/lib/sessions/api';

import { PlanLightbox } from './PlanLightbox';

type Plan = { sessionId: string; assetId: string };

/**
 * 현재 세션에 연결된 준공도면만 읽는다. 누른 뒤에만 임시 URL을 받고, 닫으면 버린다.
 * 도면이 바뀌면 부모가 key 로 다시 만들므로 늦게 도착한 이전 링크는 열지 않는다.
 */
export function AttachedWorkPlan({ sessionId, assetId }: Plan) {
  const [state, setState] = useState<'idle' | 'loading' | 'failed'>('idle');
  const [url, setUrl] = useState<string>();
  const request = useRef(0);

  // 화면에서 사라진 뒤 도착한 링크는 버린다.
  useEffect(() => () => { request.current += 1; }, []);

  function open() {
    if (state === 'loading') return;
    const id = ++request.current;
    setState('loading');
    void getFloorplanAssetSignedUrl(sessionId, assetId).then(
      (src) => {
        if (request.current !== id) return;
        setUrl(src || undefined);
        setState(src ? 'idle' : 'failed');
      },
      () => { if (request.current === id) setState('failed'); }
    );
  }

  return (
    <>
      {state === 'failed' && <Text role="alert" size="sm">도면을 불러오지 못했어요.</Text>}
      {/* 여는 동안에도 초점을 잃지 않도록 disabled 대신 aria-disabled 를 쓴다. */}
      <button
        type="button" className="chat-inline-link" aria-haspopup="dialog"
        aria-disabled={state === 'loading' || undefined} onClick={open}
      >
        {state === 'loading' ? '도면을 여는 중…' : state === 'failed' ? '도면 다시 불러오기' : '도면 보기'}
      </button>
      <VisuallyHidden role="status">{state === 'loading' ? '도면을 불러오고 있어요.' : ''}</VisuallyHidden>
      <PlanLightbox
        slides={url ? [{ src: url, alt: '첨부한 준공도면' }] : []}
        index={url ? 0 : -1}
        onClose={() => setUrl(undefined)}
        onImageError={() => { setUrl(undefined); setState('failed'); }}
      />
    </>
  );
}
