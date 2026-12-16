import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import type { ChatMessage } from '@/components/a2ui';
import { latestPlanRequest, presentThreadCards } from '@/components/a2ui/presentation';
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
  it('상담·복수 카드·재첨부 요청 너머의 같은 주소는 별도 단계로 보존한다', () => {
    const first = request('same');
    const last = request('same', 'last');
    const handoff = { kind: 'consultation-handoff', payload: {} };
    const retry = { type: 'FloorplanRequest', props: { prior_asset_id: 'file', work_address_revision: 'same' } };
    for (const dynamics of [[handoff], [retry], [handoff, ...(first.dynamics ?? [])]]) {
      const turns = [first, { ...reply, dynamics }, last];
      const cards = presentThreadCards(turns, 'dialog');
      expect(cards.map((row) => row.length)).toEqual([1, dynamics.length, 1]);
      expect(latestPlanRequest(cards)).toBe(2);
    }
  });

  it('같은 단지로 돌아와도 다른 주소에 쓰던 값을 가져오지 않고 대화 이력을 보존한다', () => {
    const turns = [request('a'), request('b', 'second'), request('a', 'last')];
    const cards = presentThreadCards(turns, 'dialog');
    expect(cards.map((row) => row.length)).toEqual([0, 0, 1]);
    expect(latestPlanRequest(cards)).toBe(2);
    expect(turns.every((turn) => turn.dynamics?.length === 1)).toBe(true);
  });

  it('같은 검색을 다시 제안해도 단지명과 검색창을 한 개만 유지한다', () => {
    const first = request();
    const { rerender } = render(conversation([first]));
    const input = screen.getByLabelText('지역과 아파트 이름') as HTMLInputElement;
    fireEvent.change(input, { target: { value: '가상구 테스트단지' } });
    rerender(conversation([first, ask], true));
    rerender(conversation([first, ask, { ...request('needs_address', 'again'), content: '계속 찾을 수 있어요.' }]));
    expect(screen.getByLabelText('지역과 아파트 이름')).toBe(input);
    expect(screen.getByText('계속 찾을 수 있어요.')).toBeTruthy();
    expect(screen.queryByText('이미지 선택')).toBeNull();
    fireEvent.click(screen.getByText(resume));
    expect(document.activeElement?.contains(input)).toBe(true);
    expect(input.value).toBe('가상구 테스트단지');
    expect(search).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it('같은 주소에서 도면 요청을 반복해도 조회 결과와 업로드 대기 파일을 그대로 둔다', async () => {
    search.mockResolvedValue({ status: 'no_match', candidates: [] });
    const first = request('saved');
    const { rerender, container } = render(conversation([first]));
    const drop = await screen.findByTestId('floorplan-dropzone');
    const file = new File(['x'], 'plan.png', { type: 'image/png' });
    fireEvent.change(container.querySelector('input[type="file"]')!, { target: { files: [file] } });
    rerender(conversation([first, ask, reply, request('saved', 'again')]));
    fireEvent.click(screen.getByText(resume));
    expect(screen.getByTestId('floorplan-dropzone')).toBe(drop);
    expect(screen.getByText('plan.png')).toBeTruthy();
    expect(container.querySelectorAll('input[type="file"]')).toHaveLength(1);
    expect(search).toHaveBeenCalledTimes(1);
    expect(send).not.toHaveBeenCalled();
  });

  it('주소가 바뀌면 이전 검색을 닫고 새 주소로 한 번만 조회한다', async () => {
    search.mockResolvedValue({ status: 'no_match', candidates: [] });
    const first = request();
    const { rerender } = render(conversation([first]));
    const input = screen.getByLabelText('지역과 아파트 이름');
    fireEvent.change(input, { target: { value: '이전 단지' } });
    rerender(conversation([first, ask, request('different', 'new')]));
    await screen.findByText(/맞는 준공도면이 없어요/);
    expect(screen.queryByDisplayValue('이전 단지')).toBeNull();
    expect(screen.queryByText(resume)).toBeNull();
    expect(screen.getAllByText('이미지 선택')).toHaveLength(1);
    expect(search).toHaveBeenCalledTimes(1);
    expect(search).toHaveBeenCalledWith('session', 'different', expect.any(AbortSignal));
  });

  it('다시 연 대화에서 반복된 검색은 이어가기를 누르기 전까지 요청하지 않는다', async () => {
    search.mockResolvedValue({ status: 'no_match', candidates: [] });
    render(conversation([request('saved'), ask, request('saved', 'again')]));
    expect(search).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(resume));
    await screen.findByText(/맞는 준공도면이 없어요/);
    expect(search).toHaveBeenCalledTimes(1);
  });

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
    const consult = await screen.findByRole('button', { name: '전문가 상담' });
    rerender(conversation([first, ask, reply]));
    fireEvent.click(screen.getByText(resume));
    expect(screen.getByRole('button', { name: '전문가 상담' })).toBe(consult);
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
    await screen.findByText(/맞는 준공도면이 없어요/);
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
