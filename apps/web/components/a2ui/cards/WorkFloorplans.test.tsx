import { MantineThemeProvider, Modal } from '@mantine/core';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import { ChatActionsProvider, CurrentAssistantTurn } from '@/components/agent/chat-actions';
import { FloorplanRequestCard } from './FloorplanRequestCard';

const { post, sendMessage, refreshSession, searchAddress } = vi.hoisted(() => ({
  post: vi.fn(), sendMessage: vi.fn(), refreshSession: vi.fn(), searchAddress: vi.fn()
}));
vi.mock('@/lib/leads/api', () => ({ searchAddress }));
vi.mock('@/lib/api-client', () => ({ apiClient: { post } }));
vi.mock('@/lib/analytics/sessions-funnel', () => ({ trackPrecheckFloorplanAttach: vi.fn() }));
vi.mock('@/lib/sessions/api', () => ({ getSession: vi.fn(), createFloorplanAsset: vi.fn() }));
vi.mock('@/lib/sessions/upload', () => ({ uploadSessionFloorplan: vi.fn(), deleteSessionFloorplan: vi.fn() }));
vi.mock('@/lib/leads/ensure-anonymous-session', () => ({ ensureAnonymousSession: vi.fn() }));

// 확대창 닫기 직후 테스트가 끝나도 jsdom 해제 뒤에 전환 콜백이 남지 않게 한다.
// 실제 Modal의 포털과 버튼, 키보드 동작은 그대로 사용한다.
const previewTheme = {
  components: {
    Modal: Modal.extend({ defaultProps: { transitionProps: { duration: 0, exitDuration: 0 } } })
  }
};

const candidate = { kind: 'as_built', preview_base64: '/9j/AA==', token: 'private-token' };
const found = {
  data: {
    status: 'found',
    candidates: [
      candidate,
      { ...candidate, token: 'duplicate' },
      { ...candidate, preview_base64: '/9j/BB==' },
      { kind: 'before', preview_base64: '/9j/CC==', token: 'other' }
    ]
  }
};

function card({ active = true, prior = null, preview = false, revision = 'revision' }:
  { active?: boolean; prior?: string | null; preview?: boolean; revision?: string } = {}) {
  return (
    <ChatActionsProvider value={{
      sessionId: 'session', busy: false, refreshSession, sendMessage,
      selectedFloorplanAssetId: prior, simulateUploads: preview
    }}>
      <CurrentAssistantTurn.Provider value={active}>
        <MantineThemeProvider theme={previewTheme}>
          <FloorplanRequestCard payload={{ prior_asset_id: prior, work_address_revision: revision }} />
        </MantineThemeProvider>
      </CurrentAssistantTurn.Provider>
    </ChatActionsProvider>
  );
}
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

async function openPlan() {
  fireEvent.click(await screen.findByRole('button', { name: '평면도 1 · 준공 당시 비교하기' }));
  const img = await screen.findByRole('img', { name: /준공 당시 미리보기/ });
  const confirm = screen.getByRole('button', { name: '같은 구조예요. 분석하기' }) as HTMLButtonElement;
  return { img, confirm };
}

