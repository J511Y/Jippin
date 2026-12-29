import { cleanup, fireEvent, render, waitFor } from '@/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ChatActionsProvider, PastTurn, type SelectionDraft } from '@/components/agent/chat-actions';

const apiMocks = vi.hoisted(() => ({
  getFloorplanAssetSignedUrl: vi.fn(() => Promise.resolve('https://example.test/plan.jpg')),
  // 실제 SessionRow 의 부분집합만 흉내낸다 — 각 테스트가 필요한 필드만 명시.
  getSession: vi.fn(
    (): Promise<Record<string, unknown>> =>
      Promise.resolve({
        id: 'session-1', selected_floorplan_asset_id: 'asset-1',
        judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
      })
  ),
  updateSelectedWalls: vi.fn(
    (): Promise<{ selected_walls: string[]; selected_windows: string[] }> =>
      Promise.resolve({ selected_walls: [], selected_windows: [] })
  )
}));

vi.mock('@/lib/sessions/api', () => apiMocks);
vi.mock('@/lib/analytics/sessions-funnel', () => ({
  trackPrecheckOverlayView: vi.fn(),
  trackPrecheckWallSelect: vi.fn()
}));

import { FloorplanOverlayCard, type FloorplanOverlayPayload } from './FloorplanOverlayCard';

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function Card({
  payload,
  selectedFloorplanAssetId
}: {
  payload: FloorplanOverlayPayload;
  selectedFloorplanAssetId?: string | null;
}) {
  return (
    <ChatActionsProvider
      value={{
        sessionId: 'session-1',
        busy: false,
        sendMessage: vi.fn(),
        selectedFloorplanAssetId
      }}
    >
      <FloorplanOverlayCard payload={payload} />
    </ChatActionsProvider>
  );
}

const wallPayload: FloorplanOverlayPayload = {
  asset_id: 'asset-1',
  image: { width: 100, height: 100 },
  vocab_version: 4,
  regions: [
    {
      region_id: 'wall:1',
      class_name: 'wall_nonbearing',
      polygon: [10, 10, 20, 10, 20, 20]
    }
  ]
};

async function showPlan(view: ReturnType<typeof render>) {
  const group = await view.findByRole('group', { name: '도면 분석 오버레이' });
  const image = group.querySelector('image');
  if (!image) throw new Error('도면 이미지가 없습니다.');
  fireEvent.load(image);
  return group;
}

