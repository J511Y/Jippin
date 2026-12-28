/**
 * useAgentStream 활성 런 복구 테스트 (#wait-active-run, #reattach-active-run).
 *
 * 서버는 세션당 활성 런 1개만 허용한다(409 AGENT_RUN_ALREADY_ACTIVE). 도면 업로드 카드가
 * 분석 중에 "분석해 주세요" 를 보내다 HTTP 409 로 실패하던 경로가 폴링 대기 후 이어
 * 보내지는지, 마운트 시 활성 런에 재부착되는지 fetch 스텁으로 검증한다.
 */
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const auth = vi.hoisted(() => ({
  getSession: vi.fn(async () => ({ data: { session: { access_token: 'tok' } } }))
}));
vi.mock('@/lib/supabase/client', () => ({
  createClient: () => ({
    auth: {
      getSession: auth.getSession,
      refreshSession: async () => ({ data: { session: null } })
    }
  })
}));
vi.mock('@/lib/leads/ensure-anonymous-session', () => ({
  ensureAnonymousSession: vi.fn(async () => ({ userId: 'u', token: 'tok' }))
}));
vi.mock('@/lib/api-base-url', () => ({ apiBaseUrl: () => 'http://api.test' }));

import { useAgentStream } from './useAgentStream';
import { clearAccessToken } from '@/lib/auth-token';
import { ensureAnonymousSession } from '@/lib/leads/ensure-anonymous-session';

const BASE = 'http://api.test/sessions/s1/agent';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' }
  });
}

function sse(frames: Array<Record<string, unknown>>, runId: string): Response {
  const body = frames
    .map((frame) => `event: ${String(frame.type)}\ndata: ${JSON.stringify(frame)}\n\n`)
    .join('');
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream', 'X-Agent-Run-Id': runId }
  });
}

const reply = (id: string, content: string, runId: string) =>
  sse(
    [
      { type: 'message', seq: 1, role: 'assistant', content, message_id: id },
      { type: 'done', seq: 2, run_status: 'succeeded' }
    ],
    runId
  );

type Call = { method: string; url: string; body: string | null };

/** URL+메서드별 호출 횟수(n, 1부터)를 넘겨 응답을 고르는 fetch 스텁. */
function installFetch(handler: (method: string, url: string, n: number) => Response | Promise<Response>) {
  const calls: Call[] = [];
  const counts = new Map<string, number>();
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      const key = `${method} ${url}`;
      const n = (counts.get(key) ?? 0) + 1;
      counts.set(key, n);
      calls.push({ method, url, body: typeof init?.body === 'string' ? init.body : null });
      return handler(method, url, n);
    })
  );
  return calls;
}

const notActive = () => json({ error: { code: 'AGENT_RUN_NOT_ACTIVE' } }, 404);
const unexpected = (method: string, url: string): never => {
  throw new Error(`unexpected ${method} ${url}`);
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
});

it('실제 답변이 제외된 기록만 이전 도면 입력으로 복원한다', async () => {
  installFetch((method, url) => {
    if (url === `${BASE}/runs/active`) return notActive();
    if (url.startsWith(`${BASE}/messages`)) return json({ messages: [
      { id: 'old', role: 'user', content: '이전 질문', reply_retired: true },
      { id: 'other', role: 'user', content: '기존 질문', reply_retired: 'true' },
      { id: 'reply', role: 'assistant', content: '새 안내', reply_retired: true },
      { id: 'current', role: 'user', content: '최근 질문' }
    ] });
    return unexpected(method, url);
  });
  const { result } = renderHook(() => useAgentStream('s1'));
  await waitFor(() => expect(result.current.historyState).toBe('ready'));
  expect(result.current.messages.filter((m) => m.replyRetired).map((m) => m.id)).toEqual(['old']);
});

it('에이전트가 답변에 붙인 이어서 물을 질문을 복원과 실시간 수신 모두에서 메시지에 싣는다', async () => {
  const restored = ['어떤 도면을 준비하면 되나요?', '행위허가는 어떻게 받나요?'];
  const live = ['비용은 얼마나 드나요?', '공사 기간은 얼마나 걸리나요?'];
  installFetch((method, url) => {
    if (url === `${BASE}/runs/active`) return notActive();
    if (url.startsWith(`${BASE}/messages`)) return json({ messages: [
      { id: 'u1', role: 'user', content: '질문', suggested_questions: restored },
      { id: 'a1', role: 'assistant', content: '답변', suggested_questions: restored },
      { id: 'a2', role: 'assistant', content: '카드 안내', suggested_questions: 'x' }
    ] });
    if (method === 'POST' && url === `${BASE}/runs`) return sse([
      { type: 'tool_step', seq: 0, tool_name: 'suggest_followups', tool_kind: 'render', status: 'started', summary: null, error_code: null },
      { type: 'message', seq: 1, role: 'assistant', content: '새 답변', message_id: 'a3', suggested_questions: [...live, 3, ' '] },
      { type: 'done', seq: 2, run_status: 'succeeded' }
    ], 'run-1');
    return unexpected(method, url);
  });
  const { result } = renderHook(() => useAgentStream('s1'));
  await waitFor(() => expect(result.current.historyState).toBe('ready'));
  expect(result.current.messages.map((m) => m.suggestedQuestions)).toEqual([undefined, restored, undefined]);
  await act(async () => { await result.current.send('다음 질문'); });
  const last = result.current.messages.at(-1)!;
  expect(last.id).toBe('a3');
  expect(last.suggestedQuestions).toEqual(live);
  // 추천 질문 도구는 작업 단계로 보이지 않는다.
  expect(last.activity).toBeUndefined();
});

