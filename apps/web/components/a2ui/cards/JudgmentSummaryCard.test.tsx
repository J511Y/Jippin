import { cleanup, render, screen, waitFor } from '@/test-utils';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { LEGAL_NOTICE_TEXT } from '@/components/LegalNotice';
import { ChatActionsProvider } from '@/components/agent/chat-actions';

const apiMocks = vi.hoisted(() => ({
  // 실제 SessionRow 의 부분집합만 흉내낸다 — 게이트는 필드 부재 시 통과(best-effort)
  // 하므로, 각 테스트가 필요한 필드만 명시한다.
  getSessionReport: vi.fn(),
  getSession: vi.fn(
    (): Promise<Record<string, unknown>> =>
      Promise.resolve({ selected_floorplan_asset_id: null })
  )
}));

vi.mock('@/lib/sessions/api', () => apiMocks);

const routerMocks = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock('next/navigation', () => ({ useRouter: () => routerMocks }));

vi.mock('@/components/leads/QuickPrecheckConsultForm', () => ({
  QuickPrecheckConsultForm: ({
    prefillAddress,
    fromSession,
    expectedFloorplanAssetId,
    expectedSelectionKey
  }: {
    prefillAddress?: string;
    fromSession?: string;
    expectedFloorplanAssetId?: string;
    expectedSelectionKey?: string;
  }) => (
    <div
      data-testid="quick-consult-form"
      data-address={prefillAddress}
      data-session={fromSession}
      data-expected-asset={expectedFloorplanAssetId}
      data-expected-selection={expectedSelectionKey}
    >
      상담 정보 입력
    </div>
  )
}));

import { JudgmentSummaryCard, selectionKeyOf } from './JudgmentSummaryCard';

afterEach(() => {
  cleanup();
  // 레거시 게이트가 CTA 클릭마다 getSession 을 부르므로, 호출 수 단언이 테스트 간
  // 누적되지 않게 초기화한다(구현은 유지 — clear 는 calls 만 비운다).
  vi.clearAllMocks();
});

describe('JudgmentSummaryCard 상담 전환', () => {
  it('결과를 먼저 보여 주고 CTA를 누른 뒤 세션 주소를 유지한 상담 폼을 연다', async () => {
    const user = userEvent.setup();
    render(
      <JudgmentSummaryCard
        payload={{
          decision: 'conditional',
          title: '지금 정보만으로는 추가 확인이 필요해요',
          summary: '선택한 벽과 창호를 기준으로 검토한 결과예요.',
          session_id: 'session-1',
          prefill_address: '서울특별시 강남구 테헤란로 12'
        }}
      />
    );

    expect(screen.getByText('선택한 벽과 창호를 기준으로 검토한 결과예요.')).not.toBeNull();
    expect(screen.queryByTestId('quick-consult-form')).toBeNull();

    await user.click(screen.getByRole('button', { name: '전문가에게 물어보기' }));

    const form = screen.getByTestId('quick-consult-form');
    expect(form.getAttribute('data-address')).toBe('서울특별시 강남구 테헤란로 12');
    expect(form.getAttribute('data-session')).toBe('session-1');
    expect(screen.queryByRole('button', { name: '전문가에게 물어보기' })).toBeNull();
  });
});

