import { afterAll, afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';

const mocks = vi.hoisted(() => {
  vi.stubEnv('NEXT_PUBLIC_AGENT_ENABLED', 'true');
  return {
    createSession: vi.fn(),
    getSession: vi.fn(),
    send: vi.fn()
  };
});

vi.mock('@/lib/leads/ensure-anonymous-session', () => ({
  ensureAnonymousSession: vi.fn(async () => ({}))
}));
vi.mock('@/lib/sessions/api', () => ({ ...mocks, warmupSegmentation: vi.fn() }));
vi.mock('@/lib/analytics/sessions-funnel', () => ({
  trackPrecheckSessionStart: vi.fn(),
  trackPrecheckAddressSelect: vi.fn()
}));
vi.mock('@/lib/agent/useAgentStream', () => ({
  useAgentStream: () => ({
    messages: [], activity: [], plan: [], status: 'idle', historyState: 'ready',
    streamingText: '', error: null, send: mocks.send
  })
}));
vi.mock('@/components/a2ui', () => ({ A2uiSurface: () => null }));

import { MessageComposer } from './MessageComposer';
import { SessionChat } from './SessionChat';
import { AddressCandidatesCard } from '@/components/a2ui/cards/AddressCandidatesCard';
import { ChatActionsProvider } from './chat-actions';

afterAll(() => vi.unstubAllEnvs());

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
  window.history.replaceState(null, '', '/');
});

const input = () => screen.getByRole('textbox', { name: '메시지 입력' }) as HTMLTextAreaElement;
const submit = () => fireEvent.click(screen.getByRole('button', { name: '메시지 보내기' }));

describe('사전검토 대화', () => {
  it('주소 후보를 단지명으로 구분해 키보드로 선택할 수 있는 버튼으로 표시한다', () => {
    const candidate = { id: 'a', building_name: '별빛아파트', road_address: '별빛로 10' };
    render(
      <ChatActionsProvider value={{ busy: false, sessionId: 's1', sendMessage: mocks.send }}>
        <AddressCandidatesCard payload={{ candidates: [candidate] }} />
      </ChatActionsProvider>
    );
    fireEvent.click(screen.getByRole('button', { name: /별빛로 10 별빛아파트/ }));
    expect(mocks.send).toHaveBeenCalledOnce();
  });
  it('세션 생성에 실패해도 첫 질문을 보존하고 재시도 때 한 번만 보낸다', async () => {
    mocks.createSession.mockRejectedValueOnce(new Error()).mockResolvedValueOnce({ id: 's1' });
    mocks.getSession.mockResolvedValue({ address_id: null, has_report: false });
    render(<SessionChat />);
    fireEvent.change(input(), { target: { value: '발코니를 넓히고 싶어요' } });
    submit();
    await screen.findByRole('alert');
    expect(input().value).toBe('발코니를 넓히고 싶어요');
    submit();
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce());
    expect(mocks.send).toHaveBeenCalledWith('발코니를 넓히고 싶어요');
    expect(screen.getByText('주소 확인').getAttribute('aria-current')).toBe('step');
  });

  it('도면 없이도 질문으로 시작하고, 저장된 주소가 있으면 도면 단계가 표시된다', async () => {
    mocks.createSession.mockResolvedValue({ id: 's1' });
    mocks.getSession.mockResolvedValue({ address_id: 'a1', has_report: false });
    render(<SessionChat />);
    fireEvent.click(screen.getByRole('button', { name: /도면이 없어요/ }));
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce());
    expect(screen.getByText('도면 선택').getAttribute('aria-current')).toBe('step');
  });

  it('도면이 저장되어도 리포트가 준비되기 전까지는 사전검토로 표시한다', async () => {
    mocks.getSession.mockResolvedValue({
      address_id: 'a1', selected_floorplan_asset_id: 'f', has_report: false
    });
    render(<SessionChat sessionId="s" />);
    expect((await screen.findByText('사전검토')).getAttribute('aria-current')).toBe('step');
    expect(screen.queryByText('리포트 보기')).toBeNull();
  });

  it('마지막 질문은 검토 후 전송하고 새 초안을 덮어쓰지 않는다', () => {
    render(<MessageComposer onSend={mocks.send} recoverText="이전 질문" />);
    fireEvent.click(screen.getByRole('button', { name: '마지막 질문 불러오기' }));
    expect(input().value).toBe('이전 질문');
    expect(document.activeElement).toBe(input());
    expect(mocks.send).not.toHaveBeenCalled();
    fireEvent.change(input(), { target: { value: '수정한 질문' } });
    expect(screen.queryByText('마지막 질문 불러오기')).toBeNull();
    fireEvent.keyDown(input(), { key: 'Enter', keyCode: 229 });
    expect(mocks.send).not.toHaveBeenCalled();
    submit();
    expect(mocks.send).toHaveBeenCalledWith('수정한 질문');
  });
});