describe('턴별 작업 내역', () => {
  const idle = (messages: unknown[] = []) => (method: string, url: string) => {
    if (url === `${BASE}/runs/active`) return notActive();
    if (url.startsWith(`${BASE}/messages`)) return json({ messages });
    return unexpected(method, url);
  };

  it('새로고침하면 저장된 작업을 그 답변에 고객 문구로 복원하고 내부 단계는 숨긴다', async () => {
    installFetch(idle([
      { id: 'ask', role: 'user', content: '우리 집 주소예요.' },
      { id: 'reply', role: 'assistant', content: '주소를 확인하지 못했어요.', activity: [
        { id: 'a', tool: 'search_address', status: 'succeeded' },
        { id: 'b', tool: 'emit_address_candidates', status: 'succeeded' },
        { id: 'c', tool: 'suggest_followups', status: 'succeeded' },
        { id: 'd', tool: 'some_future_tool', status: 'failed' },
        { id: 'e', tool: 'confirm_address', status: 'failed' }
      ] },
      { id: 'plain', role: 'assistant', content: '안녕하세요.', activity: [
        { id: 'f', tool: 'write_todos', status: 'succeeded' }
      ] }
    ]));
    const { result } = renderHook(() => useAgentStream('s1'));
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    const [ask, replied, plain] = result.current.messages;
    expect(ask?.activity).toBeUndefined();
    expect(replied?.activity).toEqual([
      { id: 'a', status: 'succeeded', text: '주소 검색을 마쳤어요' },
      { id: 'e', status: 'failed', text: '주소 확인 단계를 마치지 못했어요' }
    ]);
    // 고객에게 보일 작업이 없던 턴에는 아무것도 붙이지 않는다.
    expect(plain?.activity).toBeUndefined();
    expect(JSON.stringify(result.current.messages)).not.toMatch(/confirm_address|some_future_tool/);
  });

  it('끝난 단계만 답변에 붙이고 아직 도는 단계는 다음 답변으로 넘긴다', async () => {
    installFetch((method, url) => {
      if (url === `${BASE}/runs`) return sse([
        { type: 'tool_step', seq: 1, tool_name: 'search_address', status: 'started' },
        { type: 'tool_step', seq: 2, tool_name: 'search_address', status: 'succeeded' },
        { type: 'tool_step', seq: 3, tool_name: 'suggest_followups', status: 'started' },
        { type: 'tool_step', seq: 4, tool_name: 'confirm_address', status: 'started' },
        { type: 'message', seq: 5, role: 'assistant', content: '확인해 볼게요.', message_id: 'm1' },
        { type: 'tool_step', seq: 6, tool_name: 'confirm_address', status: 'failed', error_code: 'ADDRESS_NOT_CONFIRMED' },
        { type: 'message', seq: 7, role: 'assistant', content: '확인하지 못했어요.', message_id: 'm2' },
        { type: 'done', seq: 8, run_status: 'succeeded' }
      ], 'run');
      return idle()(method, url);
    });
    const { result } = renderHook(() => useAgentStream('s1'));
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    await act(() => result.current.send('주소 찾아 주세요'));
    const [, first, second] = result.current.messages;
    expect(first?.activity?.map((s) => [s.status, s.text])).toEqual([['succeeded', '주소 검색을 마쳤어요']]);
    expect(second?.activity?.map((s) => [s.status, s.text])).toEqual([['failed', '주소 확인 단계를 마치지 못했어요']]);
    expect(result.current.activity).toEqual([]);
  });

  it('올리자마자 분석을 요청해 그때는 첨부를 몰랐어도, 실패한 분석에 그 도면을 붙인다', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => { release = resolve; });
    installFetch(async (method, url) => {
      if (url === `${BASE}/runs`) {
        await held;
        return sse([
          { type: 'tool_step', seq: 1, tool_name: 'segment_floorplan', status: 'started' },
          { type: 'tool_step', seq: 2, tool_name: 'segment_floorplan', status: 'failed', error_code: 'SEGMENTATION_COLD_START_TIMEOUT' },
          { type: 'message', seq: 3, role: 'assistant', content: '잠시 뒤 다시 시도해 주세요.', message_id: 'm1' },
          { type: 'done', seq: 4, run_status: 'succeeded' }
        ], 'run');
      }
      return idle()(method, url);
    });
    // 보낼 때는 세션에 첨부가 아직 없다. 답이 오기 전에 세션이 새로 읽혀 첨부가 생긴다.
    const { result, rerender } = renderHook(
      ({ assetId }: { assetId: string | null }) => useAgentStream('s1', { assetId }),
      { initialProps: { assetId: null as string | null } },
    );
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    let sent!: Promise<unknown>;
    act(() => { sent = result.current.send('도면을 첨부했어요. 분석해 주세요.'); });
    rerender({ assetId: 'drawing' });
    release();
    await act(async () => { await sent; });
    const failed = result.current.messages.at(-1)?.activity?.find((s) => s.status === 'failed');
    expect(failed?.analysisAssetId).toBe('drawing');
  });

  it('답변 없이 끝난 요청이 마친 작업은 다음 질문을 보내도 그 입력 아래에 남는다', async () => {
    installFetch((method, url, n) => {
      if (url === `${BASE}/runs`) return n === 1 ? sse([
        { type: 'tool_step', seq: 1, tool_name: 'search_address', status: 'started' },
        { type: 'tool_step', seq: 2, tool_name: 'search_address', status: 'succeeded' },
        { type: 'tool_step', seq: 3, tool_name: 'segment_floorplan', status: 'started' },
        { type: 'error', seq: 4, error_code: 'AGENT_RUN_TIMEOUT' },
        { type: 'done', seq: 5, run_status: 'failed' }
      ], 'first') : reply('answer', '다시 확인했어요.', 'second');
      return idle()(method, url);
    });
    const { result } = renderHook(() => useAgentStream('s1'));
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    await act(() => result.current.send('첫 질문'));
    expect(result.current.activity.map((s) => s.status)).toEqual(['succeeded', 'failed']);
    await act(() => result.current.send('다시 보내요'));
    const [first, second, answer] = result.current.messages;
    // 결과를 듣지 못한 단계는 화면이 실패로 추정한 것이라 기록으로 남기지 않는다.
    expect(first?.activity?.map((s) => s.text)).toEqual(['주소 검색을 마쳤어요']);
    expect(second?.activity).toBeUndefined();
    expect(answer?.activity).toBeUndefined();
    expect(result.current.activity).toEqual([]);
  });
});