describe('JudgmentSummaryCard 도면 교체 감지 (#judgment-asset-stamp)', () => {
  function Card({
    currentAssetId,
    stampedAssetId
  }: {
    currentAssetId: string;
    stampedAssetId: string;
  }) {
    return (
      <ChatActionsProvider
        value={{
          sessionId: 'session-1',
          busy: false,
          sendMessage: vi.fn(),
          selectedFloorplanAssetId: currentAssetId
        }}
      >
        <JudgmentSummaryCard
          payload={{
            decision: 'possible',
            title: '검토 결과',
            summary: '요약이에요.',
            rule_backed: true,
            asset_id: stampedAssetId
          }}
        />
      </ChatActionsProvider>
    );
  }

  it('결과가 유래한 도면과 현재 도면이 다르면 이전 도면 기준으로 표시하고 상담 CTA 를 막는다', () => {
    render(<Card currentAssetId="asset-2" stampedAssetId="asset-1" />);

    expect(screen.getByText(/이전에 올렸던 도면 기준/)).toBeTruthy();
    expect(
      screen.queryByRole('button', { name: '전문가에게 물어보기' })
    ).toBeNull();
    expect(
      screen.getByText('새 도면 검토 후 상담을 신청해 주세요.')
    ).toBeTruthy();
  });

  it('같은 도면이면 상담 CTA 를 그대로 노출한다', () => {
    render(<Card currentAssetId="asset-1" stampedAssetId="asset-1" />);

    expect(
      screen.getByRole('button', { name: '전문가에게 물어보기' })
    ).toBeTruthy();
    expect(screen.queryByText(/이전에 올렸던 도면 기준/)).toBeNull();
  });

  it('CTA 클릭 시점 재검증 — 다른 탭의 교체를 감지하면 폼 대신 이전 도면 안내로 전환한다', async () => {
    // 브로드캐스트(같은 탭)는 아직 asset-1 이지만 서버는 이미 asset-2 — 다른 탭 교체.
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValueOnce({
      selected_floorplan_asset_id: 'asset-2'
    });
    render(<Card currentAssetId="asset-1" stampedAssetId="asset-1" />);

    await user.click(screen.getByRole('button', { name: '전문가에게 물어보기' }));

    expect(await screen.findByText(/이전에 올렸던 도면 기준/)).toBeTruthy();
    expect(screen.queryByTestId('quick-consult-form')).toBeNull();
    expect(apiMocks.getSession).toHaveBeenCalledTimes(1);
  });

  it('CTA 클릭 시점 재검증 — 서버도 같은 도면이면 폼을 연다', async () => {
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValueOnce({
      selected_floorplan_asset_id: 'asset-1'
    });
    render(<Card currentAssetId="asset-1" stampedAssetId="asset-1" />);

    await user.click(screen.getByRole('button', { name: '전문가에게 물어보기' }));

    expect(await screen.findByTestId('quick-consult-form')).toBeTruthy();
  });
});

