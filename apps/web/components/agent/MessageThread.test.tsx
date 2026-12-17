import { cleanup, fireEvent, render, screen } from '@/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { A2uiComponent, ChatMessage } from '@/components/a2ui';
import { presentThreadCards } from '@/components/a2ui/presentation';

import { ChatActionsProvider } from './chat-actions';
import { MessageThread } from './MessageThread';

vi.mock('@/components/leads/QuickPrecheckConsultForm', () => ({
  QuickPrecheckConsultForm: ({ onSubmitted }: { onSubmitted: (value: unknown) => void }) => (
    <>
      <input aria-label="상담 내용" />
      <button onClick={() => onSubmitted({ phone: '010-****-0000', summary: { targets: [] } })}>신청하기</button>
    </>
  )
}));

afterEach(cleanup);

const form = (address = '첫 주소', session = 'current') => ({
  root: 'ch',
  elements: {
    ch: {
      type: 'ConsultationHandoff',
      props: { from_session: session, prefill_address: address }
    }
  }
});

function turn(id: string, ...dynamics: A2uiComponent[]): ChatMessage {
  return { id, role: 'assistant', content: '', createdAt: '', dynamics };
}

function thread(messages: ChatMessage[], hasConsultation = false, refreshSession = vi.fn()) {
  return (
    <ChatActionsProvider
      value={{ sessionId: 'current', busy: false, sendMessage: vi.fn(), hasConsultation, refreshSession }}
    >
      <MessageThread messages={messages} streaming={false} streamingText="" activity={[]} error={null} />
    </ChatActionsProvider>
  );
}

describe('대화 중 상담 신청', () => {
  it('결과에 가려진 신청서나 다른 세션으로 연결하지 않는다', () => {
    const rows = presentThreadCards([
      turn('a', form(), { type: 'JudgmentSummary', props: {} }),
      turn('b', form('첫 주소', 'previous')),
      { ...turn('c'), dynamics: undefined, dynamic: form() }
    ], 'thread');
    expect(rows[0]).toHaveLength(1);
    expect(rows[1]?.[0]?.consultation?.duplicate).toBe(false);
    expect(rows[2]?.[0]?.consultation?.duplicate).toBe(false);
    expect(rows[1]?.[0]?.consultation?.id).not.toBe(rows[2]?.[0]?.consultation?.id);
  });

  it('다시 띄워도 첫 신청서의 입력을 유지하고 같은 신청서로 이동한다', () => {
    const start = turn('a', form());
    const { rerender } = render(thread([start]));
    const input = screen.getByLabelText('상담 내용');
    fireEvent.input(input, { target: { value: '거실과 주방 사이' } });
    const repeat = {
      kind: 'consultation-handoff',
      payload: { prefill_address: '첫 주소 ', from_session: 'current', reason: '추가 안내' }
    };
    rerender(thread([start, turn('b', repeat, form())]));
    expect(screen.getByLabelText('상담 내용')).toBe(input);
    expect((input as HTMLInputElement).value).toBe('거실과 주방 사이');
    const jump = screen.getByRole('button', { name: '기존 상담 신청서 보기' });
    fireEvent.click(jump);
    expect(document.activeElement?.id).toEqual(jump.getAttribute('aria-controls'));
    expect(document.activeElement?.contains(input)).toBe(true);
    expect(jump.getAttribute('aria-controls')).not.toContain('첫 주소');
  });

  it('제출 성공 후에는 새 응답이 와도 처음의 접수 안내를 보존한다', () => {
    const refresh = vi.fn();
    const start = turn('a', form());
    const { rerender } = render(thread([start], false, refresh));
    fireEvent.click(screen.getByText('신청하기'));
    expect(refresh).toHaveBeenCalledOnce();
    rerender(thread([start, turn('b', form())], true));
    expect(screen.getByText('상담을 신청했어요')).toBeTruthy();
    expect(screen.queryByLabelText('상담 내용')).toBeNull();
    fireEvent.click(screen.getByText('다른 내용으로 상담 신청하기'));
    expect((screen.getByLabelText('상담 내용') as HTMLInputElement).value).toBe('');
  });

  it('기존 접수 기록을 알려 주고 다른 내용으로 새 신청을 허용한다', () => {
    render(thread([turn('a', form())], true));
    expect(screen.getByText(/신청한 기록/)).toBeTruthy();
    expect(screen.queryByLabelText('상담 내용')).toBeNull();
    fireEvent.click(screen.getByText('다른 내용으로 상담 신청하기'));
    expect(screen.getByLabelText('상담 내용')).toBeTruthy();
  });

  it('뒤늦은 접수 기록이나 다른 집의 카드로 원래 작성 내용을 지우지 않는다', () => {
    const start = turn('a', form());
    const { rerender } = render(thread([start]));
    const input = screen.getByLabelText('상담 내용');
    fireEvent.input(input, { target: { value: '추가 내용' } });
    rerender(thread([start, turn('b', form('다른 주소'))], true));
    expect((screen.getByLabelText('상담 내용') as HTMLInputElement).value).toBe('추가 내용');
    expect(screen.getByText(/신청한 기록/)).toBeTruthy();
    expect(screen.queryByText('기존 상담 신청서 보기')).toBeNull();
  });
});
