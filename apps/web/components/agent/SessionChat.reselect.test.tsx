/**
 * 다시 고르기(reason) 카드가 대화에 한 번이라도 나온 세션의 결과 유지 (#311 회귀).
 *
 * 리포트가 만들어진 뒤 새로고침하거나 대화로 돌아오면, 기록에 남은 다시 고르기 카드가
 * '고르는 중'으로 되살아나 대장 단계·질문·결과 카드·'리포트 보기'를 영영 가렸다
 * (서버 상태는 정상 — has_report true).
 */
import { afterAll, afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import type { ChatMessage } from '@/lib/agent/useAgentStream';
import type { SessionResponse } from '@/lib/sessions/api';

const mocks = vi.hoisted(() => {
  vi.stubEnv('NEXT_PUBLIC_AGENT_ENABLED', 'true');
  return { getSession: vi.fn(), history: vi.fn(), send: vi.fn() };
});

vi.mock('@/lib/leads/api', () => ({ searchAddress: vi.fn() }));
vi.mock('@/lib/leads/ensure-anonymous-session', () => ({
  ensureAnonymousSession: vi.fn(async () => ({}))
}));
vi.mock('@/lib/sessions/api', () => ({
  getSession: mocks.getSession,
  getFloorplanAssetSignedUrl: vi.fn(async () => 'https://example.test/plan.jpg'),
  updateSelectedWalls: vi.fn(),
  warmupSegmentation: vi.fn()
}));
vi.mock('@/lib/analytics/sessions-funnel', () => ({
  trackPrecheckSessionStart: vi.fn(),
  trackPrecheckAddressSelect: vi.fn(),
  trackPrecheckOverlayView: vi.fn(),
  trackPrecheckWallSelect: vi.fn()
}));
vi.mock('@/lib/agent/useAgentStream', () => ({
  useAgentStream: () => ({
    messages: mocks.history() ?? [], activity: [], plan: [], status: 'idle', historyState: 'ready',
    streamingText: '', error: null, send: mocks.send
  })
}));

import { SessionChat } from './SessionChat';

afterAll(() => vi.unstubAllEnvs());
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

const overlay = (reason?: string) => ({
  root: 'ov',
  elements: { ov: { type: 'FloorplanOverlay', props: {
    asset_id: 'drawing', vocab_version: 4, image: { width: 100, height: 100 },
    regions: [
      { region_id: 'wall:1', class_name: 'wall_nonbearing', polygon: [10, 10, 40, 10, 40, 14, 10, 14] },
      { region_id: 'wall:2', class_name: 'wall_nonbearing', polygon: [10, 60, 40, 60, 40, 64, 10, 64] }
    ],
    ...(reason && { reason })
  } } }
});
const turn = (id: string, role: 'user' | 'assistant', content: string, card?: unknown): ChatMessage =>
  ({ id, role, content, createdAt: '', ...(card ? { dynamics: [card] } : {}) }) as ChatMessage;

const request = '도면에서 고른 비내력벽 후보 1곳의 철거 가능성을 검토해 주세요.';
const first = [
  turn('a1', 'assistant', '도면을 읽었어요.', overlay()),
  turn('u1', 'user', request),
  turn('a2', 'assistant', '첫 검토를 마쳤어요.'),
  turn('u2', 'user', '다른 벽으로 바꾸고 싶어요.'),
  turn('a3', 'assistant', '도면에서 다시 골라 주세요.', overlay('다른 벽을 골라 주세요'))
];
const finished = [...first, turn('u3', 'user', request), turn('a4', 'assistant', '리포트가 준비됐어요.')];

const session = {
  id: 's', address_id: 'a', selected_floorplan_asset_id: 'drawing', has_report: true,
  judgment_schema: { selected_walls: ['wall:2'], selected_windows: [] }
} as unknown as SessionResponse;

async function loadPlans(count: number) {
  await waitFor(() => expect(document.querySelectorAll('.fp-overlay image')).toHaveLength(count));
  for (const image of document.querySelectorAll('.fp-overlay image')) fireEvent.load(image);
}

describe('다시 고르기 카드가 있던 대화', () => {
  const report = () => screen.queryByRole('link', { name: '리포트 보기' });

  it('리포트가 만들어진 뒤 새로고침해도 결과와 리포트 보기를 그대로 보여 준다', async () => {
    mocks.getSession.mockResolvedValue(session);
    mocks.history.mockReturnValue(finished);
    render(<SessionChat sessionId="s" initialSession={session} />);
    expect(report()).toBeTruthy();
    // 처음 카드와 다시 고르기 카드 모두 도면을 불러온다 — 예전에는 이 순간 결과가 사라졌다.
    await loadPlans(2);
    await waitFor(() => expect(screen.getAllByText('1곳 검토를 요청했어요.')).toHaveLength(2));
    expect(report()).toBeTruthy();
    expect(screen.getByText('리포트가 준비됐어요.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /철거 검토하기/ })).toBeNull();
  });

  it('고객이 지난 카드에서 직접 바꾸기를 누르면 그때부터 이전 결과를 가린다', async () => {
    mocks.getSession.mockResolvedValue(session);
    mocks.history.mockReturnValue(finished);
    render(<SessionChat sessionId="s" initialSession={session} />);
    await loadPlans(2);
    const change = await screen.findAllByRole('button', { name: '고른 곳 바꾸기' });
    fireEvent.click(change.at(-1)!);
    expect(report()).toBeNull();
    await loadPlans(1);
    fireEvent.click(await screen.findByRole('button', { name: '바꾸기 취소' }));
    expect(report()).toBeTruthy();
  });

  it('아직 답하지 않은 다시 고르기 카드는 이전 결과를 가린 채 남는다', async () => {
    mocks.getSession.mockResolvedValue(session);
    mocks.history.mockReturnValue(first);
    render(<SessionChat sessionId="s" initialSession={session} />);
    await loadPlans(2);
    // 마지막 답변의 카드는 저장된 선택을 되살린 채 다시 제출을 기다린다.
    expect(await screen.findByRole('button', { name: '1곳 철거 검토하기' })).toBeTruthy();
    expect(screen.getByText('다른 벽을 골라 주세요')).toBeTruthy();
    expect(report()).toBeNull();
  });
});