describe('JudgmentSummaryCard 레거시(스탬프 없는) 카드 신선도 (#legacy-judgment-freshness)', () => {
  function legacyPayload(ruleBacked: boolean) {
    // asset_id 미지정 = #185 이전에 저장된 결과 카드. 도면 교체 뒤에도 asset 대조가
    // 불가하므로, CTA 클릭 시점에 세션의 **교체 이력**(floorplan_replaced)으로
    // 신선도를 가른다 — has_report/분석 키는 새 도면의 재검토가 완료되면 되살아나
    // 옛 카드가 다시 통과하는 구멍이 있다.
    return {
      decision: 'possible' as const,
      title: '검토 결과',
      summary: '요약이에요.',
      rule_backed: ruleBacked,
      session_id: 'session-1'
    };
  }

  it('교체 이력이 있으면 새 도면의 판정이 완료돼 있어도 차단한다', async () => {
    // 교체 뒤 새 도면(asset-2)의 재검토까지 끝난 세션 — has_report 가 true 로
    // 되살아나도, 옛 카드는 교체 이력만으로 계속 막혀야 한다.
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValueOnce({
      selected_floorplan_asset_id: 'asset-2',
      has_report: true,
      floorplan_replaced: true
    });
    render(<JudgmentSummaryCard payload={legacyPayload(true)} />);

    await user.click(screen.getByRole('button', { name: '전문가에게 물어보기' }));

    expect(await screen.findByText(/이전에 올렸던 도면 기준/)).toBeTruthy();
    expect(screen.queryByTestId('quick-consult-form')).toBeNull();
  });

  it('교체 이력이 없으면 폼을 열고, 클릭 시점 도면을 서버 재검증 지문으로 싣는다', async () => {
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValueOnce({
      selected_floorplan_asset_id: 'asset-1',
      floorplan_replaced: false
    });
    render(<JudgmentSummaryCard payload={legacyPayload(true)} />);

    await user.click(screen.getByRole('button', { name: '전문가에게 물어보기' }));

    const form = await screen.findByTestId('quick-consult-form');
    expect(form.getAttribute('data-expected-asset')).toBe('asset-1');
  });

  it('도면 없이 발행된 LLM-only 예비 결과는 교체 이력이 없으면 종전대로 폼을 연다', async () => {
    // 분석 키 부재(judgment_schema 빈 객체)는 이 세션에선 정상 — 교체의 증거가
    // 아니다. 지문으로 실을 도면도 없으므로 expected 없이 폼이 열린다(종전 동작).
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValueOnce({
      selected_floorplan_asset_id: null,
      judgment_schema: {},
      floorplan_replaced: false
    });
    render(<JudgmentSummaryCard payload={legacyPayload(false)} />);

    await user.click(screen.getByRole('button', { name: '전문가에게 물어보기' }));

    const form = await screen.findByTestId('quick-consult-form');
    expect(form.getAttribute('data-expected-asset')).toBeNull();
  });

  it('예비 관찰도 교체 이력이 있으면 차단한다', async () => {
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValueOnce({
      selected_floorplan_asset_id: 'asset-2',
      judgment_schema: { wall_objects: [{ id: 'pred:1' }] },
      floorplan_replaced: true
    });
    render(<JudgmentSummaryCard payload={legacyPayload(false)} />);

    await user.click(screen.getByRole('button', { name: '전문가에게 물어보기' }));

    expect(await screen.findByText(/이전에 올렸던 도면 기준/)).toBeTruthy();
    expect(screen.queryByTestId('quick-consult-form')).toBeNull();
  });
});

describe('JudgmentSummaryCard 재선택 감지 (#judgment-selection-stamp)', () => {
  it('selectionKeyOf 는 서버 지문 형식과 같다', () => {
    expect(selectionKeyOf(undefined)).toBe('|#');
    expect(
      selectionKeyOf({ selected_walls: ['b', 'a', 3], selected_windows: ['w'] })
    ).toBe('a,b|w#');
  });

  it('세션의 현재 선택이 스탬프와 다르면 이전 선택 기준으로 표시하고 CTA 를 막는다', async () => {
    apiMocks.getSession.mockResolvedValue({
      selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['wall:2'], selected_windows: [] }
    });
    render(
      <ChatActionsProvider
        value={{
          sessionId: 'session-1',
          busy: false,
          sendMessage: vi.fn(),
          selectedFloorplanAssetId: 'asset-1'
        }}
      >
        <JudgmentSummaryCard
          payload={{
            decision: 'possible',
            title: '철거 검토 가능',
            summary: 's',
            rule_backed: true,
            asset_id: 'asset-1',
            selection_key: 'wall:1|#'
          }}
        />
      </ChatActionsProvider>
    );
    expect(await screen.findByText(/이전에 고른 벽·창호 기준/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '전문가에게 물어보기' })).toBeNull();
    expect(screen.getByText(/바뀐 선택으로 다시 검토한 뒤 상담/)).toBeTruthy();
  });

  it('현재 선택이 스탬프와 같으면 종전대로 CTA 를 열고 폼을 띄운다', async () => {
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValue({
      selected_floorplan_asset_id: 'asset-1',
      judgment_schema: { selected_walls: ['wall:1'], selected_windows: [] }
    });
    render(
      <ChatActionsProvider
        value={{
          sessionId: 'session-1',
          busy: false,
          sendMessage: vi.fn(),
          selectedFloorplanAssetId: 'asset-1'
        }}
      >
        <JudgmentSummaryCard
          payload={{
            decision: 'possible',
            title: '철거 검토 가능',
            summary: 's',
            rule_backed: true,
            asset_id: 'asset-1',
            selection_key: 'wall:1|#'
          }}
        />
      </ChatActionsProvider>
    );
    await user.click(await screen.findByRole('button', { name: '전문가에게 물어보기' }));
    const form = await screen.findByTestId('quick-consult-form');
    // 폼이 열린 뒤 재선택돼도 서버가 잡을 수 있게 선택 지문을 폼에 싣는다.
    expect(form.getAttribute('data-expected-selection')).toBe('wall:1|#');
  });
});

