import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import type { ChatMessage } from '@/components/a2ui';
import type { SessionResponse } from '@/lib/sessions/api';
import { latestPlanRequest, presentThreadCards } from '@/components/a2ui/presentation';
import { overlayKey, savedWorkOverlay } from '@/components/a2ui/work-overlay';
import { ChatActionsProvider } from './chat-actions';
import { MessageThread } from './MessageThread';

const { search, send, getSession, sign } = vi.hoisted(() => ({
  search: vi.fn(), send: vi.fn(), getSession: vi.fn(), sign: vi.fn()
}));
vi.mock('@/lib/sessions/api', async (load) => ({
  ...await load<typeof import('@/lib/sessions/api')>(), getSession, getFloorplanAssetSignedUrl: sign
}));
const upload = vi.hoisted(() => vi.fn());
vi.mock('@/lib/leads/ensure-anonymous-session', () => ({ ensureAnonymousSession: vi.fn() }));
vi.mock('@/lib/sessions/upload', () => ({ uploadSessionFloorplan: upload, deleteSessionFloorplan: vi.fn() }));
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

function conversation(messages: ChatMessage[], busy = false, asset: string | null = null, session?: SessionResponse) {
  return (
    <ChatActionsProvider value={{
      sessionId: 'session', sendMessage: send, busy, selectedFloorplanAssetId: asset, session
    }}>
      <MessageThread
        messages={messages} streaming={busy} streamingText="" activity={[]} error={null}
      />
    </ChatActionsProvider>
  );
}

