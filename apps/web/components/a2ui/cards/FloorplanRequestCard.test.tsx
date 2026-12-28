import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ChatActionsProvider } from '@/components/agent/chat-actions';

const apiMocks = vi.hoisted(() => ({
  getSession: vi.fn(() =>
    Promise.resolve({ id: 'session-1', selected_floorplan_asset_id: null as string | null })
  ),
  createFloorplanAsset: vi.fn(() => Promise.resolve({}))
}));

vi.mock('@/lib/sessions/api', () => apiMocks);
const uploadMocks = vi.hoisted(() => ({
  uploadSessionFloorplan: vi.fn(),
  deleteSessionFloorplan: vi.fn()
}));
vi.mock('@/lib/sessions/upload', () => uploadMocks);
vi.mock('@/lib/leads/ensure-anonymous-session', () => ({
  ensureAnonymousSession: vi.fn(() => Promise.resolve())
}));
vi.mock('@/lib/analytics/sessions-funnel', () => ({
  trackPrecheckFloorplanAttach: vi.fn()
}));

import {
  FloorplanRequestCard,
  isFloorplanRequestPayload,
  type FloorplanRequestPayload
} from './FloorplanRequestCard';

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function Card({ payload }: { payload: FloorplanRequestPayload }) {
  return (
    <ChatActionsProvider
      value={{ sessionId: 'session-1', busy: false, sendMessage: vi.fn() }}
    >
      <FloorplanRequestCard payload={payload} />
    </ChatActionsProvider>
  );
}

describe('FloorplanRequestCard 재업로드 판정 (#floorplan-request-prior-asset)', () => {
  it('스탬프 없는 구 카드는 세션에 도면이 있으면 첨부 완료로 잠긴다(종전 동작)', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1'
    });
    render(<Card payload={{}} />);

    await waitFor(() =>
      expect(screen.getByText('도면 첨부 완료')).toBeTruthy()
    );
    // 잠겨도 재제출 탈출구는 항상 있다.
    expect(
      screen.getByRole('button', { name: '다른 사진으로 바꾸기' })
    ).toBeTruthy();
  });

  it('prior_asset_id 가 현재 asset 과 같으면(재요청 카드) 업로드 폼을 유지한다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1'
    });
    render(<Card payload={{ prior_asset_id: 'asset-1', reason: '다른 도면 필요' }} />);

    await waitFor(() => expect(apiMocks.getSession).toHaveBeenCalledTimes(1));
    expect(screen.getByText('평면도 사진을 올려 주세요')).toBeTruthy();
    expect(screen.queryByText('도면 첨부 완료')).toBeNull();
    // 세션에 도면이 이미 있으니 "새 도면이 기존 도면을 대체" 안내가 붙는다.
    await waitFor(() =>
      expect(
        screen.getByText('새 도면을 올리면 이전 도면 대신 새 도면으로 다시 분석해요.')
      ).toBeTruthy()
    );
  });

  it('prior_asset_id 이후 새 asset 이 붙었으면 첨부 완료로 전환된다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-2'
    });
    render(<Card payload={{ prior_asset_id: 'asset-1' }} />);

    await waitFor(() =>
      expect(screen.getByText('도면 첨부 완료')).toBeTruthy()
    );
  });

  it('prior_asset_id=null(첫 요청 카드)은 도면이 붙는 순간 첨부 완료가 된다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1'
    });
    render(<Card payload={{ prior_asset_id: null }} />);

    await waitFor(() =>
      expect(screen.getByText('도면 첨부 완료')).toBeTruthy()
    );
  });

  it("'다른 사진으로 바꾸기'를 누르면 업로드 폼이 다시 열린다(재제출)", async () => {
    apiMocks.getSession.mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'asset-1'
    });
    render(<Card payload={{}} />);

    const reopen = await screen.findByRole('button', {
      name: '다른 사진으로 바꾸기'
    });
    fireEvent.click(reopen);

    expect(screen.getByText('평면도 사진을 올려 주세요')).toBeTruthy();
    expect(
      screen.getByText('새 도면을 올리면 이전 도면 대신 새 도면으로 다시 분석해요.')
    ).toBeTruthy();
  });
});

