'use client';

/**
 * 채팅 입력 컴포저 (CMP-DIRECT 채팅 UX 재설계).
 *
 * ChatGPT/Gemini 식 단일 입력창. compose 모드(중앙 인사말 + 예시 칩)와 dock 모드(하단
 * sticky)를 같은 컴포넌트로 지원한다. 첫 질문은 세션 생성까지 보존하고, 대화 도중에는
 * 전송 즉시 비운다. 답변 중에도 다음 질문은 작성할 수 있다.
 *
 * Enter 정책: 데스크톱은 Enter=전송 / Shift+Enter=줄바꿈. 터치 기기(hover:none 또는
 * pointer:coarse)는 Enter=줄바꿈이고 전송은 버튼으로만 한다 — 모바일 소프트 키보드의
 * Enter 오전송(줄바꿈 의도)을 막는다.
 */

import { ActionIcon, Box, Button, Group, Stack, Text, Textarea, UnstyledButton } from '@mantine/core';
import { IconArrowUp, IconMapSearch } from '@tabler/icons-react';
import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react';

export const AGENT_MESSAGE_MAX_CHARS = 8000;

export type ComposerVariant = 'compose' | 'dock';

type Props = {
  onSend: (text: string) => void | Promise<void>;
  /** 응답 대기 중에도 초안을 입력할 수 있다. 전송만 비활성화한다. */
  busy?: boolean;
  disabled?: boolean;
  variant?: ComposerVariant;
  placeholder?: string;
  /** compose 모드에서 입력창 위에 노출할 예시 질문 칩. */
  examples?: string[];
  /** 예시 칩 클릭 시 콜백(없으면 onSend 로 바로 전송). */
  onExample?: (text: string) => void;
  onFindAddress?: () => void;
  focusOnMount?: boolean;
  /** 실패한 마지막 질문을 자동 재전송하지 않고 직접 검토하도록 한다. */
  recoverText?: string;
};