describe('내 답변 멈추기', () => {
  it('토큰을 기다리는 중 멈추면 늦은 인증으로도 질문을 보내지 않는다', async () => {
    const calls = installFetch((method, url) => {
      if (url.startsWith(BASE + '/messages')) return json({ messages: [] });
      if (url === BASE + '/runs/active') return notActive();
      return unexpected(method, url);
    });
    const { result } = renderHook(() => useAgentStream('s1'));
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    let resolve!: (value: Awaited<ReturnType<typeof auth.getSession>>) => void;
    auth.getSession.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
    await act(async () => {
      const task = result.current.send('멈출 요청');
      result.current.stop();
      await task;
    });
    expect(result.current.status).toBe('idle');
    expect(result.current.stopNotice).toBe('이번 요청을 멈췄어요.');
    await act(async () => { resolve({ data: { session: { access_token: 'tok' } } }); });
    expect(calls.every((c) => c.method === 'GET')).toBe(true);
  });

  it('복원 중 응답하지 않는 상태 조회도 멈추며 다른 탭의 실행은 취소하지 않는다', async () => {
    let polling: AbortSignal | null = null;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
      expect(init.method ?? 'GET').toBe('GET');
      if (url === BASE + '/runs/active') return json({ id: 'active-run', status: 'running' });
      if (url.startsWith(BASE + '/messages')) return json({ messages: [] });
      if (url === BASE + '/runs/active-run') {
        polling = init.signal!;
        return new Promise<Response>((_, reject) => {
          init.signal!.addEventListener('abort', () => reject(new Error('stopped')), { once: true });
        });
      }
      throw Error('unexpected');
    }));
    const { result } = renderHook(() => useAgentStream('s1', {activeRunPollMs:1}));
    await waitFor(() => expect(polling).toBeInstanceOf(AbortSignal));
    act(() => result.current.stop());
    await waitFor(() => expect(result.current.status).toBe('idle'));
    expect(polling!.aborted).toBe(true);
    expect(result.current.activity).toEqual([]);
    expect(result.current.historyState).toBe('ready');
    expect(vi.mocked(fetch).mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
  });

  it('새 질문에는 이전 계획이나 확인하지 못한 분석 완료를 표시하지 않는다', async () => {
    installFetch((method, url, n) => {
      if (url.startsWith(BASE + '/messages')) return json({ messages: [] });
      if (url === BASE + '/runs/active') return notActive();
      if (url === BASE + '/runs') return n === 1 ? sse([
        { type:'tool_step', seq:1, tool_name:'write_todos', status:'started',
          todos:[{content:'주소 확인', status:'pending'}]},
        { type:'tool_step', seq:2, tool_name:'segment_floorplan', status:'started' },
        { type:'done', seq:3, run_status:'cancelled' }
      ],'first') : reply('reply', '새 답변', 'second');
      return unexpected(method, url);
    });
    const { result } = renderHook(() => useAgentStream('s1'));
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    await act(() => result.current.send('첫 질문'));
    expect(result.current.activity[0]?.status).toBe('failed');
    await act(() => result.current.send('새 질문'));
    expect(result.current.plan).toEqual([]);
    expect(result.current.activity).toEqual([]);
  });

  function pending(runId: string, start = true) {
    const bytes = new TextEncoder();
    return new Response(new ReadableStream({
      start(controller) {
        if (start) controller.enqueue(bytes.encode(
          'event: token\ndata: {"type":"token","seq":1,"delta":"먼저 도착한 글"}\n\n'
        ));
      }
    }), { headers: { 'X-Agent-Run-Id': runId, 'Content-Type': 'text/event-stream' } });
  }

  it('이번 요청을 한 번만 중지하고 늦은 토큰을 버리며 다음 질문은 새 실행으로 보낸다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(BASE + '/messages')) return json({ messages: [] });
      if (url === BASE + '/runs/active') return notActive();
      if (url === BASE + '/runs') return n === 1 ? pending('mine') : reply('answer', '새 답변', 'next');
      if (url === BASE + '/runs/mine/interrupt') return json({ id: 'mine', status: 'cancelled' });
      return unexpected(method, url);
    });
    const { result } = renderHook(() => useAgentStream('s1'));
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    let sending!: Promise<void>;
    const releaseCard = vi.fn();
    act(() => { sending = result.current.send('첫 요청', releaseCard); });
    await waitFor(() => expect(result.current.streamingText).toBe('먼저 도착한 글'));
    await act(async () => {
      result.current.stop();
      result.current.stop();
      await sending;
    });
    expect(result.current.status).toBe('idle');
    expect(result.current.stopping).toBe(false);
    expect(result.current.streamingText).toBe('');
    expect(result.current.stopNotice).toBe('답변을 멈췄어요.');
    expect(result.current.error).toBeNull();
    expect(releaseCard).toHaveBeenCalledTimes(1);
    expect(calls.filter(({ url }) => url.endsWith('/interrupt'))).toEqual([
      { method: 'POST', url: BASE + '/runs/mine/interrupt', body: null }
    ]);
    expect(sessionStorage.getItem('jippin:agent-resume:s1')).toBeNull();
    await act(async () => result.current.send('다음 질문'));
    expect(result.current.messages.at(-1)?.content).toBe('새 답변');
    expect(result.current.stopNotice).toBeNull();
  });

  it('응답 헤더 직전에 멈추면 그 요청의 id만 보내고 확인이 안 된 중단은 확정하지 않는다', async () => {
    let release!: (res: Response) => void;
    const waiting = new Promise<Response>((resolve) => { release = resolve; });
    const calls = installFetch((method, url) => {
      if (url.startsWith(BASE + '/messages')) return json({ messages: [] });
      if (url === BASE + '/runs/active') return notActive();
      if (url === BASE + '/runs') return waiting;
      if (url === BASE + '/runs/mine/interrupt') return json({ id: 'other', status: 'cancelled' });
      return unexpected(method, url);
    });
    const { result } = renderHook(() => useAgentStream('s1'));
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    let sending!: Promise<void>;
    act(() => { sending = result.current.send('테스트'); });
    await waitFor(() => expect(calls.at(-1)?.method).toBe('POST'));
    act(() => result.current.stop());
    expect(result.current.stopping).toBe(true);
    await act(async () => {
      release(reply('late', '늦은 답변', 'mine'));
      await sending;
    });
    expect(result.current.stopNotice).toContain('답변 표시를 멈췄어요');
    expect(result.current.messages).toHaveLength(1);
    expect(calls.at(-1)?.url).toBe(BASE + '/runs/mine/interrupt');
  });

  it.each(['running', 'awaiting_input', 'conflict'])('다른 탭 실행에는 중단을 요청하지 않는다 (%s)', async (status) => {
    const calls = installFetch((method, url) => {
      if (url.startsWith(BASE + '/messages')) return json({ messages: [] });
      if (url === BASE + '/runs/active') return status === 'conflict' ? notActive() : json({ id: 'theirs', status });
      if (url === BASE + '/runs/theirs') return json({ id: 'theirs', status: 'running' });
      if (url === BASE + '/runs/theirs/resume') return pending('theirs', false);
      if (url === BASE + '/runs') {
        return json({ detail: { active_run_id: 'theirs', status: 'running' } }, 409);
      }
      return unexpected(method, url);
    });
    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 50 }));
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    let send: Promise<void> | undefined;
    if (status !== 'running') act(() => { send = result.current.send('요청'); });
    if (status === 'awaiting_input') {
      await waitFor(() => expect(calls.some(({ url }) => url.endsWith('/resume'))).toBe(true));
    } else {
      await waitFor(() => expect(result.current.activity).toHaveLength(1));
    }
    await act(async () => {
      result.current.stop();
      await send;
    });
    await waitFor(() => expect(result.current.status).toBe('idle'));
    expect(calls.filter(({ url }) => url.endsWith('/interrupt'))).toHaveLength(0);
    expect(result.current.activity).toHaveLength(0);
    expect(result.current.error).toBeNull();
  });
});

