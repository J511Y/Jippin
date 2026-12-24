import { MantineThemeProvider, Modal } from '@mantine/core';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@/test-utils';
import { ChatActionsProvider, CurrentAssistantTurn } from '@/components/agent/chat-actions';
import type { SessionResponse } from '@/lib/sessions/api';
import { FloorplanRequestCard } from './FloorplanRequestCard';

const { getSession, signed, post, sendMessage, refreshSession, searchAddress } = vi.hoisted(() => ({
  getSession: vi.fn(), signed: vi.fn(), post: vi.fn(), sendMessage: vi.fn(), refreshSession: vi.fn(), searchAddress: vi.fn()
}));
vi.mock('@/lib/leads/api', () => ({ searchAddress }));
vi.mock('@/lib/api-client', () => ({ apiClient: { post } }));
vi.mock('@/lib/analytics/sessions-funnel', () => ({ trackPrecheckFloorplanAttach: vi.fn() }));
vi.mock('@/lib/sessions/api', () => ({ getSession, getFloorplanAssetSignedUrl: signed, createFloorplanAsset: vi.fn() }));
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
      { ...candidate, preview_base64: '/9j/BB==', token: 'another' }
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
  vi.useRealTimers();
  vi.resetAllMocks();
});

async function openPlan() {
  const radio = await screen.findByRole('radio', { name: '도면 1' });
  fireEvent.click(radio);
  return { img: radio.querySelector('img')!, confirm: screen.getByRole('button', { name: '도면 1로 분석' }) };
}

function restored(withSession?: {
  id?: string;
  asset?: string | null;
  revision?: string;
  work?: boolean;
  active?: boolean;
  retired?: boolean;
}) {
  const row = withSession && {
    id: withSession.id ?? 'session',
    selected_floorplan_asset_id: withSession.asset ?? null,
    work_enabled: true,
    floorplan_needs_refresh: withSession.retired,
    work_attached: withSession.work ?? true,
    work_detail_revision: withSession.revision ?? 'revision',
    work_can_search: true
  };
  return (
    <ChatActionsProvider value={{
      sessionId: 'session',
      session: row as SessionResponse | undefined,
      selectedFloorplanAssetId: row?.selected_floorplan_asset_id,
      busy: false,
      refreshSession,
      sendMessage
    }}>
      <CurrentAssistantTurn.Provider value={withSession?.active ?? true}>
        <MantineThemeProvider theme={previewTheme}>
          <FloorplanRequestCard payload={withSession ? {
            prior_asset_id: null,
            work_address_revision: 'revision'
          } : {}} />
        </MantineThemeProvider>
      </CurrentAssistantTurn.Provider>
    </ChatActionsProvider>
  );
}