export function MessageComposer({
  onSend,
  busy = false,
  disabled = false,
  variant = 'dock',
  placeholder = '메시지를 입력하세요',
  examples,
  onExample,
  onFindAddress,
  focusOnMount = false,
  recoverText
}: Props) {
  const [value, setValue] = useState('');
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  // 서버 HTML이 먼저 보일 때 붙여 넣은 첫 질문도 전송할 수 있도록 복원한다.
  const attachTextarea = useCallback((node: HTMLTextAreaElement | null) => {
    textareaRef.current = node;
    const initial = node?.value;
    if (initial) setValue((draft) => draft || initial);
  }, []);

  // 터치 기기 감지(hover:none / pointer:coarse) — Enter=줄바꿈으로 바꾸는 기준.
  // SSR 에서는 false(데스크톱 동작)로 시작하고 마운트 후 미디어쿼리로 확정한다.
  const [touchInput, setTouchInput] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia('(hover: none), (pointer: coarse)');
    const update = () => setTouchInput(mq.matches);
    update();
    mq.addEventListener('change', update);
    return () => mq.removeEventListener('change', update);
  }, []);

  // 자동 높이: scrollHeight 에 맞춰 늘리되 상한(약 8줄)에서 스크롤로 전환.
  const autosize = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, []);

  useEffect(() => {
    autosize();
  }, [value, autosize]);

  const canSend = value.trim().length > 0 && !busy && !disabled;
  const exampleDisabled = busy || disabled || Boolean(value.trim());

  const submit = useCallback(() => {
    const trimmed = value.trim();
    if (!trimmed || busy || disabled) return;
    if (trimmed.length > AGENT_MESSAGE_MAX_CHARS) return;
    // 세션을 만들기 전엔 전송 실패 시 말풍선도 없다. 성공하면 곧바로 대화 화면으로
    // 전환하므로 첫 질문은 지우지 않고 실패 시 그대로 편집할 수 있게 한다.
    if (variant === 'dock') setValue('');
    void onSend(trimmed);
  }, [value, busy, disabled, onSend, variant]);

  const handleKeyDown = useCallback(
    (event: KeyboardEvent<HTMLTextAreaElement>) => {
      // 터치 기기: Enter=줄바꿈(기본 동작), 전송은 버튼으로만 — 인터셉트하지 않는다.
      if (touchInput) return;
      // 데스크톱: Enter=전송, Shift+Enter=줄바꿈. IME 조합 중 Enter 는 무시(한글 입력 보호).
      if (
        event.key === 'Enter' &&
        !event.shiftKey &&
        !event.nativeEvent.isComposing &&
        event.nativeEvent.keyCode !== 229
      ) {
        event.preventDefault();
        submit();
      }
    },
    [submit, touchInput]
  );

  const handleExample = useCallback(
    (text: string) => {
      if (busy || disabled || value.trim()) return;
      setValue(text);
      if (onExample) onExample(text);
      else void onSend(text);
    },
    [busy, disabled, onExample, onSend, value]
  );

  const field = (
    <Box
      className="chat-composer"
      style={{
        display: 'flex',
        alignItems: 'flex-end',
        gap: 8,
        padding: '8px 8px 8px 16px',
        background: 'var(--jippin-brand-surface-alt)',
        border: '1px solid var(--jippin-brand-border)',
        borderRadius: 'var(--mantine-radius-lg)',
        boxShadow: '0 1px 3px rgba(13, 27, 42, 0.06)'
      }}
    >
      <Textarea
        ref={attachTextarea}
        autoFocus={focusOnMount}
        aria-label="메시지 입력"
        autosize={false}
        disabled={disabled}
        readOnly={variant === 'compose' && busy}
        maxLength={AGENT_MESSAGE_MAX_CHARS}
        minRows={1}
        onChange={(event) => setValue(event.currentTarget.value)}
        onKeyDown={handleKeyDown}
        placeholder={placeholder}
        rows={1}
        value={value}
        variant="unstyled"
        styles={{
          root: { flex: 1, minWidth: 0 },
          input: {
            // 단일행 자연 높이(22 + 11×2 = 44px)를 전송 버튼(44px)과 맞춰, flex-end
            // 정렬에서도 placeholder 가 세로 중앙에 오게 한다.
            padding: 0,
            paddingTop: 11,
            paddingBottom: 11,
            lineHeight: '22px',
            resize: 'none',
            maxHeight: 'min(200px, max(44px, 25dvh))',
            color: 'var(--jippin-brand-ink)'
          }
        }}
      />
      {/* 전송 버튼 — 터치 타깃 44px(터치 기기에서 유일한 전송 수단이라 특히 중요). */}
      <ActionIcon
        aria-label="메시지 보내기"
        color="jippin"
        disabled={!canSend}
        loading={busy}
        onClick={submit}
        radius="xl"
        size={44}
        variant="filled"
      >
        <IconArrowUp size={20} aria-hidden />
      </ActionIcon>
    </Box>
  );

  if (variant === 'compose') {
    return (
      <Stack gap="md">
        {field}
        {onFindAddress && !value.trim() && (
          <Group justify="center">
            <Button variant="light" leftSection={<IconMapSearch size={18} aria-hidden />}
              mih={44} disabled={exampleDisabled} onClick={onFindAddress}>
              주소로 평면도 찾기
            </Button>
          </Group>
        )}
        {examples && examples.length > 0 ? (
          <>
            <Text size="xs" c="dimmed" ta="center">
              {value.trim()
                ? '작성한 질문을 지우면 예시를 선택할 수 있어요.'
                : '아래 질문을 누르면 바로 대화를 시작해요.'}
            </Text>
            {/* hover/focus-visible 은 인라인 스타일로 표현할 수 없어 컴포넌트 스코프
                <style> 로 제공한다 — globals.css `.hc-chip` 사양과 동일 수준(전역 CSS
                수정 없이 채팅 예시 칩에만 적용). */}
            <style>{`
              .chat-example-chip:hover:not(:disabled) {
                border-color: var(--jippin-brand-primary);
              }
              .chat-example-chip:focus-visible {
                outline: 2px solid var(--jippin-brand-primary);
                outline-offset: 2px;
              }
            `}</style>
            <Group gap="xs" justify="center" wrap="wrap">
              {examples.map((example) => (
                <UnstyledButton
                  key={example}
                  className="chat-example-chip"
                  onClick={() => handleExample(example)}
                  disabled={exampleDisabled}
                  style={{
                    // 터치 타깃 ≥44px(.hc-chip 과 같은 46px) — 칩만 radius 999 허용.
                    display: 'inline-flex',
                    alignItems: 'center',
                    minHeight: 46,
                    padding: '11px 18px',
                    borderRadius: 999,
                    border: '1.5px solid var(--jippin-brand-border)',
                    background: 'var(--jippin-brand-surface-alt, #FFFFFF)',
                    color: 'var(--jippin-brand-copy)',
                    fontSize: 'var(--mantine-font-size-sm)',
                    lineHeight: 1.4,
                    cursor: exampleDisabled ? 'not-allowed' : 'pointer',
                    opacity: exampleDisabled ? 0.6 : 1,
                    wordBreak: 'keep-all',
                    transition: 'border-color 130ms ease'
                  }}
                >
                  {example}
                </UnstyledButton>
              ))}
            </Group>
          </>
        ) : null}
      </Stack>
    );
  }

  return (
    <>
      {recoverText && !busy && !value ? (
        <Button
          size="sm"
          variant="light"
          mih={44}
          mb="xs"
          onClick={() => {
            setValue(recoverText);
            textareaRef.current?.focus();
          }}
        >
          마지막 질문 불러오기
        </Button>
      ) : null}
      {field}
    </>
  );
}
