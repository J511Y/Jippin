import { afterAll, afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import type { SessionResponse } from '@/lib/sessions/api';

const mocks = vi.hoisted(() => {
  vi.stubEnv('NEXT_PUBLIC_AGENT_ENABLED', 'true');
  return {
    searchAddress: vi.fn(),
    track: vi.fn(),
    createSession: vi.fn(),
    getSession: vi.fn(),
    uploadSessionFloorplan: vi.fn(),
    history: vi.fn(),
    status: vi.fn(),
    send: vi.fn()
  };
});

vi.mock('@/lib/leads/api', () => ({ searchAddress: mocks.searchAddress }));
vi.mock('@/lib/leads/ensure-anonymous-session', () => ({
  ensureAnonymousSession: vi.fn(async () => ({}))
}));
vi.mock('@/lib/sessions/api', () => ({ ...mocks, warmupSegmentation: vi.fn() }));
vi.mock('@/lib/sessions/upload', () => ({
  uploadSessionFloorplan: mocks.uploadSessionFloorplan,
  deleteSessionFloorplan: vi.fn()
}));
vi.mock('@/lib/analytics/sessions-funnel', () => ({
  trackPrecheckSessionStart: mocks.track,
  trackPrecheckAddressSelect: vi.fn()
}));
vi.mock('@/lib/agent/useAgentStream', () => ({
  useAgentStream: () => ({
    messages: mocks.history() ?? [], activity: [], plan: [], status: mocks.status() ?? 'idle', historyState: 'ready',
    streamingText: '', error: null, send: mocks.send
  })
}));

import { MessageComposer } from './MessageComposer';
import { PlanAddressLookup } from './PlanAddressLookup';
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
  const querying = '건축물대장을 조회하고 있어요.';
  const unit = {
    id: 's', address_id: 'a', selected_floorplan_asset_id: 'drawing', has_report: false,
    work_detail_revision: 'home',
    address: { road_address: '가상로 10', unit_ho: '1203', building_identity: { dong_absent: true } }
  };

  it('재판독 종료 뒤 최신 세션을 확인할 때까지 이전 결과와 리포트를 숨긴다', async () => {
    const initial = { ...unit, has_report: true } as SessionResponse;
    mocks.history.mockReturnValue([{ id: 'old', role: 'assistant', content: '리포트가 준비됐어요.' }]);
    const view = render(<SessionChat sessionId="s" initialSession={initial} />);
    const report = () => screen.queryByRole('link', { name: '리포트 보기' });
    expect(report()).toBeTruthy();
    mocks.history.mockReturnValue([
      { id: 'old', role: 'assistant', content: '리포트가 준비됐어요.' },
      { id: 'pick', role: 'user', content: '도면에서 고른 창호 1곳의 철거 가능성을 검토해 주세요.' }
    ]);
    mocks.status.mockReturnValue('streaming');
    view.rerender(<SessionChat sessionId="s" initialSession={initial} />);
    expect(report()).toBeNull();
    mocks.getSession.mockRejectedValueOnce(new Error('offline'));
    mocks.status.mockReturnValue('done');
    view.rerender(<SessionChat sessionId="s" initialSession={initial} />);
    expect(report()).toBeNull();
    expect(screen.queryByText('리포트가 준비됐어요.')).toBeNull();
    const retry = await screen.findByRole('button', { name: '검토 상태 다시 확인' });
    expect(report()).toBeNull();
    mocks.getSession.mockResolvedValueOnce(initial);
    fireEvent.click(retry);
    expect(await screen.findByRole('link', { name: '리포트 보기' })).toBeTruthy();
  });

  it('기존 조회 이력도 도면 확인을 미리 요구하지 않는다', () => {
    mocks.history.mockReturnValue([{ id: 'old', role: 'assistant', content: '준공도면이 나오면 방 배치와 좌우 방향을 확인해 주세요.' }]);
    render(<SessionChat sessionId="s" initialSession={unit as SessionResponse} />);
    expect(screen.getByText('입력한 동·라인으로 준공도면 조회를 요청했어요.')).toBeTruthy();
  });

  it('라인으로 찾은 도면에서 호수를 보완하기 전까지 대장을 발급하지 않는다', () => {
    const initial = {
      id: 'session', work_attached: true, work_can_search: true, work_enabled: true,
      address: { road_address:'가상로 10', building_dong:'224', building_identity:{unit_line:'02'} },
      selected_floorplan_asset_id:'drawing', has_report:false, work_detail_revision:'place',
      status:'floorplan_selected', register_state:null, judgment_schema:{}
    } as SessionResponse;
    render(<SessionChat sessionId="session" initialSession={initial} />);
    const edit = screen.getByRole('button', {name:'주소 바꾸기'});
    expect(edit.parentElement?.textContent).toContain('224동 02라인');
    expect(screen.getByRole('button', {name:'첨부된 도면 분석하기'})).toBeTruthy();
    fireEvent.click(edit);
    expect(screen.queryByRole('button', {name:'첨부된 도면 분석하기'})).toBeNull();
    const field = screen.getByLabelText('호수') as HTMLInputElement;
    expect(field.value).toBe('');
    expect(screen.queryByLabelText('라인')).toBeNull();
    expect(mocks.send).not.toHaveBeenCalled();
    fireEvent.change(field, {target:{value:'1202'}});
    fireEvent.click(screen.getByRole('button', {name:'건축물대장 확인'}));
    expect(mocks.send).toHaveBeenCalledWith('224동 1202호예요. 건축물대장도 확인해 주세요.', expect.any(Function),
      {building_dong:'224', unit_ho:'1202', address_revision:'place'});
  });

  it('과거 활동은 접어 두고 현재 첨부에서 실패한 도면만 다시 분석한다', () => {
    const failed = { id:'step', status:'failed', text:'분석을 마치지 못했어요', analysisAssetId:'drawing' };
    const initial = {
      ...unit, status: 'floorplan_selected', work_attached: true, judgment_schema:{}
    } as SessionResponse;
    mocks.history.mockReturnValue([
      { id:'earlier', role:'assistant', content:'첨부한 도면이에요.', activity:[{ id:'found', status:'succeeded', text:'주소를 확인했어요' }, failed] },
      { id:'ask', role:'user', content:'확인해 주세요.' },
      { id:'now', role:'assistant', content:'사진은 그대로예요.', activity:[failed] }
    ]);
    const view = render(<SessionChat sessionId="s" initialSession={initial} />);
    const summary = view.container.querySelector('details.chat-activity');
    expect(summary?.hasAttribute('open')).toBe(false);
    expect(summary?.querySelector('summary')?.textContent).toBe('작업 2개 중 1개를 마치지 못했어요');
    fireEvent.click(screen.getByRole('button', { name:'도면만 다시 분석' }));
    expect(mocks.send).toHaveBeenCalledExactlyOnceWith('도면을 첨부했어요. 분석해 주세요.');
    view.unmount();
    render(<SessionChat sessionId="s" initialSession={{ ...initial, selected_floorplan_asset_id:'changed' }} />);
    expect(screen.queryByRole('button', {name:'도면만 다시 분석'})).toBeNull();
  });

  it('답변 뒤에만 이어서 묻기를 표시하고 입력 중인 질문은 보존한다', () => {
    const initial = { id:'s', status:'draft', selected_floorplan_asset_id:null } as SessionResponse;
    // 질문은 에이전트가 답변에 붙여 보낸 것만 쓴다(고정 문구 없음).
    const suggestedQuestions = ['어떤 도면을 준비하면 되나요?', '행위허가는 어떻게 받나요?'];
    const say = (content: string, questions?: string[]) => mocks.history.mockReturnValue(
      [{id:'a',role:'assistant',content,suggestedQuestions:questions}]);
    say('궁금한 점이 있나요?', suggestedQuestions);
    const view = render(<SessionChat sessionId="s" initialSession={initial} />);
    expect(screen.queryByRole('region', {name:'이어서 묻기'})).toBeNull();
    say('평면도가 필요해요.');
    view.rerender(<SessionChat sessionId="s" initialSession={initial} />);
    expect(screen.queryByRole('region', {name:'이어서 묻기'})).toBeNull();
    say('평면도가 필요해요.', suggestedQuestions);
    view.rerender(<SessionChat sessionId="s" initialSession={initial} />);
    fireEvent.change(input(), {target:{value:'다음에 보낼 질문'}});
    fireEvent.click(screen.getByRole('button',{name:'어떤 도면을 준비하면 되나요?'}));
    expect(mocks.send).toHaveBeenCalledExactlyOnceWith('어떤 도면을 준비하면 되나요?');
    expect(input().value).toBe('다음에 보낼 질문');
  });

  it.each([
    ['querying', /건축물대장 확인 중/],
    ['completed', /건축물대장을 확인했어요/],
    ['failed', /대장을 조회하지 못했어요/],
    ['needs_input', /주소와 세대 정보를 확인해 주세요/]
  ] as const)('대장 상태는 현재 세대 패널에 한 번만 표시한다 (%s)', (status, label) => {
    const initial = {
      ...unit, register_state: status === 'completed'
        ? { status, verified: true, unit_floor: '12', dong_households: 179 } : { status }
    } as SessionResponse;
    mocks.history.mockReturnValue([
      { id: 'unit', role: 'user', content: '1203호예요.' },
      { id: 'reply', role: 'assistant', content: querying }
    ]);
    const { container } = render(<SessionChat sessionId="s" initialSession={initial} />);
    expect(screen.getByText(label)).toBeTruthy();
    if (status === 'completed') {
      fireEvent.click(screen.getByRole('button', { name: label }));
      expect(screen.getByText('12층')).toBeTruthy();
      expect(screen.getByText('179세대 (표제부 기준)')).toBeTruthy();
    }
    expect(screen.queryByText(querying)).toBeNull();
    expect(container.querySelector('.chat-assistant')).toBeNull();
    expect(screen.getByText('1203호예요.')).toBeTruthy();
    expect(mocks.send).not.toHaveBeenCalled();
  });

  it('지난 조회는 요청 이력으로 남기고 고객 원문과 설명이 포함된 답변은 보존한다', () => {
    const initial = { ...unit, has_report: true } as SessionResponse;
    const explanation = querying + ' 주소가 바뀌면 알려 주세요.';
    mocks.history.mockReturnValue([
      { id: 'reply', role: 'assistant', content: querying },
      { id: 'user', role: 'user', content: querying },
      { id: 'detail', role: 'assistant', content: explanation },
      { id: 'last', role: 'assistant', content: querying }
    ]);
    render(<SessionChat sessionId="s" initialSession={initial} />);
    expect(screen.getAllByText('건축물대장 조회를 요청했어요.')).toHaveLength(2);
    expect(screen.getByText(querying)).toBeTruthy();
    expect(screen.getByText(explanation)).toBeTruthy();
    expect(screen.getByRole('link', { name: '리포트 보기' })).toBeTruthy();
    expect(mocks.send).not.toHaveBeenCalled();
  });

  it('직접 쓴 세대 답변에는 보이는 주소의 확인값만 더하고 본문을 그대로 보낸다', () => {
    const initial = {
      id: 's', selected_floorplan_asset_id: null, has_report: false, address_id: 'a',
      work_enabled: true, work_detail_revision: 'a'.repeat(64), work_can_search: false
    } as SessionResponse;
    render(<SessionChat sessionId="s" initialSession={initial} />);
    fireEvent.change(input(), { target: { value: '106동 04라인이에요.' } });
    submit();
    expect(mocks.send).toHaveBeenCalledOnce();
    expect(mocks.send).toHaveBeenCalledWith('106동 04라인이에요.', undefined,
      { reply_to_address: 'a'.repeat(64) });
    fireEvent.change(input(), { target: { value: '비용이 궁금해요.' } });
    submit();
    expect(mocks.send).toHaveBeenLastCalledWith('비용이 궁금해요.');
    fireEvent.change(input(), { target: { value: '동 구분이 없어요.' } });
    submit();
    expect(mocks.send).toHaveBeenLastCalledWith('동 구분이 없어요.', undefined, { reply_to_address: 'a'.repeat(64) });
  });

  it('주소가 없는 세션에서 동·라인을 써도 이전 주소의 조회를 요청하지 않는다', () => {
    const initial = {
      id: 's', selected_floorplan_asset_id: null, has_report: false, address_id: null,
      work_enabled: true, work_can_search: false
    } as SessionResponse;
    render(<SessionChat sessionId="s" initialSession={initial} />);
    fireEvent.change(input(), { target: { value: '106동 04라인이에요.' } });
    submit();
    expect(mocks.send).toHaveBeenCalledWith('106동 04라인이에요.');
  });

  it.each([undefined, 'a'.repeat(64)])('주소를 고르는 중에는 이전 주소에 세대 정보를 보내지 않는다 (%s)', (revision) => {
    const initial = {
      id: 's', selected_floorplan_asset_id: null, has_report: false, address_id: revision ? 'a' : null,
      work_enabled: true, work_can_search: !!revision, work_detail_revision: revision
    } as SessionResponse;
    mocks.history.mockReturnValue([{
      id: 'pick', role: 'assistant', content: '주소를 선택해 주세요.',
      dynamics: [{ type: 'FloorplanRequest', props: { prior_asset_id: null, work_address_revision: 'needs_address' } }]
    }]);
    render(<SessionChat sessionId="s" initialSession={initial} />);
    for (const message of ['2호 라인인데요', '도면 찾아줘요']) {
      fireEvent.change(input(), { target: { value: message } });
      submit();
      expect(mocks.send).toHaveBeenLastCalledWith(message, undefined, { awaiting_address: true });
    }
    fireEvent.change(input(), { target: { value: '비용이 궁금해요.' } });
    submit();
    expect(mocks.send).toHaveBeenLastCalledWith('비용이 궁금해요.');
  });

  it('소개 화면에서 고른 질문은 직접 편집해 보낼 때까지 초안으로 남는다', async () => {
    mocks.createSession.mockResolvedValue({ id: 's' });
    mocks.getSession.mockResolvedValue({ id: 's', selected_floorplan_asset_id: null, address_id: null, has_report: false });
    render(<SessionChat initialQuestion="베란다를 확장할 수 있나요?" />);
    expect(input().value).toBe('베란다를 확장할 수 있나요?');
    expect(mocks.createSession).not.toHaveBeenCalled();
    expect(mocks.send).not.toHaveBeenCalled();
    fireEvent.change(input(), { target: { value: '주방 베란다를 확장하고 싶어요' } });
    submit();
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce());
    expect(mocks.send).toHaveBeenCalledWith('주방 베란다를 확장하고 싶어요');
  });

  it('첫 화면 검색은 주소를 고른 뒤에만 대화를 한 번 만들고 선택한 도로명만 보낸다', async () => {
    mocks.searchAddress.mockResolvedValue({
      total_count: 2,
      items: [
        { road_addr_part1: '', bd_nm: '제외' },
        { road_addr_part1: ' 서울특별시 강서구 가상로 12 ', bd_nm: ' 가상아파트 ', jibun_addr: '무관한 지번' }
      ]
    });
    mocks.createSession.mockResolvedValue({ id: 's1' });
    mocks.getSession.mockResolvedValue({ id: 's1', selected_floorplan_asset_id: null, address_id: null, has_report: false });
    render(<SessionChat />);
    fireEvent.click(screen.getByRole('button', { name: '주소로 평면도 찾기' }));
    const field = screen.getByLabelText('지역과 아파트 이름');
    expect(document.activeElement).toBe(field);
    fireEvent.change(field, { target: { value: ' 강서구 가상 ' } });
    fireEvent.click(screen.getByRole('button', { name: '주소 찾기' }));
    const option = await screen.findByRole('button', { name: /가상로 12/ });
    expect(mocks.searchAddress).toHaveBeenCalledWith('강서구 가상');
    expect(mocks.createSession).not.toHaveBeenCalled();
    expect(mocks.track).not.toHaveBeenCalled();
    expect(screen.queryByText(/제외/)).toBeNull();
    fireEvent.click(option);
    fireEvent.click(option);
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce());
    expect(mocks.createSession).toHaveBeenCalledOnce();
    expect(mocks.track.mock.calls).toEqual([['address']]);
    expect(mocks.send).toHaveBeenCalledWith(
      '우리 집 주소예요. 서울특별시 강서구 가상로 12 (가상아파트)', undefined,
      { road_address: '서울특별시 강서구 가상로 12', apartment_name: '가상아파트' }
    );
    expect(window.location.pathname).toBe('/sessions/s1');
  });

  it('입력 중 주소 검색에 실패해도 돌아오면 초안이 그대로 남는다', async () => {
    mocks.searchAddress.mockRejectedValue(new Error('내부 오류'));
    render(<SessionChat />);
    const entry = () => screen.queryByRole('button', { name: '주소로 평면도 찾기' });
    fireEvent.click(entry()!);
    fireEvent.change(screen.getByLabelText('지역과 아파트 이름'), { target: { value: '가상단지' } });
    fireEvent.click(screen.getByRole('button', { name: '주소 찾기' }));
    expect(await screen.findByText(/지금은 주소 검색이 어려워요/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '질문으로 돌아가기' }));
    await waitFor(() => expect(document.activeElement).toBe(input()));
    fireEvent.change(input(), { target: { value: '제가 쓴 질문' } });
    fireEvent.click(entry()!);
    fireEvent.click(screen.getByRole('button', { name: '질문으로 돌아가기' }));
    expect(input().value).toBe('제가 쓴 질문');
    expect(mocks.createSession).not.toHaveBeenCalled();
    expect(mocks.send).not.toHaveBeenCalled();
  });

  it('주소를 골라도 미전송 질문은 대화 입력창에만 남고 요청에 섞이지 않는다', async () => {
    mocks.searchAddress.mockResolvedValue({
      total_count: 1, items: [{ road_addr_part1: '가상로 12', bd_nm: '가상아파트' }]
    });
    mocks.createSession.mockResolvedValue({ id: 's1' });
    mocks.getSession.mockResolvedValue({ id: 's1', selected_floorplan_asset_id: null, address_id: 'a1', has_report: false });
    render(<SessionChat />);
    fireEvent.change(input(), { target: { value: '아직 보내지 않은 질문' } });
    fireEvent.click(screen.getByRole('button', { name: '주소로 평면도 찾기' }));
    fireEvent.change(screen.getByLabelText('지역과 아파트 이름'), { target: { value: '가상아파트' } });
    fireEvent.click(screen.getByRole('button', { name: '주소 찾기' }));
    fireEvent.click(await screen.findByRole('button', { name: /가상로 12/ }));
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce());
    expect(JSON.stringify(mocks.send.mock.calls)).not.toContain('아직 보내지 않은 질문');
    expect(input().value).toBe('아직 보내지 않은 질문');
  });

  it('주소 선택 후 세션 생성에 실패해도 같은 후보에서 다시 시작할 수 있다', async () => {
    mocks.searchAddress.mockResolvedValue({ total_count: 1, items: [{ road_addr_part1: '서울특별시 강서구 가상로 12' }] });
    mocks.createSession.mockRejectedValueOnce(new Error()).mockResolvedValueOnce({ id: 's2' });
    mocks.getSession.mockResolvedValue({ id: 's2', selected_floorplan_asset_id: null, address_id: null, has_report: false });
    render(<SessionChat />);
    fireEvent.click(screen.getByRole('button', { name: '주소로 평면도 찾기' }));
    fireEvent.change(screen.getByLabelText('지역과 아파트 이름'), { target: { value: '강서 가상' } });
    fireEvent.click(screen.getByRole('button', { name: '주소 찾기' }));
    fireEvent.click(await screen.findByRole('button', { name: /가상로 12/ }));
    await screen.findByRole('alert');
    expect(mocks.send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /가상로 12/ }));
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce());
    expect(mocks.send.mock.calls[0]?.[2]).toEqual({ road_address: '서울특별시 강서구 가상로 12' });
    expect(mocks.searchAddress).toHaveBeenCalledOnce();
  });

  it.each(['검색 결과', '후보 카드'])('%s를 키보드로 펼치면 첫 추가 주소에 포커스하고 선택은 기다린다', (kind) => {
    const candidates = ['1', '2', '3', '4', '5'].map(id => ({ id, road_address: '예시로 ' + id }));
    render(kind === '검색 결과'
      ? <PlanAddressLookup initialOptions={candidates} disabled={false} onPick={mocks.send} />
      : (
        <ChatActionsProvider value={{ busy: false, sessionId: 's1', sendMessage: mocks.send }}>
          <AddressCandidatesCard payload={{ candidates }} />
        </ChatActionsProvider>
      ));
    const more = screen.getByRole('button', { name: '주소 2곳 더 보기' });
    more.focus();
    fireEvent.click(more, { detail: 0 });
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /예시로 4/ }));
    expect(mocks.send).not.toHaveBeenCalled();
    more.focus();
    fireEvent.click(more, { detail: 0 });
    expect(screen.queryByText('예시로 4')).toBeNull();
    fireEvent.click(more, { detail: 1 });
    expect(document.activeElement).toBe(more);
    fireEvent.click(screen.getByRole('button', { name: /예시로 4/ }));
    expect(mocks.send).toHaveBeenCalledOnce();
  });

  it('푸터에서 대화로 돌아올 때 페이지 위치만 복구하고 대화 스크롤은 지킨다', () => {
    render(
      <>
        <SessionChat sessionId="s" initialSession={unit as SessionResponse} />
        <a href="/terms">이용약관</a>
      </>
    );
    const thread = screen.getByRole('region', { name: '사전검토 대화' });
    const scroll = vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    const original = window.scrollY;
    try {
      Object.assign(window, { scrollY: 116 });
      thread.scrollTop = 240;
      // 대화 안의 모바일 고지에도 같은 링크가 있다. 여기서는 대화 밖(페이지 푸터)의 링크를 쓴다.
      screen.getAllByRole('link', { name: '이용약관' }).at(-1)!.focus();
      fireEvent.scroll(window);
      expect(scroll).not.toHaveBeenCalled();
      thread.focus();
      expect(scroll).toHaveBeenCalledExactlyOnceWith({ top: 0, behavior: 'instant' });
      expect(thread.scrollTop).toBe(240);
      Object.assign(window, { scrollY: 0 });
      input().focus();
      expect(scroll).toHaveBeenCalledOnce();
    } finally {
      Object.assign(window, { scrollY: original });
      scroll.mockRestore();
    }
  });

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
    mocks.getSession.mockResolvedValue({ id: 's1', selected_floorplan_asset_id: null, address_id: null, has_report: false });
    render(<SessionChat />);
    fireEvent.change(input(), { target: { value: '발코니를 넓히고 싶어요' } });
    submit();
    await screen.findByRole('alert');
    expect(input().value).toBe('발코니를 넓히고 싶어요');
    submit();
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce());
    expect(mocks.send).toHaveBeenCalledWith('발코니를 넓히고 싶어요');
    // 주소가 없는 세션은 입력창이 주소부터 묻는다(상단 단계 바는 없다).
    await waitFor(() => expect(input().placeholder).toBe('궁금한 점을 적어 주세요'));
    expect(screen.queryByRole('list', { name: '사전검토 순서' })).toBeNull();
  });

  it('도면 없이도 질문으로 시작하고, 저장된 주소가 있으면 주소를 다시 묻지 않는다', async () => {
    mocks.createSession.mockResolvedValue({ id: 's1' });
    mocks.getSession.mockResolvedValue({
      id: 's1', selected_floorplan_asset_id: null, address_id: 'a1', has_report: false,
      address: { apartment_name: '별빛아파트' }
    });
    render(<SessionChat />);
    fireEvent.click(screen.getByRole('button', { name: /도면이 없어요/ }));
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce());
    // 세션 조회가 반영되면 안내 문구가 바뀐다. 입력창 위에 칩은 두지 않는다.
    await waitFor(() => expect(input().placeholder).toBe('궁금한 점을 적어 주세요'));
    expect(screen.queryByRole('list', { name: '지금 검토하는 내용' })).toBeNull();
  });

  it('도면이 저장되어도 리포트가 준비되기 전까지는 리포트 링크를 보여 주지 않는다', async () => {
    mocks.getSession.mockResolvedValue({
      id: 's',
      address_id: 'a1', selected_floorplan_asset_id: 'f', has_report: false
    });
    render(<SessionChat sessionId="s" />);
    // 세션 조회가 반영될 때까지 기다린다(주소가 있으면 안내 문구가 바뀐다).
    await waitFor(() => expect(input().placeholder).toBe('궁금한 점을 적어 주세요'));
    expect(screen.queryByText('리포트 보기')).toBeNull();
  });

  it('분석 전에 닫은 대화는 현재 첨부를 재검색하지 않고 직접 분석을 이어갈 수 있다', () => {
    const initial = {
      id: 's', address_id: 'address', selected_floorplan_asset_id: 'drawing', has_report: false,
      status: 'floorplan_selected', work_attached: true, work_detail_revision: 'revision',
      work_can_search: true, judgment_schema: {}
    } as SessionResponse;
    render(<SessionChat sessionId="s" initialSession={initial} />);
    expect(mocks.send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '첨부된 도면 분석하기' }));
    expect(mocks.send).toHaveBeenCalledOnce();
    expect(mocks.send).toHaveBeenCalledWith('도면을 첨부했어요. 분석해 주세요.');
  });

  it('분석이 완료된 빈 결과는 재분석과 상담을 함께 요청하지 않는다', () => {
    const initial = {
      id: 's', address_id: 'address', selected_floorplan_asset_id: 'drawing', has_report: false,
      status: 'floorplan_selected', work_attached: true, work_detail_revision: 'revision',
      work_can_search: true, judgment_schema: { wall_objects: [], window_objects: [] }
    } as SessionResponse;
    render(<SessionChat sessionId="s" initialSession={initial} />);
    expect(screen.queryByRole('button', { name: '첨부된 도면 분석하기' })).toBeNull();
    expect(screen.getByRole('button', { name: '전문가에게 물어보기' })).toBeTruthy();
    expect(mocks.send).not.toHaveBeenCalled();
  });

  it('상세 화면에서 확인한 현재 세션만 재사용한다', async () => {
    const initial = {
      id: 's', selected_floorplan_asset_id: null, address_id: 'a', has_report: true
    } as SessionResponse;
    const view = render(<SessionChat key="s" sessionId="s" initialSession={initial} />);
    expect(screen.getByRole('link', { name: '리포트 보기' }).getAttribute('href')).toBe('/sessions/s/report');
    expect(mocks.getSession).not.toHaveBeenCalled();
    mocks.getSession.mockResolvedValueOnce({ ...initial, id: 'other', has_report: false });
    view.rerender(<SessionChat key="other" sessionId="other" initialSession={initial} />);
    expect(screen.queryByRole('link', { name: '리포트 보기' })).toBeNull();
    await waitFor(() => expect(mocks.getSession).toHaveBeenCalledOnce());
    expect(mocks.getSession).toHaveBeenCalledWith('other');
    expect(mocks.send).not.toHaveBeenCalled();
  });

  it('이력은 먼저 보여 주고 세션 확인에 실패하거나 다른 세션이면 도구와 결과를 열지 않는다', async () => {
    mocks.history.mockReturnValue([{
      role: 'assistant', id: 'request', content: '우리 집 도면을 확인해요.', createdAt: '',
      dynamics: [{ root: 'fp', elements: {
        fp: { type: 'FloorplanRequest', props: { prior_asset_id: null, work_address_revision: 'unit:place' } }
      } }]
    }]);
    const correct = {
      id: 's', selected_floorplan_asset_id: null, work_enabled: true, work_attached: false,
      address_id: 'a1', work_can_search: false, work_detail_revision: 'place', has_report: false
    };
    mocks.getSession.mockRejectedValueOnce(new Error('private'))
      .mockResolvedValueOnce({ ...correct, id: 'other', has_report: true })
      .mockResolvedValueOnce({ ...correct, work_attached: true })
      .mockResolvedValueOnce(correct);
    const { container } = render(<SessionChat sessionId="s" />);
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      const retry = await screen.findByRole('button', { name: '검토 상태 다시 확인' });
      expect(screen.getByText('우리 집 도면을 확인해요.')).toBeTruthy();
      expect(screen.queryByLabelText('호수')).toBeNull();
      expect(screen.queryByRole('link', { name: '리포트 보기' })).toBeNull();
      expect(container.querySelector('input[type=file]')).toBeNull();
      expect(screen.queryByText(/private/)).toBeNull();
      expect(mocks.getSession).toHaveBeenCalledTimes(attempt);
      fireEvent.click(retry);
    }
    expect(await screen.findByLabelText('호수')).toBeTruthy();
    expect(mocks.getSession).toHaveBeenCalledTimes(4);
    expect(mocks.send).not.toHaveBeenCalled();
  });

  it('이전 도면 세션은 검토 결과나 업로드 대신 동·호수 입력부터 재개한다', async () => {
    mocks.getSession.mockResolvedValue({
      id: 's', selected_floorplan_asset_id: null,
      address_id: 'a1', address: { apartment_name: '가상아파트', road_address: '테스트로 1' },
      work_enabled: true, work_can_search: false, work_detail_revision: 'place',
      floorplan_needs_refresh: true, selected_floorplan_asset_id: null, has_report: false
    });
    const { container } = render(<SessionChat sessionId="s" />);
    expect(await screen.findByLabelText('동')).toBeTruthy();
    expect(screen.getByLabelText('호수')).toBeTruthy();
    expect(screen.queryByRole('link', { name: '리포트 보기' })).toBeNull();
    expect(container.querySelector('input[type=file]')).toBeNull();
    expect(mocks.send).not.toHaveBeenCalled();
  });

  it('단지만 입력했을 때 주소를 다시 묻고 스크롤해도 리포트 링크를 유지한다', async () => {
    mocks.getSession.mockResolvedValueOnce({ id: 's', selected_floorplan_asset_id: null, address_id: 'a1', work_can_search: false, has_report: false });
    const view = render(<SessionChat key="s" sessionId="s" />);
    await waitFor(() => expect(input().placeholder).toBe('궁금한 점을 적어 주세요'));
    mocks.getSession.mockResolvedValueOnce({ id: 'other', selected_floorplan_asset_id: null, address_id: 'a2', has_report: true });
    view.rerender(<SessionChat key="other" sessionId="other" />);
    const link = await screen.findByRole('link', { name: '리포트 보기' });
    const scroller = screen.getByRole('region', { name: '사전검토 대화' });
    expect(scroller.contains(link)).toBe(false);
    fireEvent.scroll(scroller, { target: {scrollTop:0} });
    expect(link.getAttribute('href')).toBe('/sessions/other/report');
    expect(link.hasAttribute('data-redundant')).toBe(false);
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

  it('시작 화면에서 평면도를 바로 올리면 보낼 말 없이 대화를 열고 올리기 카드를 보여 준다', async () => {
    mocks.createSession.mockResolvedValueOnce({ id: 'new' });
    mocks.getSession.mockResolvedValue({
      id: 'new', selected_floorplan_asset_id: null, has_report: false, work_enabled: true, work_can_search: false
    });
    const { container } = render(<SessionChat />);
    fireEvent.click(screen.getByRole('button', { name: '갖고 있는 평면도 올리기' }));
    await waitFor(() => expect(container.querySelector('input[type=file]')).toBeTruthy());
    expect(mocks.track).toHaveBeenCalledWith('upload');
    expect(window.location.pathname).toBe('/sessions/new');
    // 주소부터 묻지 않고, 아무 말도 대신 보내지 않는다.
    expect(screen.queryByLabelText('지역과 아파트 이름')).toBeNull();
    expect(mocks.send).not.toHaveBeenCalled();
  });

  it('도면이 없는 대화에서는 입력창 옆에서 평면도를 올릴 수 있고, 도면이 있으면 그 버튼을 두지 않는다', () => {
    const empty = { id: 's', selected_floorplan_asset_id: null, has_report: false } as SessionResponse;
    const { container, unmount } = render(<SessionChat sessionId="s" initialSession={empty} />);
    expect(container.querySelector('input[type=file]')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '평면도 사진 올리기' }));
    expect(container.querySelector('input[type=file]')).toBeTruthy();
    unmount();
    render(<SessionChat sessionId="s" initialSession={unit as SessionResponse} />);
    expect(screen.queryByRole('button', { name: '평면도 사진 올리기' })).toBeNull();
  });

  it('사진을 올리는 중에는 대화가 이어져도 올리기 카드를 거두지 않고, 그동안 보내기를 막는다', async () => {
    const empty = { id: 's', selected_floorplan_asset_id: null, has_report: false } as SessionResponse;
    mocks.uploadSessionFloorplan.mockReturnValue(new Promise(() => {}));
    const { container, rerender } = render(<SessionChat sessionId="s" initialSession={empty} />);
    fireEvent.click(screen.getByRole('button', { name: '평면도 사진 올리기' }));
    fireEvent.drop(screen.getByTestId('floorplan-dropzone'), {
      dataTransfer: { types: ['Files'], files: [new File(['x'], 'plan.jpg', { type: 'image/jpeg' })] }
    });
    await waitFor(() => expect(mocks.uploadSessionFloorplan).toHaveBeenCalled());
    await waitFor(() => expect(input().disabled).toBe(true));
    // 잠긴 입력창은 미리 적으라고 하지 않고, 언제 적을 수 있는지 알린다.
    expect(input().placeholder).toBe('평면도 확인이 끝나면 적을 수 있어요');
    // 올리는 사이 앞선 답변이 도착해 대화가 길어져도 카드는 남아 있어야 한다.
    mocks.history.mockReturnValue([{ id: 'late', role: 'assistant', content: '앞선 질문의 답변이에요.' }]);
    rerender(<SessionChat sessionId="s" initialSession={empty} />);
    expect(container.querySelector('#upload-s')).toBeTruthy();
  });

  it('답변 중에 글을 적으면 둥근 버튼은 보내기로 남고, 눌러도 적은 글을 지우거나 보내지 않는다', () => {
    mocks.status.mockReturnValue('streaming');
    render(<SessionChat sessionId="s" initialSession={unit as SessionResponse} />);
    fireEvent.change(input(), { target: { value: '다음 질문' } });
    const button = screen.getByRole('button', { name: '메시지 보내기' });
    expect(button.getAttribute('aria-disabled')).toBe('true');
    fireEvent.click(button);
    expect(input().value).toBe('다음 질문');
    expect(mocks.send).not.toHaveBeenCalled();
    expect(screen.getByText('답변이 끝나면 보낼 수 있어요.')).toBeTruthy();
  });

  it('대화 화면은 입력창 아래에 법적 고지 전문과 사업자 표기를 늘 보이게 둔다', () => {
    render(<SessionChat sessionId="s" initialSession={unit as SessionResponse} />);
    const legal = screen.getByRole('contentinfo', { name: '서비스 고지' });
    expect(legal.textContent).toContain('본 서비스는 AI 기반 사전 검토 시스템입니다. 최종 행위허가 여부는 관할 행정기관 판단에 따라 달라질 수 있습니다.');
    // 대화(스크롤) 안이 아니라 입력창과 같은 도크에 있다 — 답변 바로 밑에 붙지 않는다.
    expect(legal.closest('.chat-dock')).toBeTruthy();
    expect(legal.closest('.chat-scroll')).toBeNull();
    // 사업자 표기는 누르지 않아도 보인다(DESIGN.md §4.8).
    expect(legal.textContent).toContain('신한이너텍 주식회사');
    expect(legal.textContent).toContain('사업자등록번호 106-86-55414');
    expect(screen.queryByRole('button', { name: '사업자 정보' })).toBeNull();
    expect(screen.getByText('개인정보처리방침').getAttribute('href')).toBe('/privacy');
  });
});
