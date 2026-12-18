import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@/test-utils';

import type { ChatMessage } from '@/components/a2ui';
import type { SessionResponse } from '@/lib/sessions/api';

import { FollowUpQuestions } from './FollowUpQuestions';

afterEach(cleanup);

const QUESTIONS = ['어떤 도면을 준비하면 되나요?', '행위허가는 어떻게 받나요?'];
const draft = { id: 's', status: 'draft', has_report: false } as SessionResponse;
const answer = (extra: Partial<ChatMessage> = {}): ChatMessage => ({
  id: 'a', role: 'assistant', content: '비내력벽은 철거할 수 있어요.', createdAt: '',
  suggestedQuestions: QUESTIONS, ...extra
});
const row = () => screen.queryByRole('region', { name: '이어서 묻기' });
const show = (last: ChatMessage | undefined, session: SessionResponse = draft, send = vi.fn(async () => undefined)) => {
  const view = render(<FollowUpQuestions last={last} session={session} send={send} />);
  return { ...view, send };
};

describe('이어서 묻기', () => {
  it('에이전트가 이 답변에 붙인 질문만 버튼으로 보여 주고 누르면 그대로 보낸다', () => {
    const { send, container } = show(answer());
    expect(container.querySelector('section.chat-follow')).toBe(row());
    expect(screen.getAllByRole('button').map((b) => b.textContent)).toEqual(QUESTIONS);
    fireEvent.click(screen.getByRole('button', { name: QUESTIONS[1] }));
    expect(send).toHaveBeenCalledExactlyOnceWith(QUESTIONS[1]);
  });

  it('리포트가 있는 세션에서도 고정 문구 없이 에이전트 질문을 쓴다', () => {
    const report = { ...draft, status: 'report_ready', has_report: true, address_id: 'a' } as SessionResponse;
    show(answer({ suggestedQuestions: ['시공 전에 무엇을 확인하나요?', '서류는 무엇이 필요한가요?'] }), report);
    expect(screen.getAllByRole('button').map((b) => b.textContent))
      .toEqual(['시공 전에 무엇을 확인하나요?', '서류는 무엇이 필요한가요?']);
    expect(screen.queryByText('행위허가에 어떤 서류가 필요한가요?')).toBeNull();
  });

  it.each([
    ['제안 없음', answer({ suggestedQuestions: undefined })],
    ['빈 제안', answer({ suggestedQuestions: [] })],
    ['공백뿐인 제안', answer({ suggestedQuestions: [' ', ''] })],
    ['마지막이 사용자 메시지', answer({ role: 'user' })],
    ['메시지 없음', undefined]
  ])('에이전트가 제안하지 않으면 아무것도 그리지 않는다 (%s)', (_, last) => {
    const { container } = show(last);
    expect(container.querySelector('.chat-follow')).toBeNull();
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });

  it('겹치는 질문은 한 번만, 최대 세 개까지 보여 준다', () => {
    show(answer({ suggestedQuestions: ['가 질문이에요?', ' 가 질문이에요? ', '나 질문이에요?', '다 질문이에요?', '라 질문이에요?'] }));
    expect(screen.getAllByRole('button').map((b) => b.textContent))
      .toEqual(['가 질문이에요?', '나 질문이에요?', '다 질문이에요?']);
  });

  it.each([
    ['카드가 함께 뜬 답변', answer({ dynamics: [{ root: 'x', elements: {} }] }), draft],
    ['단일 카드 슬롯', answer({ dynamic: { kind: 'x', payload: {} } }), draft],
    ['고객에게 되묻는 답변', answer({ content: '어느 벽을 철거하시나요?' }), draft],
    ['본문 없는 답변', answer({ content: '  ' }), draft],
    ['상담 전환', answer(), { ...draft, status: 'handoff' }],
    ['상담 결정', answer(), { ...draft, completion_decision: 'HOLD_OR_HANDOFF' }],
    ['도면 재확인 필요', answer(), { ...draft, floorplan_needs_refresh: true }],
    ['검토 질문 진행 중', answer(), { ...draft, review_form: { status: 'questions' } }]
  ])('먼저 처리할 화면이 있으면 에이전트 질문이 있어도 숨긴다 (%s)', (_, last, session) => {
    show(last, session as SessionResponse);
    expect(row()).toBeNull();
  });
});