describe('실제 도면 로드', () => {
  it('현재 도면에서 동일한 벽이 세 번 저장돼도 한 곳으로 선택한다', async () => {
    const region = wallPayload.regions![0]!;
    const wall = { id: region.region_id, wall_type: 'NON_LOAD_BEARING', coords: [{x:10,y:10},{x:20,y:10},{x:20,y:20}] };
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1', work_attached: true, work_plan_size: [100,100],
      judgment_schema: { wall_objects: [wall, wall, wall], window_objects: [], selected_walls: [] }
    });
    const view = render(<Card payload={{ ...wallPayload, regions: [region, region, region] }} />);
    const group = await showPlan(view);
    const polygons = group.querySelectorAll('polygon[role="button"]');
    expect(polygons.length).toBe(1);
    fireEvent.click(polygons[0]!);
    expect(view.getByRole('button', { name: /1곳.*검토/ })).toBeTruthy();
  });

  it('서명 URL만 받아서는 이미지를 대신하는 선이나 검토 버튼을 표시하지 않는다', async () => {
    const view = render(<Card payload={wallPayload} />);
    const group = await view.findByRole('group', { name: '도면 분석 오버레이' });
    expect(group.getAttribute('aria-busy')).toBe('true');
    expect(group.querySelector('polygon')).toBeNull();
    expect(view.queryByRole('button', { name: /검토/ })).toBeNull();

    fireEvent.error(group.querySelector('image')!);
    expect(view.queryByRole('group', { name: '도면 분석 오버레이' })).toBeNull();
    expect(view.getByText('도면을 불러오지 못했어요')).toBeTruthy();
    expect(view.queryByText(/올려|업로드|분석 영역만/)).toBeNull();
    expect(apiMocks.updateSelectedWalls).not.toHaveBeenCalled();
    fireEvent.click(view.getByRole('button', { name: '도면 다시 불러오기' }));
    await showPlan(view);
    expect(apiMocks.getFloorplanAssetSignedUrl.mock.calls).toEqual([
      ['session-1', 'asset-1'], ['session-1', 'asset-1']
    ]);
    expect(view.getByText('1곳 검토를 요청했어요.')).toBeTruthy();
    expect(apiMocks.updateSelectedWalls).not.toHaveBeenCalled();
  });

  it('서명 실패 시 복원된 선택을 보여 주거나 검토를 보내지 않는다', async () => {
    apiMocks.getFloorplanAssetSignedUrl.mockRejectedValueOnce(new Error('offline'));
    const view = render(<Card payload={wallPayload} />);
    await view.findByRole('button', { name: '도면 다시 불러오기' });
    expect(view.container.querySelector('polygon')).toBeNull();
    expect(view.queryByRole('button', { name: /검토|선택/ })).toBeNull();
    expect(apiMocks.updateSelectedWalls).not.toHaveBeenCalled();
  });

  it('카드의 도면이 바뀌면 이전 이미지 로드 완료와 선택을 가져오지 않는다', async () => {
    const view = render(<Card payload={wallPayload} />);
    await showPlan(view);
    fireEvent.click(view.getByRole('button', { name: '고른 곳 바꾸기' }));
    await showPlan(view);
    expect(view.container.querySelector('polygon')).toBeTruthy();
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-2', judgment_schema: {}
    });
    view.rerender(<Card payload={{ ...wallPayload, asset_id: 'asset-2' }} />);
    const group = await view.findByRole('group', { name: '도면 분석 오버레이' });
    expect(group.querySelector('polygon')).toBeNull();
    await showPlan(view);
    expect(view.getByRole('button', { name: /비내력벽 후보, 누르면/ }).getAttribute('aria-pressed')).toBe('false');
  });

  it.each([
    { id: 'elsewhere', selected_floorplan_asset_id: 'asset-1' },
    { id: 'session-1' },
    { id: 'session-1', selected_floorplan_asset_id: 'asset-1', floorplan_needs_refresh: true }
  ])('서명돼도 현재 세션과 첨부를 확인하기 전에는 오버레이를 사용하지 않는다 %j', async (row) => {
    apiMocks.getSession.mockResolvedValueOnce(row);
    const view = render(<Card payload={wallPayload} />);
    const retry = await view.findByRole('button', { name: '도면 다시 불러오기' });
    expect(view.container.querySelector('image')).toBeNull();
    fireEvent.click(retry);
    await showPlan(view);
    fireEvent.click(view.getByRole('button', { name: '고른 곳 바꾸기' }));
    await showPlan(view);
    expect(view.container.querySelector('polygon')).toBeTruthy();
  });

  it('세션 조회 오류가 나면 그 전 도면의 선택 상태로 계속하지 않는다', async () => {
    apiMocks.getSession.mockRejectedValueOnce(new Error('temporarily unavailable'));
    const view = render(<Card payload={wallPayload} />);
    await view.findByRole('button', { name: '도면 다시 불러오기' });
    expect(view.container.querySelector('image')).toBeNull();
    expect(apiMocks.updateSelectedWalls).not.toHaveBeenCalled();
  });

  it('같은 도면을 다시 분석한 결과가 비어도 과거 후보를 재사용하지 않는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { wall_objects: [], window_objects: [] }
    });
    const view = render(<Card payload={wallPayload} />);
    await view.findByText('이전 도면이에요');
    expect(view.container.querySelector('image')).toBeNull();
    expect(view.queryByRole('button')).toBeNull();
  });

  it('연결이 해제된 도면은 표시하지 않는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({ id: 'session-1', selected_floorplan_asset_id: null });
    const view = render(<Card payload={wallPayload} />);
    expect(await view.findByText('이전 도면이에요')).toBeTruthy();
    expect(view.container.querySelector('image')).toBeNull();
    expect(view.queryByRole('button')).toBeNull();
  });

  it('로컬 미리보기만 서명 요청 없이 상호작용을 시연한다', () => {
    const view = render(
      <ChatActionsProvider value={{ sessionId: 'preview', busy: false, sendMessage: vi.fn(), simulateUploads: true }}>
        <FloorplanOverlayCard payload={wallPayload} />
      </ChatActionsProvider>
    );
    expect(view.getByRole('button', { name: /비내력벽 후보, 누르면/ })).toBeTruthy();
    expect(apiMocks.getFloorplanAssetSignedUrl).not.toHaveBeenCalled();
    expect(apiMocks.getSession).not.toHaveBeenCalled();
  });
});