describe('현재 워크 첨부와 대화 복원', () => {
  const empty = { wall_objects: [], window_objects: [] };
  function restored(
    messages: ChatMessage[], fields: Record<string, unknown> = {},
    asset = 'work', busy = false
  ) {
    const session = {
      id: 'session', selected_floorplan_asset_id: 'work', work_attached: true,
      work_can_search: true, work_detail_revision: 'unit-filled', has_report: false,
      judgment_schema: empty, ...fields
    } as SessionResponse;
    return (
      <ChatActionsProvider value={{
        sessionId: 'session', selectedFloorplanAssetId: asset, session, sendMessage: send, busy,
        hasReport: session.has_report, hasConsultation: session.status === 'handoff'
      }}>
        <MessageThread messages={messages} streaming={busy} streamingText="" activity={[]} error={null} restoredWorkId={asset} />
      </ChatActionsProvider>
    );
  }

  const wall = {
    id: 'pred:1', wall_type: 'UNKNOWN', coords: [{ x: 1, y: 3 }, { x: 99, y: 4 }, { x: 98, y: 8 }]
  };
  const saved = {
    id: 'session', selected_floorplan_asset_id: 'work', status: 'analyzing',
    work_attached: true, work_plan_size: [1000, 800],
    judgment_schema: { wall_objects: [wall], window_objects: [] }
  };
  const card = {
    asset_id: 'work', vocab_version: 4, image: { width: 1000, height: 800 },
    regions: [{ region_id: 'pred:1', class_name: 'wall_unknown', polygon: [1, 3, 99, 4, 98, 8] }]
  };
  const overlay = (type: string): ChatMessage => ({
    ...reply,
    dynamics: [{ root: 'ov', elements: { ov: { type: 'FloorplanOverlay', props: {
      ...card, regions: [{ ...card.regions[0], class_name: type }]
    } } } }]
  });

  it.each([[], [overlay('wall_other')], [overlay('wall_nonbearing')]].map((messages) => ({ messages })))(
    '누락되거나 분류가 바뀐 카드 대신 실제 도면의 최신 좌표를 한 번만 보여 준다 %j',
    async ({ messages }) => {
      getSession.mockResolvedValue(saved);
      sign.mockResolvedValue('https://example.test/current.jpg');
      const view = render(restored([ask, ...messages], saved));
      const frame = await screen.findByRole('group', { name: '도면 분석 오버레이' });
      const image = frame.querySelector('image')!;
      expect(image.getAttribute('width')).toBe('1000');
      expect(image.getAttribute('height')).toBe('800');
      expect(frame.querySelector('polygon')).toBeNull();
      fireEvent.load(image);
      expect(frame.querySelector('polygon')?.getAttribute('points')).toBe('1,3 99,4 98,8');
      const uncertain = screen.getByText('미확정 벽').closest('li');
      expect(uncertain?.textContent).toContain('전문가 확인');
      expect(uncertain?.querySelector('[data-kind="uncertain"]')).toBeTruthy();
      expect(screen.queryByText('비내력벽 후보')).toBeNull();
      expect(view.container.querySelectorAll('.plan-selection')).toHaveLength(1);
      expect(sign).toHaveBeenCalledOnce();
      expect(sign).toHaveBeenCalledWith('session', 'work');
      expect(send).not.toHaveBeenCalled();
      expect(search).not.toHaveBeenCalled();
    }
  );

  it('내력벽·미확정 벽과 창호를 구분하고 번호가 같아도 좌표와 원래 분류가 다르면 이전 카드로 본다', () => {
    const from = (fields = {}) => savedWorkOverlay({ ...saved, ...fields } as unknown as SessionResponse);
    expect(from()).toEqual(card);
    const other = from({ judgment_schema: {
      wall_objects: [wall, { ...wall, id: 'w2', wall_type: 'LOAD_BEARING' },
        { ...wall, id: 'w3', wall_type: 'NON_LOAD_BEARING' }],
      window_objects: [{ id: 'win', coords: wall.coords }]
    } });
    expect(other?.regions?.map((r) => r.class_name)).toEqual([
      'wall_unknown', 'wall_reinforced_concrete', 'wall_nonbearing', 'window'
    ]);
    const legacy = { ...card, regions: [{ ...card.regions[0]!, class_name: 'wall_other' }] };
    expect(overlayKey(legacy)).toBe(overlayKey(card));
    expect(overlayKey({ ...legacy, vocab_version: 3 })).not.toBe(overlayKey(card));
    expect(overlayKey({ ...card, image: { width: 999, height: 800 } })).not.toBe(overlayKey(card));
    expect(overlayKey({ ...card, regions: [{ ...card.regions[0]!, polygon: [2, 3, 99, 4, 98, 8] }] }))
      .not.toBe(overlayKey(card));
  });

  it.each([
    { work_plan_size: null }, { work_plan_size: [90, 800] }, { work_plan_size: [0, 800] },
    { judgment_schema: { ...empty, wall_objects: [wall, { ...wall, coords: [{ x: 2, y: 3 }, ...wall.coords.slice(1)] }] } },
    { judgment_schema: { ...empty, wall_objects: [{ ...wall, wall_type: 'UNRECOGNIZED' }] } },
    { judgment_schema: { ...empty, wall_objects: [{ ...wall, coords: [{ x: 1, y: 1 }] }] } },
    { judgment_schema: { ...saved.judgment_schema, selected_walls: ['pred:1'] } },
    { work_attached: false }, { has_report: true }, { review_form: { status: 'questions' } }
  ])('크기와 좌표가 불확실하거나 이미 제출한 경우 위치 선택을 되살리지 않는다 %j', (fields) => {
    render(restored([ask], { ...saved, ...fields }));
    expect(sign).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it('최신 조회에서 같은 도면의 판단이 바뀌면 복원 도중에도 이전 이미지를 열지 않는다', async () => {
    sign.mockResolvedValue('https://example.test/old.jpg');
    getSession.mockResolvedValue({ ...saved, judgment_schema: {
      ...empty, wall_objects: [{ ...wall, wall_type: 'LOAD_BEARING' }]
    } });
    const view = render(restored([ask], saved));
    expect(await screen.findByText('이전 도면이에요')).toBeTruthy();
    expect(view.container.querySelector('image, polygon')).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('이전 도면 답변에 대응한 입력만 묶고 최신 질문과 답변은 남긴다', () => {
    const old = Array.from({ length: 7 }, (_, i) => ({
      ...ask, id: 'old-' + i, content: '예전 질문 ' + i, replyRetired: true
    }));
    const view = render(conversation([...old, ask, reply]));
    const details = view.container.querySelector('details')!;
    expect(details.open).toBe(false);
    expect(details.querySelectorAll('li')).toHaveLength(7);
    expect(details.contains(screen.getByText(ask.content))).toBe(false);
    expect(details.contains(screen.getByText(reply.content))).toBe(false);
    fireEvent.click(screen.getByText('이전 도면 관련 입력 7건'));
    expect(details.open).toBe(true);
    view.rerender(conversation([...old, ask, reply, { ...ask, id: 'new', content: '새 질문' }], true));
    expect(details.open).toBe(true);
    expect(details.contains(screen.getByText('새 질문'))).toBe(false);
    expect(send).not.toHaveBeenCalled();
  });

  it('라인에 호수를 보완한 뒤에도 현재 첨부를 한 번만 열 수 있다', () => {
    const view = render(restored([request('line'), reply]));
    expect(screen.getAllByRole('button', { name: '도면 보기' })).toHaveLength(1);
    view.rerender(restored([request('unit-filled'), reply]));
    expect(screen.getAllByRole('button', { name: '도면 보기' })).toHaveLength(1);
    expect(search).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
    expect(screen.queryByText('사진 고르기')).toBeNull();
  });

  it('검출된 벽과 창호가 없으면 버튼을 눌렀을 때만 상담 대화를 연다', () => {
    const view = render(restored([reply], {}, 'work', true));
    const consult = () => screen.getByRole('button', { name: '전문가에게 물어보기' }) as HTMLButtonElement;
    expect(consult().disabled).toBe(true);
    view.rerender(restored([reply]));
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(consult());
    expect(send).toHaveBeenCalledOnce();
    expect(send).toHaveBeenCalledWith('전문가 확인을 받고 싶어요.');
    view.rerender(restored([{ ...reply, dynamics: [{ kind: 'consultation-handoff', payload: {} }] }]));
    expect(screen.queryByRole('button', { name: '전문가에게 물어보기' })).toBeNull();
    expect(screen.queryByText('사진 고르기')).toBeNull();
  });

  it.each([
    { judgment_schema: {} },
    { judgment_schema: { wall_objects: [] } },
    { judgment_schema: { ...empty, window_objects: [{ id: 'w' }] } },
    { judgment_schema: { ...empty, wall_objects: [{ id: 'w' }] } },
    { review_form: { status: 'hold' } },
    { register_state: { status: 'failed' } },
    { register_state: { status: 'needs_input' } },
    { completion_decision: 'HOLD_OR_HANDOFF' },
    { status: 'handoff' },
    { has_report: true }
  ])('분석 중이거나 다른 검토 단계가 있으면 상담을 중복 제안하지 않는다 %j', (fields) => {
    render(restored([reply], fields));
    expect(screen.queryByRole('button', { name: '전문가에게 물어보기' })).toBeNull();
  });

  it.each([
    { floorplan_needs_refresh: true },
    { work_attached: false },
    { selected_floorplan_asset_id: 'other' },
    { work_can_search: false },
    { work_detail_revision: null },
    { id: 'other' }
  ])('세션·첨부를 확정할 수 없으면 도면 버튼과 상담을 만들지 않는다 %j', (fields) => {
    render(restored([reply], fields));
    expect(screen.queryByRole('button', { name: '도면 보기' })).toBeNull();
    expect(screen.queryByRole('button', { name: '전문가에게 물어보기' })).toBeNull();
    expect(search).not.toHaveBeenCalled();
  });
});

describe('주소를 고르기 전 대화', () => {
  const home = { road_address: '서울특별시 시험구 가상로 10', apartment_name: '가상·구름아파트' };
  const options = Array.from({ length: 5 }, (_, i) => ({ ...home, road_address: home.road_address + i }));
  const card = (hits: typeof options, id = 'pick'): ChatMessage => ({
    ...request('needs_address', id), content: '주소를 골라 주세요.',
    dynamics: [{ root: 'fp', elements: { fp: { type: 'FloorplanRequest', props: {
      prior_asset_id: null, work_address_revision: 'needs_address', address_options: hits
    } } } }]
  });
  const info = { ...ask, id: 'info', content: '시험구 가상 구름 224동인데요' };
  const line = { ...ask, id: 'line', content: '2호 라인인데요' };
  const find = { ...ask, id: 'find', content: '도면 찾아줘요' };
  const prompt = { ...reply, content: '아래 카드에서 주소를 선택해 주세요.' };
  const row = { ...request('needs_address', 'followup'), content: '먼저 우리 집 주소를 선택해 주세요.' };
  const selected = { ...ask, content: '우리 집 주소예요. ' + home.road_address + ' (' + home.apartment_name + ')' };
  const session = {
    id: 'session', selected_floorplan_asset_id: null, work_detail_revision: 'confirmed',
    work_enabled: true, work_can_search: false, address: home
  } as unknown as SessionResponse;

  it('주소 후보가 대화 아래로 함께 이동하며 한 번만 선택할 수 있다', () => {
    const first = card(options);
    const view = render(conversation([info, first]));
    const list = screen.getByRole('list', { name: '주소 검색 결과' });
    expect(list.children).toHaveLength(3);
    fireEvent.click(screen.getByText('주소 2곳 더 보기'));
    const turns = [info, first, line, row, find, prompt];
    view.rerender(conversation(turns));
    expect(screen.getByRole('list', { name: '주소 검색 결과' })).toBe(list);
    expect(list.children).toHaveLength(5);
    expect(screen.getByText(prompt.content).compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(list.closest('[data-current-tools]')).toBeTruthy();
    expect(screen.queryByText(resume)).toBeNull();
    expect(screen.queryByLabelText('지역과 아파트 이름')).toBeNull();
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(options[4]!.road_address));
    expect(send).toHaveBeenCalledOnce();
    expect(send).toHaveBeenCalledWith('우리 집 주소예요. 서울특별시 시험구 가상로 104 (가상·구름아파트)', undefined, options[4]);
    expect(search).not.toHaveBeenCalled();
  });

  it('예전 대화에 주소 후보가 없어도 최신 안내 바로 아래에 입력창을 둔다', () => {
    const first = request();
    const view = render(conversation([first]));
    const input = screen.getByLabelText('지역과 아파트 이름') as HTMLInputElement;
    fireEvent.change(input, { target: { value: '가상 구름' } });
    view.rerender(conversation([first, line, row, find, prompt]));
    expect(screen.getByLabelText('지역과 아파트 이름')).toBe(input);
    expect(input.value).toBe('가상 구름');
    expect(screen.getByText(prompt.content).compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText(resume)).toBeNull();
    expect(search).not.toHaveBeenCalled();
  });

  it('다른 주소를 검색한 결과가 없으면 종전 후보를 없앤다', () => {
    const view = render(conversation([card(options)]));
    fireEvent.click(screen.getByText('다른 주소 찾기'));
    expect(screen.getByLabelText('지역과 아파트 이름')).toBeTruthy();
    view.rerender(conversation([card(options), ask, card([home], 'new')]));
    expect(screen.getByText(home.road_address)).toBeTruthy();
    view.rerender(conversation([card([home], 'new'), ask, card([], 'empty')]));
    expect(screen.queryByText(home.road_address)).toBeNull();
    expect(screen.getByLabelText('지역과 아파트 이름')).toBeTruthy();
    expect(search).not.toHaveBeenCalled();
  });

  it('확인한 같은 단지의 고객 발화만 동과 라인에 미리 채우고 고객 확인을 기다린다', () => {
    const turns = [info, card([home]), line, row, find, prompt, selected, request('unit:confirmed', 'units')];
    const view = render(conversation(turns));
    view.rerender(conversation(turns, false, null, session));
    expect((screen.getByLabelText('동') as HTMLInputElement).value).toBe('224');
    expect((screen.getByLabelText('라인') as HTMLInputElement).value).toBe('02');
    expect(screen.queryByLabelText('호수')).toBeNull();
    expect(send).not.toHaveBeenCalled();
    expect(search).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('준공도면 찾기'));
    expect(send).toHaveBeenCalledWith('224동 02라인의 준공도면을 찾아 주세요.', expect.any(Function),
      { address_revision: 'confirmed', building_dong: '224', unit_line: '02' });
  });

  it.each(['다른단지 224동', '이웃집 가상 구름 224동', '가상 구름 224동 225동', '가상 구름 224동인가요?'])(
    '다른 단지나 이웃집, 예시의 동과 라인은 가져오지 않는다 (%s)', (content) => {
      render(conversation([{ ...info, content }, card([home]), line, row, selected, request('unit:confirmed')], false, null, session));
      expect((screen.getByLabelText('동') as HTMLInputElement).value).toBe('');
      expect((screen.getByLabelText('호수') as HTMLInputElement).value).toBe('');
      expect(send).not.toHaveBeenCalled();
    }
  );
});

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
    expect(screen.queryByText('사진 고르기')).toBeNull();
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
    fireEvent.click(await screen.findByRole('button', { name: '평면도 올리기' }));
    const drop = await screen.findByTestId('floorplan-dropzone');
    upload.mockRejectedValueOnce(new Error('connection'));
    const file = new File(['x'], 'plan.png', { type: 'image/png' });
    fireEvent.change(container.querySelector('input[type="file"]')!, { target: { files: [file] } });
    await screen.findByRole('button', { name: '다시 올리기' });
    rerender(conversation([first, ask, reply, request('saved', 'again')]));
    fireEvent.click(screen.getByText(resume));
    expect(screen.getByTestId('floorplan-dropzone')).toBe(drop);
    expect(screen.getByText('plan.png')).toBeTruthy();
    expect(upload).toHaveBeenCalledOnce();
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
    await screen.findByText(/준공도면은 아직 등록돼 있지 않아요/);
    expect(screen.queryByDisplayValue('이전 단지')).toBeNull();
    expect(screen.queryByText(resume)).toBeNull();
    expect(screen.getAllByText('평면도 올리기')).toHaveLength(1);
    expect(search).toHaveBeenCalledTimes(1);
    expect(search).toHaveBeenCalledWith('session', 'different', expect.any(AbortSignal));
  });

  it('다시 연 대화에서 반복된 검색은 이어가기를 누르기 전까지 요청하지 않는다', async () => {
    search.mockResolvedValue({ status: 'no_match', candidates: [] });
    render(conversation([request('saved'), ask, request('saved', 'again')]));
    expect(search).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(resume));
    await screen.findByText(/준공도면은 아직 등록돼 있지 않아요/);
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
    const consult = await screen.findByRole('button', { name: '전문가에게 물어보기' });
    rerender(conversation([first, ask, reply]));
    fireEvent.click(screen.getByText(resume));
    expect(screen.getByRole('button', { name: '전문가에게 물어보기' })).toBe(consult);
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
    await screen.findByText(/준공도면은 아직 등록돼 있지 않아요/);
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
