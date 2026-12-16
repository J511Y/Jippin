'use client';

/**
 * 채팅 메시지 스레드 (CMP-DIRECT 채팅 UX 재설계).
 *
 * 한 어시스턴트 턴 = **하나의 아바타** 아래 [도구 활동 → 본문] 순서로 렌더한다(도구가
 * 본문보다 먼저 실행되므로 활동이 위). 활동은 그 턴의 메시지에 귀속되어(useAgentStream
 * 이 message 커밋 시 attach) 완료 후에도 본문 위에 남는다. 진행 중 턴(스트리밍)도 같은
 * 한-아바타 블록으로 임시 활동 + 스트리밍 텍스트/타이핑을 보여 준다.
 */

import { Alert, Box, Button, Group, Loader, Stack, Text } from '@mantine/core';
import { IconAlertTriangle, IconCheck } from '@tabler/icons-react';
import Image from 'next/image';
import { useId, useState } from 'react';

import {
  A2uiSurface,
  type ChatActivityStep,
  type ChatMessage
} from '@/components/a2ui';
import { FloorplanRequestCard } from '@/components/a2ui/cards/FloorplanRequestCard';
import { latestPlanRequest, presentThreadCards, type ThreadCard } from '@/components/a2ui/presentation';
import { maskStreamingJson } from '@/lib/agent/streaming-text';
import type { ToolActivityStep } from '@/lib/agent/useAgentStream';

import { ChatMarkdown } from './ChatMarkdown';
import { CurrentAssistantTurn, useChatActions } from './chat-actions';

function focusCard(id: string) {
  const target = document.getElementById(id);
  target?.focus({ preventScroll: true });
  target?.scrollIntoView?.({ block: 'start' });
}

function Avatar() {
  return (
    <Box aria-hidden visibleFrom="sm" className="chat-avatar">
      <Image src="/logo.png" alt="" width={24} height={24} />
    </Box>
  );
}

/** 도구 활동 단계 목록(아바타 없음 — AssistantTurn 이 감싼다). */
function ActivitySteps({ steps }: { steps: ChatActivityStep[] }) {
  return (
    <Stack role="status" gap={6} style={{ minWidth: 0 }}>
      {steps.map((step) => (
        <Group key={step.id} gap={8} wrap="nowrap" align="center">
          {step.status === 'started' ? (
            <Loader size={14} color="jippin" />
          ) : step.status === 'succeeded' ? (
            <IconCheck size={15} color="var(--jippin-brand-primary)" aria-hidden />
          ) : (
            <IconAlertTriangle size={14} color="var(--mantine-color-danger-6)" aria-hidden />
          )}
          <Text
            size="xs"
            c={step.status === 'failed' ? 'danger.7' : 'dimmed'}
            style={{ wordBreak: 'keep-all' }}
          >
            {step.text}
          </Text>
        </Group>
      ))}
    </Stack>
  );
}

/** 타이핑 인디케이터(아직 토큰도 활동도 없을 때). */
function TypingDots() {
  return (
    <Group role="status" gap={5} className="chat-typing" aria-label="응답 생성 중">
      <span className="chat-typing-dot" />
      <span className="chat-typing-dot" />
      <span className="chat-typing-dot" />
    </Group>
  );
}

/**
 * 어시스턴트 한 턴 — 아바타 1개 + [활동 → 본문(마크다운 버블 + A2UI) / 타이핑].
 * 확정 메시지와 진행 중 스트리밍 모두 이 컴포넌트로 렌더해 아바타가 턴마다 1개만 나온다.
 */
function AssistantTurn({
  activity,
  content,
  cards = [],
  current = false,
  planAnchor,
  resumed = false,
  typing,
  bubbleKey
}: {
  activity?: ChatActivityStep[];
  content?: string;
  cards?: ThreadCard[];
  current?: boolean;
  planAnchor?: string;
  resumed?: boolean;
  typing?: boolean;
  bubbleKey: string;
}) {
  // 방금 화면에 띄운 검색은 글로만 질문하는 동안 그대로 둔다. 과거 이력으로
  // 처음 마운트한 카드는 사용자가 이어가기를 누르기 전까지 자동으로 조회하지 않는다.
  const [openedHere] = useState(current);
  const allowLookup = current || (Boolean(planAnchor) && (openedHere || resumed));
  const hasActivity = activity != null && activity.length > 0;
  const hasContent = content != null && content.length > 0;
  const hasDynamics = cards.length > 0;
  if (!hasActivity && !hasContent && !hasDynamics && !typing) return null;
  return (
    <Group align="flex-start" gap="sm" wrap="nowrap" style={{ alignSelf: 'stretch' }}>
      <Avatar />
      <Stack gap="xs" style={{ minWidth: 0, flex: 1 }}>
        {hasActivity ? <ActivitySteps steps={activity!} /> : null}
        {/* 마크다운은 버블 크롬 없이 본문에 직접 렌더한다(영역 확보·카드 UI 축소). */}
        {hasContent ? <ChatMarkdown content={content!} /> : null}
        {/* A2UI 카드(오버레이 등)는 본문 유무와 무관하게 렌더한다 — UI-only 메시지(빈 본문 +
            카드)가 새로고침 시 사라지던 문제 해소(#ui-only-render). */}
        {hasDynamics ? (
          <CurrentAssistantTurn.Provider value={allowLookup}>
            <Stack
              gap="lg"
              className="chat-tools"
              data-current-tools={current || undefined}
              id={planAnchor}
              tabIndex={planAnchor ? -1 : undefined}
            >
              {cards.map(({ component, consultation }, index) => {
                const key = `${bubbleKey}-dyn-${index}`;
                if (!consultation) return <A2uiSurface key={key} component={component} />;
                const { id, duplicate } = consultation;
                return duplicate ? (
                  <Button
                    key={key}
                    variant="light"
                    mih={44}
                    style={{ alignSelf: 'flex-start' }}
                    aria-controls={id}
                    onClick={() => focusCard(id)}
                  >
                    기존 상담 신청서 보기
                  </Button>
                ) : (
                  <div key={key} id={id} tabIndex={-1}>
                    <A2uiSurface component={component} />
                  </div>
                );
              })}
            </Stack>
          </CurrentAssistantTurn.Provider>
        ) : null}
        {!hasContent && !hasDynamics && typing ? <TypingDots /> : null}
      </Stack>
    </Group>
  );
}