describe('대화 연결 실패', () => {
  it('인증 갱신에 실패하면 질문을 남기고 다음 전송을 허용한다', async () => {
    installFetch((method, url) => {
      if (url.startsWith(`${BASE}/messages`)) return json({ messages: [] });
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') return reply('m', '안녕하세요', 'r');
      return unexpected(method, url);
    });
    const { result } = renderHook(() => useAgentStream('s1'));
    await waitFor(() => expect(result.current.historyState).toBe('ready'));
    clearAccessToken();
    auth.getSession.mockRejectedValueOnce(new Error('session failed'));
    vi.mocked(ensureAnonymousSession).mockRejectedValueOnce(new Error('token failed'));
    const failed = vi.fn();
    await act(async () => result.current.send('거실 벽을 철거하고 싶어요', failed));
    expect(failed).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe('error');
    expect(result.current.messages.at(-1)?.content).toBe('거실 벽을 철거하고 싶어요');
    expect(result.current.error).not.toContain('token failed');
    await act(async () => result.current.send('다시 질문'));
    expect(result.current.status).toBe('done');
  });

  it('대화 복원 실패와 빈 대화를 구분하고, 재전송 전에 서버 진단 내용은 가린다', async () => {
    installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) return json({}, 500);
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) throw new Error('raw diagnostic');
        return reply('m', '확인할게요', 'r');
      }
      return unexpected(method, url);
    });
    const { result } = renderHook(() => useAgentStream('s1'));
    await waitFor(() => expect(result.current.historyState).toBe('failed'));
    await act(async () => result.current.send('질문'));
    expect(result.current.error).toContain('다시 보내');
    expect(result.current.error).not.toContain('raw diagnostic');
    expect(result.current.messages.at(-1)?.content).toBe('질문');
    await act(async () => result.current.send('다시 질문'));
    expect(result.current.status).toBe('done');
    expect(result.current.error).toBeNull();
  });
});

describe('useAgentStream 전송 중 409 복구', () => {
  it('새 런 시작이 409(running)면 끝날 때까지 기다렸다가 그 답을 합치고 이어서 보낸다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        // 1회차=마운트 히스토리(비어 있음), 2회차=대기 후 합치기(기다린 런의 답).
        return json({
          messages:
            n === 1
              ? []
              : [
                  {
                    id: 'm-prev',
                    role: 'assistant',
                    content: '이전 도면 분석 결과예요',
                    ui_components: []
                  }
                ]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) {
          return json(
            {
              error: { code: 'AGENT_RUN_ALREADY_ACTIVE', message: 'busy' },
              detail: { active_run_id: 'run-a', status: 'running' }
            },
            409
          );
        }
        return reply('m-new', '이어서 분석할게요', 'run-b');
      }
      if (url === `${BASE}/runs/run-a`) {
        return json({ id: 'run-a', status: n < 3 ? 'running' : 'succeeded' });
      }
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));

    await act(async () => {
      await result.current.send('도면을 첨부했어요. 분석해 주세요.');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.error).toBeNull();
    expect(calls.filter((c) => c.method === 'POST' && c.url === `${BASE}/runs`)).toHaveLength(2);
    expect(calls.filter((c) => c.url === `${BASE}/runs/run-a`).length).toBeGreaterThanOrEqual(3);
    // 기다린 런의 답 → 내 메시지 → 새 런의 답 순서.
    expect(result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ['assistant', '이전 도면 분석 결과예요'],
      ['user', '도면을 첨부했어요. 분석해 주세요.'],
      ['assistant', '이어서 분석할게요']
    ]);
    // 대기 표시(활동 단계)는 끝나면 지워진다.
    expect(result.current.activity).toEqual([]);
  });

  it('409 활성 런이 awaiting_input 이면 같은 메시지를 /resume 로 보낸다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) return json({ messages: [] });
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST' && n === 1) {
        return json(
          {
            error: { code: 'AGENT_RUN_ALREADY_ACTIVE' },
            detail: { active_run_id: 'run-w', status: 'awaiting_input' }
          },
          409
        );
      }
      if (url === `${BASE}/runs/run-w/resume` && method === 'POST') {
        return reply('m1', '네, 이어갈게요', 'run-w');
      }
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('답변이에요');
    });

    expect(result.current.status).toBe('done');
    const resume = calls.find((c) => c.url === `${BASE}/runs/run-w/resume`);
    expect(resume?.body).toContain('답변이에요');
    expect(result.current.messages.map((m) => m.content)).toEqual(['답변이에요', '네, 이어갈게요']);
  });
});