describe('도면의 선택 안내', () => {
  it('표시된 범례만 읽히며 키보드 선택과 줌이 서로 간섭하지 않는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1', judgment_schema: {}
    });
    const view = render(<Card payload={wallPayload} />);
    const group = await showPlan(view);
    const wall = view.getByRole('button', { name: /비내력벽 후보, 누르면/ });
    const zoom = view.getByRole('button', { name: '확대' });
    expect(view.getByText('철거하고 싶은 벽을 눌러 주세요')).toBeTruthy();
    expect(group.contains(wall)).toBe(true);
    expect(group.contains(zoom)).toBe(false);
    const reset = view.getByRole('button', { name: '원래 크기로' });
    expect(reset.getAttribute('aria-disabled')).toBe('true');
    expect(reset).toHaveProperty('disabled', false);
    expect(view.queryByText(/고를 수 없어요/)).toBeNull();
    expect(view.queryByText(/바깥 공기/)).toBeNull();
    fireEvent.keyDown(wall, { key: 'Enter' });
    expect(wall.getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(zoom);
    expect(view.getByText('140%')).toBeTruthy();
    expect(reset.hasAttribute('aria-disabled')).toBe(false);
    expect(wall.getAttribute('aria-pressed')).toBe('true');
    fireEvent.keyDown(wall, { key: ' ' });
    expect(wall.getAttribute('aria-pressed')).toBe('false');
    expect(apiMocks.updateSelectedWalls).not.toHaveBeenCalled();
  });

  it('내력벽 후보만 있으면 선택과 검토 제출을 안내하지 않는다', async () => {
    const view = render(<Card payload={{
      ...wallPayload,
      regions: [{
        region_id: 'bearing',
        class_name: 'wall_reinforced_concrete',
        polygon: [10, 10, 20, 10, 20, 20]
      }]
    }} />);
    await showPlan(view);
    expect(view.getByText('고를 수 없어요')).toBeTruthy();
    expect(view.getByText('내력벽 후보만 표시됐어요')).toBeTruthy();
    expect(view.getByText('철거 여부는 전문가 확인이 필요해요.')).toBeTruthy();
    expect(view.queryByText(/다른 도면|올려|업로드/)).toBeNull();
    expect(view.queryByText(/점선을 눌러/)).toBeNull();
    expect(view.queryByRole('button', { name: /검토할 곳|철거 검토하기/ })).toBeNull();
  });

  it('선택할 대상이 없을 때만 상담을 제안하고 사용자가 눌러야 대화를 이어간다', async () => {
    const sendMessage = vi.fn();
    const payload = {
      ...wallPayload,
      regions: [{ region_id: 'rc', class_name: 'wall_reinforced_concrete', polygon: [0, 0, 8, 0, 8, 8] }]
    };
    const mount = (asset: string, hasConsultation = false) => (
      <ChatActionsProvider value={{
        sessionId: 'session-1', busy: false, sendMessage, selectedFloorplanAssetId: asset, hasConsultation
      }}>
        <FloorplanOverlayCard payload={payload} />
      </ChatActionsProvider>
    );
    const view = render(mount('asset-1'));
    await showPlan(view);
    expect(sendMessage).not.toHaveBeenCalled();
    fireEvent.click(view.getByRole('button', { name: '전문가에게 물어보기' }));
    expect(sendMessage).toHaveBeenCalledWith('전문가 확인을 받고 싶어요.');
    expect(apiMocks.updateSelectedWalls).not.toHaveBeenCalled();

    view.rerender(mount('asset-1', true));
    expect(view.queryByRole('button', { name: '전문가에게 물어보기' })).toBeNull();
    view.rerender(mount('new-asset'));
    expect(view.queryByRole('button', { name: '전문가에게 물어보기' })).toBeNull();
  });

  it('창호만 보이면 벽을 고르도록 유도하지 않고 창호 선택은 유지한다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1', judgment_schema: {}
    });
    const view = render(<Card payload={{
      ...wallPayload,
      regions: [{ region_id: 'win:1', class_name: 'window', polygon: [30, 30, 44, 30, 44, 40] }]
    }} />);
    await showPlan(view);
    const win = await view.findByRole('button', { name: /창호, 누르면/ });
    expect(view.getByText('철거하고 싶은 창호를 눌러 주세요')).toBeTruthy();
    expect(view.getByText(/벽은 전문가 확인이 필요해요/)).toBeTruthy();
    expect(view.queryByText(/다른 도면|올려|업로드/)).toBeNull();
    fireEvent.click(win);
    expect(win.getAttribute('aria-pressed')).toBe('true');
    expect(view.getByRole('status').textContent).toBe('창호 1곳');
  });

  it('고르면 전문가 확인으로 보류될 비내력벽 후보는 미확정 벽으로 보여 준다', async () => {
    const view = render(<Card payload={{
      ...wallPayload,
      regions: [
        { region_id: 'sure:1', class_name: 'wall_nonbearing', polygon: [10, 10, 20, 10, 20, 20] },
        { region_id: 'doubt:1', class_name: 'wall_nonbearing', polygon: [50, 50, 60, 50, 60, 60], needs_expert: true }
      ]
    }} />);
    await showPlan(view);
    const legend = view.getByRole('list', { name: '고를 수 있어요' }).textContent;
    expect(legend).toContain('비내력벽 후보1곳');
    expect(legend).toContain('미확정 벽· 전문가 확인1곳');
    expect(view.getByText(/골라도 자동 검토 대신 전문가 확인으로 이어져요/)).toBeTruthy();
    expect(view.getAllByRole('button', { name: /비내력벽 후보, 누르면/ })).toHaveLength(1);
    fireEvent.click(view.getByRole('button', { name: /미확정 벽, 누르면/ }));
    expect(view.getByRole('status').textContent).toBe('미확정 벽 1곳');
  });

  it('미확정 벽도 함께 고를 수 있으면 벽과 창호를 모두 안내한다', async () => {
    const view = render(<Card payload={{
      ...wallPayload,
      regions: [
        { region_id: 'wall:2', class_name: 'wall_other', polygon: [10, 10, 20, 10, 20, 20] },
        { region_id: 'win:1', class_name: 'window', polygon: [30, 30, 44, 30, 44, 40] }
      ]
    }} />);
    await showPlan(view);
    expect(view.getByText('철거하고 싶은 곳을 눌러 주세요')).toBeTruthy();
    expect(view.getByText('미확정 벽').closest('li')?.textContent).toContain('전문가 확인');
    expect(view.queryByText(/창호는 점선/)).toBeNull();
    fireEvent.click(view.getByRole('button', { name: /미확정 벽, 누르면/ }));
    fireEvent.click(view.getByRole('button', { name: /창호, 누르면/ }));
    expect(view.getByRole('status').textContent).toBe('미확정 벽 1곳, 창호 1곳');
  });

  it.each([
    { drawingTop: 80, firstScroll: 40 },
    { drawingTop: 10, firstScroll: 0 }
  ])('도면을 자르지 않을 때만 첫 선택에서 제출 버튼을 보인다 ($drawingTop)', async ({ drawingTop, firstScroll }) => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1', judgment_schema: {}
    });
    const view = render(
      <div className="chat-scroll">
        <Card payload={{
          ...wallPayload,
          regions: [
            ...wallPayload.regions,
            { region_id: 'win:1', class_name: 'window', polygon: [30, 30, 44, 30, 44, 40] }
          ]
        }} />
      </div>
    );
    await showPlan(view);
    const wall = await view.findByRole('button', { name: /비내력벽 후보, 누르면/ });
    const scroll = view.container.querySelector<HTMLElement>('.chat-scroll')!;
    const drawing = view.container.querySelector('.plan-selection__drawing')!;
    const submit = view.container.querySelector('.plan-selection__submit')!;
    scroll.getBoundingClientRect = () => new DOMRect(0, 0, 320, 420);
    drawing.getBoundingClientRect = () => new DOMRect(0, drawingTop, 300, 290);
    submit.getBoundingClientRect = () => new DOMRect(0, 416, 300, 44);
    fireEvent.click(wall);
    expect(scroll.scrollTop).toBe(firstScroll);
    scroll.scrollTop = 5;
    fireEvent.click(view.getByRole('button', { name: /창호, 누르면/ }));
    expect(scroll.scrollTop).toBe(5);
  });
});

