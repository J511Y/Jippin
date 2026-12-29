'use client';

/**
 * 에이전트 SSE 스트림 훅 (CMP-DIRECT).
 *
 * 브라우저가 백엔드(api.jippin.ai)로 **직접** `fetch`+ReadableStream POST 한다
 * (Vercel 우회). EventSource 는 Authorization 헤더를 실을 수 없어 쓰지 않는다.
 * token/tool_step/state_change/message/error/done 이벤트를 받아 채팅 상태로 환원한다.
 *
 * 세션당 활성 런은 1개다(서버 409 AGENT_RUN_ALREADY_ACTIVE). 새로고침·다른 탭 등으로 이
 * 훅이 모르는 런이 살아 있을 수 있으므로, 마운트 시 활성 런을 확인해 재부착하고
 * (#reattach-active-run) 전송이 409 를 받으면 그 런이 끝나길 기다렸다가 이어 보낸다
 * (#wait-active-run) — 도면 업로드 카드가 분석 중에 "분석해 주세요" 를 보내다 HTTP 409 로
 * 실패하던 경로(2026-09-03 운영 재현)의 수정이다.
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import type { A2uiComponent, ChatActivityStep, ChatMessage } from '@/components/a2ui';
import { apiBaseUrl } from '@/lib/api-base-url';
import { getAccessToken, setAccessToken } from '@/lib/auth-token';
import { ensureAnonymousSession } from '@/lib/leads/ensure-anonymous-session';
import type { WorkAddressChoice } from '@/lib/sessions/work-floorplans';
import { createClient } from '@/lib/supabase/client';

import { dropSupersededFailures, failedBefore, isRetryNotice } from './activity';
import { createReplyControl } from './reply-control';
import { parseSseFrame, splitSseBuffer, type AgentSseEvent } from './sse';
import { ANALYSIS_TOOL, toolDisplay, toolRetryText, toolStepText } from './tool-labels';

export type AgentStreamStatus = 'idle' | 'streaming' | 'done' | 'error';
type HistoryState = 'loading' | 'ready' | 'failed';

// 네트워크·인증 예외, 서버 진단 문구와 내부 코드가 대화에 그대로 노출되지 않게 한다.
const REQUEST_FAILED = '일시적으로 답변을 받지 못했어요. 잠시 후 다시 보내 주세요.';
class ChatNotice extends Error {}

function requestFailure(status: number): ChatNotice {
  if (status === 401 || status === 403 || status === 404) {
    return new ChatNotice('대화에 연결할 수 없어요. 처음 대화를 시작한 브라우저나 계정을 확인해 주세요.');
  }
  if (status === 429) {
    return new ChatNotice('지금은 요청이 많아요. 잠시 후 다시 보내 주세요.');
  }
  return new ChatNotice(REQUEST_FAILED);
}

// 에이전트 SSE 전용 base URL. `/api` 프록시(Next dev / Vercel rewrite)를 거치면 응답이
// 버퍼링되어 토큰 스트리밍이 한꺼번에 도착할 수 있다 — `NEXT_PUBLIC_AGENT_BASE_URL` 이
// 설정되면 백엔드로 **직접** 연결해 프록시 버퍼링을 우회한다(직접 연결은 백엔드 CORS 가
// 해당 웹 오리진을 허용해야 함). 미설정 시 apiBaseUrl(`/api`)로 폴백(현행 동작 유지).
function agentBaseUrl(): string {
  const direct = process.env.NEXT_PUBLIC_AGENT_BASE_URL;
  return direct && direct.length > 0 ? direct : apiBaseUrl();
}

function uid(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

async function resolveToken(): Promise<string> {
  // Supabase 세션이 토큰 정본 — SDK 가 만료 임박 시 갱신하므로 getSession 으로 현재
  // 토큰을 받아 메모리에 동기화한다(만료된 메모리 토큰으로 401 나는 것 방지). 세션이
  // 없으면 익명 세션을 만든다.
  try {
    const supabase = createClient();
    const {
      data: { session }
    } = await supabase.auth.getSession();
    if (session?.access_token) {
      setAccessToken(session.access_token);
      return session.access_token;
    }
  } catch {
    /* getSession 실패 — 메모리/익명 폴백 */
  }
  const existing = getAccessToken();
  if (existing) return existing;
  const session = await ensureAnonymousSession();
  return session.token;
}

// 401 시 한 번 강제 갱신한다. 직접 fetch 라 apiClient 의 401 refresh 경로를 못 타므로
// Supabase refreshSession 으로 새 토큰을 받아 메모리에 반영한다.
async function refreshToken(): Promise<string | null> {
  try {
    const supabase = createClient();
    const {
      data: { session }
    } = await supabase.auth.refreshSession();
    if (session?.access_token) {
      setAccessToken(session.access_token);
      return session.access_token;
    }
  } catch {
    /* refresh 실패 */
  }
  return null;
}

// resumable run id 를 세션별 sessionStorage 에 보존한다 — 컴포넌트 remount/새로고침
// 후에도 다음 send 가 /resume 로 이어갈 수 있게(없으면 새 런이 AGENT_RUN_ALREADY_ACTIVE).
const resumeKey = (sessionId: string) => `jippin:agent-resume:${sessionId}`;

function loadResumeId(sessionId: string): string | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.sessionStorage.getItem(resumeKey(sessionId));
  } catch {
    return null;
  }
}

function saveResumeId(sessionId: string, id: string | null): void {
  if (typeof window === 'undefined') return;
  try {
    if (id) window.sessionStorage.setItem(resumeKey(sessionId), id);
    else window.sessionStorage.removeItem(resumeKey(sessionId));
  } catch {
    /* sessionStorage 비가용(SSR/프라이빗) — 무시 */
  }
}

// 런 한 건의 현재 상태를 조회한다. 'missing'=404(없음/타세션), null=일시 오류(호출자가
// 보수적으로 다룬다). resume 실패 뒤 id 를 비워도 되는지, 활성 런이 끝났는지 판정에 쓴다.
async function fetchRunStatus(
  base: string,
  sessionId: string,
  runId: string,
  token: string,
  signal: AbortSignal,
): Promise<string | 'missing' | null> {
  try {
    const res = await fetch(`${base}/sessions/${sessionId}/agent/runs/${runId}`, {
      signal,
      headers: { Authorization: `Bearer ${token}` },
    });
    if (res.status === 404) return 'missing';
    if (!res.ok) return null;
    const data = (await res.json()) as { status?: string };
    return typeof data?.status === 'string' ? data.status : null;
  } catch {
    return null;
  }
}

const TERMINAL_RUN_STATUSES = ['succeeded', 'failed', 'cancelled'];
// 재개(/resume)도 재스트림도 안 되는 상태 — 끝나길 기다리는 수밖에 없다(#wait-active-run).
const ACTIVE_RUN_STATUSES = ['pending', 'running'];
type ActiveRunRef = { id: string; status: string };
// 기다리는 동안 활동 타임라인에 올리는 클라이언트 전용 의사 단계(문구는 tool-labels).
const WAIT_ACTIVE_RUN_STEP = 'wait_active_run';
const DEFAULT_ACTIVE_RUN_POLL_MS = 2000;
// 서버 wallclock(agent_run_wallclock_timeout_seconds=1200s)보다 짧게 — 그 뒤엔 포기하고
// 안내한다(정상 도면 분석은 1~2분).
const DEFAULT_ACTIVE_RUN_MAX_WAIT_MS = 10 * 60 * 1000;

