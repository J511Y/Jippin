import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { useBackToClose } from './useBackToClose';

afterEach(() => {
  vi.restoreAllMocks();
  window.history.replaceState(null, '');
});

describe('useBackToClose', () => {
  it('열릴 때 방문 기록을 한 칸 쌓고, 뒤로 가면 닫는다', () => {
    const push = vi.spyOn(window.history, 'pushState');
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => undefined);
    const close = vi.fn();
    const { rerender } = renderHook(({ open }) => useBackToClose(open, close), {
      initialProps: { open: false }
    });
    expect(push).not.toHaveBeenCalled();

    rerender({ open: true });
    expect(push).toHaveBeenCalledTimes(1);
    expect(window.history.state).toMatchObject({ jippinOverlay: true });

    act(() => { window.dispatchEvent(new PopStateEvent('popstate')); });
    expect(close).toHaveBeenCalledTimes(1);

    // 뒤로 가서 닫힌 것이므로 기록을 한 번 더 되돌리지 않는다.
    rerender({ open: false });
    expect(back).not.toHaveBeenCalled();
  });

  it('닫기 버튼으로 닫으면 쌓아 둔 칸을 되돌린다', () => {
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => undefined);
    const close = vi.fn();
    const { rerender } = renderHook(({ open }) => useBackToClose(open, close), {
      initialProps: { open: true }
    });
    rerender({ open: false });
    expect(back).toHaveBeenCalledTimes(1);
    expect(close).not.toHaveBeenCalled();
  });

  it('라우터가 넣어 둔 기록 값은 보존한다', () => {
    window.history.replaceState({ __NA: true, tree: 'kept' }, '');
    vi.spyOn(window.history, 'back').mockImplementation(() => undefined);
    renderHook(() => useBackToClose(true, () => undefined));
    expect(window.history.state).toEqual({ __NA: true, tree: 'kept', jippinOverlay: true });
  });

  it('다른 화면으로 이동해 사라질 때는 되돌리지 않는다', () => {
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => undefined);
    const { unmount } = renderHook(() => useBackToClose(true, () => undefined));
    window.history.pushState({ next: true }, '', '/sessions/abc/report');
    unmount();
    expect(back).not.toHaveBeenCalled();
    window.history.replaceState(null, '', '/');
  });
});
