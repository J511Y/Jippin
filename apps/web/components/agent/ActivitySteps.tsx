'use client';

import { Button, VisuallyHidden } from '@mantine/core';
import { IconAlertTriangle, IconCheck, IconChevronDown, IconCircle } from '@tabler/icons-react';

import type { ChatActivityStep } from '@/components/a2ui';
import type { PlanTodo } from '@/lib/agent/useAgentStream';

import { type ChatActions, useChatActions } from './chat-actions';

export function showTodo(step: PlanTodo) {
  return !!step && (step.status === 'pending' || step.status === 'in_progress') &&
    typeof step.content === 'string' && !!step.content.trim() &&
    !/[_{}]|https?:/i.test(step.content);
}

// 대장은 발급 상태를 아는 ReviewPanel에서, 도면은 분석 전인 같은 첨부에만 재시도한다.
export function canRetryAnalysis(steps: ChatActivityStep[], actions: ChatActions): boolean {
  const session = actions.session;
  const sheet = steps.find((s) => s.status === 'failed' && s.analysisAssetId)?.analysisAssetId;
  const schema = session?.judgment_schema;
  return Boolean(!actions.busy && !actions.simulateUploads &&
    sheet && session?.id === actions.sessionId && session.selected_floorplan_asset_id === sheet &&
    !session.floorplan_needs_refresh && session.status === 'floorplan_selected' &&
    !session.has_report && !session.review_form && session.completion_decision !== 'HOLD_OR_HANDOFF' &&
    schema && !schema.wall_objects && !schema.window_objects && !schema.selected_walls && !schema.selected_windows);
}

function WorkList({ steps, planned }: { steps: ChatActivityStep[]; planned: PlanTodo[] }) {
  return (
    <ol className="chat-activity__list" aria-label="진행 단계">
      {steps.map(({ id, status, text }) => (
        <li key={id} data-state={status}>
          {status === 'succeeded' ? <IconCheck size={17} aria-hidden />
            : status === 'failed' ? <IconAlertTriangle size={17} aria-hidden />
            : <span className="chat-spinner" aria-hidden />}
          <span>
            <VisuallyHidden>{status === 'succeeded' ? '완료' : status === 'failed' ? '실패' : '진행 중'} </VisuallyHidden>
            {text}
          </span>
        </li>
      ))}
      {planned.map(({ content, status }, index) => (
        <li key={index} data-state={status === 'pending' ? 'pending' : 'started'}>
          {status === 'pending' ? <IconCircle size={16} aria-hidden /> : <span className="chat-spinner" aria-hidden />}
          <span>{status === 'pending' ? '예정' : '진행 중'} · {content}</span>
        </li>
      ))}
    </ol>
  );
}

/** 펼친 목록이 대화 영역 아래로 잘리면 보이는 만큼만 올린다. 접힌 줄은 화면에 남긴다. */
function revealOpened(details: HTMLDetailsElement) {
  const scroll = details.closest<HTMLElement>('.chat-scroll');
  if (!details.open || !scroll) return;
  const view = scroll.getBoundingClientRect();
  const box = details.getBoundingClientRect();
  const inset = parseFloat(getComputedStyle(scroll).scrollPaddingTop) || 0;
  const hidden = box.bottom - view.bottom;
  if (hidden > 0) scroll.scrollTop += Math.min(hidden, Math.max(0, box.top - view.top - inset));
}

/** 접힌 한 줄 요약. 무엇을 몇 개 했고, 못 마친 것이 있는지만 말한다. */
export function activitySummary(steps: ChatActivityStep[]): string {
  const failed = steps.filter((step) => step.status !== 'succeeded').length;
  if (!failed) return `작업 ${steps.length}개를 마쳤어요`;
  return failed === steps.length
    ? `작업 ${steps.length}개를 마치지 못했어요`
    : `작업 ${steps.length}개 중 ${failed}개를 마치지 못했어요`;
}

/**
 * 한 턴이 한 작업. 진행 중에는 단계를 그대로 나열하고, 끝난 턴에는 그 답변 옆에 접힌
 * 한 줄로 남겨 제자리에서 펼친다. 새로고침 뒤에도 같은 답변에 같은 줄이 붙는다.
 */
export function ActivitySteps({ steps, plan = [], streaming = false, current = false }: {
  steps: ChatActivityStep[];
  plan?: PlanTodo[];
  streaming?: boolean;
  current?: boolean;
}) {
  const actions = useChatActions();
  const failed = steps.filter((step) => step.status === 'failed');
  const doing = steps.some((step) => step.status === 'started');
  const planned = streaming ? plan.filter((step) => showTodo(step) &&
    (step.status === 'pending' || !doing) && !steps.some((s) => s.text === step.content)) : [];
  const list = <WorkList steps={steps} planned={planned} />;
  if (!steps.length && !planned.length) return null;
  if (streaming || (current && failed.length > 0)) {
    const retry = !streaming && actions && canRetryAnalysis(steps, actions);
    return (
      <div className="chat-activity">
        <div aria-live="polite">{list}</div>
        {retry && (
          <Button size="md" mih={48}
            onClick={() => void actions.sendMessage('도면을 첨부했어요. 분석해 주세요.')}>
            도면만 다시 분석
          </Button>
        )}
      </div>
    );
  }
  // 한 단계뿐이면 펼칠 것이 없다 — 그 단계를 그대로 한 줄로 둔다.
  if (steps.length === 1) return <div className="chat-activity">{list}</div>;
  const trouble = failed.length > 0 || doing;
  return (
    <details className="chat-activity" onToggle={(event) => revealOpened(event.currentTarget)}>
      <summary data-state={trouble ? 'failed' : undefined}>
        {trouble ? <IconAlertTriangle size={17} aria-hidden /> : <IconCheck size={17} aria-hidden />}
        <span>{activitySummary(steps)}</span>
        <IconChevronDown size={17} aria-hidden />
      </summary>
      {list}
    </details>
  );
}
