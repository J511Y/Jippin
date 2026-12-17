import { IconArrowUpRight } from '@tabler/icons-react';

import type { ChatMessage } from '@/components/a2ui';
import type { SessionResponse } from '@/lib/sessions/api';

export function FollowUpQuestions({ last, session, send }: {
  last?: ChatMessage;
  session: SessionResponse;
  send: (text: string) => Promise<void>;
}) {
  // 주소 선택, 도면 조작, 확인 질문과 상담이 먼저다. 실제 답변 뒤에만 바로 이어서 물을 수 있다.
  if (last?.role !== 'assistant' || !last.content.trim() || last.dynamics?.length || last.dynamic ||
      session.status === 'handoff' || session.completion_decision === 'HOLD_OR_HANDOFF' ||
      session.floorplan_needs_refresh || /[?？]\s*$/.test(last.content)) return null;
  if (!session.has_report && (
    session.review_form || session.register_state || session.selected_floorplan_asset_id ||
    session.address_id || session.status !== 'draft'
  )) return null;

  const questions = session.has_report
    ? ['시공 전에 무엇을 확인해야 하나요?', '행위허가에 어떤 서류가 필요한가요?']
    : ['어떤 도면을 준비하면 되나요?', '행위허가는 어떻게 받나요?'];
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