describe('useAgentStream 마운트 재부착', () => {
  it('활성 런이 awaiting_input 이면 다음 전송이 409 왕복 없이 바로 /resume 로 간다', async () => {
    const calls = installFetch((method, url) => {
      if (url.startsWith(`${BASE}/messages`)) return json({ messages: [] });
      if (url === `${BASE}/runs/active`) return json({ id: 'run-w', status: 'awaiting_input' });
      if (url === `${BASE}/runs/run-w/resume` && method === 'POST') {
        return reply('m1', '이어갈게요', 'run-w');
      }
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('추가 답변');
    });

    expect(calls.filter((c) => c.method === 'POST' && c.url === `${BASE}/runs`)).toHaveLength(0);
    expect(calls.some((c) => c.url === `${BASE}/runs/run-w/resume`)).toBe(true);
    expect(result.current.status).toBe('done');
  });

  it('활성 런이 running 이면 busy 로 기다렸다가 그 런의 메시지를 합치고 idle 로 돌아온다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages:
            n === 1
              ? []
              : [{ id: 'm-late', role: 'assistant', content: '분석을 마쳤어요', ui_components: [] }]
        });
      }
      if (url === `${BASE}/runs/active`) return json({ id: 'run-r', status: 'running' });
      if (url === `${BASE}/runs/run-r`) {
        return json({ id: 'run-r', status: n < 12 ? 'running' : 'succeeded' });
      }
      if (url === `${BASE}/runs` && method === 'POST') {
        return reply('m2', '다음 질문에 답할게요', 'run-n');
      }
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    // 기다리는 동안은 streaming(busy) + 대기 문구.
    await waitFor(() => expect(result.current.status).toBe('streaming'), { interval: 5 });
    expect(result.current.activity.some((s) => s.text.includes('이전 요청'))).toBe(true);

    await waitFor(() => expect(result.current.status).toBe('idle'), { interval: 5 });
    expect(result.current.activity).toEqual([]);
    expect(result.current.messages.map((m) => m.content)).toEqual(['분석을 마쳤어요']);

    // 끝난 런은 id 를 비우므로 다음 전송은 새 런 시작.
    await act(async () => {
      await result.current.send('다음 질문');
    });
    expect(calls.filter((c) => c.method === 'POST' && c.url === `${BASE}/runs`)).toHaveLength(1);
    expect(result.current.messages.map((m) => m.content)).toEqual([
      '분석을 마쳤어요',
      '다음 질문',
      '다음 질문에 답할게요'
    ]);
  });
});

/** 프레임을 delayMs 뒤에 흘리는 SSE — 전송이 "진행 중" 인 동안 다른 조회가 끝나는 상황 재현. */
function sseDelayed(frames: Array<Record<string, unknown>>, runId: string, delayMs: number): Response {
  const body = frames
    .map((frame) => `event: ${String(frame.type)}\ndata: ${JSON.stringify(frame)}\n\n`)
    .join('');
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      setTimeout(() => {
        controller.enqueue(new TextEncoder().encode(body));
        controller.close();
      }, delayMs);
    }
  });
  return new Response(stream, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream', 'X-Agent-Run-Id': runId }
  });
}

describe('useAgentStream 리뷰 회귀 (Codex PR #204)', () => {
  it('스트림 안(HTTP 200)으로 온 AGENT_RUN_ALREADY_ACTIVE 도 대기 후 이어 보낸다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages:
            n === 1 ? [] : [{ id: 'm-prev', role: 'assistant', content: '이전 답', ui_components: [] }]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) {
          return sse(
            [
              {
                type: 'error',
                seq: 1,
                error_code: 'AGENT_RUN_ALREADY_ACTIVE',
                message: '이미 진행 중인 런이 있습니다.',
                recoverable: false,
                active_run_id: 'run-a',
                active_run_status: 'running'
              },
              { type: 'done', seq: 2, run_status: 'failed' }
            ],
            'run-x'
          );
        }
        return reply('m-new', '이어서 답할게요', 'run-b');
      }
      if (url === `${BASE}/runs/run-a`) {
        return json({ id: 'run-a', status: n < 3 ? 'running' : 'succeeded' });
      }
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('질문');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.error).toBeNull();
    expect(calls.filter((c) => c.method === 'POST' && c.url === `${BASE}/runs`)).toHaveLength(2);
    expect(result.current.messages.map((m) => m.content)).toEqual(['이전 답', '질문', '이어서 답할게요']);
  });

  it('409 대기 후 병합할 때 이 탭의 낙관적 user 버블(클라이언트 id)을 중복 삽입하지 않는다', async () => {
    // 1턴 정상 전송 → 2턴 409 대기. 대기 후 히스토리에는 1턴의 영속본(DB id)이 함께 온다.
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        // 첫 턴의 답(a1)이 커서가 되어 병합 조회는 ?after=a1 로 오고, 서버는 그 뒤 행만 준다.
        return json({
          messages:
            !url.includes('after=')
              ? []
              : [
                  { id: 'db-u2', role: 'user', content: '다른 탭 질문', ui_components: [] },
                  { id: 'a2', role: 'assistant', content: '다른 탭 답', ui_components: [] }
                ]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) return reply('a1', '첫 답', 'run-1');
        if (n === 2) {
          return json(
            { error: { code: 'AGENT_RUN_ALREADY_ACTIVE' }, detail: { active_run_id: 'run-a', status: 'running' } },
            409
          );
        }
        return reply('a3', '둘째 답', 'run-3');
      }
      if (url === `${BASE}/runs/run-a`) return json({ id: 'run-a', status: n < 2 ? 'running' : 'succeeded' });
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('첫 질문');
    });
    await act(async () => {
      await result.current.send('둘째 질문');
    });

    expect(result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ['user', '첫 질문'],
      ['assistant', '첫 답'],
      ['user', '다른 탭 질문'],
      ['assistant', '다른 탭 답'],
      ['user', '둘째 질문'],
      ['assistant', '둘째 답']
    ]);
  });

  it('이 탭의 send 가 이미 돌리는 런은 마운트 재부착이 건드리지 않는다', async () => {
    const calls = installFetch((method, url) => {
      if (url.startsWith(`${BASE}/messages`)) return json({ messages: [] });
      // 마운트 조회 시점엔 이 탭이 방금 시작한 런이 활성 런으로 보인다.
      if (url === `${BASE}/runs/active`) return json({ id: 'run-self', status: 'running' });
      if (url === `${BASE}/runs` && method === 'POST') return sseDelayed([
        { type: 'message', seq: 1, role: 'assistant', content: '첫 답', message_id: 'm1' },
        { type: 'done', seq: 2, run_status: 'succeeded' }
      ], 'run-self', 80);
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    // 새 세션의 첫 메시지(pendingFirstMessage)처럼 마운트 조회가 끝나기 전에 보낸다.
    await act(async () => {
      await result.current.send('첫 질문');
    });
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await new Promise((r) => setTimeout(r, 40));

    expect(calls.some((c) => c.url === `${BASE}/runs/run-self`)).toBe(false);
    expect(result.current.status).toBe('done');
    expect(result.current.activity).toEqual([]);
    expect(result.current.messages.map((m) => m.content)).toEqual(['첫 질문', '첫 답']);
  });
});