describe('평면도 선택', () => {
  it('주소가 없는 첫 요청도 주소 찾기와 상담을 제공하고 빈 주소로 조회하지 않는다', async () => {
    render(card({ revision: 'needs_address' }));
    expect(screen.getByText(/평면도가 없어도.*지역과 아파트 이름.*동·호수/)).toBeTruthy();
    expect(screen.getByRole('button', {name: '주소 찾기'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: '도면 없이 상담하는 방법 보기'}));
    expect(sendMessage).toHaveBeenCalledWith(expect.stringContaining('도면 없이 상담'));
    expect(post).not.toHaveBeenCalled();
  });

  it('자동 참고도는 실물 일치 확인 전에는 분석하지 않는다', async () => {
    post.mockResolvedValueOnce({data: {status:'found', candidates:[{...candidate,kind:'layout'}]}});
    render(card());
    fireEvent.click(await screen.findByRole('button',{name:/AI 참고도 비교하기/}));
    expect(await screen.findByText(/다시 그린 참고도/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'돌아가기'}));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
    expect(sendMessage).not.toHaveBeenCalled();
  });
  it('중복을 한 번만 보여 주고, 크게 확인한 뒤 선택해야 분석한다', async () => {
    post.mockResolvedValueOnce(found).mockResolvedValueOnce({ data: { id: 'asset' } });
    render(card());
    expect(await screen.findByText(/평면도 2개를 찾았어요/)).toBeTruthy();
    expect(screen.getAllByRole('button', { name: /비교하기/ })).toHaveLength(2);
    expect(screen.getByTestId('floorplan-dropzone')).toBeTruthy();
    expect(post).toHaveBeenCalledWith('/sessions/session/work-floorplans/search',
      { address_revision: 'revision' }, { signal: expect.any(AbortSignal) });
    const { img, confirm } = await openPlan();
    expect(confirm.disabled).toBe(true);
    fireEvent.load(img);
    expect(confirm.disabled).toBe(false);
    expect(post).toHaveBeenCalledTimes(1);
    fireEvent.click(confirm);
    await waitFor(() => expect(sendMessage).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenLastCalledWith(
      '/sessions/session/work-floorplans/select', { token: candidate.token }, { timeout: 55_000 }
    );
    expect(refreshSession).toHaveBeenCalledTimes(1);
    expect(sendMessage).toHaveBeenCalledWith('도면을 첨부했어요. 분석해 주세요.', expect.any(Function));
    expect(screen.getByText('평면도를 받았어요')).toBeTruthy();
  });

  it('후보가 있더라도 첨부하지 않고 다른 주소를 찾을 수 있다', async () => {
    post.mockResolvedValueOnce(found);
    render(card());
    fireEvent.click(await screen.findByRole('button', { name: '다른 주소로 찾기' }));
    expect(screen.getByLabelText('지역과 아파트 이름')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '주소 찾기 닫기' }));
    expect(screen.queryByLabelText('지역과 아파트 이름')).toBeNull();
    expect(sendMessage).not.toHaveBeenCalled();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('열리지 않는 도면으로 분석을 시작하지 않는다', async () => {
    post.mockResolvedValueOnce(found);
    render(card());
    const { img, confirm } = await openPlan();
    fireEvent.error(img);
    expect(confirm.disabled).toBe(true);
    expect(screen.getByText(/미리보기를 열지 못했어요/)).toBeTruthy();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('등록 이후 대화 요청이 실패하면 도면 선택 없이 분석만 다시 요청한다', async () => {
    post.mockResolvedValueOnce(found).mockResolvedValueOnce({ data: { id: 'asset' } });
    sendMessage.mockImplementationOnce((_text, onFailure) => onFailure());
    render(card());
    const { img, confirm } = await openPlan();
    fireEvent.load(img);
    fireEvent.click(confirm);
    fireEvent.click(await screen.findByRole('button', { name: '분석 다시 요청하기' }));
    await waitFor(() => expect(sendMessage).toHaveBeenCalledTimes(2));
    expect(post).toHaveBeenCalledTimes(2);
  });

  it('검색에 실패해도 직접 올리기는 유지하고 기술 오류를 노출하지 않는다', async () => {
    post.mockRejectedValueOnce(new Error('internal'));
    render(card());
    expect(await screen.findByText(/지금은 평면도를 불러오기 어려워요/)).toBeTruthy();
    expect(screen.queryByText(/internal/)).toBeNull();
    expect(screen.getByTestId('floorplan-dropzone')).toBeTruthy();
  });

  it('만료된 선택 토큰은 재전송하지 않고 다시 검색할 수 있다', async () => {
    post.mockResolvedValueOnce(found)
      .mockRejectedValueOnce({ isAxiosError: true, response: { status: 409 } })
      .mockResolvedValueOnce({ data: { status: 'unverified', candidates: [] } });
    render(card());
    const { img, confirm } = await openPlan();
    fireEvent.load(img);
    fireEvent.click(confirm);
    fireEvent.click(await screen.findByRole('button', { name: '다시 찾기' }));
    expect(await screen.findByText(/지금 바로 보여 드릴 수 있는 평면도/)).toBeTruthy();
    expect(screen.getByTestId('floorplan-dropzone')).toBeTruthy();
    expect(sendMessage).not.toHaveBeenCalled();
    expect(post).toHaveBeenCalledTimes(3);
  });

  it('이전 주소의 서명이 만료되면 주소 찾기와 직접 첨부를 함께 안내한다', async () => {
    post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 409 } });
    render(card());
    expect(await screen.findByText(/이전 검색이 만료/)).toBeTruthy();
    expect(screen.getByLabelText('지역과 아파트 이름')).toBeTruthy();
    expect(screen.getByTestId('floorplan-dropzone')).toBeTruthy();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('주소 조회 중에는 진행을 알리고 중복 요청을 막은 뒤 다시 입력할 수 있다', async () => {
    let finish!: () => void;
    searchAddress.mockImplementationOnce(() => new Promise((resolve) => {
      finish = () => resolve({ total_count: 0, items: [] });
    }));
    render(card({ revision: 'needs_address' }));
    const input = screen.getByLabelText('지역과 아파트 이름') as HTMLInputElement;
    const submit = screen.getByRole('button', { name: '주소 찾기' }) as HTMLButtonElement;
    fireEvent.change(input, { target: { value: '가상구 테스트' } });
    fireEvent.click(submit);
    expect(screen.getByText('주소를 찾고 있어요.').getAttribute('role')).toBe('status');
    expect(submit.getAttribute('aria-busy')).toBe('true');
    expect(input.disabled && submit.disabled).toBe(true);
    fireEvent.click(submit);
    fireEvent.submit(submit.form!);
    expect(searchAddress).toHaveBeenCalledOnce();
    finish();
    await screen.findByText(/검색 결과가 없어요/);
    expect(screen.queryByText('주소를 찾고 있어요.')).toBeNull();
    expect(submit.getAttribute('aria-busy')).toBe('false');
    expect(input.disabled || submit.disabled).toBe(false);
    expect(input.value).toBe('가상구 테스트');
    expect(sendMessage).not.toHaveBeenCalled();
  });
  it('주소가 부족하면 선택한 도로명주소만 대화로 보낸다', async () => {
    post.mockResolvedValueOnce({ data: { status: 'needs_address', candidates: [] } });
    searchAddress.mockResolvedValueOnce({ total_count: 1, items: [
      { road_addr_part1: '서울 강서구 가상로 12', bd_nm: '가상아파트' }
    ] });
    render(card());
    fireEvent.change(await screen.findByLabelText('지역과 아파트 이름'), { target: { value: '강서구 가상' } });
    fireEvent.click(screen.getByRole('button', { name: '주소 찾기' }));
    const option = await screen.findByRole('button', { name: /가상로 12/ });
    expect(sendMessage).not.toHaveBeenCalled();
    fireEvent.click(option);
    expect(sendMessage).toHaveBeenCalledWith(
      '이 주소로 평면도를 찾아 주세요. 서울 강서구 가상로 12 (가상아파트)', undefined,
      { road_address: '서울 강서구 가상로 12', apartment_name: '가상아파트' }
    );
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('과거 카드, 재업로드, 미리보기, 서명 없는 카드는 검색하지 않는다', async () => {
    const view = render(card({ active: false }));
    view.rerender(card({ prior: 'asset' }));
    view.rerender(card({ preview: true }));
    view.rerender(card({ revision: '' }));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(post).not.toHaveBeenCalled();
  });

  it('새로운 주소가 오면 이전 검색을 중단하고 미확인과 미발견을 구분한다', async () => {
    post.mockImplementationOnce(() => new Promise(() => {}))
      .mockResolvedValueOnce({ data: { status: 'no_match', candidates: [] } });
    const view = render(card());
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    const signal = post.mock.calls[0]![2].signal;
    view.rerender(card({ revision: 'changed' }));
    expect(signal.aborted).toBe(true);
    expect(await screen.findByText(/이 주소로 바로 보여 드릴 평면도/)).toBeTruthy();
    expect(screen.getByTestId('floorplan-dropzone')).toBeTruthy();
  });
});