describe('선택 확인과 재시도', () => {
  function mountSelection() {
    const sendMessage = vi.fn();
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1', judgment_schema: {}
    });
    const view = render(
      <ChatActionsProvider value={{ sessionId: 'session-1', busy: false, sendMessage }}>
        <FloorplanOverlayCard payload={wallPayload} />
      </ChatActionsProvider>
    );
    return { view, sendMessage };
  }

  it.each(['network', 'mismatch'])('%s 오류일 때 선택을 보존하고 저장된 경우만 전달한다', async (mode) => {
    const { view, sendMessage } = mountSelection();
    if (mode === 'network') {
      apiMocks.updateSelectedWalls.mockRejectedValueOnce(new Error('offline'));
    }
    await showPlan(view);
    const wall = await view.findByRole('button', { name: /비내력벽 후보, 누르면/ });
    fireEvent.click(wall);
    fireEvent.click(view.getByRole('button', { name: /1곳/ }));
    await view.findByRole('alert');
    expect(wall.getAttribute('aria-pressed')).toBe('true');
    expect(sendMessage).not.toHaveBeenCalled();

    apiMocks.updateSelectedWalls.mockResolvedValueOnce({ selected_walls: ['wall:1'], selected_windows: [] });
    fireEvent.click(view.getByRole('button', { name: '다시 시도' }));
    await waitFor(() => expect(sendMessage).toHaveBeenCalledTimes(1));
    expect(sendMessage.mock.calls[0]?.[0]).toContain('비내력벽 후보 1곳');
    expect(view.queryByRole('alert')).toBeNull();
    expect(apiMocks.updateSelectedWalls).toHaveBeenCalledTimes(2);
  });

  it('저장 후 대화 요청이 실패하면 같은 선택으로 다시 시도할 수 있다', async () => {
    const { view, sendMessage } = mountSelection();
    sendMessage.mockImplementationOnce((_: string, onFailure: () => void) => onFailure());
    apiMocks.updateSelectedWalls.mockResolvedValueOnce({ selected_walls: ['wall:1'], selected_windows: [] });
    await showPlan(view);
    fireEvent.click(await view.findByRole('button', { name: /비내력벽 후보, 누르면/ }));
    fireEvent.click(view.getByRole('button', { name: /1곳/ }));
    expect((await view.findByRole('alert')).textContent).toContain('검토가 끝나지');
    expect(view.getByRole('button', { name: '다시 시도' }).hasAttribute('disabled')).toBe(false);
    expect(view.queryByText(/곳 검토를 요청했어요/)).toBeNull();
  });
});

describe('FloorplanOverlayCard 도면 복원', () => {
  it('같은 A2UI payload가 새 객체로 재구성돼도 signed URL과 세션을 다시 조회하지 않는다', async () => {
    const payload: FloorplanOverlayPayload = {
      asset_id: 'asset-1',
      image: { width: 100, height: 100 },
      vocab_version: 4,
      regions: [
        {
          region_id: 'wall:1',
          class_name: 'wall_nonbearing',
          polygon: [10, 10, 20, 10, 20, 20]
        }
      ]
    };
    const view = render(<Card payload={payload} />);

    await waitFor(() => {
      expect(apiMocks.getFloorplanAssetSignedUrl).toHaveBeenCalledTimes(1);
      expect(apiMocks.getSession).toHaveBeenCalledTimes(1);
    });

    view.rerender(
      <Card
        payload={{
          ...payload,
          image: { ...payload.image },
          regions: payload.regions?.map((region) => ({
            ...region,
            polygon: [...region.polygon]
          }))
        }}
      />
    );

    await waitFor(() =>
      expect(apiMocks.getFloorplanAssetSignedUrl).toHaveBeenCalledTimes(1)
    );
    expect(apiMocks.getSession).toHaveBeenCalledTimes(1);
  });

  it('세션의 선택이 이 카드의 도면 기준이면 제출됨 상태로 복원한다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1',
      selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    const view = render(<Card payload={wallPayload} />);
    await showPlan(view);

    await waitFor(() =>
      expect(
        view.getByText('1곳 검토를 요청했어요.')
      ).toBeTruthy()
    );
  });
});