describe('useAgentStream 리뷰 회귀 2라운드 (Codex PR #204)', () => {
  it('resume 점유 레이스에서 진 쪽(스트림 내 AGENT_RUN_NOT_RESUMABLE)도 활성 런을 조회해 대기 후 이어 보낸다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages:
            n === 1 ? [] : [{ id: 'm-win', role: 'assistant', content: '다른 탭 답', ui_components: [] }]
        });
      }
      // 마운트 땐 awaiting_input 이던 런이, 충돌 뒤 조회에선 다른 탭이 이어받아 running.
      if (url === `${BASE}/runs/active`) {
        return json({ id: 'run-w', status: n === 1 ? 'awaiting_input' : 'running' });
      }
      if (url === `${BASE}/runs/run-w/resume` && method === 'POST') {
        return sse(
          [
            {
              type: 'error',
              seq: 1,
              error_code: 'AGENT_RUN_NOT_RESUMABLE',
              message: '재개할 수 없는 런입니다.',
              recoverable: false
            },
            { type: 'done', seq: 2, run_status: 'failed' }
          ],
          'run-w'
        );
      }
      if (url === `${BASE}/runs/run-w`) return json({ id: 'run-w', status: n < 3 ? 'running' : 'succeeded' });
      if (url === `${BASE}/runs` && method === 'POST') return reply('m-new', '이어서 답할게요', 'run-n');
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('답변');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.error).toBeNull();
    expect(calls.filter((c) => c.method === 'POST' && c.url === `${BASE}/runs`)).toHaveLength(1);
    expect(result.current.messages.map((m) => m.content)).toEqual(['다른 탭 답', '답변', '이어서 답할게요']);
  });

  it('같은 내용의 새 user 메시지(다른 탭)는 옛 영속 버블로 오인되지 않고 병합된다', async () => {
    installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        const old = [
          { id: 'db-u0', role: 'user', content: '네', ui_components: [] },
          { id: 'a0', role: 'assistant', content: '처음 답', ui_components: [] }
        ];
        return json({
          messages:
            !url.includes('after=')
              ? old
              : [
                  { id: 'db-u9', role: 'user', content: '네', ui_components: [] },
                  { id: 'a9', role: 'assistant', content: '다른 탭 답', ui_components: [] }
                ]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) {
          return json(
            { error: { code: 'AGENT_RUN_ALREADY_ACTIVE' }, detail: { active_run_id: 'run-a', status: 'running' } },
            409
          );
        }
        return reply('a2', '둘째 답', 'run-2');
      }
      if (url === `${BASE}/runs/run-a`) return json({ id: 'run-a', status: n < 2 ? 'running' : 'succeeded' });
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(result.current.messages).toHaveLength(2));
    await act(async () => {
      await result.current.send('둘째');
    });

    expect(result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ['user', '네'],
      ['assistant', '처음 답'],
      ['user', '네'],
      ['assistant', '다른 탭 답'],
      ['user', '둘째'],
      ['assistant', '둘째 답']
    ]);
  });
});

describe('useAgentStream 리뷰 회귀 3라운드 (Codex PR #204)', () => {
  it('409 대기 후 병합 시 이긴 탭이 같은 내용을 보냈어도 두 user 턴이 모두 남는다', async () => {
    // 이 탭의 '분석해 주세요' 는 아직 전달되지 않았으니 영속본이 있을 수 없다 — 이긴 탭의
    // 같은 내용 user 턴이 내 버블에 오인돼 빠지면 안 된다.
    installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages:
            n === 1
              ? []
              : [
                  { id: 'db-other', role: 'user', content: '분석해 주세요', ui_components: [] },
                  { id: 'a-other', role: 'assistant', content: '다른 탭 답', ui_components: [] }
                ]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) {
          return json(
            { error: { code: 'AGENT_RUN_ALREADY_ACTIVE' }, detail: { active_run_id: 'run-a', status: 'running' } },
            409
          );
        }
        return reply('a-mine', '내 답', 'run-m');
      }
      if (url === `${BASE}/runs/run-a`) return json({ id: 'run-a', status: n < 2 ? 'running' : 'succeeded' });
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await act(async () => {
      await result.current.send('분석해 주세요');
    });

    expect(result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ['user', '분석해 주세요'],
      ['assistant', '다른 탭 답'],
      ['user', '분석해 주세요'],
      ['assistant', '내 답']
    ]);
  });
});

describe('useAgentStream 리뷰 회귀 4라운드 (Codex PR #204)', () => {
  it('interrupted 런의 reconnect drain 이 되돌리는 답은 새 user 버블 앞에 끼운다', async () => {
    const calls = installFetch((method, url) => {
      if (url.startsWith(`${BASE}/messages`)) return json({ messages: [] });
      if (url === `${BASE}/runs/active`) return json({ id: 'run-i', status: 'interrupted' });
      if (url === `${BASE}/runs/run-i/resume` && method === 'POST') {
        return reply('m-old', '이전 답(재전송)', 'run-i');
      }
      if (url === `${BASE}/runs` && method === 'POST') return reply('m-new', '새 답', 'run-n');
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('새 질문', undefined, { road_address: '서울 가상로 12' });
    });

    const pick = calls.find((c) => c.url === `${BASE}/runs` && c.method === 'POST');
    expect(JSON.parse(pick?.body ?? '{}').metadata).toEqual({ work_address: { road_address: '서울 가상로 12' } });
    const drain = calls.find((c) => c.url === `${BASE}/runs/run-i/resume`);
    expect(drain?.body ?? '').not.toContain('새 질문'); // no-message drain
    expect(drain?.body ?? '').not.toContain('work_address');
    expect(result.current.messages.map((m) => m.content)).toEqual(['이전 답(재전송)', '새 질문', '새 답']);
  });

  it('충돌 뒤 활성 런이 이미 끝났으면 그 런의 턴을 합친 뒤 새 런으로 보낸다', async () => {
    // 스트림 내 NOT_RESUMABLE → 활성 런 조회 404(이긴 탭이 끝남) → 히스토리 병합 → 새 런.
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages:
            n === 1
              ? []
              : [
                  { id: 'u-win', role: 'user', content: '다른 탭 질문', ui_components: [] },
                  { id: 'a-win', role: 'assistant', content: '다른 탭 답', ui_components: [] }
                ]
        });
      }
      if (url === `${BASE}/runs/active`) {
        return n === 1 ? json({ id: 'run-w', status: 'awaiting_input' }) : notActive();
      }
      if (url === `${BASE}/runs/run-w/resume` && method === 'POST') {
        return sse(
          [
            { type: 'error', seq: 1, error_code: 'AGENT_RUN_NOT_RESUMABLE', message: 'x', recoverable: false },
            { type: 'done', seq: 2, run_status: 'failed' }
          ],
          'run-w'
        );
      }
      if (url === `${BASE}/runs` && method === 'POST') return reply('m-new', '새 답', 'run-n');
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('답변');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ['user', '다른 탭 질문'],
      ['assistant', '다른 탭 답'],
      ['user', '답변'],
      ['assistant', '새 답']
    ]);
  });
});

