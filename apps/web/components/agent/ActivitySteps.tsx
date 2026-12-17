'use client';

import { Button, VisuallyHidden } from '@mantine/core';
import { IconAlertTriangle, IconCheck, IconChevronDown, IconCircle, IconClock } from '@tabler/icons-react';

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
            : <IconClock size={17} aria-hidden />}
          <span>
            <VisuallyHidden>{status === 'succeeded' ? '완료' : status === 'failed' ? '확인 필요' : '진행 중'} </VisuallyHidden>
            {text}
          </span>
        </li>
      ))}
      {planned.map(({ content, status }, index) => (
        <li key={index} data-state={status === 'pending' ? 'pending' : 'started'}>
          {status === 'pending' ? <IconCircle size={16} aria-hidden /> : <IconClock size={17} aria-hidden />}
          <span>{status === 'pending' ? '예정' : '진행 중'} · {content}</span>
        </li>
      ))}
    </ol>
  );
}

/** 실제로 받은 단계와 앞으로 할 일만 나열한다. 완료한 활동은 한 줄만 남긴다. */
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
  const last = steps.at(-1);
  if (!last && !planned.length) return null;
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
  const summary = failed.length || doing
    ? '확인이 필요한 단계가 있어요'
    : last?.text || '작업을 마쳤어요';
  return (
    <details className="chat-activity">
      <summary>
        {failed.length || doing ? <IconAlertTriangle size={17} aria-hidden /> : <IconCheck size={17} aria-hidden />}
        <span>{summary} · {steps.length}단계</span>
        <IconChevronDown size={17} aria-hidden />
      </summary>
      {list}
    </details>
  );
}
