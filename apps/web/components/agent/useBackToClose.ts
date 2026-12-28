'use client';

import { useEffect, useRef } from 'react';

const MARK = 'jippinOverlay';

function marked() {
  const state: unknown = window.history.state;
  return typeof state === 'object' && state !== null && (state as Record<string, unknown>)[MARK] === true;
}

/**
 * 화면을 덮는 보기(크게 연 도면 등)를 브라우저 '뒤로'로 닫게 한다.
 *
 * 열릴 때 같은 주소로 방문 기록을 한 칸 쌓고, 뒤로 가면 그 칸만 빠지면서 닫는다. 기록을
 * 쌓지 않으면 모바일의 뒤로 버튼·스와이프가 보기를 닫는 대신 대화 화면을 떠난다.
 * 화면의 닫기 버튼으로 닫으면 쌓아 둔 칸을 되돌려, 다음 '뒤로'가 헛돌지 않게 한다.
 */
export function useBackToClose(open: boolean, close: () => void) {
  const closeRef = useRef(close);
  useEffect(() => { closeRef.current = close; });

  useEffect(() => {
    if (!open) return;
    // Next 라우터가 기록에 넣어 둔 값은 그대로 두고 표시만 더한다.
    const current: unknown = window.history.state;
    window.history.pushState(
      { ...(typeof current === 'object' && current !== null ? current : {}), [MARK]: true }, ''
    );
    let popped = false;
    const onPop = () => {
      popped = true;
      closeRef.current();
    };
    window.addEventListener('popstate', onPop);
    return () => {
      window.removeEventListener('popstate', onPop);
      // 다른 화면으로 이동해 닫힌 경우(현재 칸이 우리 것이 아님)에는 되돌리지 않는다.
      if (!popped && marked()) window.history.back();
    };
  }, [open]);
}
