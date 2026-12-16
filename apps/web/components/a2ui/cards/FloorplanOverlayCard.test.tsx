import { cleanup, fireEvent, render, waitFor } from '@/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ChatActionsProvider } from '@/components/agent/chat-actions';

const apiMocks = vi.hoisted(() => ({
  getFloorplanAssetSignedUrl: vi.fn(() => Promise.resolve('https://example.test/plan.jpg')),
  // 실제 SessionRow 의 부분집합만 흉내낸다 — 각 테스트가 필요한 필드만 명시.
  getSession: vi.fn(
    (): Promise<Record<string, unknown>> =>
      Promise.resolve({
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

describe('도면의 선택 안내', () => {
  it('표시된 범례만 읽히며 키보드 선택과 줌이 서로 간섭하지 않는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({ judgment_schema: {} });
    const view = render(<Card payload={wallPayload} />);
    const group = await view.findByRole('group', { name: '도면 분석 오버레이' });
    const wall = view.getByRole('button', { name: /비내력벽 후보, 누르면/ });
    const zoom = view.getByRole('button', { name: '확대' });
    expect(group.contains(wall)).toBe(true);
    expect(group.contains(zoom)).toBe(false);
    expect(view.queryByText(/내력벽 후보 · 선택 불가/)).toBeNull();
    expect(view.queryByText(/바깥 공기/)).toBeNull();
    fireEvent.keyDown(wall, { key: 'Enter' });
    expect(wall.getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(zoom);
    expect(view.getByText('140%')).toBeTruthy();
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
    await view.findByRole('group', { name: '도면 분석 오버레이' });
    expect(view.getByText('내력벽 후보 · 선택 불가')).toBeTruthy();
    expect(view.getByText(/다른 도면을 올려 주세요/)).toBeTruthy();
    expect(view.queryByText(/점선을 눌러/)).toBeNull();
    expect(view.queryByRole('button', { name: /검토할 곳|철거 검토하기/ })).toBeNull();
  });
});

describe('선택 확인과 재시도', () => {
  function mountSelection() {
    const sendMessage = vi.fn();
    apiMocks.getSession.mockResolvedValueOnce({ judgment_schema: {} });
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
    const wall = await view.findByRole('button', { name: /비내력벽 후보, 누르면/ });
    fireEvent.click(wall);
    fireEvent.click(view.getByRole('button', { name: /선택한 1곳/ }));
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
    fireEvent.click(await view.findByRole('button', { name: /비내력벽 후보, 누르면/ }));
    fireEvent.click(view.getByRole('button', { name: /선택한 1곳/ }));
    expect((await view.findByRole('alert')).textContent).toContain('검토가 끝나지');
    expect(view.getByRole('button', { name: '다시 시도' }).hasAttribute('disabled')).toBe(false);
    expect(view.queryByText(/검토 요청을 보냈어요/)).toBeNull();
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
      selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    const view = render(<Card payload={wallPayload} />);

    await waitFor(() =>
      expect(
        view.getByRole('button', { name: '철거 검토 요청을 보냈어요 · 1곳' })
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
      selected_floorplan_asset_id: 'asset-2',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    const view = render(<Card payload={wallPayload} />);

    await waitFor(() =>
      expect(view.getByText(/이 카드의 선택은 더 이상 쓸 수 없어요/)).toBeTruthy()
    );
    expect(
      view.getByRole('button', { name: '이 카드는 이전 분석 결과예요' })
    ).toBeTruthy();
    expect(
      view.queryByRole('button', { name: '철거 검토 요청을 보냈어요 · 1곳' })
    ).toBeNull();
  });

  it('브로드캐스트가 다른 선택 도면을 알리면 즉시 만료 표시한다', async () => {
    // 같은 트리의 형제 도면 카드가 새 도면을 올린 직후 — 세션 재조회 없이도
    // 컨텍스트 브로드캐스트(#floorplan-cards-broadcast)로 이 카드가 함께 재조정된다.
    const view = render(
      <Card payload={wallPayload} selectedFloorplanAssetId="asset-2" />
    );

    await waitFor(() =>
      expect(view.getByText(/이 카드의 선택은 더 이상 쓸 수 없어요/)).toBeTruthy()
    );
    expect(
      view.getByRole('button', { name: '이 카드는 이전 분석 결과예요' })
    ).toBeTruthy();
  });

  it('스탬프 없는 구 카드는 종전대로 id 교집합 복원을 유지한다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      selected_floorplan_asset_id: 'asset-2',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    const legacyPayload: FloorplanOverlayPayload = { ...wallPayload };
    delete legacyPayload.asset_id;
    const view = render(<Card payload={legacyPayload} />);

    await waitFor(() =>
      expect(
        view.getByRole('button', { name: '철거 검토 요청을 보냈어요 · 1곳' })
      ).toBeTruthy()
    );
  });
});

describe('FloorplanOverlayCard 재제공(재선택) 모드 (#overlay-reshow)', () => {
  it('reason 이 있으면 머리말과 안내를 보여 주고, 복원된 선택을 제출됨으로 잠그지 않는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    const view = render(
      <Card payload={{ ...wallPayload, reason: '거실 날개벽을 골라 주세요' }} />
    );

    expect(view.getByText('거실 날개벽을 골라 주세요')).toBeTruthy();
    expect(view.getByText('검토할 벽·창호 다시 선택')).toBeTruthy();
    // 이전 선택(wall:1)은 복원되지만 버튼은 '보냈어요'가 아니라 재제출 가능 상태.
    await waitFor(() =>
      expect(view.getByRole('button', { name: '선택한 1곳 철거 검토하기' })).toBeTruthy()
    );
    expect(
      (view.getByRole('button', { name: '선택한 1곳 철거 검토하기' }) as HTMLButtonElement)
        .disabled
    ).toBe(false);
  });

  it('reason 이 없으면 종전대로 복원된 선택을 제출됨으로 표시한다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    const view = render(<Card payload={{ ...wallPayload, reason: '   ' }} />);
    expect(view.queryByText('검토할 벽·창호 다시 선택')).toBeNull();
    await waitFor(() =>
      expect(
        view.getByRole('button', { name: '철거 검토 요청을 보냈어요 · 1곳' })
      ).toBeTruthy()
    );
  });
});