describe('FloorplanOverlayCard 도면 교체 감지 (#overlay-asset-fingerprint 복원 짝)', () => {
  it('복원 시점에 도면이 교체돼 있으면 세션의 선택(새 도면 것)을 복원하지 않고 만료 표시한다', async () => {
    // region id(pred:N/wall:N)는 도면이 달라도 재사용된다 — 세션에 저장된 선택은
    // 교체된 새 도면(asset-2)의 것이지만 id 교집합만으로는 이 옛 카드(asset-1)에
    // '제출됨'으로 되살아난다. asset 지문 대조가 이를 막는다.
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1',
      selected_floorplan_asset_id: 'asset-2',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    const view = render(<Card payload={wallPayload} />);

    expect(await view.findByText('이전 도면이에요')).toBeTruthy();
    expect(view.queryByRole('button')).toBeNull();
    expect(
      view.queryByText('1곳 검토를 요청했어요.')
    ).toBeNull();
  });

  it('브로드캐스트가 다른 선택 도면을 알리면 즉시 만료 표시한다', async () => {
    // 같은 트리의 형제 도면 카드가 새 도면을 올린 직후 — 세션 재조회 없이도
    // 컨텍스트 브로드캐스트(#floorplan-cards-broadcast)로 이 카드가 함께 재조정된다.
    const view = render(
      <Card payload={wallPayload} selectedFloorplanAssetId="asset-2" />
    );

    expect(await view.findByText('이전 도면이에요')).toBeTruthy();
    expect(view.queryByRole('button')).toBeNull();
  });

  it('출처를 확인할 수 없는 옛 카드에 현재 세션의 선택을 대신 그리지 않는다', () => {
    const legacyPayload: FloorplanOverlayPayload = { ...wallPayload };
    delete legacyPayload.asset_id;
    const view = render(<Card payload={legacyPayload} />);
    expect(view.getByText('이전 도면이에요')).toBeTruthy();
    expect(view.queryByRole('button')).toBeNull();
    expect(view.container.querySelector('polygon')).toBeNull();
    expect(apiMocks.getSession).not.toHaveBeenCalled();
  });
});

describe('FloorplanOverlayCard 재제공(재선택) 모드 (#overlay-reshow)', () => {
  it('reason 이 있으면 머리말과 안내를 보여 주고, 복원된 선택을 제출됨으로 잠그지 않는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1',
      selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    const view = render(
      <Card payload={{ ...wallPayload, reason: '거실 날개벽을 골라 주세요' }} />
    );
    await showPlan(view);

    expect(view.getByText('거실 날개벽을 골라 주세요')).toBeTruthy();
    expect(view.getByText('철거하고 싶은 벽을 다시 눌러 주세요')).toBeTruthy();
    // 이전 선택(wall:1)은 복원되지만 버튼은 '보냈어요'가 아니라 재제출 가능 상태.
    await waitFor(() =>
      expect(view.getByRole('button', { name: '1곳 철거 검토하기' })).toBeTruthy()
    );
    expect(
      (view.getByRole('button', { name: '1곳 철거 검토하기' }) as HTMLButtonElement)
        .disabled
    ).toBe(false);
  });

  it('reason 이 없으면 종전대로 복원된 선택을 제출됨으로 표시한다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1',
      selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    const view = render(<Card payload={{ ...wallPayload, reason: '   ' }} />);
    await showPlan(view);
    expect(view.queryByText('철거하고 싶은 벽을 다시 눌러 주세요')).toBeNull();
    await waitFor(() =>
      expect(
        view.getByText('1곳 검토를 요청했어요.')
      ).toBeTruthy()
    );
  });
});