// 세션의 활성 런(pending/running/awaiting_input/interrupted)을 조회한다. 없으면(404) null.
async function fetchActiveRun(
  base: string,
  sessionId: string,
  token: string,
  signal: AbortSignal,
): Promise<{ id: string; status: string } | null> {
  try {
    const res = await fetch(`${base}/sessions/${sessionId}/agent/runs/active`, {
      signal,
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) return null;
    const data = (await res.json()) as { id?: string; status?: string };
    if (typeof data?.id !== 'string' || typeof data?.status !== 'string') return null;
    return { id: data.id, status: data.status };
  } catch {
    return null;
  }
}

/** 인증 라이브러리의 세션 복원을 기다리는 중에도 대기만 즉시 풀 수 있게 한다. */
function untilStopped<T>(task: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    const abort = () => reject(abortError());
    if (signal.aborted) abort();
    else signal.addEventListener('abort', abort, { once: true });
    task.then(resolve, reject).finally(() => signal.removeEventListener('abort', abort));
  });
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

function abortError(): Error {
  const err = new Error('aborted');
  err.name = 'AbortError';
  return err;
}

// 활성 런(pending/running)이 끝나기를 폴링으로 기다린다(#wait-active-run). 서버는 세션당
// 활성 런 1개만 허용하고(409 AGENT_RUN_ALREADY_ACTIVE) 진행 중 런의 스트림을 다시 붙일
// 경로가 없다 — 상태만 폴링하다가 활성 상태를 벗어나면(awaiting_input/interrupted/
// terminal/missing) 그 상태를 돌려준다. 상한 초과면 null, 중단(signal)되면 AbortError.
async function waitForRunToSettle(
  base: string,
  sessionId: string,
  runId: string,
  getToken: () => Promise<string>,
  signal: AbortSignal,
  pollMs: number,
  maxWaitMs: number,
): Promise<string | 'missing' | null> {
  const deadline = Date.now() + maxWaitMs;
  while (Date.now() < deadline) {
    await sleep(pollMs, signal);
    if (signal.aborted) throw abortError();
    const token = await untilStopped(getToken(), signal);
    const status = await fetchRunStatus(base, sessionId, runId, token, signal);
    if (signal.aborted) throw abortError();
    if (status === null) continue; // 일시 오류 — 다음 폴링에서 다시
    if (!ACTIVE_RUN_STATUSES.includes(status)) return status;
  }
  return null;
}

type HistoryItem = {
  id: string;
  role: string;
  content: string;
  reply_retired?: boolean;
  ui_components?: Record<string, unknown>[];
  suggested_questions?: unknown;
  created_at?: string;
  /** 이 메시지에 속한 작업 내역(서버가 답변·입력별로 묶어 준다). */
  activity?: { id?: unknown; tool?: unknown; status?: unknown }[];
};

// 서버가 검증해 보낸 추천 질문만 받는다. 형태가 어긋나면 버린다.
function suggestedQuestions(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const questions = value
    .filter((q): q is string => typeof q === 'string' && q.trim().length > 0)
    .map((q) => q.trim())
    .slice(0, 3);
  return questions.length > 0 ? questions : undefined;
}

// 저장된 작업 내역을 라이브 활동과 같은 문구·숨김 분류로 바꾼다. 모르는 도구와 내부
// 단계는 버린다 — 새로고침 전후에 같은 줄이 보이게 하는 유일한 변환 지점이다.
function savedActivity(steps: HistoryItem['activity']): ChatActivityStep[] | undefined {
  if (!Array.isArray(steps)) return undefined;
  const shown: (ChatActivityStep & { tool: string })[] = [];
  for (const step of steps) {
    if (!step || typeof step.tool !== 'string' || toolDisplay(step.tool).hidden) continue;
    const status = step.status === 'succeeded' ? 'succeeded' : 'failed';
    shown.push({
      id: typeof step.id === 'string' ? step.id : `${step.tool}-${shown.length}`,
      status,
      text: toolStepText(step.tool, status),
      tool: step.tool,
    });
  }
  // 다시 시도해 끝난 작업의 옛 실패는 새로고침 뒤에도 남기지 않는다(#retry-clears-failure).
  const kept = dropSupersededFailures(shown, (step) => step.tool)
    .map(({ id, status, text }): ChatActivityStep => ({ id, status, text }));
  return kept.length > 0 ? kept : undefined;
}