describe('JudgmentSummaryCard 리포트 진입 (2026-09 감사)', () => {
  const basePayload = {
    decision: 'possible' as const,
    title: '검토 결과',
    summary: '선택한 벽과 창호를 기준으로 검토한 결과예요.',
    session_id: 'sess-1'
  };

  it('호스트가 has_report 를 주면 리포트 보기가 1차 액션(링크)으로 붙고 상담은 2차가 된다', () => {
    render(
      <ChatActionsProvider
        value={{
          sessionId: 'sess-1',
          sendMessage: vi.fn(),
          busy: false,
          hasReport: true,
          floorplanReplaced: false
        }}
      >
        <JudgmentSummaryCard payload={basePayload} />
      </ChatActionsProvider>
    );
    const link = screen.getByRole('link', { name: '자세한 리포트 보기' });
    expect(link.getAttribute('href')).toBe('/sessions/sess-1/report');
    expect(screen.getByRole('button', { name: '전문가에게 물어보기' })).toBeTruthy();
  });

  it('리포트가 없는 예비 결과(rule_backed 없음·has_report 없음)에는 리포트 링크가 없다', () => {
    render(<JudgmentSummaryCard payload={basePayload} />);
    expect(screen.queryByRole('link', { name: '자세한 리포트 보기' })).toBeNull();
    expect(screen.getByRole('button', { name: '전문가에게 물어보기' })).toBeTruthy();
  });

  it('호스트 브로드캐스트가 없으면 payload.rule_backed 로 폴백한다(스탬프 카드)', () => {
    render(
      <JudgmentSummaryCard payload={{ ...basePayload, rule_backed: true, asset_id: 'asset-1' }} />
    );
    expect(screen.getByRole('link', { name: '자세한 리포트 보기' })).toBeTruthy();
  });

  it('스탬프 없는 옛 카드는 호스트가 교체 이력 없음을 확인했을 때만 리포트 링크를 띄운다', () => {
    const legacy = { ...basePayload, rule_backed: true };
    const { unmount } = render(
      <ChatActionsProvider
        value={{ sessionId: 'sess-1', sendMessage: vi.fn(), busy: false, hasReport: true, floorplanReplaced: true }}
      >
        <JudgmentSummaryCard payload={legacy} />
      </ChatActionsProvider>
    );
    expect(screen.queryByRole('link', { name: '자세한 리포트 보기' })).toBeNull();
    unmount();
    render(
      <ChatActionsProvider
        value={{ sessionId: 'sess-1', sendMessage: vi.fn(), busy: false, hasReport: true, floorplanReplaced: false }}
      >
        <JudgmentSummaryCard payload={legacy} />
      </ChatActionsProvider>
    );
    expect(screen.getByRole('link', { name: '자세한 리포트 보기' })).toBeTruthy();
  });

  it('도면이 교체된 옛 카드에서는 리포트 링크도 막는다', () => {
    render(
      <ChatActionsProvider
        value={{
          sessionId: 'sess-1',
          sendMessage: vi.fn(),
          busy: false,
          hasReport: true,
          selectedFloorplanAssetId: 'asset-new'
        }}
      >
        <JudgmentSummaryCard payload={{ ...basePayload, asset_id: 'asset-old' }} />
      </ChatActionsProvider>
    );
    expect(screen.queryByRole('link', { name: '자세한 리포트 보기' })).toBeNull();
  });
});

