import { IconArrowUpRight } from '@tabler/icons-react';

import type { ChatMessage } from '@/components/a2ui';
import type { SessionResponse } from '@/lib/sessions/api';

export function FollowUpQuestions({ last, session, send }: {
  last?: ChatMessage;
  session: SessionResponse;
  send: (text: string) => Promise<void>;
}) {
  // 질문은 에이전트가 이 답변에 맞춰 제안한 것만 쓴다. 제안이 없으면 아무것도 그리지 않는다.
  // 주소 선택, 도면 조작, 확인 질문과 상담이 먼저다. 실제 답변 뒤에만 바로 이어서 물을 수 있다.
  if (last?.role !== 'assistant' || !last.content.trim() || last.dynamics?.length || last.dynamic ||
      session.status === 'handoff' || session.completion_decision === 'HOLD_OR_HANDOFF' ||
      session.floorplan_needs_refresh || /[?？]\s*$/.test(last.content)) return null;
  // 확인 질문 패널이 열려 있으면 그 답이 먼저다. 그 밖의 단계에서는 에이전트 제안을 그대로 보여 준다.
  if (!session.has_report && session.review_form) return null;

  const questions = [...new Set(
    (last.suggestedQuestions ?? []).map((question) => question.trim()).filter(Boolean)
  )].slice(0, 3);
  if (questions.length === 0) return null;
  return (
    <section className="chat-follow" aria-label="이어서 묻기">
      {questions.map((question) => (
        <button key={question} type="button" onClick={() => void send(question)}>
          {question}<IconArrowUpRight size={18} aria-hidden />
        </button>
      ))}
    </section>
  );
}
