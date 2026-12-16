import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import type { ChatMessage } from '@/components/a2ui';
import { ChatActionsProvider } from './chat-actions';
import { MessageThread } from './MessageThread';

const { search, send } = vi.hoisted(() => ({ search: vi.fn(), send: vi.fn() }));
vi.mock('@/lib/sessions/work-floorplans', () => ({
  searchWorkFloorplans: search,
  isStaleFloorplan: () => false
}));
vi.mock('@/components/leads/QuickPrecheckConsultForm', () => ({
  QuickPrecheckConsultForm: () => <span>상담 양식</span>
}));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

function request(revision = 'needs_address', id = 'plan'): ChatMessage {
  return {
    id, role: 'assistant', content: '', createdAt: '',
    dynamics: [{
      root: 'fp',
      elements: { fp: { type: 'FloorplanRequest', props: {
        prior_asset_id: null, work_address_revision: revision
      } } }
    }]
  };
}
const ask: ChatMessage = {
  id: 'ask', role: 'user', content: '연락처가 필요한가요?', createdAt: ''
};
const reply: ChatMessage = {
  id: 'reply', role: 'assistant', content: '없어도 시작할 수 있어요.', createdAt: ''
};
const resume = '평면도 찾기 이어가기';

function conversation(messages: ChatMessage[], busy = false, asset: string | null = null) {
  return (
    <ChatActionsProvider value={{
      sessionId: 'session', sendMessage: send, busy, selectedFloorplanAssetId: asset
    }}>
      <MessageThread
        messages={messages} streaming={busy} streamingText="" activity={[]} error={null}
      />
    </ChatActionsProvider>
  );
}

describe('평면도를 찾다가 다른 질문을 하면', () => {
  it('작성하던 단지명을 유지하고 최신 답변에서 기존 검색창으로 돌아간다', () => {
    const first = request();
    const { rerender } = render(conversation([first]));
    const input = screen.getByLabelText('지역과 아파트 이름') as HTMLInputElement;
    fireEvent.change(input, { target: { value: '가상구 테스트단지' } });
    rerender(conversation([first, ask], true));
    expect(screen.queryByText(resume)).toBeNull();
    expect(input.disabled).toBe(true);
    rerender(conversation([first, ask, reply]));
    fireEvent.click(screen.getByText(resume));
    expect(screen.getByLabelText('지역과 아파트 이름')).toBe(input);
    expect(input.value).toBe('가상구 테스트단지');
    expect(document.activeElement?.contains(input)).toBe(true);
    expect(input.disabled).toBe(false);
    expect(search).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it('이미 조회한 경우 이어가기나 새 답변으로 중복 조회하지 않는다', async () => {
    search.mockResolvedValue({ status: 'unverified', candidates: [] });
    const first = request('saved');
    const { rerender } = render(conversation([first]));
    const retry = await screen.findByText('다시 찾기');
    rerender(conversation([first, ask, reply]));
    fireEvent.click(screen.getByText(resume));
    expect(screen.getByText('다시 찾기')).toBe(retry);
    expect(search).toHaveBeenCalledTimes(1);
  });

  it('과거 대화를 열 때 자동 검색하지 않고 명시적으로 누른 뒤에만 마지막 주소를 조회한다', async () => {
    search.mockResolvedValue({ status: 'no_match', candidates: [] });
    render(conversation([request('old'), request('last', 'recent'), ask, reply]));
    await new Promise((r) => setTimeout(r, 20));
    expect(search).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(resume));
    await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
    expect(search).toHaveBeenCalledWith('session', 'last', expect.any(AbortSignal));
    expect(send).not.toHaveBeenCalled();
    await screen.findByText(/이 주소로 바로 보여 드릴/);
  });

  it('이미 첨부했거나 상담으로 전환한 뒤에 과거 주소를 다시 열지 않는다', () => {
    const first = request();
    const { rerender } = render(conversation([first, ask, reply], false, 'asset'));
    expect(screen.queryByText(resume)).toBeNull();
    const consult = { ...reply, dynamics: [{ kind: 'consultation-handoff', payload: {} }] };
    rerender(conversation([first, ask, consult]));
    expect(screen.getByText('상담 양식')).toBeTruthy();
    expect(screen.queryByText(resume)).toBeNull();
    expect(screen.queryByLabelText('지역과 아파트 이름')).toBeNull();
    expect(search).not.toHaveBeenCalled();
  });
});
