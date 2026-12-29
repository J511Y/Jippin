'use client';

/**
 * 채팅 입력 컴포저 (CMP-DIRECT 채팅 UX 재설계).
 *
 * 단일 입력창. compose 모드(첫 질문 + 예시 목록)와 dock 모드(하단
 * sticky)를 같은 컴포넌트로 지원한다. 첫 질문은 세션 생성까지 보존하고, 대화 도중에는
 * 전송 즉시 비운다. 답변 중에도 다음 질문은 작성할 수 있다.
 *
 * 답변 중에는 둥근 보내기 버튼이 같은 자리에서 '멈추기'로 바뀐다(다른 대화형 서비스와 같은
 * 익숙한 자리). 다만 입력창에 적은 글이 있으면 버튼은 '보내기'로 남는다 — 질문을 적고
 * 보내려던 고객이 답변을 멈추게 되지 않게. 그때는 초안을 그대로 두고 답변이 끝나면 보낼 수
 * 있다고 알리며, 멈추기는 그 안내 옆에 둔다.
 *
 * Enter 정책: 데스크톱은 Enter=전송 / Shift+Enter=줄바꿈. 터치 기기(hover:none 또는
 * pointer:coarse)는 Enter=줄바꿈이고 전송은 버튼으로만 한다 — 모바일 소프트 키보드의
 * Enter 오전송(줄바꿈 의도)을 막는다.
 */

import { ActionIcon, Box, Button, Text, Textarea, UnstyledButton } from '@mantine/core';
import { IconArrowUp, IconArrowUpRight, IconMapSearch, IconPhotoUp, IconPlayerStopFilled } from '@tabler/icons-react';
import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';

import { ApartmentSketch } from './ApartmentSketch';

export const AGENT_MESSAGE_MAX_CHARS = 8000;

export type ComposerVariant = 'compose' | 'dock';

type Props = {
  onSend: (text: string) => void | Promise<void>;
  /** 응답 대기 중에도 초안을 입력할 수 있다. 전송만 비활성화한다. */
  busy?: boolean;
  onStop?: () => void;
  stopping?: boolean;
  disabled?: boolean;
  variant?: ComposerVariant;
  placeholder?: string;
  initialValue?: string;
  /** compose 모드에서 입력창 아래에 노출할 예시 질문. */
  examples?: string[];
  /** 예시 질문 클릭 시 콜백(없으면 onSend 로 바로 전송). */
  onExample?: (text: string) => void;
  onFindAddress?: (draft: string) => void;
  /** 평면도 사진을 바로 올리는 길. 주면 버튼을 보여 준다. */
  onAttach?: (draft: string) => void;
  /** 입력창 위 한 줄(맨 아래로 이동 등). */
  toolbar?: ReactNode;
  focusOnMount?: boolean;
  /** 실패한 마지막 질문을 자동 재전송하지 않고 직접 검토하도록 한다. */
  recoverText?: string;
};