describe('도면 번호와 선택 확인', () => {
  const payload = {
    ...wallPayload,
    regions: [
      ...(wallPayload.regions ?? []),
      { region_id: 'wall:2', class_name: 'wall_other', polygon: [30, 10, 40, 10, 40, 20] },
      { region_id: 'win:1', class_name: 'window', polygon: [30, 30, 44, 30, 44, 40] },
      { region_id: 'rc', class_name: 'wall_reinforced_concrete', polygon: [20, 50, 20, 70, 25, 70] }
    ]
  };

  async function openChoices() {
    const sendMessage = vi.fn();
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1', judgment_schema: {}
    });
    const view = render(
      <ChatActionsProvider value={{ sessionId: 'session-1', busy: false, sendMessage }}>
        <FloorplanOverlayCard payload={payload} />
      </ChatActionsProvider>
    );
    await showPlan(view);
    return { view, sendMessage };
  }

  it('빈 선택으로 제출하면 첫 후보에 포커스를 주고 저장하지 않는다', async () => {
    const { view, sendMessage } = await openChoices();
    const submit = view.getByRole('button', { name: '철거 검토하기' });
    expect(submit.hasAttribute('disabled')).toBe(false);
    fireEvent.click(submit);
    const alert = view.getByRole('alert');
    expect(alert.textContent).toContain('고른 곳이 없어요');
    const first = view.getByRole('button', { name: /비내력벽 후보, 누르면/ });
    expect(document.activeElement).toBe(first);
    expect(first.getAttribute('aria-describedby')?.split(' ')).toContain(alert.id);
    expect(apiMocks.updateSelectedWalls).not.toHaveBeenCalled();
    expect(sendMessage).not.toHaveBeenCalled();
    fireEvent.keyDown(first, { key: 'Enter' });
    expect(view.queryByRole('alert')).toBeNull();
    expect(view.getByRole('button', { name: '1곳 철거 검토하기' })).toBeTruthy();
  });

  it('범례와 같은 네 종류의 선을 그리고 내력벽은 포커스와 누름 보정 모두에서 제외한다', async () => {
    const { view } = await openChoices();
    expect(view.getByRole('list', { name: '고를 수 있어요' }).children).toHaveLength(3);
    expect(view.getByRole('list', { name: '고를 수 없어요' }).children).toHaveLength(1);
    const svg = view.getByRole('group', { name: '도면 분석 오버레이' });
    const items = svg.querySelectorAll<SVGPolygonElement>('.fp-poly-selectable');
    expect(items).toHaveLength(3);
    expect([...items].map((item) => item.tabIndex)).toEqual([0, -1, -1]);
    fireEvent.keyDown(items[0]!, { key: 'ArrowLeft' });
    expect(document.activeElement).toBe(items[2]);
    expect([...items].map((item) => item.tabIndex)).toEqual([-1, -1, 0]);
    fireEvent.keyDown(items[2]!, { key: 'Home' });
    expect(document.activeElement).toBe(items[0]);
    // 내력벽 후보는 고를 수 있는 곳 아래에 그리고 클릭을 가로채지 않는다(누름은 위치로 푼다).
    const rc = svg.querySelector('.fp-poly-bearing')!;
    expect(rc.getAttribute('pointer-events')).toBe('none');
    expect(rc.hasAttribute('tabindex')).toBe(false);
    expect(rc.compareDocumentPosition(items[0]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // 색 없이도 갈리는 네 가지 선: 긴 파선 · 점선 · 두 줄 · 빗금 채움. 모두 흰 테를 깐다.
    expect(items[0]!.getAttribute('stroke-dasharray')).toBe('8 4');
    expect(items[1]!.getAttribute('stroke-dasharray')).toBe('0.1 5');
    expect(items[1]!.getAttribute('stroke-linecap')).toBe('round');
    expect(items[2]!.hasAttribute('stroke-dasharray')).toBe(false);
    expect(items[2]!.parentElement?.querySelector('.fp-window-gap')).toBeTruthy();
    expect(rc.getAttribute('fill')).toMatch(/^url\(#fp-hatch-/);
    expect(svg.querySelectorAll('.fp-halo')).toHaveLength(4);
    expect(svg.querySelector('.fp-halo')!.compareDocumentPosition(rc) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('창호부터 골라도 리포트 순서로 번호를 붙이고 빼기 후 목록, 핀, 실제 저장을 일치시킨다', async () => {
    const { view, sendMessage } = await openChoices();
    for (const kind of [/창호, 누르면/, /미확정 벽, 누르면/, /비내력벽 후보, 누르면/]) {
      fireEvent.click(view.getByRole('button', { name: kind }));
    }
    const pins = () => [...view.container.querySelectorAll('.plan-selection__markers .plan-number')]
      .map((pin) => pin.textContent);
    expect(pins()).toEqual(['2', '1', '3']);
    const remove = view.getByRole('button', { name: '2번 비내력벽 후보 빼기' });
    fireEvent.click(remove);
    expect(pins()).toEqual(['1', '2']);
    expect(document.activeElement).toBe(view.getByRole('button', { name: '2번 창호 빼기' }));
    expect(apiMocks.updateSelectedWalls).not.toHaveBeenCalled();
    apiMocks.updateSelectedWalls.mockResolvedValueOnce({ selected_walls: ['wall:2'], selected_windows: ['win:1'] });
    fireEvent.click(view.getByRole('button', { name: '2곳 철거 검토하기' }));
    await view.findByText('2곳 검토를 요청했어요.');
    expect(apiMocks.updateSelectedWalls).toHaveBeenCalledWith('session-1', ['wall:2'], ['win:1'], 'asset-1');
    expect(sendMessage).toHaveBeenCalledOnce();
    fireEvent.click(view.getByRole('button', { name: '고른 곳 바꾸기' }));
    await showPlan(view);
    expect(pins()).toEqual(['1', '2']);
    expect(apiMocks.updateSelectedWalls).toHaveBeenCalledOnce();
  });

  it('목록을 다 비우면 도면으로 포커스가 돌아간다', async () => {
    const { view } = await openChoices();
    const first = view.getByRole('button', { name: /비내력벽 후보, 누르면/ });
    fireEvent.click(first);
    fireEvent.click(view.getByRole('button', { name: '1번 비내력벽 후보 빼기' }));
    expect(document.activeElement).toBe(first);
    expect(view.queryByRole('list', { name: '고른 곳' })).toBeNull();
    expect(first.getAttribute('aria-pressed')).toBe('false');
  });

  it('저장된 번호 순서가 바뀌면 대화를 시작하지 않는다', async () => {
    const { view, sendMessage } = await openChoices();
    fireEvent.click(view.getByRole('button', { name: /비내력벽 후보, 누르면/ }));
    fireEvent.click(view.getByRole('button', { name: /미확정 벽, 누르면/ }));
    apiMocks.updateSelectedWalls.mockResolvedValueOnce({ selected_walls: ['wall:2', 'wall:1'], selected_windows: [] });
    fireEvent.click(view.getByRole('button', { name: '2곳 철거 검토하기' }));
    expect((await view.findByRole('alert')).textContent).toContain('번호');
    expect(sendMessage).not.toHaveBeenCalled();
    expect(view.getByRole('button', { name: '1번 비내력벽 후보 빼기' })).toBeTruthy();
  });
});

describe('누른 자리로 고르기 (겹친 판독)', () => {
  const box = (x: number, y: number, w: number, h: number) => [x, y, x + w, y, x + w, y + h, x, y + h];
  // 운영 도면에서 본 겹침을 줄인 것 — 비내력벽 후보를 미확정 벽이 통째로 덮고, 그 미확정 벽
  // 위에 창호가 걸쳐 있다. 내력벽 후보(rc)가 덮은 미확정 벽(under-rc)은 누를 수 없던 곳이다.
  const payload: FloorplanOverlayPayload = {
    asset_id: 'asset-1',
    image: { width: 100, height: 100 },
    vocab_version: 4,
    regions: [
      { region_id: 'green', class_name: 'wall_nonbearing', polygon: box(20, 20, 20, 4) },
      { region_id: 'grey', class_name: 'wall_other', polygon: box(18, 18, 40, 8) },
      { region_id: 'glass', class_name: 'window', polygon: box(50, 16, 12, 12) },
      { region_id: 'alone', class_name: 'wall_nonbearing', polygon: box(20, 80, 30, 4) },
      { region_id: 'under-rc', class_name: 'wall_other', polygon: box(72, 52, 6, 20) },
      { region_id: 'rc', class_name: 'wall_reinforced_concrete', polygon: box(70, 50, 10, 40) },
      { region_id: 'room', class_name: 'space_living_room', polygon: box(18, 26, 40, 54) }
    ]
  };

  async function open() {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1', judgment_schema: {}
    });
    const view = render(<Card payload={payload} />);
    const svg = await showPlan(view);
    // 화면 1px = 도면 1칸. 좌표가 있는 실제 누름(detail 1)만 위치로 푼다.
    svg.getBoundingClientRect = () => new DOMRect(0, 0, 100, 100);
    const tap = (x: number, y: number) => fireEvent.click(svg, { detail: 1, clientX: x, clientY: y });
    const pressed = () => [...svg.querySelectorAll('.fp-poly-selectable[aria-pressed="true"]')]
      .map((item) => item.getAttribute('data-region'));
    return { view, svg, tap, pressed };
  }

  it('겹치지 않은 곳은 얇은 선 옆을 눌러도 바로 그곳이 골라지고 위치가 목록에 나온다', async () => {
    const { view, svg, tap, pressed } = await open();
    tap(30, 90);
    expect(pressed()).toEqual(['alone']);
    expect(view.queryByRole('group', { name: '겹쳐 있는 곳 중에서 고르기' })).toBeNull();
    const item = view.getByRole('list', { name: '고른 곳' }).querySelector('li')!;
    expect(item.textContent).toContain('비내력벽 후보');
    expect(item.textContent).toContain('거실 쪽');
    // 고른 곳은 다른 도형에 가려지지 않게 맨 위에 한 번 더 그린다.
    const top = svg.querySelector('.fp-picked')!;
    expect(top.getAttribute('points')).toBe(svg.querySelector('[data-region="alone"]')!.getAttribute('points'));
    expect(svg.querySelector('[data-region="glass"]')!.compareDocumentPosition(top) & Node.DOCUMENT_POSITION_FOLLOWING)
      .toBeTruthy();
  });

  it('겹친 곳은 그려진 순서대로 고르지 않고 무엇을 고를지 물어본다', async () => {
    const { view, tap, pressed } = await open();
    tap(30, 22);
    expect(pressed()).toEqual([]);
    const chooser = view.getByRole('group', { name: '겹쳐 있는 곳 중에서 고르기' });
    const options = [...chooser.querySelectorAll('.fp-choice__item')];
    expect(options.map((option) => option.querySelector('b')?.textContent)).toEqual(['비내력벽 후보', '미확정 벽']);
    expect(options.every((option) => option.querySelector('small')?.textContent)).toBe(true);
    fireEvent.click(options[0]!);
    expect(pressed()).toEqual(['green']);
    expect(view.queryByRole('group', { name: '겹쳐 있는 곳 중에서 고르기' })).toBeNull();
    // 같은 자리를 다시 누르면 고른 곳이 무엇인지 보이고, 거기서 뺄 수 있다.
    tap(30, 22);
    const again = view.getByRole('group', { name: '겹쳐 있는 곳 중에서 고르기' });
    expect(again.querySelector('[aria-pressed="true"]')?.textContent).toContain('1번 · 빼기');
    fireEvent.keyDown(again, { key: 'Escape' });
    expect(view.queryByRole('group', { name: '겹쳐 있는 곳 중에서 고르기' })).toBeNull();
    expect(pressed()).toEqual(['green']);
  });

  it('미확정 벽과 창호가 겹친 자리도 둘 다 선택지에 나온다', async () => {
    const { view, tap, pressed } = await open();
    tap(54, 22);
    const chooser = view.getByRole('group', { name: '겹쳐 있는 곳 중에서 고르기' });
    expect([...chooser.querySelectorAll('.fp-choice__item b')].map((b) => b.textContent).sort())
      .toEqual(['미확정 벽', '창호']);
    fireEvent.click([...chooser.querySelectorAll('.fp-choice__item')].find((item) => item.textContent?.startsWith('창호'))!);
    expect(pressed()).toEqual(['glass']);
  });

  it('내력벽 후보를 누르면 고를 수 없다고 알리고, 덮인 곳은 범례와 도면에서 뺀다', async () => {
    const { view, svg, tap, pressed } = await open();
    expect(svg.querySelector('[data-region="under-rc"]')).toBeNull();
    expect(view.getByRole('list', { name: '고를 수 있어요' }).textContent).toContain('미확정 벽· 전문가 확인1곳');
    const notice = view.container.querySelector('.fp-notice')!;
    expect(notice.getAttribute('aria-live')).toBe('polite');
    expect(notice.textContent).toBe('');
    tap(75, 60);
    expect(pressed()).toEqual([]);
    expect(notice.textContent).toContain('내력벽 후보라 철거 검토 대상으로 고를 수 없어요');
    expect(notice.textContent).toContain('전문가 상담');
    expect(view.queryByRole('button', { name: /1곳 철거 검토하기/ })).toBeNull();
    // 다른 곳을 고르면 안내는 사라진다.
    tap(30, 90);
    expect(notice.textContent).toBe('');
  });

  it('이미 저장된 선택은 내력벽 후보에 덮였어도 보여 주고 뺄 수 있게 둔다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['under-rc'], selected_windows: [] }
    });
    const view = render(<Card payload={payload} />);
    await showPlan(view);
    fireEvent.click(await view.findByRole('button', { name: '고른 곳 바꾸기' }));
    const svg = await showPlan(view);
    expect(svg.querySelector('[data-region="under-rc"]')?.getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(view.getByRole('button', { name: '1번 미확정 벽 빼기' }));
    expect(svg.isConnected ? svg.querySelector('[data-region="under-rc"]') : null).toBeNull();
  });

  it('여섯 곳 넘게 겹쳐도 선택지에서 하나도 빠지지 않는다', async () => {
    const ids = ['a', 'b', 'c', 'd', 'e', 'f'];
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1', judgment_schema: {}
    });
    const view = render(<Card payload={{
      ...payload,
      regions: ids.map((id, n) => ({
        region_id: id,
        class_name: n % 2 ? 'wall_other' : 'wall_nonbearing',
        polygon: box(20 + n, 20 + n, 30, 30)
      }))
    }} />);
    const svg = await showPlan(view);
    svg.getBoundingClientRect = () => new DOMRect(0, 0, 100, 100);
    fireEvent.click(svg, { detail: 1, clientX: 40, clientY: 40 });
    const chooser = view.getByRole('group', { name: '겹쳐 있는 곳 중에서 고르기' });
    expect(chooser.querySelectorAll('.fp-choice__item')).toHaveLength(6);
    expect(chooser.textContent).toContain('6곳이 겹쳐 있어요');
    fireEvent.click(chooser.querySelectorAll('.fp-choice__item')[5]!);
    expect(svg.querySelectorAll('.fp-poly-selectable[aria-pressed="true"]')).toHaveLength(1);
  });

  it('덮인 선택 하나만 남은 도면에서 그것을 빼도 바꾸기 취소로 되돌릴 수 있다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['under-rc'], selected_windows: [] }
    });
    const view = render(<Card payload={{
      ...payload,
      regions: payload.regions.filter((r) => ['under-rc', 'rc', 'room'].includes(r.region_id))
    }} />);
    await showPlan(view);
    fireEvent.click(await view.findByRole('button', { name: '고른 곳 바꾸기' }));
    await showPlan(view);
    fireEvent.click(view.getByRole('button', { name: '1번 미확정 벽 빼기' }));
    fireEvent.click(view.getByRole('button', { name: '바꾸기 취소' }));
    expect(await view.findByRole('button', { name: '고른 곳 바꾸기' })).toBeTruthy();
  });

  it('문구 — 누르면 넣고 빼는 말과, 고를 수 있다는 말에 어긋나지 않는 창호 안내', async () => {
    const { view, svg } = await open();
    const wall = svg.querySelector('[data-region="alone"]')!;
    expect(wall.getAttribute('aria-label')).toBe('비내력벽 후보, 누르면 철거 검토 대상에 넣어요 · 위치 거실 쪽');
    fireEvent.keyDown(wall, { key: 'Enter' });
    expect(wall.getAttribute('aria-label')).toBe('1번 비내력벽 후보, 누르면 철거 검토 대상에서 빼요 · 위치 거실 쪽');
    expect(view.container.textContent).not.toMatch(/대상으로 해제|철거할 수 없어요\.$/);
    expect(view.getByText(/창호도 골라서 검토를 요청할 수 있어요/).textContent).toContain('바깥 공기와 바로 닿는 창은 검토해도');
  });
});