describe('useAgentStream 리뷰 회귀 5라운드 (Codex PR #204)', () => {
  it('병합 조회는 마지막으로 아는 서버 메시지 뒤(after 커서)만 받는다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        if (!url.includes('after=')) {
          return json({
            messages: [
              { id: 'u0', role: 'user', content: '처음', ui_components: [] },
              { id: 'a0', role: 'assistant', content: '처음 답', ui_components: [] }
            ]
          });
        }
        return json({
          messages: [{ id: 'a-other', role: 'assistant', content: '다른 탭 답', ui_components: [] }]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) {
          return json(
            { error: { code: 'AGENT_RUN_ALREADY_ACTIVE' }, detail: { active_run_id: 'run-a', status: 'running' } },
            409
          );
        }
        return reply('a-mine', '내 답', 'run-m');
      }
      if (url === `${BASE}/runs/run-a`) return json({ id: 'run-a', status: n < 2 ? 'running' : 'succeeded' });
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(result.current.messages).toHaveLength(2));
    await act(async () => {
      await result.current.send('질문');
    });

    expect(calls.some((c) => c.url === `${BASE}/messages?after=a0`)).toBe(true);
    expect(result.current.messages.map((m) => m.content)).toEqual([
      '처음',
      '처음 답',
      '다른 탭 답',
      '질문',
      '내 답'
    ]);
  });

  it('reconnect drain 이 스트림 내 NOT_RESUMABLE 로 지면 이긴 탭 기준으로 정리한 뒤 새 입력을 보낸다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages:
            n === 1 ? [] : [{ id: 'a-win', role: 'assistant', content: '이긴 탭 답', ui_components: [] }]
        });
      }
      if (url === `${BASE}/runs/active`) {
        return json({ id: 'run-i', status: n === 1 ? 'interrupted' : 'running' });
      }
      if (url === `${BASE}/runs/run-i/resume` && method === 'POST') {
        return sse(
          [
            {
              type: 'error',
              seq: 1,
              error_code: 'AGENT_RUN_NOT_RESUMABLE',
              message: '재개할 수 없는 런입니다.',
              recoverable: false
            },
            { type: 'done', seq: 2, run_status: 'failed' }
          ],
          'run-i'
        );
      }
      if (url === `${BASE}/runs/run-i`) return json({ id: 'run-i', status: n < 3 ? 'running' : 'succeeded' });
      if (url === `${BASE}/runs` && method === 'POST') return reply('m-new', '새 답', 'run-n');
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('새 질문');
    });

    expect(result.current.error).toBeNull();
    expect(result.current.status).toBe('done');
    expect(result.current.messages.map((m) => m.content)).toEqual(['이긴 탭 답', '새 질문', '새 답']);
  });

  it('resume 이 HTTP 409 로 지고 그 런이 이미 끝났으면 이긴 탭의 턴을 합친 뒤 새 런으로 보낸다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages:
            n === 1
              ? []
              : [
                  { id: 'u-win', role: 'user', content: '이긴 탭 답변', ui_components: [] },
                  { id: 'a-win', role: 'assistant', content: '이긴 탭 답', ui_components: [] }
                ]
        });
      }
      if (url === `${BASE}/runs/active`) return json({ id: 'run-w', status: 'awaiting_input' });
      if (url === `${BASE}/runs/run-w/resume` && method === 'POST') {
        return json({ error: { code: 'AGENT_RUN_NOT_RESUMABLE', message: 'x' } }, 409);
      }
      if (url === `${BASE}/runs/run-w`) return json({ id: 'run-w', status: 'succeeded' });
      if (url === `${BASE}/runs` && method === 'POST') return reply('m-new', '새 답', 'run-n');
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('내 답변');
    });

    expect(result.current.status).toBe('done');
    expect(result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ['user', '이긴 탭 답변'],
      ['assistant', '이긴 탭 답'],
      ['user', '내 답변'],
      ['assistant', '새 답']
    ]);
  });

  it('전송에 실패한 옛 낙관적 버블은 내용 대응에 쓰지 않는다(다른 탭의 같은 내용 새 메시지 보존)', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages:
            n === 1
              ? []
              : [
                  { id: 'u-other', role: 'user', content: '네', ui_components: [] },
                  { id: 'a-other', role: 'assistant', content: '다른 탭 답', ui_components: [] }
                ]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) return json({ error: { code: 'INTERNAL_ERROR', message: 'boom' } }, 500);
        if (n === 2) {
          return json(
            { error: { code: 'AGENT_RUN_ALREADY_ACTIVE' }, detail: { active_run_id: 'run-a', status: 'running' } },
            409
          );
        }
        return reply('a2', '둘째 답', 'run-2');
      }
      if (url === `${BASE}/runs/run-a`) return json({ id: 'run-a', status: n < 2 ? 'running' : 'succeeded' });
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(calls.some((c) => c.url === `${BASE}/runs/active`)).toBe(true));
    await act(async () => {
      await result.current.send('네'); // 500 → 실패한 버블(미수락)이 남는다
    });
    expect(result.current.status).toBe('error');
    await act(async () => {
      await result.current.send('둘째');
    });

    expect(result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ['user', '네'],
      ['user', '네'],
      ['assistant', '다른 탭 답'],
      ['user', '둘째'],
      ['assistant', '둘째 답']
    ]);
  });
});

