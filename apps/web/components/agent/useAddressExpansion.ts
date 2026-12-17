'use client';

import { useLayoutEffect, useRef, useState, type MouseEvent } from 'react';

export const INITIAL_ADDRESS_COUNT = 3;

export function useAddressExpansion() {
  const [expanded, setExpanded] = useState(false);
  const firstExtra = useRef<HTMLButtonElement>(null);
  const moveFocus = useRef(false);

  // 추가 주소는 ‘더 보기’ 앞에 생긴다. 키보드·보조 기술로 열면 Tab 순서에서 빠지지 않게 한다.
  function toggle(event: MouseEvent<HTMLButtonElement>) {
    moveFocus.current = !expanded && event.detail === 0;
    setExpanded(!expanded);
  }

  useLayoutEffect(() => {
    if (expanded && moveFocus.current) firstExtra.current?.focus();
    moveFocus.current = false;
  }, [expanded]);

  return { expanded, firstExtra, toggle, collapse: () => setExpanded(false) };
}
