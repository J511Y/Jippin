'use client';

import { Button, createPolymorphicComponent, type ButtonProps } from '@mantine/core';
import { forwardRef, type ReactNode } from 'react';

export type CtaButtonProps = ButtonProps & { children: ReactNode };

/**
 * 전환 CTA 표준 버튼 (DESIGN.md 버튼 위계 §1).
 *
 * 흰 라벨과 5.45:1 대비를 확보하는 코랄 8단계(COLOR_SYSTEM.md §6.1).
 * 규칙: 한 화면에 1회만. 제품 기능 진입(사전검토 시작 등)은 CtaButton 이 아니라
 * jippin filled(1차 액션)를 쓴다 — 코랄이 여러 곳에 보이면 전환 신호가 흐려진다.
 */
export const CtaButton = createPolymorphicComponent<'button', CtaButtonProps>(
  forwardRef<HTMLButtonElement, CtaButtonProps>(function CtaButton(
    { children, ...rest },
    ref
  ) {
    return (
      <Button
        ref={ref}
        color="coral.8"
        variant="filled"
        size="md"
        radius="md"
        fw={700}
        {...rest}
      >
        {children}
      </Button>
    );
  })
);