describe('JudgmentSummaryCard 리포트 상태 미확정(hasReport undefined)', () => {
  it('호스트가 아직 모르면(undefined) payload.rule_backed 폴백이 살아 있고, 상담 진입은 테두리 버튼으로 둔다', () => {
    render(
      <ChatActionsProvider
        value={{ sessionId: 'sess-1', sendMessage: vi.fn(), busy: false, hasReport: undefined }}
      >
        <JudgmentSummaryCard
          payload={{
            decision: 'possible',
            title: '검토 결과',
            summary: '요약',
            session_id: 'sess-1',
            rule_backed: true,
            asset_id: 'asset-1'
          }}
        />
      </ChatActionsProvider>
    );
    expect(screen.getByRole('link', { name: '자세한 리포트 보기' })).toBeTruthy();
    const consult = screen.getByRole('button', { name: '전문가에게 물어보기' });
    expect(consult.getAttribute('data-variant')).toBe('outline');
  });

  it('예비 결과도 폼을 여는 버튼과 신청 제출을 구분한다', () => {
    render(<JudgmentSummaryCard payload={{ decision: 'possible', title: 't', summary: 's' }} />);
    const consult = screen.getByRole('button', { name: '전문가에게 물어보기' });
    expect(consult.getAttribute('data-variant')).toBe('outline');
    expect(consult.getAttribute('style') ?? '').not.toContain('coral');
  });
});

describe('JudgmentSummaryCard 리포트 링크 클릭 시점 재검증', () => {
  const stamped = {
    decision: 'possible' as const,
    title: '검토 결과',
    summary: '요약',
    session_id: 'sess-1',
    rule_backed: true,
    asset_id: 'asset-1'
  };

  it('클릭 시 세션을 다시 읽어 도면이 바뀌었으면 이동하지 않고 이전 도면 기준으로 표시한다', async () => {
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValueOnce({ selected_floorplan_asset_id: 'asset-2' });
    render(<JudgmentSummaryCard payload={stamped} />);
    await user.click(screen.getByRole('link', { name: '자세한 리포트 보기' }));
    await screen.findByText(/이전에 올렸던 도면 기준/);
    expect(routerMocks.push).not.toHaveBeenCalled();
    expect(screen.queryByRole('link', { name: '자세한 리포트 보기' })).toBeNull();
  });

  it('세션이 그대로면 리포트로 이동한다', async () => {
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValueOnce({ selected_floorplan_asset_id: 'asset-1' });
    render(<JudgmentSummaryCard payload={stamped} />);
    await user.click(screen.getByRole('link', { name: '자세한 리포트 보기' }));
    await waitFor(() => expect(routerMocks.push).toHaveBeenCalledWith('/sessions/sess-1/report'));
  });
});