describe('이전 대화에서 도면 상태 복원', () => {
  it('세션 확인 전에는 직접 첨부를 열지 않고 동과 호수가 없으면 입력을 기다린다', async () => {
    let resolve!: (row: object) => void;
    getSession.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    render(restored());
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(screen.getByText('도면 정보를 확인하고 있어요.')).toBeTruthy();
    await act(async () => resolve({
      id: 'session', selected_floorplan_asset_id: null, work_enabled: true,
      work_detail_revision: 'address', work_can_search: false
    }));
    expect(await screen.findByLabelText('호수')).toBeTruthy();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(post).not.toHaveBeenCalled();
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('세션 확인 실패는 미보유가 아니다. 재시도 후 명시적으로 미보유일 때만 업로드를 열어 준다', async () => {
    getSession.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({
      id: 'session', selected_floorplan_asset_id: null, work_enabled: true,
      work_detail_revision: 'revision', work_can_search: true
    });
    post.mockResolvedValueOnce({ data: { status: 'no_match', candidates: [] } });
    render(restored());
    const retry = await screen.findByRole('button', { name: '도면 정보 다시 확인' });
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(retry);
    fireEvent.click(await screen.findByRole('button', { name: '평면도 올리기' }));
    expect(screen.getByTestId('floorplan-dropzone')).toBeTruthy();
    expect(getSession).toHaveBeenCalledTimes(2);
    expect(post).toHaveBeenCalledTimes(1);
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('세션을 자체 복원해도 이미 연결된 워크 도면에 재업로드를 제안하지 않는다', async () => {
    getSession.mockResolvedValueOnce({
      id: 'session', selected_floorplan_asset_id: 'work-asset', work_attached: true, work_enabled: true
    });
    render(restored());
    expect(await screen.findByText('도면 첨부 완료')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /다른 도면/ })).toBeNull();
    expect(post).not.toHaveBeenCalled();
    expect(signed).not.toHaveBeenCalled();
  });

  it('다른 세션의 상태가 돌아오면 첨부·조회·재열람을 모두 멈춘다', async () => {
    getSession.mockResolvedValueOnce({ id: 'other', selected_floorplan_asset_id: 'mismatch', work_attached: true });
    render(restored());
    expect(await screen.findByRole('button', { name: '도면 정보 다시 확인' })).toBeTruthy();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(post).not.toHaveBeenCalled();
    expect(signed).not.toHaveBeenCalled();
  });
});

describe('첨부한 준공도면 다시 보기', () => {
  const plan = { asset: 'work-asset' };
  const open = () => fireEvent.click(screen.getByRole('button', { name: '도면 보기' }));
  const drawing = () => screen.findByAltText('첨부한 준공도면');

  it('이전 대화에서도 누른 후에만 현재 첨부를 읽고 닫으면 도면을 지운다', async () => {
    signed.mockResolvedValueOnce('https://example.test/first').mockResolvedValueOnce('https://example.test/second');
    render(restored({ ...plan, active: false }));
    expect(signed).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: /다른 도면/ })).toBeNull();
    open();
    const img = await drawing();
    expect(signed).toHaveBeenCalledWith('session', 'work-asset');
    expect(img.getAttribute('referrerpolicy')).toBe('no-referrer');
    expect(img.getAttribute('src')).toBe('https://example.test/first');
    // 누르면 바로 전체 화면 뷰어 하나가 열린다. 한 장이라 앞뒤 이동은 없다.
    const viewer = within(screen.getByRole('dialog'));
    expect(viewer.getByRole('button', { name: '확대' })).toBeTruthy();
    expect(viewer.queryByRole('button', { name: '다음 도면' })).toBeNull();
    expect(screen.queryByRole('button', { name: '원래 크기로' })).toBeNull();
    fireEvent.click(viewer.getByRole('button', { name: '닫기' }));
    await waitFor(() => expect(screen.queryByAltText('첨부한 준공도면')).toBeNull());
    open();
    expect((await drawing()).getAttribute('src')).toBe('https://example.test/second');
    expect(signed).toHaveBeenCalledTimes(2);
    expect(post).not.toHaveBeenCalled();
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('링크 발급과 이미지 로딩이 각각 실패해도 같은 첨부만 다시 요청한다', async () => {
    signed.mockRejectedValueOnce(new Error('private')).mockResolvedValueOnce('https://example.test/bad')
      .mockResolvedValueOnce('https://example.test/retry');
    render(restored(plan));
    open();
    const retry = () => screen.findByRole('button', { name: '도면 다시 불러오기' });
    fireEvent.click(await retry());
    // 실패 안내와 다시 불러오기는 뷰어가 아니라 카드에 남는다.
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.error(await drawing());
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.getByRole('alert').textContent).toBe('도면을 불러오지 못했어요.');
    fireEvent.click(await retry());
    expect((await drawing()).getAttribute('src')).toBe('https://example.test/retry');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(signed.mock.calls).toEqual(Array(3).fill(['session', 'work-asset']));
    expect(screen.queryByText(/private/)).toBeNull();
    expect(post).not.toHaveBeenCalled();
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('도면이 바뀌면 열려 있던 창을 닫고 도착이 늦은 이전 링크를 버린다', async () => {
    let resolve!: (url: string) => void;
    signed.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    const view = render(restored(plan));
    open();
    // 링크를 받는 동안에는 뷰어를 열지 않고 버튼만 여는 중으로 바뀐다.
    expect(screen.getByRole('button', { name: '도면을 여는 중…' })).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
    view.rerender(restored({ asset: 'new-plan' }));
    await act(async () => resolve('https://example.test/old'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByAltText('첨부한 준공도면')).toBeNull();
    expect(signed).toHaveBeenCalledTimes(1);
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('고객이 올린 도면, 다른 주소, 교체해야 하는 도면에는 준공도면 버튼을 붙이지 않는다', () => {
    const view = render(restored({ ...plan, work: false }));
    expect(screen.queryByRole('button', { name: '도면 보기' })).toBeNull();
    view.rerender(restored({ ...plan, revision: 'other' }));
    expect(screen.queryByRole('button', { name: '도면 보기' })).toBeNull();
    view.rerender(restored({ ...plan, retired: true }));
    expect(screen.queryByRole('button', { name: '도면 보기' })).toBeNull();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(signed).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
  });
});

describe('평면도 선택', () => {
  it('주소가 없으면 주소만 받고 도면 검색과 업로드를 보류한다', () => {
    render(card({ revision: 'needs_address' }));
    expect(screen.getByLabelText('지역과 아파트 이름')).toBeTruthy();
    expect(screen.getByRole('button', {name: '주소 찾기'})).toBeTruthy();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it('채팅 답변이 먼저 도착해도 갱신한 동을 표시하고 이후 작성 중인 호수는 유지한다', () => {
    const form = (revision: string, dong?: string) => (
      <ChatActionsProvider value={{
        sessionId: 'session', busy: false, refreshSession, sendMessage,
        selectedFloorplanAssetId: null,
        session: {
          id: 'session', work_enabled: true, work_can_search: false,
          work_detail_revision: revision, selected_floorplan_asset_id: null,
          address: { road_address: '가상로 1', building_dong: dong }
        } as SessionResponse
      }}>
        <CurrentAssistantTurn.Provider value>
          <FloorplanRequestCard payload={{ prior_asset_id: null, work_address_revision: 'unit:latest' }} />
        </CurrentAssistantTurn.Provider>
      </ChatActionsProvider>
    );
    const view = render(form('before'));
    expect((screen.getByLabelText('동') as HTMLInputElement).value).toBe('');
    view.rerender(form('latest', '101'));
    expect((screen.getByLabelText('동') as HTMLInputElement).value).toBe('101');
    fireEvent.change(screen.getByLabelText('호수'), { target: { value: '1203' } });
    view.rerender(form('latest', '101'));
    expect((screen.getByLabelText('호수') as HTMLInputElement).value).toBe('1203');
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('준공도면 찾기'));
    expect(sendMessage).toHaveBeenCalledWith(
      '101동 1203호예요. 건축물대장도 확인해 주세요.', expect.any(Function),
      { address_revision: 'latest', building_dong: '101', unit_ho: '1203' }
    );
  });

  it('빈칸으로도 누를 수 있고, 빠진 항목으로 이동해 안내한다', () => {
    render(card({ revision: 'unit:place' }));
    const submit = screen.getByRole('button', { name: '준공도면 찾기' });
    const dong = screen.getByLabelText('동');
    const unit = screen.getByLabelText('호수');
    fireEvent.click(submit);
    expect(document.activeElement).toBe(dong);
    expect(dong.getAttribute('aria-invalid')).toBe('true');
    expect(dong.getAttribute('aria-describedby')).toBe(screen.getByRole('alert').id);
    fireEvent.change(dong, { target: { value: '101' } });
    fireEvent.click(submit);
    expect(document.activeElement).toBe(unit);
    expect(screen.getByRole('alert').textContent).toContain('1203');
    fireEvent.change(unit, { target: { value: '1203' } });
    fireEvent.click(screen.getByRole('button', { name: '라인만 알아요' }));
    expect(screen.getByRole('button', { name: '라인만 알아요' }).getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(submit);
    expect(document.activeElement).toBe(screen.getByLabelText('라인'));
    fireEvent.change(screen.getByLabelText('라인'), { target: { value: '2' } });
    fireEvent.click(screen.getByRole('button', { name: '호수를 알아요' }));
    expect((screen.getByLabelText('호수') as HTMLInputElement).value).toBe('1203');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(sendMessage).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
  });

  it('수정 모드에서 검색어가 부족하면 검색창으로 이동하고 원래 동·호수는 유지한다', () => {
    render(card({ revision: 'unit:place' }));
    fireEvent.change(screen.getByLabelText('동'), { target: { value: '101' } });
    fireEvent.click(screen.getByRole('button', { name: '수정' }));
    fireEvent.click(screen.getByRole('button', { name: '주소 찾기' }));
    expect(document.activeElement).toBe(screen.getByLabelText('지역과 아파트 이름'));
    expect(screen.getByRole('alert').textContent).toContain('두 글자');
    expect(document.activeElement?.getAttribute('aria-describedby')).toBe(screen.getByRole('alert').id);
    expect(searchAddress).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '취소' }));
    expect((screen.getByLabelText('동') as HTMLInputElement).value).toBe('101');
  });

  it('동과 호수를 확인하기 전에는 도면 요청을 보내지 않는다', () => {
    render(card({ revision: 'unit:place' }));
    fireEvent.change(screen.getByLabelText('동'), {target:{value:'제101동'}});
    fireEvent.change(screen.getByLabelText('호수'), {target:{value:'03'}});
    fireEvent.click(screen.getByText('준공도면 찾기'));
    expect(screen.getByRole('alert').textContent).toContain('층을 포함');
    expect(sendMessage).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('호수'), {target:{value:'1203호'}});
    fireEvent.click(screen.getByText('준공도면 찾기'));
    expect(sendMessage).toHaveBeenCalledWith(
      '101동 1203호예요. 건축물대장도 확인해 주세요.', expect.any(Function),
      {address_revision:'place', building_dong:'101', unit_ho:'1203'});
    expect(post).not.toHaveBeenCalled();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
  });

  it('지번만 있으면 호수를 두 번 입력할 필요 없이 도로명주소를 먼저 선택한다', () => {
    render(
      <ChatActionsProvider value={{
        sessionId: 'session', busy: false, refreshSession, sendMessage, selectedFloorplanAssetId: null,
        session: { id: 'session', work_enabled: true, work_can_search: false, work_detail_revision: 'place',
          selected_floorplan_asset_id: null, address: { jibun_address: '서울 강서구 가상동 101' }
        } as SessionResponse
      }}>
        <CurrentAssistantTurn.Provider value>
          <FloorplanRequestCard payload={{ prior_asset_id: null, work_address_revision: 'unit:place' }} />
        </CurrentAssistantTurn.Provider>
      </ChatActionsProvider>
    );
    fireEvent.click(screen.getByRole('checkbox', { name: '동 구분이 없어요' }));
    expect(screen.queryByLabelText('호수')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '도로명주소 선택' }));
    expect(screen.getByLabelText('지역과 아파트 이름')).toBeTruthy();
    expect(sendMessage).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
  });

  it.each([true, false])('동 구분 없음을 직접 선택해야 동 없이 진행한다 (라인만 %s)', (line) => {
    render(
      <ChatActionsProvider value={{
        sessionId: 'session', busy: false, refreshSession, sendMessage, selectedFloorplanAssetId: null,
        session: { id: 'session', work_enabled: true, work_can_search: false, work_detail_revision: 'place',
          selected_floorplan_asset_id: null, address: { road_address: '서울 강서구 가상로 12' }
        } as SessionResponse
      }}>
        <CurrentAssistantTurn.Provider value>
          <FloorplanRequestCard payload={{ prior_asset_id: null, work_address_revision: 'unit:place' }} />
        </CurrentAssistantTurn.Provider>
      </ChatActionsProvider>
    );
    const toggle = screen.getByRole('checkbox', { name: '동 구분이 없어요' }) as HTMLInputElement;
    const find = screen.getByRole('button', { name: '준공도면 찾기' }) as HTMLButtonElement;
    expect(toggle.checked).toBe(false);
    if (line) fireEvent.click(screen.getByText('라인만 알아요'));
    const field = screen.getByLabelText(line ? '라인' : '호수') as HTMLInputElement;
    fireEvent.change(field, { target: { value: line ? '2' : '1202' } });
    expect(find.disabled).toBe(false);
    fireEvent.click(find);
    expect(document.activeElement).toBe(screen.getByLabelText('동'));
    expect(screen.getByRole('alert').textContent).toContain('동이 없으면');
    expect(sendMessage).not.toHaveBeenCalled();
    fireEvent.click(toggle);
    expect(screen.queryByLabelText('동')).toBeNull();
    expect(find.disabled).toBe(false);
    fireEvent.click(toggle);
    expect(find.disabled).toBe(false);
    fireEvent.click(find);
    expect(document.activeElement).toBe(screen.getByLabelText('동'));
    expect(field.value).toBe(line ? '2' : '1202');
    fireEvent.change(screen.getByLabelText('동'), { target: { value: '101' } });
    fireEvent.click(toggle);
    expect(sendMessage).not.toHaveBeenCalled();
    fireEvent.click(find);
    expect(sendMessage).toHaveBeenCalledOnce();
    expect(sendMessage).toHaveBeenCalledWith(
      line ? '동 구분이 없어요. 02라인의 준공도면을 찾아 주세요.' : '동 구분이 없어요. 1202호예요. 건축물대장도 확인해 주세요.',
      expect.any(Function), { address_revision: 'place', dong_absent: true, ...(line ? { unit_line: '02' } : { unit_ho: '1202' }) }
    );
    expect(post).not.toHaveBeenCalled();
  });

  it('라인만 알 때 전체 호수를 만들지 않고 대장 확인도 요청하지 않는다', () => {
    render(card({ revision: 'unit:place' }));
    fireEvent.click(screen.getByText('라인만 알아요'));
    fireEvent.change(screen.getByLabelText('동'), {target:{value:'A동'}});
    fireEvent.change(screen.getByLabelText('라인'), {target:{value:'3'}});
    fireEvent.click(screen.getByText('준공도면 찾기'));
    expect(sendMessage).toHaveBeenCalledWith('A동 03라인의 준공도면을 찾아 주세요.', expect.any(Function),
      { address_revision:'place', building_dong:'A', unit_line:'03' });
    expect(post).not.toHaveBeenCalled();
  });

  it.each(['layout', 'before', 'unknown'])('준공도면 이외의 응답 %s는 표시하거나 선택하지 않는다', async (kind) => {
    post.mockResolvedValueOnce({data: {status:'found', candidates:[{...candidate,kind}]}});
    render(card());
    expect(await screen.findByText(/준공도면을 확인하지 못했어요/)).toBeTruthy();
    expect(screen.queryByRole('button', {name:/비교하기/})).toBeNull();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
    expect(sendMessage).not.toHaveBeenCalled();
  });
  it('중복을 제외하고 고른 도면만 카드에서 첨부한다. 누락을 알리고 전송 전에 미리보기 로드를 검사한다', async () => {
    post.mockResolvedValueOnce(found).mockResolvedValueOnce({ data: { id: 'asset' } });
    render(card());
    const group = await screen.findByRole('radiogroup', { name: '우리 집과 같은 도면을 골라 주세요' });
    const radios = within(group).getAllByRole('radio');
    expect(radios).toHaveLength(2);
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(post).toHaveBeenCalledWith('/sessions/session/work-floorplans/search',
      { address_revision: 'revision' }, { signal: expect.any(AbortSignal) });
    fireEvent.click(screen.getByRole('button', { name: '선택한 도면으로 분석' }));
    expect(screen.getByRole('alert').textContent).toContain('하나 골라');
    expect(document.activeElement).toBe(radios[0]);
    fireEvent.click(radios[0]!);
    const confirm = screen.getByRole('button', { name: '도면 1로 분석' });
    expect(confirm.hasAttribute('disabled')).toBe(false);
    fireEvent.click(confirm);
    expect(screen.getByText(/도면이 보이면/)).toBeTruthy();
    expect(post).toHaveBeenCalledTimes(1);
    fireEvent.load(radios[0]!.querySelector('img')!);
    fireEvent.click(confirm);
    await waitFor(() => expect(sendMessage).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenLastCalledWith(
      '/sessions/session/work-floorplans/select', { token: candidate.token }, { timeout: 55_000 }
    );
    expect(refreshSession).toHaveBeenCalledTimes(1);
    expect(sendMessage).toHaveBeenCalledWith('도면을 첨부했어요. 분석해 주세요.', expect.any(Function));
    expect(screen.getByText('도면 첨부 완료')).toBeTruthy();
    expect(screen.queryByText('다른 사진으로 바꾸기')).toBeNull();
  });

  it('방향키로 고른 도면과 확대창에서 비교하는 도면을 구분한다', async () => {
    post.mockResolvedValueOnce(found).mockResolvedValueOnce({ data: { id: 'asset' } });
    render(card());
    const first = await screen.findByRole('radio', { name: '도면 1' });
    const second = screen.getByRole('radio', { name: '도면 2' });
    fireEvent.keyDown(first, { key: 'ArrowRight' });
    expect(second.getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(second);
    fireEvent.load(first.querySelector('img')!);
    fireEvent.click(screen.getByRole('button', { name: '도면 2로 분석' }));
    expect(post).toHaveBeenCalledTimes(1);
    fireEvent.load(second.querySelector('img')!);
    fireEvent.click(screen.getByRole('button', { name: '도면 2 크게 보기' }));
    const dialog = await screen.findByRole('dialog');
    const modal = within(dialog);
    const current = () => dialog.querySelector('.yarl__slide_current img');
    expect(modal.queryByRole('button', { name: /분석/ })).toBeNull();
    // 창 안에서 다시 확대 모드를 켜지 않는다. 열자마자 핀치·더블탭·휠로 확대된다.
    expect(modal.queryByRole('button', { name: '확대해서 보기' })).toBeNull();
    await waitFor(() => expect(current()?.getAttribute('alt')).toBe('준공도면 2 미리보기'));
    fireEvent.click(modal.getByRole('button', { name: '이전 도면' }));
    await waitFor(() => expect(current()?.getAttribute('alt')).toBe('준공도면 1 미리보기'));
    expect(current()?.getAttribute('src')).toContain('/9j/AA==');
    fireEvent.click(modal.getByRole('button', { name: '닫기' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(second.getAttribute('aria-checked')).toBe('true');
    fireEvent.click(screen.getByRole('button', { name: '도면 2로 분석' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post).toHaveBeenLastCalledWith(
      '/sessions/session/work-floorplans/select', { token: 'another' }, { timeout: 55_000 }
    );
  });

  it('한 장이면 카드에 질문과 두 답을 보여 주고 확대 없이 분석할 수 있다', async () => {
    post.mockResolvedValueOnce({ data: { status: 'found', candidates: [candidate] } })
      .mockResolvedValueOnce({ data: { id: 'asset' } });
    render(card());
    expect(await screen.findByRole('heading', { name: '이 도면이 우리 집과 같은가요?' })).toBeTruthy();
    expect(screen.queryByRole('radio')).toBeNull();
    expect(screen.getByRole('button', { name: '우리 집과 달라요' })).toBeTruthy();
    fireEvent.load(screen.getByRole('button', { name: '도면 크게 보기' }).querySelector('img')!);
    fireEvent.click(screen.getByRole('button', { name: '같아요, 이 도면으로 분석' }));
    await waitFor(() => expect(sendMessage).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(post).toHaveBeenCalledTimes(2);
  });

  it('한 장인 도면을 누르면 바로 전체 화면 뷰어가 열리고 첨부는 하지 않는다', async () => {
    post.mockResolvedValueOnce({ data: { status: 'found', candidates: [candidate] } });
    render(card());
    const plan = await screen.findByRole('button', { name: '도면 크게 보기' });
    expect(plan.textContent).toBe('');
    fireEvent.click(plan);
    const dialog = within(await screen.findByRole('dialog'));
    expect((await dialog.findByAltText('준공도면 1 미리보기')).getAttribute('src')).toContain('/9j/AA==');
    expect(dialog.queryByRole('button', { name: '다음 도면' })).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: '닫기' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(post).toHaveBeenCalledTimes(1);
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('일치하지 않으면 신청이나 첨부 없이 돌아가거나 동·호수를 고친다', async () => {
    post.mockResolvedValueOnce(found);
    render(card());
    fireEvent.click(await screen.findByRole('radio', { name: '도면 2' }));
    fireEvent.click(screen.getByRole('button', { name: '둘 다 우리 집과 달라요' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '도면 다시 보기' }));
    expect(screen.getByRole('radio', { name: '도면 2' }).getAttribute('aria-checked')).toBe('true');
    fireEvent.click(screen.getByRole('button', { name: '둘 다 우리 집과 달라요' }));
    fireEvent.click(screen.getByRole('button', { name: '동·호수 수정' }));
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('후보가 한 장일 때에도 사용자가 선택해야 전문가 확인 대화가 시작된다', async () => {
    post.mockResolvedValueOnce({ data: { status: 'found', candidates: [candidate] } });
    render(card());
    fireEvent.click(await screen.findByRole('button', { name: '우리 집과 달라요' }));
    expect(sendMessage).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '전문가에게 물어보기' }));
    expect(sendMessage).toHaveBeenCalledWith('전문가 확인을 받고 싶어요.');
    expect(sendMessage).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
  });

  it('후보가 있더라도 첨부하지 않고 다른 주소를 찾을 수 있다', async () => {
    post.mockResolvedValueOnce(found);
    render(card());
    fireEvent.click(await screen.findByRole('button', { name: '둘 다 우리 집과 달라요' }));
    fireEvent.click(screen.getByRole('button', { name: '동·호수 수정' }));
    fireEvent.click(screen.getByRole('button', { name: '수정' }));
    expect(screen.getByLabelText('지역과 아파트 이름')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '취소' }));
    expect(screen.queryByLabelText('지역과 아파트 이름')).toBeNull();
    expect(sendMessage).not.toHaveBeenCalled();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('열리지 않는 도면으로 분석을 시작하지 않는다', async () => {
    post.mockResolvedValueOnce(found);
    render(card());
    const { img } = await openPlan();
    fireEvent.error(img);
    expect(screen.queryByRole('button', { name: /분석/ })).toBeNull();
    expect(screen.getByRole('alert').textContent).toContain('미리보기를 열지 못해 도면을 첨부하지 않았어요');
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('깨진 미리보기는 그 자리에서 새로 조회하고 이전 선택을 폐기한다', async () => {
    post.mockResolvedValueOnce(found).mockResolvedValueOnce({ data: { status: 'unavailable', candidates: [] } });
    render(card());
    const { img } = await openPlan();
    fireEvent.error(img);
    fireEvent.click(screen.getByRole('button', { name: '도면 다시 불러오기' }));
    expect(await screen.findByText(/준공도면 조회가 늦어지고/)).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(sendMessage).not.toHaveBeenCalled();
    expect(post.mock.calls.map(([url]) => url.split('/').pop())).toEqual(['search', 'search']);
  });

  it('작은 이미지가 열리지 않으면 빈 프레임 대신 다시 확인하는 방법을 표시한다', async () => {
    post.mockResolvedValueOnce(found);
    render(card());
    const { img } = await openPlan();
    fireEvent.error(img);
    expect(screen.getByRole('button', { name: '도면 다시 불러오기' })).toBeTruthy();
    // 열리지 않는 도면은 크게 보기를 막고, 다른 도면의 뷰어에도 끼워 넣지 않는다.
    const broken = screen.getByRole('button', { name: '도면 1 크게 보기' });
    expect(broken).toHaveProperty('disabled', true);
    fireEvent.click(broken);
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '도면 2 크게 보기' }));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getAllByAltText('준공도면 2 미리보기').length).toBeGreaterThan(0);
    expect(dialog.queryByAltText('준공도면 1 미리보기')).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
    expect(sendMessage).not.toHaveBeenCalled();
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

  it('조회 오류를 미보유로 간주하지 않고 기술 오류는 숨긴다', async () => {
    post.mockRejectedValueOnce(new Error('internal'));
    render(card());
    expect(await screen.findByText(/준공도면을 확인하지 못했어요/)).toBeTruthy();
    expect(screen.queryByText(/internal/)).toBeNull();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
  });

  it('보류된 도면은 재시도와 업로드를 권하지 않고 전문가에게 연결한다', async () => {
    post.mockResolvedValueOnce({ data: { status: 'unverified', candidates: [] } });
    render(card());
    expect(await screen.findByText(/자동으로 분석하기 어려워요/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '다시 찾기' })).toBeNull();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '전문가에게 물어보기' }));
    expect(sendMessage).toHaveBeenCalledWith('전문가 확인을 받고 싶어요.');
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('첫 두 번의 재조회 후 직접 올리기로 전환하면 대기 요청을 취소하고 늦은 결과를 무시한다', async () => {
    vi.useFakeTimers();
    let finish!: (data: typeof found) => void;
    const preparing = { data: { status: 'preparing', candidates: [] } };
    post.mockResolvedValueOnce(preparing).mockResolvedValueOnce(preparing)
      .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    render(card());
    const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    await advance(14_999);
    expect(screen.queryByRole('button', { name: '갖고 있는 평면도 올리기' })).toBeNull();
    await advance(1);
    expect(post).toHaveBeenCalledTimes(3);
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    const signal: AbortSignal = post.mock.calls[2]![2].signal;
    fireEvent.click(screen.getByRole('button', { name: '갖고 있는 평면도 올리기' }));
    expect(signal.aborted).toBe(true);
    await act(async () => { finish(found); });
    await advance(180_000);
    expect(screen.getByTestId('floorplan-dropzone')).toBeTruthy();
    expect(screen.queryByRole('radio')).toBeNull();
    expect(post).toHaveBeenCalledTimes(3);
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('계속 기다리기를 선택하면 재조회는 한 번만 이어진다', async () => {
    vi.useFakeTimers();
    post.mockResolvedValue({ data: { status: 'preparing', candidates: [] } });
    render(card());
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    fireEvent.click(screen.getByRole('button', { name: '계속 기다리기' }));
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(post).toHaveBeenCalledTimes(3);
    post.mockResolvedValueOnce(found);
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    expect(screen.getByRole('radio', { name: '도면 1' })).toBeTruthy();
    expect(post).toHaveBeenCalledTimes(4);
  });

  it('조회 제한 시간에만 직접 올리는 길을 제공하고 주소가 바뀌면 닫는다', async () => {
    post.mockRejectedValueOnce({ isAxiosError: true, code: 'ECONNABORTED' });
    const view = render(card());
    fireEvent.click(await screen.findByRole('button', { name: '평면도 올리기' }));
    expect(screen.getByTestId('floorplan-dropzone')).toBeTruthy();
    const photo = new File(['photo'], 'draft.png', { type: 'image/png' });
    fireEvent.drop(screen.getByTestId('floorplan-dropzone'), { dataTransfer: { types: ['Files'], files: [photo] } });
    expect(screen.getByText('draft.png')).toBeTruthy();
    view.rerender(card({ revision: 'unit:new' }));
    expect((screen.getByLabelText('호수') as HTMLInputElement).disabled).toBe(false);
    expect(screen.queryByText('draft.png')).toBeNull();
    expect(screen.getByLabelText('동')).toBeTruthy();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('대장 완료는 검증된 발급 정보가 있을 때만 표시한다', () => {
    const view = (verified: boolean) => (
      <ChatActionsProvider value={{
        sessionId: 'session', busy: false, refreshSession, sendMessage, selectedFloorplanAssetId: null,
        session: {
          id: 'session', work_can_search: true, work_detail_revision: 'revision',
          address: { building_dong: '101', unit_ho: '1203' },
          register_state: { status: 'completed', verified }
        } as SessionResponse
      }}>
        <CurrentAssistantTurn.Provider value>
          <FloorplanRequestCard payload={{ prior_asset_id: null, work_address_revision: 'revision' }} />
        </CurrentAssistantTurn.Provider>
      </ChatActionsProvider>
    );
    const test = render(view(false));
    expect(screen.getByText('101동 03라인 준공도면을 찾고 있어요')).toBeTruthy();
    expect(screen.queryByText('건축물대장 확인 완료')).toBeNull();
    test.rerender(view(true));
    expect(screen.getByText('건축물대장 확인 완료')).toBeTruthy();
  });

  it('준비 중에는 자동 확인하고 2분 뒤에는 수동으로 한 번씩만 확인한다', async () => {
    vi.useFakeTimers();
    post.mockResolvedValue({ data: { status: 'preparing', candidates: [] } });
    render(card());
    const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    await advance(0);
    expect(screen.getByText('같은 동·라인 도면 찾는 중')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '다시 찾기' })).toBeNull();
    await advance(5_000);
    expect(post).toHaveBeenCalledTimes(2);
    await advance(115_000);
    expect(screen.getByText(/준공도면 조회가 늦어지고/)).toBeTruthy();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(screen.getByRole('button', { name: '평면도 올리기' })).toBeTruthy();
    const last = post.mock.calls.length;
    await advance(60_000);
    expect(post).toHaveBeenCalledTimes(last);
    post.mockResolvedValueOnce({ data: { status: 'found', candidates: [candidate] } });
    fireEvent.click(screen.getByRole('button', { name: '다시 찾기' }));
    await advance(0);
    expect(screen.getByRole('button', { name: '도면 크게 보기' })).toBeTruthy();
    await advance(120_000);
    expect(post).toHaveBeenCalledTimes(last + 1);
  });

  it('미보유라는 응답과 실제 후보가 충돌하면 업로드와 분석을 모두 보류한다', async () => {
    post.mockResolvedValueOnce({ data: { status: 'no_match', candidates: [candidate] } });
    render(card());
    expect(await screen.findByText(/준공도면을 확인하지 못했어요/)).toBeTruthy();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(screen.queryByRole('button', { name: '평면도 올리기' })).toBeNull();
    expect(screen.queryByRole('button', { name: /도면 크게 보기/ })).toBeNull();
    expect(sendMessage).not.toHaveBeenCalled();
  });

  async function loseResponse() {
    post.mockResolvedValueOnce(found).mockRejectedValueOnce(new TypeError('network'));
    render(card());
    const { img, confirm } = await openPlan();
    fireEvent.load(img);
    fireEvent.click(confirm);
    return screen.findByRole('button', { name: '첨부 상태 다시 확인' });
  }

  const saved = {
    id: 'session', selected_floorplan_asset_id: 'registered', work_attached: true,
    work_detail_revision: 'revision', work_can_search: true
  };

  it('선택 응답을 잃으면 첨부 상태를 먼저 읽고 고객이 원할 때만 분석한다', async () => {
    getSession.mockResolvedValueOnce(saved);
    fireEvent.click(await loseResponse());
    const analyze = await screen.findByRole('button', { name: '첨부된 도면 분석하기' });
    expect(getSession).toHaveBeenCalledWith('session');
    expect(sendMessage).not.toHaveBeenCalled();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(screen.queryByRole('button', { name: '다른 사진으로 바꾸기' })).toBeNull();
    fireEvent.click(analyze);
    await waitFor(() => expect(sendMessage).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenCalledTimes(2);
  });

  it('첨부 상태 확인 중 연결이 끊긴 경우, 비어 있는 세션이 확인돼야 후보만 다시 읽는다', async () => {
    getSession.mockRejectedValueOnce(new TypeError('network'))
      .mockResolvedValueOnce({ ...saved, selected_floorplan_asset_id: null, work_attached: false });
    const retry = await loseResponse();
    post.mockResolvedValueOnce(found);
    fireEvent.click(retry);
    expect(await screen.findByText(/인터넷 연결이 끊겼어요/)).toBeTruthy();
    expect(post).toHaveBeenCalledTimes(2);
    fireEvent.click(retry);
    expect(await screen.findByText(/준공도면 2장을 찾았어요/)).toBeTruthy();
    expect(post.mock.calls.map(([url]) => url.split('/').pop())).toEqual(['search', 'select', 'search']);
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('복구 중 주소가 바뀌면 이전 도면을 분석하거나 다시 첨부하지 않는다', async () => {
    getSession.mockResolvedValueOnce({ ...saved, work_detail_revision: 'other' });
    fireEvent.click(await loseResponse());
    expect(await screen.findByLabelText('지역과 아파트 이름')).toBeTruthy();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(sendMessage).not.toHaveBeenCalled();
    expect(post).toHaveBeenCalledTimes(2);
  });

  it('만료된 선택 토큰은 재전송하지 않고 다시 검색할 수 있다', async () => {
    post.mockResolvedValueOnce(found)
      .mockRejectedValueOnce({ isAxiosError: true, response: { status: 409 } })
      .mockResolvedValueOnce({ data: { status: 'unverified', candidates: [] } });
    render(card());
    const { img, confirm } = await openPlan();
    fireEvent.load(img);
    fireEvent.click(confirm);
    fireEvent.click(await screen.findByRole('button', { name: '도면 다시 불러오기' }));
    expect(await screen.findByText(/자동으로 분석하기 어려워요/)).toBeTruthy();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
    expect(sendMessage).not.toHaveBeenCalled();
    expect(post).toHaveBeenCalledTimes(3);
  });

  it('이전 주소의 서명이 만료되면 주소부터 다시 받는다', async () => {
    post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 409 } });
    render(card());
    expect(await screen.findByLabelText('지역과 아파트 이름')).toBeTruthy();
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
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
      '우리 집 주소예요. 서울 강서구 가상로 12 (가상아파트)', undefined,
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
    expect(await screen.findByText(/준공도면은 아직 등록돼 있지 않아요/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '동·호수 다시 확인' })).toBeTruthy();
    // 도면이 없어 주소로 찾은 고객은 올리기 화면에 들어가지 않고도 상담으로 갈 수 있다.
    fireEvent.click(screen.getByRole('button', { name: '평면도가 없어요 — 전문가에게 물어보기' }));
    expect(sendMessage).toHaveBeenLastCalledWith(expect.stringContaining('도면 없이 상담'));
    sendMessage.mockClear();
    fireEvent.click(screen.getByRole('button', { name: '평면도 올리기' }));
    expect(screen.getByTestId('floorplan-dropzone')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '평면도가 없어요 — 전문가에게 물어보기' }));
    expect(sendMessage).toHaveBeenCalledWith(expect.stringContaining('도면 없이 상담'));
    post.mockResolvedValueOnce({ data: { status: 'no_match', candidates: [] } });
    fireEvent.click(screen.getByRole('button', { name: '준공도면 다시 찾기' }));
    fireEvent.click(await screen.findByRole('button', { name: '동·호수 다시 확인' }));
    expect(screen.queryByTestId('floorplan-dropzone')).toBeNull();
  });
});