describe('다시 고르기 카드와 이전 결과 (#311 회귀)', () => {
  const saved = {
    id: 'session-1', selected_floorplan_asset_id: 'asset-1', has_report: true,
    judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
  };
  const reselect = { ...wallPayload, reason: '다른 벽도 골라 주세요' };

  function host(payload: FloorplanOverlayPayload, past: boolean) {
    const drafts: (SelectionDraft | null)[] = [];
    const view = render(
      <ChatActionsProvider value={{
        sessionId: 'session-1', busy: false, sendMessage: vi.fn(),
        setSelectionDraft: (draft) => { drafts.push(draft); }
      }}>
        <PastTurn.Provider value={past}>
          <FloorplanOverlayCard payload={payload} />
        </PastTurn.Provider>
      </ChatActionsProvider>
    );
    return { view, picking: () => drafts.at(-1) != null };
  }

  it('대화가 뒤로 이어진 다시 고르기 카드는 새로고침해도 고르는 중으로 되살아나지 않는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce(saved);
    const { view, picking } = host(reselect, true);
    await showPlan(view);
    expect(await view.findByText('1곳 검토를 요청했어요.')).toBeTruthy();
    expect(picking()).toBe(false);
    // 고객이 직접 바꾸기를 누르면 그때부터 고르는 중이다.
    fireEvent.click(view.getByRole('button', { name: '고른 곳 바꾸기' }));
    expect(picking()).toBe(true);
    await showPlan(view);
    fireEvent.click(view.getByRole('button', { name: '바꾸기 취소' }));
    expect(picking()).toBe(false);
  });

  it('방금 받은 다시 고르기 카드는 저장된 선택을 되살린 채 고르는 중으로 남는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce(saved);
    const { view, picking } = host(reselect, false);
    await showPlan(view);
    expect(await view.findByRole('button', { name: '1곳 철거 검토하기' })).toBeTruthy();
    expect(picking()).toBe(true);
  });

  it('선택이 저장되지 않은 지난 카드는 고객이 손대기 전까지 결과를 가리지 않는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({ ...saved, judgment_schema: {} });
    const { view, picking } = host(reselect, true);
    await showPlan(view);
    expect(view.getByRole('button', { name: '철거 검토하기' })).toBeTruthy();
    expect(picking()).toBe(false);
    fireEvent.click(view.getByRole('button', { name: /비내력벽 후보, 누르면/ }));
    expect(picking()).toBe(true);
  });
});