describe('useAgentStream 리뷰 회귀 6라운드 (Codex PR #204)', () => {
  it('409 의 활성 런이 awaiting_input 이면 다른 탭의 질문·답을 합친 뒤 /resume 로 답한다', async () => {
    installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages:
            n === 1
              ? []
              : [
                  { id: 'u-other', role: 'user', content: '다른 탭 질문', ui_components: [] },
                  { id: 'a-q', role: 'assistant', content: '몇 동인가요?', ui_components: [] }
                ]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        return json(
          { error: { code: 'AGENT_RUN_ALREADY_ACTIVE' }, detail: { active_run_id: 'run-w', status: 'awaiting_input' } },
          409
        );
      }
      if (url === `${BASE}/runs/run-w/resume` && method === 'POST') return reply('a-r', '네 101동이군요', 'run-w');
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await act(async () => {
      await result.current.send('101동');
    });

    expect(result.current.messages.map((m) => m.content)).toEqual([
      '다른 탭 질문',
      '몇 동인가요?',
      '101동',
      '네 101동이군요'
    ]);
  });

  it('마운트는 활성 런을 먼저 조회한 뒤 히스토리를 받아, 그 사이 끝난 런의 마지막 턴을 놓치지 않는다', async () => {
    const calls = installFetch((method, url) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages: [
            { id: 'u0', role: 'user', content: '질문', ui_components: [] },
            { id: 'a0', role: 'assistant', content: '마무리 답', ui_components: [] }
          ]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await waitFor(() => expect(result.current.messages).toHaveLength(2));
    const order = calls.map((c) => c.url);
    expect(order.indexOf(`${BASE}/runs/active`)).toBeLessThan(order.findIndex((u) => u.startsWith(`${BASE}/messages`)));
  });

  it('병합 조회는 200건 페이지를 커서로 끝까지 따라간다', async () => {
    const page1 = Array.from({ length: 200 }, (_, i) => ({
      id: `p${i + 1}`,
      role: 'assistant',
      content: `답 ${i + 1}`,
      ui_components: []
    }));
    installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        if (!url.includes('after=')) return json({ messages: [] });
        if (url.endsWith('after=p200')) {
          return json({ messages: [{ id: 'p201', role: 'assistant', content: '답 201', ui_components: [] }] });
        }
        return json({ messages: page1 });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) return reply('a-first', '첫 답', 'run-f');
        if (n === 2) {
          return json(
            { error: { code: 'AGENT_RUN_ALREADY_ACTIVE' }, detail: { active_run_id: 'run-a', status: 'running' } },
            409
          );
        }
        return reply('a-mine', '내 답', 'run-m');
      }
      if (url === `${BASE}/runs/run-a`) return json({ id: 'run-a', status: n < 2 ? 'running' : 'succeeded' });
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    // 첫 답이 커서(a-first)가 되어 이후 병합 조회는 after 로 온다.
    await act(async () => {
      await result.current.send('시작');
    });
    // 두 번째 전송에서 409 → 대기 → 커서 뒤 201건을 두 페이지로 받는다.
    await act(async () => {
      await result.current.send('질문');
    });

    const contents = result.current.messages.map((m) => m.content);
    expect(contents.filter((c) => c.startsWith('답 ')).length).toBe(201);
    expect(contents.slice(-2)).toEqual(['질문', '내 답']);
  });

  it('서버 메시지를 받은 턴의 낙관적 버블은 대응 집합에서 물러나, 다른 탭의 같은 내용 새 메시지를 삼키지 않는다', async () => {
    installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        return json({
          messages: !url.includes('after=')
            ? []
            : [
                { id: 'u-other', role: 'user', content: '네', ui_components: [] },
                { id: 'a-other', role: 'assistant', content: '다른 탭 답', ui_components: [] }
              ]
        });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) return reply('a1', '첫 답', 'run-1');
        if (n === 2) {
          return json(
            { error: { code: 'AGENT_RUN_ALREADY_ACTIVE' }, detail: { active_run_id: 'run-a', status: 'running' } },
            409
          );
        }
        return reply('a2', '둘째 답', 'run-2');
      }
      if (url === `${BASE}/runs/run-a`) return json({ id: 'run-a', status: n < 2 ? 'running' : 'succeeded' });
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    await act(async () => {
      await result.current.send('네'); // 정상 전송 — 답(a1)이 커서가 된다
    });
    await act(async () => {
      await result.current.send('둘째');
    });

    expect(result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ['user', '네'],
      ['assistant', '첫 답'],
      ['user', '네'],
      ['assistant', '다른 탭 답'],
      ['user', '둘째'],
      ['assistant', '둘째 답']
    ]);
  });
});

/** 본문을 delayMs 뒤에 흘리는 JSON — 마운트 조회가 사용자 전송보다 늦게 끝나는 상황 재현. */
function jsonDelayed(body: unknown, delayMs: number): Response {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      setTimeout(() => {
        controller.enqueue(new TextEncoder().encode(JSON.stringify(body)));
        controller.close();
      }, delayMs);
    }
  });
  return new Response(stream, { status: 200, headers: { 'Content-Type': 'application/json' } });
}

describe('useAgentStream 리뷰 회귀 7라운드 (Codex PR #204)', () => {
  it('마운트 히스토리가 즉시 전송보다 늦게 오면 버리지 않고 앞에 합치며, 커서는 되돌리지 않는다', async () => {
    const calls = installFetch((method, url, n) => {
      if (url.startsWith(`${BASE}/messages`)) {
        if (!url.includes('after=')) {
          return jsonDelayed(
            {
              messages: [
                { id: 'u0', role: 'user', content: '옛 질문', ui_components: [] },
                { id: 'a0', role: 'assistant', content: '옛 답', ui_components: [] }
              ]
            },
            60
          );
        }
        return json({ messages: [] });
      }
      if (url === `${BASE}/runs/active`) return notActive();
      if (url === `${BASE}/runs` && method === 'POST') {
        if (n === 1) return reply('a-new', '새 답', 'run-new');
        if (n === 2) {
          return json(
            { error: { code: 'AGENT_RUN_ALREADY_ACTIVE' }, detail: { active_run_id: 'run-a', status: 'running' } },
            409
          );
        }
        return reply('a-2', '둘째 답', 'run-2');
      }
      if (url === `${BASE}/runs/run-a`) return json({ id: 'run-a', status: 'succeeded' });
      return unexpected(method, url);
    });

    const { result } = renderHook(() => useAgentStream('s1', { activeRunPollMs: 5 }));
    // 기존 세션을 열자마자(히스토리 도착 전) 전송.
    await act(async () => {
      await result.current.send('새 질문');
    });
    await waitFor(() => expect(result.current.messages).toHaveLength(4), { interval: 5 });
    expect(result.current.messages.map((m) => m.content)).toEqual(['옛 질문', '옛 답', '새 질문', '새 답']);

    // 커서는 SSE 로 받은 a-new 그대로 — 뒤늦은 히스토리(a0)로 되돌아가지 않는다.
    await act(async () => {
      await result.current.send('둘째');
    });
    expect(calls.some((c) => c.url === `${BASE}/messages?after=a-new`)).toBe(true);
    expect(calls.some((c) => c.url === `${BASE}/messages?after=a0`)).toBe(false);
  });
});