export function MessageComposer({
  onSend,
  busy = false,
  onStop,
  stopping = false,
  disabled = false,
  variant = 'dock',
  placeholder = '메시지를 입력하세요',
  initialValue = '',
  examples,
  onExample,
  onFindAddress,
  onAttach,
  toolbar,
  focusOnMount = false,
  recoverText
}: Props) {
  const [value, setValue] = useState(initialValue);
  const [error, setError] = useState('');
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  // 서버 HTML이 먼저 보일 때 붙여 넣은 첫 질문도 전송할 수 있도록 복원한다.
  const attachTextarea = useCallback((node: HTMLTextAreaElement | null) => {
    textareaRef.current = node;
    if (node) setValue(node.value);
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
    // 높이는 테두리까지 포함한 값이라 scrollHeight 에 테두리 두께를 더해야 마지막 줄이 잘리지 않는다.
    el.style.height = `${Math.min(el.scrollHeight + el.offsetHeight - el.clientHeight, 200)}px`;
  }, []);

  useEffect(() => {
    autosize();
  }, [value, autosize]);

  const canStop = busy && !!onStop;
  // 대화 중에는 답변을 기다리는 동안에도 보내기 버튼을 눌러 볼 수 있다(안내로 답한다).
  const waiting = busy && variant === 'dock';
  // 적은 글이 없을 때만 보내기 자리를 멈추기로 쓴다. 글이 있으면 안내 옆에서 멈춘다.
  const drafted = Boolean(value.trim());
  const holding = waiting && drafted;
  const stopHere = canStop && variant === 'dock' && !drafted;
  const exampleDisabled = busy || disabled || Boolean(value.trim());

  const submit = useCallback(() => {
    const trimmed = value.trim();
    if (disabled) return;
    // 답변 중에는 멈추지도 보내지도 않는다. 적은 글은 그대로 둔다(안내는 holding 이 맡는다).
    if (busy) return;
    if (!trimmed || trimmed.length > AGENT_MESSAGE_MAX_CHARS) {
      setError(trimmed ? '질문을 8,000자 안으로 줄여 주세요.' : '궁금한 점을 적어 주세요.');
      textareaRef.current?.focus();
      return;
    }
    setError('');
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
      setError('');
      setValue(text);
      if (onExample) onExample(text);
      else void onSend(text);
    },
    [busy, disabled, onExample, onSend, value]
  );

  const field = (
    <Box className="chat-composer" data-placement={variant}>
      <Textarea
        ref={attachTextarea}
        autoFocus={focusOnMount}
        aria-label="메시지 입력"
        error={error || undefined}
        errorProps={{ role: 'alert', c: 'danger.8', size: 'sm' }}
        autosize={false}
        disabled={disabled}
        readOnly={variant === 'compose' && busy}
        maxLength={AGENT_MESSAGE_MAX_CHARS}
        onChange={(event) => { setValue(event.currentTarget.value); setError(''); }}
        onKeyDown={handleKeyDown}
        placeholder={placeholder}
        rows={1}
        value={value}
        variant="unstyled"
        classNames={{ root: 'chat-composer__field', input: 'chat-composer__input' }}
      />
      <ActionIcon
        className="chat-composer__send"
        aria-label={stopHere ? (stopping ? '멈추는 중' : '답변 멈추기') : '메시지 보내기'}
        aria-disabled={(!stopHere && waiting) || undefined}
        data-waiting={(!stopHere && waiting) || undefined}
        data-stop={stopHere || undefined}
        color="jippin"
        disabled={stopHere ? stopping : disabled || (busy && !waiting)}
        loading={stopHere ? stopping : busy && !waiting}
        onClick={stopHere ? onStop : submit}
        radius={999}
        size={32}
        variant="filled"
      >
        {stopHere ? <IconPlayerStopFilled size={14} aria-hidden /> : <IconArrowUp size={18} aria-hidden />}
      </ActionIcon>
    </Box>
  );

  // 입력창 위 한 줄 — 호스트가 주는 도구(맨 아래로 이동).
  const bar = toolbar ? <div className="chat-composer__bar">{toolbar}</div> : null;

  if (variant === 'compose') {
    return (
      <div className="chat-start">
        {field}
        <div className="chat-start__paths">
          {onFindAddress && (
            <div className="chat-start__lookup">
              <ApartmentSketch />
              <div className="chat-start__address">
                <Text fw={600}>
                  {value.trim() ? '질문은 입력창에 남겨 둘게요.' : '우리 집 평면도가 필요하세요?'}
                </Text>
                <Button
                  variant="light"
                  size="md"
                  leftSection={<IconMapSearch size={18} aria-hidden />}
                  h={48}
                  disabled={busy || disabled}
                  onClick={() => onFindAddress(value)}
                >
                  주소로 평면도 찾기
                </Button>
                {onAttach && (
                  <Button
                    variant="outline"
                    size="md"
                    leftSection={<IconPhotoUp size={18} aria-hidden />}
                    h={48}
                    disabled={busy || disabled}
                    onClick={() => onAttach(value)}
                  >
                    갖고 있는 평면도 올리기
                  </Button>
                )}
              </div>
            </div>
          )}
          {examples && examples.length > 0 && (
            <div className="chat-start__examples">
              <Text size="sm" fw={600} c="var(--jippin-brand-copy)">
                예시로 바로 질문하기
              </Text>
              <ul>
                {examples.map((example) => (
                  <li key={example}>
                    <UnstyledButton
                      className="chat-example"
                      onClick={() => handleExample(example)}
                      disabled={exampleDisabled}
                    >
                      {example}
                      <IconArrowUpRight size={18} aria-hidden />
                    </UnstyledButton>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>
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
            setError('');
            setValue(recoverText);
            textareaRef.current?.focus();
          }}
        >
          마지막 질문 불러오기
        </Button>
      ) : null}
      {bar}
      {holding ? (
        <div className="chat-composer__hold">
          <Text role="status" size="sm">답변이 끝나면 보낼 수 있어요.</Text>
          {canStop && (
            <UnstyledButton className="chat-composer__hold-stop" disabled={stopping} onClick={onStop}>
              {stopping ? '멈추는 중' : '답변 멈추기'}
            </UnstyledButton>
          )}
        </div>
      ) : null}
      <div className="chat-composer__row">
        {onAttach && (
          <ActionIcon
            className="chat-composer__attach"
            aria-label="평면도 사진 올리기"
            variant="default"
            radius={999}
            size={44}
            disabled={disabled || busy}
            onClick={() => onAttach(value)}
          >
            <IconPhotoUp size={20} aria-hidden />
          </ActionIcon>
        )}
        {field}
      </div>
    </>
  );
}