describe('FloorplanRequestCard 형제 카드 동기화 (#floorplan-cards-broadcast)', () => {
  function BroadcastCard({
    assetId,
    payload
  }: {
    assetId: string | null;
    payload: FloorplanRequestPayload;
  }) {
    return (
      <ChatActionsProvider
        value={{
          sessionId: 'session-1',
          busy: false,
          sendMessage: vi.fn(),
          selectedFloorplanAssetId: assetId
        }}
      >
        <FloorplanRequestCard payload={payload} />
      </ChatActionsProvider>
    );
  }

  it('컨텍스트가 asset 을 주면 자체 세션 조회 없이 그 값으로 판정한다', async () => {
    render(<BroadcastCard assetId="asset-1" payload={{ prior_asset_id: 'asset-1' }} />);

    // 재요청 카드(prior == current) — 폼 유지, 자체 getSession 호출 없음.
    await waitFor(() =>
      expect(
        screen.getByText('새 도면을 올리면 이전 도면 대신 새 도면으로 다시 분석해요.')
      ).toBeTruthy()
    );
    expect(screen.getByText('평면도 사진을 올려 주세요')).toBeTruthy();
    expect(apiMocks.getSession).not.toHaveBeenCalled();
  });

  it('형제 카드가 올린 새 asset 이 브로드캐스트되면 폼 상태 카드도 첨부 완료로 재조정된다', async () => {
    const view = render(
      <BroadcastCard assetId="asset-1" payload={{ prior_asset_id: 'asset-1' }} />
    );
    expect(screen.getByText('평면도 사진을 올려 주세요')).toBeTruthy();

    // 다른 카드의 업로드 → refreshSession → 컨텍스트 값이 asset-2 로 갱신.
    view.rerender(
      <BroadcastCard assetId="asset-2" payload={{ prior_asset_id: 'asset-1' }} />
    );
    await waitFor(() =>
      expect(screen.getByText('도면 첨부 완료')).toBeTruthy()
    );
    expect(apiMocks.getSession).not.toHaveBeenCalled();
  });
});

describe('FloorplanRequestCard 단위세대 평면도 예시 안내', () => {
  function GuideCard({
    assetId,
    payload
  }: {
    assetId: string | null;
    payload: FloorplanRequestPayload;
  }) {
    return (
      <ChatActionsProvider
        value={{
          sessionId: 'session-1',
          busy: false,
          sendMessage: vi.fn(),
          selectedFloorplanAssetId: assetId
        }}
      >
        <FloorplanRequestCard payload={payload} />
      </ChatActionsProvider>
    );
  }

  it('고르는 곳과 전체·잘린 예시를 함께 보여 준다', () => {
    render(<GuideCard assetId={null} payload={{ prior_asset_id: null }} />);

    expect(screen.getByText('평면도 사진을 올려 주세요')).toBeTruthy();
    expect(screen.getByTestId('floorplan-sample-guide')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: /크게 보기$/ })).toHaveLength(1);
    expect(screen.getByRole('button', { name: '사진 고르기' })).toBeTruthy();
  });

  it('첨부 완료로 잠긴 카드에는 예시 안내가 없다', async () => {
    render(<GuideCard assetId="asset-2" payload={{ prior_asset_id: 'asset-1' }} />);

    await waitFor(() =>
      expect(screen.getByText('도면 첨부 완료')).toBeTruthy()
    );
    expect(screen.queryByTestId('floorplan-sample-guide')).toBeNull();
  });
});

describe('isFloorplanRequestPayload', () => {
  it('prior_asset_id 는 string/null/생략만 허용한다', () => {
    expect(isFloorplanRequestPayload({})).toBe(true);
    expect(isFloorplanRequestPayload({ prior_asset_id: null })).toBe(true);
    expect(isFloorplanRequestPayload({ prior_asset_id: 'asset-1' })).toBe(true);
    expect(isFloorplanRequestPayload({ prior_asset_id: 7 })).toBe(false);
    expect(isFloorplanRequestPayload({ reason: 7 })).toBe(false);
  });
});

