import { cleanup, fireEvent, render, screen, within } from '@/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ChatActivityStep, ChatMessage } from '@/components/a2ui';

import { ActivitySteps, activitySummary } from './ActivitySteps';
import { ChatActionsProvider } from './chat-actions';
import { MessageThread } from './MessageThread';

afterEach(cleanup);

const done = (id: string, text: string): ChatActivityStep => ({ id, status: 'succeeded', text });
const failed = (id: string, text: string): ChatActivityStep => ({ id, status: 'failed', text });
const search = done('a', '주소 검색을 마쳤어요');
const confirmed = done('b', '주소를 확인했어요');
const unconfirmed = failed('c', '주소 확인 단계를 마치지 못했어요');

function thread(messages: ChatMessage[], extra: Partial<Parameters<typeof MessageThread>[0]> = {}) {
  return (
    <ChatActionsProvider value={{ sessionId: 's', busy: false, sendMessage: vi.fn() }}>
      <MessageThread messages={messages} streaming={false} streamingText="" activity={[]} error={null} {...extra} />
    </ChatActionsProvider>
  );
}

const say = (id: string, role: 'user' | 'assistant', content: string, activity?: ChatActivityStep[]): ChatMessage =>
  ({ id, role, content, createdAt: '', activity });

describe('activitySummary', () => {
  it('몇 개를 했고 못 마친 것이 있는지만 말한다', () => {
    expect(activitySummary([search, confirmed])).toBe('작업 2개를 마쳤어요');
    expect(activitySummary([search, confirmed, unconfirmed])).toBe('작업 3개 중 1개를 마치지 못했어요');
    expect(activitySummary([unconfirmed, failed('d', '도면 분석을 마치지 못했어요')])).toBe('작업 2개를 마치지 못했어요');
  });
});

