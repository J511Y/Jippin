// 유닛 테스트용 공용 render — 앱과 동일하게 Mantine 테마 Provider 로 감싼다.
// 컴포넌트를 렌더하는 테스트는 '@testing-library/react' 대신 본 모듈에서 render 를 import 한다.
import { MantineProvider } from '@mantine/core';
import { render as rtlRender, type RenderOptions } from '@testing-library/react';
import type { ReactElement, ReactNode } from 'react';

import { jippinTheme } from '@/lib/mantine-theme';

// 테스트에서는 Mantine 전환 애니메이션을 끈다(모션 줄이기 존중 + test-setup 의 matchMedia).
// Mantine Transition 은 첫 프레임을 flushSync 로 그리는 도중 mounted 가 다시 바뀌면
// 예약해 둔 프레임 하나를 취소하지 못한다(예: Button loading 이 곧바로 꺼질 때).
// 그 프레임이 언마운트 뒤에 타이머를 걸고, 타이머가 jsdom 정리 뒤에 setState 를 불러
// "window is not defined" 로 테스트 실행 전체가 실패했다(home-check-funnel 에서 간헐 재현).
// 전환 시간이 0 이면 프레임·타이머를 아예 걸지 않는다.
const testTheme = { ...jippinTheme, respectReducedMotion: true };

function Providers({ children }: { children: ReactNode }) {
  return <MantineProvider theme={testTheme}>{children}</MantineProvider>;
}

function render(ui: ReactElement, options?: Omit<RenderOptions, 'wrapper'>) {
  return rtlRender(ui, { wrapper: Providers, ...options });
}

export * from '@testing-library/react';
export { render };