// 영속된 transcript(`GET /agent/messages`)를 ChatMessage 로 변환한다. 실패는 null.
// afterId 를 주면 그 메시지 **뒤**만 받는다(서버 after 커서) — 서버는 오래된 순 200건만 주므로,
// 200건이 넘는 긴 세션에서 병합용 조회가 최신 턴을 놓치지 않게 한다(#history-after-cursor).
async function fetchHistory(
  base: string,
  sessionId: string,
  token: string,
  signal: AbortSignal,
  afterId?: string,
): Promise<ChatMessage[] | null> {
  try {
    const query = afterId ? `?after=${encodeURIComponent(afterId)}` : '';
    const res = await fetch(`${base}/sessions/${sessionId}/agent/messages${query}`, {
      signal,
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) return null;
    const data = (await res.json()) as { messages?: HistoryItem[] };
    if (!Array.isArray(data?.messages)) return null;
    return data.messages.map((m) => ({
      id: String(m.id),
      role: m.role === 'assistant' ? 'assistant' : 'user',
      content: typeof m.content === 'string' ? m.content : '',
      ...(m.role === 'user' && m.reply_retired === true ? { replyRetired: true } : {}),
      createdAt: m.created_at ?? new Date().toISOString(),
      // A2UI 컴포넌트는 raw 그대로 보존한다 — A2uiSurface 가 json-render spec /
      // 레거시 {kind,payload} 양쪽을 해석한다.
      dynamics:
        m.role === 'assistant' ? ((m.ui_components ?? []) as A2uiComponent[]) : undefined,
      suggestedQuestions:
        m.role === 'assistant' ? suggestedQuestions(m.suggested_questions) : undefined,
      activity: m.reply_retired === true ? undefined : savedActivity(m.activity),
    }));
  } catch {
    return null;
  }
}

// 서버 페이지 크기(list_session_chat_messages 의 limit) — 커서를 이 크기만큼 따라간다.
const HISTORY_PAGE_SIZE = 200;
const HISTORY_MAX_PAGES = 20;

// afterId 뒤의 메시지를 페이지가 짧아질 때까지 따라가며 모두 받는다(#history-after-cursor).
// 오래 잠든 탭이 200건 넘게 뒤처졌어도 최신 턴까지 받고, afterId 없이 부르면 transcript
// 전체를 받는다. 실패한 페이지까지 받은 것은 유지하고 실패 여부를 별도로 알린다.
async function fetchHistorySince(
  base: string,
  sessionId: string,
  getToken: () => Promise<string>,
  signal: AbortSignal,
  afterId: string | undefined,
  onFailure?: () => void,
): Promise<ChatMessage[]> {
  const all: ChatMessage[] = [];
  let cursor = afterId;
  for (let page = 0; page < HISTORY_MAX_PAGES; page += 1) {
    const token = await untilStopped(getToken(), signal);
    const items = await fetchHistory(base, sessionId, token, signal, cursor);
    if (signal.aborted) break;
    if (items === null) {
      onFailure?.();
      break;
    }
    if (items.length === 0) break;
    all.push(...items);
    cursor = items[items.length - 1]!.id;
    if (items.length < HISTORY_PAGE_SIZE) break;
  }
  return all;
}

// 이미 있는 메시지는 두고 히스토리의 새 메시지만 끼워 넣는다. beforeId(방금 붙인 낙관적
// 사용자 말풍선)가 있으면 그 앞에 — 기다린 런의 답은 시간상 내 메시지보다 먼저다.
//
// "이미 있음" 판정: assistant 는 서버 id(SSE message_id = chat_messages.id)로 맞지만, 이 탭이
// 낙관적으로 붙인 user 버블은 클라이언트 uid 라 영속본(DB id)과 id 가 다르다 — id 만 보면
// 지난 user 턴이 전부 "새 메시지" 로 보여 중복 버블이 생긴다. 그래서 user 역할은 같은
// 내용의 기존 낙관적 버블을 하나씩(1:1) 소비해 영속본과 대응시킨다(#reconcile-optimistic-user).
function mergeHistory(
  prev: ChatMessage[],
  history: ChatMessage[],
  options: {
    /** 새 메시지를 이 메시지 앞에 끼운다(없으면 뒤에 붙인다). */
    insertBeforeId?: string;
    /** 서버가 받아들여 영속본이 있을 수 있는 낙관적 user 버블 id. */
    acceptedOptimisticIds: ReadonlySet<string>;
    /** 아직 전달되지 않은 현재 버블 — 영속본이 있을 수 없으므로 대응에 쓰지 않는다. */
    undeliveredId?: string;
  },
): ChatMessage[] {
  const { insertBeforeId, acceptedOptimisticIds, undeliveredId } = options;
  const knownIds = new Set(prev.map((m) => m.id));
  // 서버가 받아들인 낙관적 user 버블만 센다(#accepted-optimistic) — 전송이 실패한 옛 버블이나
  // 아직 전달되지 않은 현재 버블은 영속본이 없으므로, 세면 다른 탭이 보낸 같은 내용의 새
  // 메시지를 삼킨다. 영속 id 를 가진 메시지는 id 로 대조돼 여기 들어오지 않는다.
  const unmatchedUserTexts = new Map<string, number>();
  for (const m of prev) {
    if (m.role !== 'user' || !acceptedOptimisticIds.has(m.id) || m.id === undeliveredId) {
      continue;
    }
    const key = m.content.trim();
    unmatchedUserTexts.set(key, (unmatchedUserTexts.get(key) ?? 0) + 1);
  }
  const missing: ChatMessage[] = [];
  for (const m of history) {
    if (knownIds.has(m.id)) continue;
    if (m.role === 'user') {
      const key = m.content.trim();
      const left = unmatchedUserTexts.get(key) ?? 0;
      if (left > 0) {
        unmatchedUserTexts.set(key, left - 1);
        continue; // 낙관적 버블의 영속본 — 이미 화면에 있다.
      }
    }
    missing.push(m);
  }
  if (missing.length === 0) return prev;
  const at = insertBeforeId ? prev.findIndex((m) => m.id === insertBeforeId) : -1;
  if (at < 0) return [...prev, ...missing];
  return [...prev.slice(0, at), ...missing, ...prev.slice(at)];
}

// 409 AGENT_RUN_ALREADY_ACTIVE 응답의 detail(active_run_id/status)을 읽는다(복구용).
async function readActiveRun(res: Response): Promise<{ id: string; status: string } | null> {
  try {
    const data = (await res.clone().json()) as {
      detail?: { active_run_id?: string; status?: string };
    };
    const id = data?.detail?.active_run_id;
    if (typeof id !== 'string' || !id) return null;
    return { id, status: typeof data?.detail?.status === 'string' ? data.detail.status : '' };
  } catch {
    return null;
  }
}

// run_status → resume mode. interrupted/드롭은 reconnect(다음 입력 전 no-message drain),
// awaiting_input 은 reply(메시지 전송), 그 외(terminal)는 null.
function modeForStatus(status: string): 'reply' | 'reconnect' | null {
  if (status === 'awaiting_input') return 'reply';
  if (status === 'interrupted') return 'reconnect';
  return null;
}

/** 도구 진행 단계 한 줄 — UI(MessageThread)가 스피너/체크로 렌더한다. */
export interface ToolActivityStep {
  /** 안정 키(같은 toolName 의 마지막 started 를 갱신할 때 재사용). */
  id: string;
  toolName: string;
  status: ToolStepStatusValue;
  /** 화이트라벨 문구(toolStepText 결과). raw 도구명은 절대 담지 않는다. */
  text: string;
  /** 서버가 결과를 알려 주기 전에 연결이 끝나 화면이 실패로 둔 단계. 기록으로 남기지 않는다. */
  unconfirmed?: boolean;
  /** 오래 걸리는 도면 분석의 진행 표시용. 시작 시각과, 한 번 실패한 뒤의 재시도인지. */
  wait?: { startedAt: number; retry: boolean };
}

type ToolStepStatusValue = 'started' | 'succeeded' | 'failed';

/**
 * deepagents 의 write_todos 계획 한 단계. status 는 들어오는 문자열을 그대로 둔다 —
 * 알 수 없는 값은 UI(PlanPanel)에서 'pending' 으로 취급한다.
 */
export interface PlanTodo {
  content: string;
  status: 'pending' | 'in_progress' | 'completed';
}

export interface UseAgentStream {
  messages: ChatMessage[];
  historyState: HistoryState;
  streamingText: string;
  /** 하위호환 — 마지막 활동 한 줄. 신규 UI 는 activity 배열을 쓴다. */
  toolActivity: string | null;
  /** 이번 턴의 도구 활동 타임라인(숨김 도구는 제외). */
  activity: ToolActivityStep[];
  /** write_todos 가 세운 최신 전체 계획(턴을 넘어 유지·갱신). 비면 빈 배열. */
  plan: PlanTodo[];
  status: AgentStreamStatus;
  error: string | null;
  send: (content: string, onFailure?: () => void, choice?: WorkAddressChoice) => Promise<void>;
  stop: () => void;
  stopping: boolean;
  stopNotice: string | null;
}

export interface UseAgentStreamOptions {
  /** 전송할 때 이미 확인한 세대와 첨부만 범위 표시에 쓴다. */
  planLine?: string;
  assetId?: string | null;
  /** 활성 런 상태 폴링 간격(ms). 테스트에서 줄인다. */
  activeRunPollMs?: number;
  /** 활성 런을 기다리는 상한(ms). 서버 wallclock 보다 짧게. */
  activeRunMaxWaitMs?: number;
}

export function useAgentStream(
  sessionId: string,
  options: UseAgentStreamOptions = {},
): UseAgentStream {
  const { planLine, assetId } = options;
  // 올리자마자 분석을 요청하면 그 순간의 세션에는 아직 첨부가 없다. 실패 단계에 붙일 도면은
  // 답이 도착한 때의 값으로 읽는다 — 보낼 때 값을 쓰면 '다시 분석'이 뜨지 않는다.
  const assetIdRef = useRef(assetId);
  assetIdRef.current = assetId;
  const pollMs = options.activeRunPollMs ?? DEFAULT_ACTIVE_RUN_POLL_MS;
  const maxWaitMs = options.activeRunMaxWaitMs ?? DEFAULT_ACTIVE_RUN_MAX_WAIT_MS;
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [historyState, setHistoryState] = useState<HistoryState>('loading');
  const [streamingText, setStreamingText] = useState('');
  const [toolActivity, setToolActivity] = useState<string | null>(null);
  const [activity, setActivity] = useState<ToolActivityStep[]>([]);
  // activity state 의 최신 스냅샷 미러. message 커밋 시 그 턴의 활동을 메시지에 귀속
  // 시키려면(아바타 중복·순서 문제 해소) 함수형 updater 밖에서 현재값을 읽어야 한다.
  const activityRef = useRef<ToolActivityStep[]>([]);
  const setActivitySynced = useCallback((next: ToolActivityStep[]) => {
    activityRef.current = next;
    setActivity(next);
  }, []);
  // 계획은 턴을 넘어 유지·갱신한다(send 시작 시 초기화하지 않음). sessionId 가 바뀌면
  // 부모가 Conversation 을 key 로 remount 시키므로 자연히 초기화된다.
  const [plan, setPlan] = useState<PlanTodo[]>([]);
  const [status, setStatus] = useState<AgentStreamStatus>('idle');
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const replyRef = useRef<ReturnType<typeof createReplyControl> | null>(null);
  const [stopping, setStopping] = useState(false);
  const [stopNotice, setStopNotice] = useState<string | null>(null);
  const streamingRef = useRef(false);
  // 직전 런이 resumable(interrupted/awaiting_input)로 끝났으면 그 run_id 를 들고
  // 있다가 다음 send 에서 /resume 로 보낸다. 그렇지 않으면 null(=새 런 시작).
  const resumableRunIdRef = useRef<string | null>(null);
  // resume 의 의미를 구분한다: 'reply'=awaiting_input 후속 입력(메시지 전송),
  // 'reconnect'=drop 으로 끊긴 in-flight 런 이어 받기(메시지 없이 drain). 서버
  // reconnect 경로가 message 를 무시하므로, 새 입력을 reconnect 로 보내면 유실된다
  // → reconnect 는 no-message 로 먼저 drain 하고 새 입력은 그 뒤 새 턴으로 보낸다(#reconnect).
  const resumeModeRef = useRef<'reply' | 'reconnect' | null>(null);
  // 마지막으로 아는 **서버** 메시지 id(히스토리 마지막 항목·SSE message_id) — 병합용 조회의
  // after 커서(#history-after-cursor). 낙관적 버블(클라이언트 uid)은 절대 넣지 않는다.
  const lastServerMessageIdRef = useRef<string | null>(null);
  // 서버가 받아들인(스트림이 열린) 낙관적 user 버블 id — 히스토리 병합에서 영속본과 내용으로
  // 대응시킬 수 있는 버블(#accepted-optimistic). 실패한 전송의 버블은 들어가지 않는다.
  const acceptedUserIdsRef = useRef<Set<string>>(new Set());
  // 진행 중 전송의 낙관적 버블 id — 마운트 히스토리가 그 전송 뒤에 도착하면 그 행이 이미
  // 영속됐을 수 있어 대응 후보에 넣는다(#merge-mount-history).
  const inFlightUserIdRef = useRef<string | null>(null);
  // 커서를 전진시킨다 — 이 탭이 받은 서버 메시지(SSE message_id·히스토리 마지막 항목) 뒤로.
  // 그 시점까지 받아들여진 낙관적 버블의 영속본은 모두 커서 앞이라 다시 조회되지 않으므로
  // 대응 집합에서 물러나게 한다(#retire-accepted) — 남겨 두면 다른 탭의 같은 내용 새
  // 메시지를 옛 버블의 영속본으로 오인해 삼킨다.
  const advanceCursor = useCallback((id: string) => {
    lastServerMessageIdRef.current = id;
    acceptedUserIdsRef.current.clear();
  }, []);
  // 받아 온 히스토리를 화면에 합치고 커서를 전진시킨다. 대응 집합은 스냅숏으로 넘긴다 —
  // setMessages 의 updater 는 나중에 실행되는데 그새 advanceCursor 가 집합을 비운다.
  const mergeIncoming = useCallback(
    (items: ChatMessage[], undeliveredId?: string) => {
      if (items.length === 0) return;
      const accepted = new Set(acceptedUserIdsRef.current);
      setMessages((prev) =>
        mergeHistory(prev, items, {
          insertBeforeId: undeliveredId,
          acceptedOptimisticIds: accepted,
          undeliveredId,
        }),
      );
      advanceCursor(items[items.length - 1]!.id);
    },
    [advanceCursor],
  );

  const setResumeId = useCallback(
    (id: string | null) => {
      resumableRunIdRef.current = id;
      saveResumeId(sessionId, id);
    },
    [sessionId],
  );

  // 활성 런을 기다리는 동안 보여 줄 활동 한 줄(스피너) — 사용자가 "왜 멈춰 있는지" 알게
  // 한다. 기다림이 끝나면 지운다(성공 체크로 남기지 않음).
  const showWaiting = useCallback((): string => {
    const step: ToolActivityStep = {
      id: uid(),
      toolName: WAIT_ACTIVE_RUN_STEP,
      status: 'started',
      text: toolStepText(WAIT_ACTIVE_RUN_STEP, 'started'),
    };
    setToolActivity(step.text);
    setActivitySynced([...activityRef.current, step]);
    return step.id;
  }, [setActivitySynced]);
  const clearWaiting = useCallback(
    (stepId: string) => {
      setActivitySynced(activityRef.current.filter((s) => s.id !== stepId));
      setToolActivity(null);
    },
    [setActivitySynced],
  );

  // 답변 없이 끝난 턴(오류·시간 초과·중지)이 마친 작업은 마지막 메시지(대개 그 턴을
  // 시작한 입력) 아래에 남긴다 — 다음 전송이 활동을 비울 때 함께 사라지지 않게. 서버도 이력을 같은 자리에
  // 붙여 주므로(#turn-activity) 새로고침 전후가 같다. 끝나지 않은 단계는 남기지 않는다.
  const parkActivity = useCallback(() => {
    const finished: ChatActivityStep[] = activityRef.current
      .filter((s) => s.status !== 'started' && !s.unconfirmed && s.toolName !== WAIT_ACTIVE_RUN_STEP)
      .map((s) => ({ id: s.id, status: s.status, text: s.text }));
    setActivitySynced([]);
    if (finished.length === 0) return;
    setMessages((prev) => {
      const last = prev.at(-1);
      if (!last || last.replyRetired) return prev;
      return [...prev.slice(0, -1), { ...last, activity: [...(last.activity ?? []), ...finished] }];
    });
  }, [setActivitySynced]);

  // resumable run id 를 복원하고, 언마운트/세션변경 시 진행 중 스트림을 중단한다 —
  // 옛 스트림이 프레임을 계속 흘리는 누수를 막는다(#stale-stream-leak). 메시지 등
  // useState 리셋은 부모가 AgentChat 을 sessionId 로 key 해 remount 시키는 것으로
  // 처리한다(effect 안 setState 회피 — 아래 setState 는 모두 await 이후).
  useEffect(() => {
    // 빈 sessionId(=compose 단계) 가드: 히스토리 로드/resume 복원을 no-op 으로 둔다.
    if (!sessionId) return;
    resumableRunIdRef.current = loadResumeId(sessionId);
    const controller = new AbortController();
    abortRef.current = controller;
    let ignore = false;
    void (async () => {
      try {
        const base = agentBaseUrl();
        const token = await resolveToken();
        // 활성 런 재부착(#reattach-active-run). 새로고침/다른 탭으로 연 화면은 서버에 아직
        // 살아 있는 런을 모른다 — 그대로 두면 다음 전송(도면 카드의 "분석해 주세요" 포함)이
        // 새 런을 시작하다 409 AGENT_RUN_ALREADY_ACTIVE 로 실패했다. resumable 이면 다음
        // 전송이 바로 /resume 로 가게 refs 만 맞추고, pending/running 이면 끝날 때까지
        // busy(streaming)로 두어 입력·카드 액션을 잠갔다가 그 런이 남긴 메시지를 합친다.
        // 활성 런을 **히스토리보다 먼저** 조회한다 — 반대 순서면 두 조회 사이에 런이 끝나
        // 마지막 턴을 놓친다(새로고침 중 마무리 레이스, #mount-order).
        const active = await fetchActiveRun(base, sessionId, token, controller.signal);
        if (ignore) return;
        // 마운트/새로고침 시 영속된 transcript 를 복원한다 — 완료된 런은 resume 스트림이
        // 없어 SSE 로 다시 못 받으므로(#load-history-on-mount). 페이지를 끝까지 따라가
        // 200건이 넘는 세션도 전부 받는다. 라이브 메시지가 이미 있으면 덮어쓰지 않는다.
        let failed = false;
        const history = await fetchHistorySince(base, sessionId, resolveToken, controller.signal, undefined, () => {
          failed = true;
        });
        if (ignore) return;
        setHistoryState(failed ? 'failed' : 'ready');
        if (history.length > 0) {
          // 이 조회가 끝나기 전에 사용자가 보냈으면(기존 세션 즉시 입력) 라이브 메시지가 이미
          // 있다 — 버리지 말고 앞에 합친다(#merge-mount-history). 진행 중 전송의 버블은 그
          // 행이 이미 영속됐을 수 있어 대응 후보에 넣는다.
          const accepted = new Set(acceptedUserIdsRef.current);
          if (inFlightUserIdRef.current) accepted.add(inFlightUserIdRef.current);
          setMessages((prev) =>
            prev.length > 0
              ? mergeHistory(prev, history, {
                  insertBeforeId: prev[0]!.id,
                  acceptedOptimisticIds: accepted,
                })
              : history,
          );
          // 커서는 앞으로만 — 그새 SSE 가 더 새 메시지로 전진시켰으면 되돌리지 않는다.
          if (lastServerMessageIdRef.current === null) {
            advanceCursor(history[history.length - 1]!.id);
          }
        }
        if (!active) return;
        // 이 탭의 send 가 이미 런을 돌리고 있으면(새 세션의 첫 메시지가 이 조회보다 먼저
        // 시작하는 경우) 조회된 활성 런은 우리 것이다 — 재부착하면 스트림을 소비 중인
        // send 와 상태(streamingRef/status/refs)를 두 곳에서 만져 꼬인다. 건드리지 않는다
        // (#reattach-not-own-run).
        if (streamingRef.current || abortRef.current !== controller) return;
        if (!ACTIVE_RUN_STATUSES.includes(active.status)) {
          setResumeId(active.id);
          resumeModeRef.current = modeForStatus(active.status);
          return;
        }
        streamingRef.current = true;
        setStatus('streaming');
        const waitId = showWaiting();
        let settled: string | 'missing' | null = null;
        try {
          settled = await waitForRunToSettle(
            base,
            sessionId,
            active.id,
            resolveToken,
            controller.signal,
            pollMs,
            maxWaitMs,
          );
        } catch {
          settled = null; // AbortError(언마운트/stop) — ignore 가드로 빠지거나 idle 로 복귀
        }
        if (ignore) return;
        clearWaiting(waitId);
        if (controller.signal.aborted) {
          streamingRef.current = false;
          setStatus('idle');
          return;
        }
        const later = await fetchHistorySince(
          base,
          sessionId,
          resolveToken,
          controller.signal,
          lastServerMessageIdRef.current ?? undefined,
          () => { if (!ignore) setHistoryState('failed'); },
        );
        if (ignore) return;
        streamingRef.current = false;
        if (controller.signal.aborted) {
          setStatus('idle');
          return;
        }
        mergeIncoming(later);
        if (
          settled === null ||
          settled === 'missing' ||
          TERMINAL_RUN_STATUSES.includes(settled)
        ) {
          // 끝났거나(terminal/없음) 상한 초과·중단 — id 를 비운다. 아직 살아 있었다면 다음
          // 전송의 409 복구(#wait-active-run)가 다시 기다린다.
          setResumeId(null);
          resumeModeRef.current = null;
        } else {
          setResumeId(active.id);
          resumeModeRef.current = modeForStatus(settled);
        }
        setStatus('idle');
      } catch {
        if (!ignore && controller.signal.aborted) {
          streamingRef.current = false;
          setStatus('idle');
        } else if (!ignore) {
          setHistoryState('failed');
          if (!streamingRef.current) setStatus((prev) => prev === 'streaming' ? 'idle' : prev);
        }
      }
    })();
    return () => {
      ignore = true;
      controller.abort();
      replyRef.current = null;
      abortRef.current?.abort();
      abortRef.current = null;
      streamingRef.current = false;
    };
  }, [
    sessionId,
    setResumeId,
    showWaiting,
    clearWaiting,
    advanceCursor,
    mergeIncoming,
    pollMs,
    maxWaitMs,
  ]);

  const send = useCallback(
    async (content: string, onFailure?: () => void, choice?: WorkAddressChoice) => {
      const text = content.trim();
      // 빈 sessionId(compose 단계)면 send 를 no-op 으로 둔다(SessionChat 이 세션 생성 후 재마운트).
      if (!text || !sessionId || streamingRef.current) {
        onFailure?.();
        return;
      }

      streamingRef.current = true;
      setStopNotice(null);
      setStopping(false);
      setError(null);
      setStatus('streaming');
      setToolActivity(null);
      parkActivity();
      setPlan([]);
      setStreamingText('');

      const controller = new AbortController();
      abortRef.current = controller;
      const base = agentBaseUrl();
      const startUrl = `${base}/sessions/${sessionId}/agent/runs`;
      const resumeUrl = (id: string) =>
        `${base}/sessions/${sessionId}/agent/runs/${id}/resume`;
      let token: string;

      // body: message 가 null 이면 no-message reconnect(끊긴 런 drain).
      const bodyFor = (msg: string | null): string =>
        JSON.stringify({
          schema_version: '1.0.0',
          ...(msg !== null ? { message: { role: 'user', content: msg } } : {}),
          // 끊긴 이전 턴을 복구하는 빈 요청에는 새 주소를 포함하지 않는다.
          ...(msg !== null && choice
            ? { metadata: 'review' in choice ? choice : { work_address: choice } }
            : {}),
        });
      const makeInit = (tok: string, payload: string): RequestInit => ({
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'text/event-stream',
          Authorization: `Bearer ${tok}`,
        },
        body: payload,
        signal: controller.signal,
      });
      // 만료 토큰이면 1회 갱신 후 재시도(직접 fetch 라 apiClient 401 경로를 못 탐).
      const fetchAuthed = async (url: string, payload: string): Promise<Response> => {
        const res = await fetch(url, makeInit(token, payload));
        if (res.status !== 401 || reply.stopped) return res;
        const refreshed = await untilStopped(refreshToken(), controller.signal);
        if (!refreshed || reply.stopped) return res;
        token = refreshed;
        return fetch(url, makeInit(token, payload));
      };

      // 이번 탭이 실제로 보낸 메시지의 응답 헤더로만 중단할 실행을 정한다.
      // 재부착, 다른 탭의 409, 이전 응답 수신은 화면의 대기만 멈출 수 있다.
      const reply = createReplyControl(controller, startUrl);
      replyRef.current = reply;

      const sendText = async (url: string, payload: string) => {
        reply.beforeSend(url);
        let response: Response | undefined;
        try {
          response = await fetchAuthed(url, payload);
          if (reply.stopped) throw abortError();
          return response;
        } finally {
          reply.afterSend(response, token);
        }
      };

      // 한 SSE 응답 본문을 소비하며 채팅 상태를 갱신하고 종료 run_status 를 돌려준다.
      // insertBeforeId: 이 스트림의 메시지를 그 메시지(방금 붙인 낙관적 user 버블) 앞에 끼운다 —
      // reconnect drain 이 되돌리는 직전 런의 답이 새 입력 뒤에 붙어 순서가 뒤집히지 않게
      // (#drain-before-bubble).
      const pump = async (
        res: Response,
        insertBeforeId?: string,
      ): Promise<{
        runStatus: string | null;
        // 스트림 안으로 온 활성 런 충돌(error AGENT_RUN_ALREADY_ACTIVE)의 활성 런 — 호출부가
        // 409 와 같은 복구(대기·재전달)를 한다(#stream-conflict-recovery).
        // 'unknown' = 충돌은 확실한데 활성 런 정보가 없다(resume 점유 레이스 등) — 호출부가
        // 세션의 활성 런을 조회해 복구한다.
        recovered: ActiveRunRef | 'unknown' | null;
        // 이 스트림에서 서버 메시지(message_id)를 하나라도 받았는가 — 받았다면 커서가 이미
        // 이 턴의 user 영속본 뒤라, 낙관적 버블을 대응 집합에 넣지 않는다(#retire-accepted).
        sawServerMessage: boolean;
      }> => {
        let assembled = '';
        let runStatus: string | null = null;
        let recovered: ActiveRunRef | 'unknown' | null = null;
        let sawServerMessage = false;
        const reader = res.body!.getReader();
        controller.signal.addEventListener('abort', () => {
          void reader.cancel().catch(() => undefined);
        }, { once: true });
        const decoder = new TextDecoder();
        let buffer = '';
        for (;;) {
          const { value, done } = await reader.read();
          if (controller.signal.aborted || reply.stopped) throw abortError();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const { frames, rest } = splitSseBuffer(buffer);
          buffer = rest;
          for (const frame of frames) {
            const parsed = parseSseFrame(frame);
            if (!parsed) continue;
            const ev = parsed.data as AgentSseEvent;
            if (!insertBeforeId && (ev.type === 'tool_step' || ev.type === 'token' || ev.type === 'message')) {
              reply.claimed();
            }
            if (ev.type === 'token') {
              assembled += ev.delta;
              setStreamingText(assembled);
            } else if (ev.type === 'tool_step') {
              // write_todos 가 보낸 최신 전체 계획이면 plan 을 그대로 교체한다(누적 아님).
              // write_todos 는 tool-labels 에서 hidden 이라 활동 타임라인엔 안 뜨고,
              // 대신 PlanPanel 로 보여 준다. 빈 배열은 의미 없는 갱신이라 무시한다.
              if (ev.tool_name === 'write_todos' && Array.isArray(ev.todos)) {
                setPlan(ev.todos as PlanTodo[]);
              }
              // 숨김 도구(set_completion_decision, write_todos 등)는 활동 UI 에 노출하지 않는다.
              if (!toolDisplay(ev.tool_name).hidden) {
                const text = toolStepText(ev.tool_name, ev.status, ev.summary, planLine);
                setToolActivity(text);
                const prev = activityRef.current;
                if (ev.status === 'started') {
                  // 같은 도구의 진행 중 단계가 이미 있으면 갱신, 없으면 push.
                  const existing = prev.find(
                    (s) => s.toolName === ev.tool_name && s.status === 'started',
                  );
                  // 이번 턴에서 실패한 같은 작업을 다시 시작한 것이면 그 실패 줄을 '다시
                  // 시도 중'으로 바꾼다 — 실패 표시 옆에서 말없이 다시 도는 것처럼 보이지 않게.
                  const failed = existing
                    ? undefined
                    : prev.findLast((s) => s.toolName === ev.tool_name && s.status === 'failed');
                  // 서버가 시간 초과 뒤 스스로 다시 시도할 때는 실패 없이 진행 안내만 온다.
                  const autoRetry = isRetryNotice(ev.summary);
                  const retry = autoRetry || (existing
                    ? existing.wait?.retry === true
                    : failedBefore(prev, (s) => s.toolName, ev.tool_name));
                  const said = typeof ev.summary === 'string' && ev.summary.trim() !== '';
                  const step: ToolActivityStep = {
                    id: existing ? existing.id : failed ? failed.id : uid(),
                    toolName: ev.tool_name,
                    status: 'started',
                    text: retry && !said ? toolRetryText(ev.tool_name) : text,
                    ...(ev.tool_name === ANALYSIS_TOOL
                      ? { wait: { startedAt: existing?.wait?.startedAt ?? Date.now(), retry } }
                      : {}),
                  };
                  if (retry) setToolActivity(step.text);
                  const replaced = existing ?? failed;
                  setActivitySynced(
                    replaced
                      ? prev.map((s) => (s === replaced ? step : s))
                      : [...prev, step],
                  );
                } else {
                  // succeeded/failed: 같은 도구의 마지막 started 를 종료 상태로 갱신.
                  let target: ToolActivityStep | undefined;
                  for (let i = prev.length - 1; i >= 0; i -= 1) {
                    const s = prev[i];
                    if (s && s.toolName === ev.tool_name && s.status === 'started') {
                      target = s;
                      break;
                    }
                  }
                  const next: ToolActivityStep[] = target
                    ? prev.map((s) =>
                        s === target
                          ? { id: target.id, toolName: target.toolName, status: ev.status, text }
                          : s,
                      )
                    : [
                        ...prev,
                        { id: uid(), toolName: ev.tool_name, status: ev.status, text },
                      ];
                  // 다시 시도해 끝났으면 앞선 실패 줄을 지운다(#retry-clears-failure).
                  setActivitySynced(
                    ev.status === 'succeeded' ? dropSupersededFailures(next, (s) => s.toolName) : next,
                  );
                }
              }
            } else if (ev.type === 'message') {
              // 방어적 차단: assistant 메시지만 채팅 버블로 만든다. tool/system role 은
              // 내부 메시지라 raw 누출을 막기 위해 버블화하지 않는다(#raw-leak-guard).
              if (ev.role !== 'assistant') continue;
              const dynamics = (ev.ui_components ?? []) as A2uiComponent[];
              const msgId = ev.message_id ?? uid();
              if (ev.message_id) {
                advanceCursor(ev.message_id);
                sawServerMessage = true;
              }
              // 이 턴의 도구 활동을 메시지에 귀속시킨다 — 한 아바타 아래 [활동 → 본문]
              // 순서로 렌더되도록(도구가 본문보다 먼저 실행되므로). 귀속 후 임시 활동은
              // 비워, 다음 턴 도구가 새로 쌓이고 진행 중 블록이 중복 표시되지 않게 한다.
              // 아직 끝나지 않은 단계(답변 글과 도구 호출이 한 메시지로 온 경우)는 여기
              // 붙이지 않고 진행 중 목록에 남긴다 — 붙이면 끝난 결과가 다음 답변에 한 번
              // 더 생기고, 이 답변에는 영영 끝나지 않는 줄이 남는다(#pending-step-stays).
              const unfinished = activityRef.current.filter((s) => s.status === 'started');
              const turnActivity: ChatActivityStep[] = activityRef.current.filter((s) => s.status !== 'started').map((s) => ({
                id: s.id,
                status: s.status,
                text: s.text,
                ...(s.status === 'failed' && s.toolName === 'segment_floorplan' && assetIdRef.current && !insertBeforeId
                  ? { analysisAssetId: assetIdRef.current } : {})
              }));
              // resume 재연결 시 서버가 이미 영속된 메시지를 다시 보낼 수 있다 —
              // message_id 로 dedupe 한다(#replay-on-resume).
              setMessages((prev) => {
                if (prev.some((m) => m.id === msgId)) return prev;
                const next: ChatMessage = {
                  id: msgId,
                  role: 'assistant',
                  content: ev.content,
                  createdAt: new Date().toISOString(),
                  dynamics,
                  activity: turnActivity.length > 0 ? turnActivity : undefined,
                  suggestedQuestions: suggestedQuestions(ev.suggested_questions),
                };
                const at = insertBeforeId ? prev.findIndex((m) => m.id === insertBeforeId) : -1;
                return at < 0 ? [...prev, next] : [...prev.slice(0, at), next, ...prev.slice(at)];
              });
              setActivitySynced(unfinished);
              setPlan([]);
              setToolActivity(unfinished.at(-1)?.text ?? null);
              assembled = '';
              setStreamingText('');
            } else if (ev.type === 'error') {
              setError(
                ev.error_code === 'AGENT_RUN_TIMEOUT'
                  ? '검토 시간이 길어져 답변이 중단됐어요. 잠시 후 다시 보내 주세요.'
                  : REQUEST_FAILED,
              );
              if (ev.error_code === 'AGENT_RUN_ALREADY_ACTIVE') {
                // 사전판정 뒤 generator insert 직전의 동시 시작 레이스 — 서버는 HTTP 200
                // 스트림 안에 이 오류를 실어 보낸다(#active-run-on-race). 메시지는 아직
                // 전달되지 않았으므로 호출부가 활성 런 기준으로 복구한다.
                if (ev.active_run_id) {
                  recovered = { id: ev.active_run_id, status: ev.active_run_status ?? '' };
                  setResumeId(ev.active_run_id);
                  resumeModeRef.current = modeForStatus(recovered.status);
                } else {
                  recovered = 'unknown';
                }
              } else if (ev.error_code === 'AGENT_RUN_NOT_RESUMABLE') {
                // 동시 resume 점유 레이스에서 진 쪽 — 사전판정은 둘 다 통과하고 generator 의
                // 조건부 claim 에서 실패한다. 활성 런 정보가 없으니 호출부가 조회해 같은
                // 복구(대기·재전달)를 한다(#resume-claim-conflict).
                recovered = 'unknown';
              }
            } else if (ev.type === 'done') {
              runStatus = ev.run_status;
              if (!insertBeforeId) reply.done(Boolean(recovered));
            }
          }
        }
        return { runStatus, recovered, sawServerMessage };
      };

      // 런이 에러/중단으로 끝났는지 — finally 에서 남은 'started' 단계를 succeeded 로 둘지
      // failed 로 둘지 가른다. 성공/대기/정상중단은 false 유지(#orphan-tool-step).
      let errored = false;
      try {
        // 낙관적 user 버블의 id — deliver 의 reconnect drain 이 되돌리는 메시지와 다른 탭 런의
        // 턴은 이 앞에 끼운다.
        const userMessageId = uid();
        inFlightUserIdRef.current = userMessageId;

        // 다른 탭의 런이 남긴 턴(user/assistant)을 내 말풍선 앞에 합친다 — 다음 답이 그 맥락에
        // 기대므로 화면도 맞춰야 한다(#wait-active-run 병합). 마지막으로 아는 서버 메시지 뒤
        // (after 커서)만 받아 200건이 넘는 긴 세션에서도 최신 턴이 빠지지 않게 한다.
        const syncHistory = async (): Promise<void> => {
          token = await untilStopped(resolveToken(), controller.signal);
          const history = await fetchHistorySince(
            base,
            sessionId,
            resolveToken,
            controller.signal,
            lastServerMessageIdRef.current ?? undefined,
          );
          if (controller.signal.aborted) throw abortError();
        mergeIncoming(history, userMessageId);
        };

        // 활성 런과의 충돌을 정리하고 refs 를 맞춘다(#active-run-recovery) — HTTP 409 든 스트림
        // 안 error 든, 시작이든 resume/drain 이든 같은 경로. pending/running 이면 재개도
        // 재스트림도 안 되니 끝나길 기다렸다가(#wait-active-run) 그 런의 턴을 합치고,
        // resumable 이면 refs 만 맞추고, 활성 런이 이미 없으면(이긴 쪽이 끝남) 턴만 합친다.
        // 새로고침·다른 탭 전의 분석이 아직 도는 중에(예: 도면 업로드 카드의 "분석해 주세요")
        // 전송한 경우다 — 예전엔 "HTTP 409" 로 실패해 사용자가 같은 도면을 다시 올려야 했다.
        const settleConflict = async (active: ActiveRunRef | null): Promise<void> => {
          if (active && ACTIVE_RUN_STATUSES.includes(active.status)) {
            const waitId = showWaiting();
            let settled: string | 'missing' | null;
            try {
              settled = await waitForRunToSettle(
                base,
                sessionId,
                active.id,
                resolveToken,
                controller.signal,
                pollMs,
                maxWaitMs,
              );
            } finally {
              clearWaiting(waitId);
            }
            if (settled === null) {
              throw new ChatNotice('이전 요청을 아직 처리하고 있어요. 잠시 후 다시 보내 주세요.');
            }
            await syncHistory();
            if (settled === 'missing' || TERMINAL_RUN_STATUSES.includes(settled)) {
              setResumeId(null);
              resumeModeRef.current = null;
            } else {
              setResumeId(active.id);
              resumeModeRef.current = modeForStatus(settled);
            }
            return;
          }
          if (active) {
            // resumable(awaiting_input/interrupted) — 다른 탭이 남긴 턴(질문·답)을 먼저 합쳐
            // 내 답이 빠진 맥락 위에 붙지 않게 한다. interrupted 는 deliver 가 먼저 no-message
            // 로 drain 한다(서버 재연결 경로가 message 를 무시하므로 바로 /resume 에 실으면 유실).
            await syncHistory();
            setResumeId(active.id);
            resumeModeRef.current = modeForStatus(active.status);
            return;
          }
          await syncHistory();
          setResumeId(null);
          resumeModeRef.current = null;
        };
        // 충돌 정보 → 활성 런. 'unknown'(resume 점유 레이스 등)이면 세션의 활성 런을 조회한다.
        const resolveActive = (hint: ActiveRunRef | 'unknown'): Promise<ActiveRunRef | null> =>
          hint === 'unknown' ? fetchActiveRun(base, sessionId, token, controller.signal) : Promise.resolve(hint);

        // 사용자 입력 1건을 서버에 전달한다 — (0) drop 된 런은 no-message reconnect 로 먼저
        // drain 하고(서버 reconnect 경로가 message 를 무시해 새 입력이 유실되는 것을 막는다,
        // #reconnect), (1) awaiting_input 이면 /resume 로 답을, 아니면 새 런을 시작한다.
        const deliver = async (): Promise<Response> => {
          controller.signal.throwIfAborted();
          const dropRunId = resumableRunIdRef.current;
          if (dropRunId && resumeModeRef.current === 'reconnect') {
            const rc = await fetchAuthed(resumeUrl(dropRunId), bodyFor(null));
            if (rc.ok && rc.body) {
              const drained = await pump(rc, userMessageId);
              if (drained.recovered) {
                // 재연결 점유 레이스에서 진 쪽(스트림 내 NOT_RESUMABLE) — 이긴 탭의 런 기준으로
                // 정리한 뒤 새 입력을 보낸다(#drain-conflict).
                setError(null);
                await settleConflict(await resolveActive(drained.recovered));
              } else if (
                drained.runStatus === 'awaiting_input' ||
                drained.runStatus === 'interrupted'
              ) {
                resumeModeRef.current = modeForStatus(drained.runStatus);
              } else {
                setResumeId(null);
                resumeModeRef.current = null;
              }
            }
          }

          const replyId =
            resumeModeRef.current === 'reply' ? resumableRunIdRef.current : null;
          let res = await sendText(
            replyId ? resumeUrl(replyId) : startUrl,
            bodyFor(text),
          );
          // resume(reply) 실패 시 런이 terminal/missing 이면 — 다른 탭이 먼저 답해 끝냈을 수
          // 있으니 그 턴을 합친 뒤 — id 를 비우고 새 런으로 1회 재시도.
          if ((!res.ok || !res.body) && replyId) {
            const probe = await fetchRunStatus(base, sessionId, replyId, token, controller.signal);
            if (
              probe === 'missing' ||
              (probe !== null && TERMINAL_RUN_STATUSES.includes(probe))
            ) {
              await syncHistory();
              setResumeId(null);
              resumeModeRef.current = null;
              res = await sendText(startUrl, bodyFor(text));
            }
          }
          return res;
        };

        // 낙관적 user 버블을 먼저 추가한다(전송 실패해도 입력이 사라지지 않게).
        setMessages((prev) => [
          ...prev,
          {
            id: userMessageId,
            role: 'user',
            content: text,
            createdAt: new Date().toISOString(),
          },
        ]);

        // 인증 갱신 실패도 catch/finally에서 처리해야 입력 잠금이 풀리고 질문이 남는다.
        token = await untilStopped(resolveToken(), controller.signal);
        let res = await deliver();

        // 새 런 시작 409(AGENT_RUN_ALREADY_ACTIVE)는 detail 에 active_run_id/status 를 싣는다.
        // resume 409(AGENT_RUN_NOT_RESUMABLE — 다른 탭이 먼저 이어받아 running)는 detail 이
        // 없으므로 세션의 활성 런을 직접 조회한다.
        if (res.status === 409) {
          await settleConflict(await resolveActive((await readActiveRun(res)) ?? 'unknown'));
          res = await deliver();
        }

        if (!res.ok || !res.body) {
          throw requestFailure(res.status);
        }
        setResumeId(res.headers.get('X-Agent-Run-Id') ?? resumableRunIdRef.current);

        let outcome = await pump(res);
        // 사전판정을 지나 generator insert 직전에 다른 탭이 런을 만든 레이스는 HTTP 200
        // 스트림 안에 error(AGENT_RUN_ALREADY_ACTIVE)+done(failed) 로 온다 — 메시지는 전달
        // 되지 않았으므로 같은 복구를 1회 더 시도한다(#stream-conflict-recovery).
        if (outcome.recovered) {
          setError(null);
          await settleConflict(await resolveActive(outcome.recovered));
          const retried = await deliver();
          if (!retried.ok || !retried.body) {
            throw requestFailure(retried.status);
          }
          setResumeId(retried.headers.get('X-Agent-Run-Id') ?? resumableRunIdRef.current);
          outcome = await pump(retried);
        }
        if (controller.signal.aborted || reply.stopped) throw abortError();
        const { runStatus, recovered } = outcome;
        // 이 입력이 서버에 받아들여졌고(스트림이 열렸고 충돌로 끝나지 않음) 그 영속본이 아직
        // 커서 앞에 남아 있을 수 있는(이 스트림에서 서버 메시지를 못 받은) 경우만 대응 집합에
        // 넣는다(#accepted-optimistic). 서버 메시지를 받았다면 커서가 이미 그 뒤라 영속본은
        // 다시 조회되지 않는다(#retire-accepted).
        if (!recovered && !outcome.sawServerMessage) {
          acceptedUserIdsRef.current.add(userMessageId);
        }
        setToolActivity(null);
        setStreamingText('');
        if (runStatus === 'awaiting_input') {
          resumeModeRef.current = 'reply';
          setStatus('done');
        } else if (runStatus === 'interrupted') {
          resumeModeRef.current = 'reconnect';
          setStatus('done');
        } else if (runStatus === 'succeeded' || runStatus === 'cancelled') {
          setResumeId(null);
          resumeModeRef.current = null;
          setStatus('done');
        } else if (runStatus === 'failed') {
          setError((prev) => prev ?? REQUEST_FAILED);
          // conflict 로 활성 런 id 를 복구한 경우엔 비우지 않는다(다음 send 가 resume).
          if (!recovered) {
            setResumeId(null);
            resumeModeRef.current = null;
          }
          errored = true;
          setStatus('error');
        } else {
          // done 프레임 없이 스트림이 끊김(네트워크/프록시) — reconnect 로 표시해 다음
          // send 가 no-message drain 후 이어가도록 한다(#done-required).
          resumeModeRef.current = 'reconnect';
          setError((prev) => prev ?? '연결이 끊겼습니다. 다시 보내면 이어서 진행합니다.');
          errored = true;
          setStatus('error');
        }
        if (errored) onFailure?.();
      } catch (err) {
        errored = true;
        if (reply.stopped) return;
        if ((err as Error)?.name === 'AbortError') {
          setStatus('idle');
          return;
        }
        setStreamingText('');
        setError(err instanceof ChatNotice ? err.message : REQUEST_FAILED);
        onFailure?.();
        setStatus('error');
      } finally {
        if (reply.stopped) {
          const notice = await reply.stopResult;
          if (abortRef.current === controller) {
            // 중지한 응답을 다음 메시지에서 재연결하지 않는다.
            if (reply.id && resumableRunIdRef.current === reply.id) {
              setResumeId(null);
              resumeModeRef.current = null;
            }
            if (!reply.completed) onFailure?.();
            setError(null);
            setStopping(false);
            setStopNotice(notice);
            setStatus('idle');
          }
        }
        if (abortRef.current === controller) {
          replyRef.current = null;
          streamingRef.current = false;
          abortRef.current = null;
          inFlightUserIdRef.current = null;
        }
        // 실행 종료만으로 개별 작업의 성공을 단정하지 않는다.
        const remaining = activityRef.current;
        if (!controller.signal.aborted && remaining.some((s) => s.status === 'started')) {
          setActivitySynced(
            remaining.map((s) =>
              s.status === 'started'
                ? { ...s, status: 'failed', text: toolStepText(s.toolName, 'failed'), unconfirmed: true }
                : s,
            ),
          );
        }
      }
    },
    [
      sessionId,
      planLine,
      setResumeId,
      setActivitySynced,
      parkActivity,
      showWaiting,
      clearWaiting,
      advanceCursor,
      mergeIncoming,
      pollMs,
      maxWaitMs,
    ],
  );

  const stop = useCallback(() => {
    if (!streamingRef.current) return;
    const reply = replyRef.current;
    if (reply?.stopped) return;
    setError(null);
    parkActivity();
    setStreamingText('');
    setToolActivity(null);
    setPlan([]);
    if (!reply) {
      // 과거 대기 상태로 접속한 경우 다른 탭의 실행을 취소하지 않는다.
      abortRef.current?.abort();
      setStopNotice('이전 요청을 기다리지 않아요. 결과는 대화를 다시 열어 확인해 주세요.');
      return;
    }

    setStopping(true);
    void reply.stop();
  }, [parkActivity]);

  return {
    messages, historyState, streamingText, toolActivity, activity, plan, status, error, send,
    stop, stopping, stopNotice
  };
}