describe('턴별 작업 내역', () => {
  it('끝난 턴의 작업은 접힌 한 줄로 두고 제자리에서 순서대로 펼친다', () => {
    const { container } = render(<ActivitySteps steps={[search, confirmed, unconfirmed]} />);
    const details = container.querySelector('details.chat-activity') as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(details.querySelector('summary')?.textContent).toBe('작업 3개 중 1개를 마치지 못했어요');
    const items = within(details).getAllByRole('listitem', { hidden: true });
    expect(items.map((item) => item.dataset.state)).toEqual(['succeeded', 'succeeded', 'failed']);
    expect(items.map((item) => item.textContent)).toEqual([
      '완료 주소 검색을 마쳤어요', '완료 주소를 확인했어요', '실패 주소 확인 단계를 마치지 못했어요'
    ]);
  });

  it('한 단계뿐이면 펼침 없이 그 단계를 그대로 보여 주고, 작업이 없으면 아무것도 두지 않는다', () => {
    const one = render(<ActivitySteps steps={[unconfirmed]} />);
    expect(one.container.querySelector('details')).toBeNull();
    expect(one.container.querySelector('[data-state="failed"]')?.textContent).toBe('실패 주소 확인 단계를 마치지 못했어요');
    one.unmount();
    expect(render(<ActivitySteps steps={[]} />).container.querySelector('.chat-activity')).toBeNull();
  });

  it('작업은 각자의 답변에 붙고 대화 맨 아래에 따로 모으지 않는다', () => {
    const history = [
      say('q1', 'user', '주소 찾아 주세요'),
      say('a1', 'assistant', '후보를 찾았어요.', [search, confirmed]),
      say('q2', 'user', '이 주소예요'),
      say('a2', 'assistant', '도구 없이 답했어요.'),
      say('q3', 'user', '다시 확인해 주세요'),
      say('a3', 'assistant', '다음 질문을 드릴게요.', [search, done('e', '분석한 도면을 열었어요')])
    ];
    const { container, rerender } = render(thread(history));
    expect(screen.queryByText('지난 작업 보기')).toBeNull();
    expect(screen.queryByText('저장된 작업이 없어요.')).toBeNull();
    const turns = [...container.querySelectorAll('.chat-assistant')];
    expect(turns).toHaveLength(3);
    expect(turns.map((turn) => turn.querySelector('.chat-activity summary')?.textContent ?? null)).toEqual([
      '작업 2개를 마쳤어요', null, '작업 2개를 마쳤어요'
    ]);
    // 작업 줄은 그 턴의 답변 글보다 먼저 온다.
    const first = turns[0]!;
    const row = first.querySelector('.chat-activity')!;
    expect(row.compareDocumentPosition(within(first as HTMLElement).getByText('후보를 찾았어요.')) &
      Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // 펼쳐 둔 줄은 새 메시지가 와도 닫히거나 다른 턴으로 옮겨 가지 않는다.
    const opened = row as HTMLDetailsElement;
    opened.open = true;
    fireEvent(opened, new Event('toggle'));
    rerender(thread([...history, say('q4', 'user', '고마워요'), say('a4', 'assistant', '도움이 됐길 바라요.')]));
    expect(container.querySelector('.chat-assistant .chat-activity')).toBe(opened);
    expect(opened.open).toBe(true);
    expect(container.querySelectorAll('details.chat-activity[open]')).toHaveLength(1);
  });

  it('답변 없이 끝난 요청의 작업은 그 입력 바로 아래에 남긴다', () => {
    const { container } = render(thread([
      say('q1', 'user', '도면 분석해 주세요', [search, unconfirmed]),
      say('q2', 'user', '다시 해 주세요'),
      say('a2', 'assistant', '이번에는 확인했어요.')
    ]));
    const rows = [...container.querySelectorAll('.chat-thread > *')];
    expect(rows[0]?.textContent).toBe('도면 분석해 주세요');
    expect(rows[1]?.querySelector('.chat-activity summary')?.textContent).toBe('작업 2개 중 1개를 마치지 못했어요');
    expect(rows[2]?.textContent).toBe('다시 해 주세요');
  });

  it('진행 중에는 단계를 펼쳐 보여 주고 접힌 요약으로 바꾸지 않는다', () => {
    const { container } = render(thread([say('q', 'user', '주소 찾아 주세요')], {
      streaming: true,
      activity: [
        { id: 'a', toolName: 'search_address', status: 'succeeded', text: '주소 검색을 마쳤어요' },
        { id: 'b', toolName: 'confirm_address', status: 'started', text: '주소를 확인하고 있어요' }
      ]
    }));
    expect(container.querySelector('details.chat-activity')).toBeNull();
    const items = screen.getAllByRole('listitem');
    expect(items.map((item) => item.dataset.state)).toEqual(['succeeded', 'started']);
    expect(container.querySelector('[aria-live="polite"]')).toBeTruthy();
  });
});

describe('도면 분석을 기다리는 동안', () => {
  it('보통 걸리는 시간과 지난 시간을 함께 보여 준다', () => {
    const step: ChatActivityStep = {
      id: 'seg', status: 'started', text: '도면에서 벽과 공간을 찾고 있어요',
      wait: { startedAt: Date.now() - 20_000, retry: false }
    };
    const { container } = render(<ActivitySteps steps={[step]} streaming current />);
    expect(screen.getByText('보통 1분 안팎 걸려요.')).toBeTruthy();
    expect(container.querySelector('.chat-wait progress')).toBeTruthy();
    // 매초 바뀌는 숫자는 읽어 주지 않는다.
    expect(container.querySelector('.chat-wait__time')?.getAttribute('aria-hidden')).toBe('true');
  });

  it('다시 시도 중이면 그 사실을 알린다', () => {
    const step: ChatActivityStep = {
      id: 'seg', status: 'started', text: '분석이 오래 걸려 한 번 더 시도하고 있어요',
      wait: { startedAt: Date.now(), retry: true }
    };
    const { container } = render(<ActivitySteps steps={[step]} streaming current />);
    expect(screen.getByText('분석이 오래 걸려 한 번 더 시도하고 있어요')).toBeTruthy();
    expect(screen.getByText('처음 분석이 길어져 한 번 더 하고 있어요. 보통 1분 안팎 걸려요.')).toBeTruthy();
    expect(container.querySelector('.chat-wait')?.hasAttribute('data-retry')).toBe(true);
  });

  it('끝난 단계에는 대기 안내를 남기지 않는다', () => {
    const { container } = render(<ActivitySteps steps={[{
      id: 'seg', status: 'succeeded', text: '도면 분석을 마쳤어요', wait: { startedAt: 0, retry: true }
    }]} />);
    expect(container.querySelector('.chat-wait')).toBeNull();
  });
});