describe('FloorplanRequestCard 드래그앤드롭 업로드', () => {
  function DropCard({ sendMessage }: { sendMessage: ReturnType<typeof vi.fn> }) {
    return (
      <ChatActionsProvider
        value={{
          sessionId: 'session-1',
          busy: false,
          sendMessage,
          selectedFloorplanAssetId: null
        }}
      >
        <FloorplanRequestCard payload={{ prior_asset_id: null }} />
      </ChatActionsProvider>
    );
  }
  const drop = (file: File) =>
    fireEvent.drop(screen.getByTestId('floorplan-dropzone'), {
      dataTransfer: { types: ['Files'], files: [file] }
    });

  it('드롭존에 이미지를 놓으면 별도 제출 없이 업로드 → asset 등록 → 분석 요청으로 이어진다', async () => {
    const sendMessage = vi.fn();
    uploadMocks.uploadSessionFloorplan.mockResolvedValueOnce({
      bucket: 'session-floorplans',
      object_key: 'u/session-1/k.png',
      content_type: 'image/png',
      byte_size: 1
    });
    render(<DropCard sendMessage={sendMessage} />);
    const file = new File(['x'], 'plan.png', { type: 'image/png' });
    drop(file);
    expect(screen.getByText('plan.png')).toBeTruthy();

        await waitFor(() =>
      expect(sendMessage).toHaveBeenCalledWith('도면을 첨부했어요. 분석해 주세요.', expect.any(Function))
    );
    expect(uploadMocks.uploadSessionFloorplan).toHaveBeenCalledWith('session-1', file);
    expect(apiMocks.createFloorplanAsset).toHaveBeenCalledWith('session-1', {
      bucket: 'session-floorplans',
      object_key: 'u/session-1/k.png',
      content_type: 'image/png',
      byte_size: 1
    });
    await waitFor(() => expect(screen.getByText('도면 첨부 완료')).toBeTruthy());
  });

  it('첫 전송에 실패하면 고른 사진을 그대로 다시 보내고 성공 후에만 분석한다', async () => {
    const sendMessage = vi.fn();
    uploadMocks.uploadSessionFloorplan.mockRejectedValueOnce(new Error('private-location'))
      .mockResolvedValueOnce({ bucket: 'session-floorplans', object_key: 'u/session-1/k.png',
        content_type: 'image/png', byte_size: 1 });
    render(<DropCard sendMessage={sendMessage} />);
    const file = new File(['x'], 'retry.png', { type: 'image/png' });
    drop(file);
    expect((await screen.findByRole('alert')).textContent).toContain('고른 사진은 그대로');
    expect(screen.queryByText(/private-location/)).toBeNull();
    expect(screen.getByText('retry.png')).toBeTruthy();
    expect(screen.getByRole('button', { name: '다른 사진으로' })).toBeTruthy();
    expect(sendMessage).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '다시 올리기' }));
    await waitFor(() => expect(sendMessage).toHaveBeenCalledOnce());
    expect(uploadMocks.uploadSessionFloorplan).toHaveBeenLastCalledWith('session-1', file);
    expect(apiMocks.createFloorplanAsset).toHaveBeenCalledOnce();
  });

  it('등록 응답을 잃어도 새 첨부가 확인되면 다시 업로드하거나 분석하지 않는다', async () => {
    const sendMessage = vi.fn();
    uploadMocks.uploadSessionFloorplan.mockResolvedValueOnce({ bucket: 'session-floorplans',
      object_key: 'u/session-1/k.png', content_type: 'image/png', byte_size: 1 });
    apiMocks.createFloorplanAsset.mockRejectedValueOnce(new TypeError('offline'));
    apiMocks.getSession.mockRejectedValueOnce(new TypeError('offline')).mockResolvedValueOnce({
      id: 'session-1', selected_floorplan_asset_id: 'registered'
    });
    render(<DropCard sendMessage={sendMessage} />);
    drop(new File(['x'], 'one.png', { type: 'image/png' }));
    const again = await screen.findByRole('button', { name: '첨부 상태 다시 확인' });
    expect(screen.queryByRole('button', { name: '다시 올리기' })).toBeNull();
    fireEvent.click(again);
    expect(await screen.findByText('도면 첨부 완료')).toBeTruthy();
    expect(apiMocks.createFloorplanAsset).toHaveBeenCalledOnce();
    expect(uploadMocks.uploadSessionFloorplan).toHaveBeenCalledOnce();
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('빈 사진은 올리지 않고 새 사진을 고르도록 안내한다', () => {
    const sendMessage = vi.fn();
    render(<DropCard sendMessage={sendMessage} />);
    drop(new File([], 'empty.png', { type: 'image/png' }));
    expect(screen.getByRole('alert').textContent).toContain('빈 파일');
    expect(screen.getByRole('button', { name: '사진 고르기' })).toBeTruthy();
    expect(uploadMocks.uploadSessionFloorplan).not.toHaveBeenCalled();
    expect(sendMessage).not.toHaveBeenCalled();
  });

  it('이미지가 아닌 파일은 사유를 표시하고 분석·업로드·발화를 모두 막는다', () => {
    const sendMessage = vi.fn();
    render(<DropCard sendMessage={sendMessage} />);
    drop(new File(['x'], 'plan.pdf', { type: 'application/pdf' }));
    expect(screen.getByRole('alert').textContent).toContain('이미지 파일만 첨부할 수 있어요');
    expect(screen.queryByRole('button', { name: '도면 첨부하고 분석' })).toBeNull();
    expect(sendMessage).not.toHaveBeenCalled();
    expect(apiMocks.createFloorplanAsset).not.toHaveBeenCalled();
    expect(uploadMocks.uploadSessionFloorplan).not.toHaveBeenCalled();
  });
});