describe('판정 띠와 현재 리포트의 검토 근거', () => {
  const time = '2026-11-30T04:20:00.123Z';
  const verdict_revision = Date.parse(time);
  const judgment_schema = {
    wall_objects: [{ id: 'w1', wall_type: 'NON_LOAD_BEARING' }],
    window_objects: [{ id: 'win2' }],
    selected_walls: ['w1'],
    selected_windows: ['win2']
  };
  const saved = {
    id: 's', selected_floorplan_asset_id: 'a', has_report: true,
    judgment_schema, verdict_revision
  };
  const result = {
    verdict: 'WARN', legal_basis: [{ summary: '검토 근거 A' }, { summary: '검토 근거 B' }],
    additional_checks: ['추가 확인 A', '추가 확인 B', '추가 확인 A', '추가 확인 C'],
    required_facilities: [{ label: '시설 A' }]
  };
  const report = { session_id: 's', evaluated_at: time, rule_eval_result: result };
  const payload = {
    decision: 'conditional' as const, title: '검토 결과', summary: '기존 요약',
    risks: ['추가 확인 A'], asset_id: 'a', session_id: 's', rule_backed: true,
    selection_key: selectionKeyOf(judgment_schema, verdict_revision)
  };

  it('같은 도면과 판정의 번호, 근거, 겹치지 않는 할 일, 두 버튼과 고지 순서를 유지한다', async () => {
    const user = userEvent.setup();
    apiMocks.getSession.mockResolvedValueOnce(saved);
    apiMocks.getSessionReport.mockResolvedValueOnce(report);
    render(<JudgmentSummaryCard payload={payload} />);
    // 리포트의 '추가 확인'과 같은 목록·같은 건수(중복 제거 3건). 시설은 따로 적어 건수에 넣지 않는다.
    const more = await screen.findByText('시공 전에 확인할 일 3건');
    expect([...more.parentElement!.querySelectorAll('li')].map((li) => li.textContent))
      .toEqual(['추가 확인 A', '추가 확인 B', '추가 확인 C']);
    expect(screen.queryByText(/더 보기/)).toBeNull();
    expect(screen.getByText('시설 A').closest('.verdict-facilities')?.textContent).toBe('필요 시설 시설 A');
    const heading = screen.getByRole('heading', { name: '조건부 가능' });
    expect(heading.closest('.a2ui-verdict')).toBeTruthy();
    const targets = screen.getByRole('list', { name: '검토한 곳' });
    expect([...targets.children].map((li) => li.textContent)).toEqual(['1비내력벽 후보', '2창호']);
    await user.click(screen.getByText('검토 기준 2개 보기'));
    expect(screen.getByText('검토 근거 B').closest('details')?.open).toBe(true);
    expect(screen.getAllByText('추가 확인 A')).toHaveLength(1);
    const link = screen.getByRole('link', { name: '자세한 리포트 보기' });
    const expert = screen.getByRole('button', { name: '전문가에게 물어보기' });
    const legal = screen.getByText(LEGAL_NOTICE_TEXT);
    const flow = [heading, targets, screen.getByText('기존 요약'), more, link, expert, legal];
    flow.slice(1).forEach((el, i) => {
      expect(flow[i]!.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });
    expect(apiMocks.getSessionReport).toHaveBeenCalledTimes(1);
  });

  it.each([
    { session_id: 'other' }, { evaluated_at: '2026-11-30T04:20:00.200Z' },
    { evaluated_at: null }, { rule_eval_result: { ...result, verdict: 'DENY' } }
  ])('다른 시각·세션·판정의 근거와 시설을 합치지 않는다 %j', async (other) => {
    apiMocks.getSession.mockResolvedValueOnce(saved);
    apiMocks.getSessionReport.mockResolvedValueOnce({ ...report, ...other });
    render(<JudgmentSummaryCard payload={payload} />);
    await screen.findByRole('list', { name: '검토한 곳' });
    expect(apiMocks.getSessionReport).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('검토 근거 A')).toBeNull();
    expect(screen.queryByText('추가 확인 B')).toBeNull();
    expect(screen.queryByText(/시설 A/)).toBeNull();
    expect(screen.getByText('기존 요약')).toBeTruthy();
  });

  it('도면이 해제됐으면 같은 지문이어도 상담과 리포트, 새 번호를 붙이지 않는다', async () => {
    apiMocks.getSession.mockResolvedValueOnce({ ...saved, selected_floorplan_asset_id: null });
    render(<JudgmentSummaryCard payload={payload} />);
    await screen.findByText('이전에 올렸던 도면 기준');
    expect(apiMocks.getSessionReport).not.toHaveBeenCalled();
    expect(screen.queryByRole('list', { name: '검토한 곳' })).toBeNull();
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.getByText(LEGAL_NOTICE_TEXT)).toBeTruthy();
  });
});