function UserBubble({ message }: { message: ChatMessage }) {
  return (
    <Box className="chat-user-text">
      {message.content}
    </Box>
  );
}

type Props = {
  messages: ChatMessage[];
  awaitingSession?: boolean;
  streamingText: string;
  /** 진행 중 턴의 임시 활동(아직 메시지에 귀속되기 전). */
  activity: ToolActivityStep[];
  streaming: boolean;
  error: string | null;
};

export function MessageThread({ messages, awaitingSession, streamingText, activity, streaming, error }: Props) {
  // 스트리밍 프리뷰는 JSON 덤프(내부 LLM 누수/모델 오동작)를 가린 표시용 텍스트를 쓴다 —
  // 카드는 완료 message 의 ui_components 채널로만 렌더한다(#raw-json-mask).
  const displayText = maskStreamingJson(streamingText);
  const prefix = useId();
  // 대화 본문은 바로 보여 주되, 이전 도면·결과 카드는 세션을 한 번 확인한 뒤에만 복원한다.
  const cards = awaitingSession ? [] : presentThreadCards(messages, prefix);
  const actions = useChatActions();
  const [resumedId, setResumedId] = useState<string>();
  const planIndex = actions?.selectedFloorplanAssetId === null && !actions.simulateUploads
    ? latestPlanRequest(cards)
    : -1;
  const plan = messages[planIndex];
  const anchor = prefix + '-plan';
  const recovery = actions?.session?.floorplan_needs_refresh && !plan && !streaming;
  const revision = actions?.session?.work_detail_revision;
  // 진행 중(스트리밍) 턴을 보여 줄지: 임시 활동이 있거나 스트리밍 텍스트가 있거나,
  // 아직 둘 다 없지만 응답 대기 중일 때. 메시지가 커밋되면 활동은 메시지로 귀속되고
  // 임시 활동/스트리밍 텍스트가 비워져 이 블록은 사라진다(아바타 중복 방지).
  const showTyping = streaming && !displayText && activity.length === 0;
  const showInProgress = displayText.length > 0 || activity.length > 0 || showTyping;

  return (
    <Stack gap="lg" className="chat-thread">
      {messages.map((message, index) =>
        message.role === 'user' ? (
          <UserBubble key={message.id} message={message} />
        ) : (
          <AssistantTurn
            key={message.id}
            bubbleKey={message.id}
            current={index === messages.length - 1 && message.role === 'assistant'}
            planAnchor={index === planIndex ? anchor : undefined}
            resumed={resumedId === message.id}
            activity={message.activity}
            content={message.content}
            cards={cards[index]}
          />
        )
      )}

      {plan?.role === 'assistant' && planIndex < messages.length - 1 &&
        messages.at(-1)?.role === 'assistant' && !showInProgress && !streaming && !error ? (
        <Button
          variant="light"
          mih={44}
          style={{ alignSelf: 'flex-start' }}
          aria-controls={anchor}
          onClick={() => {
            setResumedId(plan.id);
            focusCard(anchor);
          }}
        >
          평면도 찾기 이어가기
        </Button>
      ) : null}

      {recovery && (
        <CurrentAssistantTurn.Provider value>
          <Stack gap="sm" className="chat-tools" data-current-tools>
            <Text>이전 도면은 제외하고 준공도면을 다시 찾아요.</Text>
            <FloorplanRequestCard payload={{
              prior_asset_id: null,
              work_address_revision: revision ? 'unit:' + revision : 'needs_address'
            }} />
          </Stack>
        </CurrentAssistantTurn.Provider>
      )}

      {showInProgress ? (
        <AssistantTurn
          bubbleKey="__streaming__"
          activity={activity}
          content={displayText || undefined}
          typing={showTyping}
        />
      ) : null}

      {error ? (
        <Alert color="danger" variant="light" radius="md" icon={<IconAlertTriangle aria-hidden />}>
          {error}
        </Alert>
      ) : null}
    </Stack>
  );
}