describe('FloorplanRequestCard 미리보기 스텁 (simulateUploads)', () => {
  it('simulateUploads 면 실제 업로드·등록·전송 없이 첨부 완료 상태만 재현한다', async () => {
    const sendMessage = vi.fn();
    render(
      <ChatActionsProvider
        value={{
          sessionId: 'preview',
          busy: false,
          sendMessage,
          selectedFloorplanAssetId: null,
          simulateUploads: true
        }}
      >
        <FloorplanRequestCard payload={{ prior_asset_id: null }} />
      </ChatActionsProvider>
    );
    fireEvent.drop(screen.getByTestId('floorplan-dropzone'), {
      dataTransfer: { types: ['Files'], files: [new File(['x'], 'plan.png', { type: 'image/png' })] }
    });

    await waitFor(() => expect(screen.getByText('도면 첨부 완료')).toBeTruthy());
    expect(uploadMocks.uploadSessionFloorplan).not.toHaveBeenCalled();
    expect(apiMocks.createFloorplanAsset).not.toHaveBeenCalled();
    expect(sendMessage).not.toHaveBeenCalled();
  });
});

describe('주소 찾기를 건너뛰는 올리기 카드', () => {
  const work = {
    id: 'session-1', selected_floorplan_asset_id: null, work_enabled: true, work_can_search: false,
    work_detail_revision: null, has_report: false
  };
  function Direct({ payload, entry }: { payload: FloorplanRequestPayload; entry?: boolean }) {
    return (
      <ChatActionsProvider value={{
        sessionId: 'session-1', busy: false, sendMessage: vi.fn(),
        session: work as never, selectedFloorplanAssetId: null
      }}>
        <FloorplanRequestCard payload={payload} entry={entry} />
      </ChatActionsProvider>
    );
  }

  it('direct_upload 가 온 카드는 주소를 묻지 않고 올리기 폼을 바로 연다', () => {
    const { container } = render(<Direct payload={{ prior_asset_id: null, direct_upload: true }} />);
    expect(screen.getByText('평면도 사진을 올려 주세요')).toBeTruthy();
    expect(container.querySelector('input[type=file]')).toBeTruthy();
    expect(screen.queryByLabelText('지역과 아파트 이름')).toBeNull();
  });

  it('고객이 직접 연 올리기 카드(entry)도 같다', () => {
    const { container } = render(<Direct payload={{ prior_asset_id: null }} entry />);
    expect(container.querySelector('input[type=file]')).toBeTruthy();
    expect(screen.queryByLabelText('지역과 아파트 이름')).toBeNull();
  });

  it('direct_upload 는 불리언만 뜻을 갖고, 없는 구 서버 카드는 종전대로 둔다', () => {
    expect(isFloorplanRequestPayload({ direct_upload: true })).toBe(true);
    expect(isFloorplanRequestPayload({})).toBe(true);
  });
});
