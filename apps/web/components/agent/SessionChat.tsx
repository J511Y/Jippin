'use client';

/**
 * 세션 채팅 컨테이너 (CMP-DIRECT 채팅 UX 재설계).
 *
 * ChatGPT/Gemini 식 UX 의 정점. activeId 가 없으면(=/sessions 진입) 중앙 인사말 + 단일
 * 입력창 + 예시 칩(compose)을 보여 주고, 첫 전송 시 익명 세션 보장 → createSession →
 * `history.replaceState` 로 URL 만 교체(리마운트 없음) → 대화 레이아웃으로 부드럽게 전환한다.
 * activeId 가 있으면 곧장 대화 레이아웃(Conversation)을 마운트한다.
 */

import { ActionIcon, Alert, Box, Button, Group, Loader, Stack, Text } from '@mantine/core';
import { useFocusTrap } from '@mantine/hooks';
import {
  IconAlertTriangle,
  IconArrowDown,
  IconArrowLeft,
  IconArrowRight,
  IconCheck,
  IconExternalLink,
  IconReportAnalytics
} from '@tabler/icons-react';
import Link from 'next/link';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

import { a2uiRootType, awaitingAddressPick } from '@/components/a2ui/presentation';
import { ChatActionsProvider, isSessionSnapshot, type AnswerDraft, type SelectionDraft } from '@/components/agent/chat-actions';
import { trackPrecheckSessionStart } from '@/lib/analytics/sessions-funnel';
import { ensureAnonymousSession } from '@/lib/leads/ensure-anonymous-session';
import { useAgentStream } from '@/lib/agent/useAgentStream';
import { createSession, getSession, warmupSegmentation, type SessionResponse } from '@/lib/sessions/api';
import type { WorkAddressChoice } from '@/lib/sessions/work-floorplans';
import { USAGE_GUIDE_URLS } from '@/lib/site';

import { MessageComposer } from './MessageComposer';
import { MessageThread } from './MessageThread';
import { PlanAddressLookup } from './PlanAddressLookup';
import { ConversationContext, planLineOf } from './ConversationContext';
import { FollowUpQuestions } from './FollowUpQuestions';
import { ReviewPanel } from './ReviewPanel';

const AGENT_ENABLED = process.env.NEXT_PUBLIC_AGENT_ENABLED === 'true';

/** draft는 화면에만 복원하며 주소 선택 메시지나 분석 요청에는 포함하지 않는다. */
type FirstMessage = { text: string; choice?: WorkAddressChoice; draft?: string };
type Entry = 'example' | 'typed' | 'address';

const EXAMPLE_QUESTIONS = [
  '발코니를 확장하고 싶어요',
  '거실 벽을 철거하고 싶어요',
  '도면이 없어요. 어떻게 시작하나요?'
];

// 서버에 저장된 주소와 도면을 기준으로 현재 위치를 표시한다.
const STEPS = ['주소 확인', '도면 선택', '사전검토'];

function SessionSteps({ hasAddress, hasFloorplan }: { hasAddress: boolean; hasFloorplan: boolean }) {
  const current = !hasAddress ? 0 : !hasFloorplan ? 1 : 2;
  return (
    <Box className="chat-column chat-progress">
      <ol className="chat-steps" aria-label="사전검토 순서">
        {STEPS.map((label, i) => {
          const complete = (i === 0 && hasAddress) || (i === 1 && hasFloorplan);
          return (
            <li key={label} aria-current={i === current ? 'step' : undefined}>
              <span className="chat-steps__number" data-complete={complete}>
                {complete ? <IconCheck size={18} aria-label="완료" /> : String(i + 1).padStart(2, '0')}
              </span>
              {label}
            </li>
          );
        })}
      </ol>
    </Box>
  );
}

// 도면 추론 엔드포인트 keep-alive 재핑 간격 — 서버 scale-to-zero idle(15분)보다 짧게
// 잡아 세션이 활성인 동안 잠들지 않게 한다(백엔드 /health 핑이 idle 타이머를 리셋).
const WARMUP_KEEPALIVE_INTERVAL_MS = 10 * 60 * 1000;

function restoreChatViewport() {
  if (window.scrollY > 0) window.scrollTo({ top: 0, behavior: 'instant' });
}

/** 활성 세션의 대화 레이아웃 — useAgentStream 을 소비한다. key={sessionId} 로 마운트. */
function Conversation({
  sessionId,
  initialSession,
  pendingFirstMessage,
  onConsumePending
}: {
  sessionId: string;
  initialSession?: SessionResponse;
  pendingFirstMessage?: FirstMessage | null;
  onConsumePending?: () => void;
}) {
  // undefined = 첫 조회 중, null = 확인 실패. 첨부·리포트·단계는 같은 응답에서만 읽는다.
  const initial = initialSession && isSessionSnapshot(initialSession, sessionId) ? initialSession : undefined;
  const [sessionRow, setSessionRow] = useState<SessionResponse | null | undefined>(initial);
  const [expandedPlan, showPlan] = useState<string | null>(null);
  const scrollBeforePlan = useRef<number | null>(null);
  const [selection, setSelectionDraft] = useState<SelectionDraft | null>(null);
  const [answer, setAnswerDraft] = useState<AnswerDraft | null>(null);
  const trap = useFocusTrap(!!expandedPlan);
  const {
    messages, streamingText, activity, plan, status, error, send, historyState,
    stop, stopping, stopNotice
  } = useAgentStream(sessionId, {
    planLine: sessionRow?.work_attached ? planLineOf(sessionRow.address) : '',
    assetId: sessionRow?.selected_floorplan_asset_id
  });
  const hasAddress = sessionRow ? Boolean(sessionRow.address_id) && sessionRow.work_can_search !== false : undefined;
  const hasConsultation = sessionRow?.status === 'handoff';
  const [reviewSync, setReviewSync] = useState<'current' | 'waiting' | 'failed'>('current');
  const floorplanReplaced = sessionRow ? sessionRow.floorplan_replaced === true : undefined;
  const selectedFloorplanAssetId = sessionRow?.selected_floorplan_asset_id;
  const choosingAddress = useMemo(() => awaitingAddressPick(messages), [messages]);

  const busy = status === 'streaming';
  const picking = Boolean(selection && selection.asset === selectedFloorplanAssetId);
  const lastRequest = messages.findLast(message => message.role === 'user')?.content ?? '';
  const reviewRun = Boolean(selectedFloorplanAssetId && busy && (
    !sessionRow?.has_report || picking || lastRequest.endsWith('의 철거 가능성을 검토해 주세요.') ||
    lastRequest.endsWith('리포트를 만들어 주세요.')
  ));
  // Keep the guard across the render in which the stream settles. Only a read
  // started after that run may unlock the new questions and report together.
  if (reviewRun && reviewSync !== 'waiting') setReviewSync('waiting');
  const blockReview = picking || reviewRun || reviewSync !== 'current' ||
    Boolean(selectedFloorplanAssetId && historyState === 'loading');
  const hasReport = blockReview ? false : sessionRow?.has_report;
  useLayoutEffect(restoreChatViewport, [sessionId]);

  // 리포트는 대화 스크롤과 독립적으로 유지한다. 맨 아래로 이동하는 버튼만 스크롤을 따른다.
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const columnRef = useRef<HTMLDivElement | null>(null);
  const following = useRef(true);
  const lastId = useRef<string | undefined>(undefined);
  const [atBottom, setAtBottom] = useState(true);
  const recomputeAtBottom = useCallback(() => {
    if (scrollBeforePlan.current !== null) return;
    const el = scrollRef.current;
    if (!el) return;
    // 임계값 80px — 거의 바닥이면 버튼을 숨겨 깜빡임을 막는다.
    following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    setAtBottom(following.current);
  }, []);
  const setExpandedPlan = useCallback((id: string | null) => {
    if (id) scrollBeforePlan.current = scrollRef.current?.scrollTop ?? null;
    showPlan(id);
  }, []);
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (expandedPlan) {
      el.scrollTop = 0;
    } else if (scrollBeforePlan.current !== null) {
      el.scrollTop = scrollBeforePlan.current;
      scrollBeforePlan.current = null;
      recomputeAtBottom();
    }
  }, [expandedPlan, recomputeAtBottom]);
  const scrollToBottom = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTo({
      top: el.scrollHeight,
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
    });
  }, []);
  // 이전 답변이나 도면을 읽는 동안 새 토큰이 와도 스크롤을 빼앗지 않는다.
  // 직접 질문을 보내거나 하단에 있을 때만 대화 영역 내부를 따라간다.
  const last = messages.at(-1);
  // Earlier releases stored the resident's note as a chat message only. Carry it
  // into an editable consultation memo, never back into the rule engine as facts.
  const [reopenedReview, setReopenedReview] = useState<string | null>(null);
  const handoffOpen = last?.role === 'assistant' && reopenedReview !== last.id &&
    (last.dynamics ?? (last.dynamic ? [last.dynamic] : [])).some(card => a2uiRootType(card) === 'ConsultationHandoff');
  const prior = messages.at(-2);
  const legacySuffix = '\n미확인 답변을 남겨 주세요.';
  const previousMemo = last?.role === 'assistant' && last.content.includes('답변을 남겼어요.') &&
    prior?.role === 'user' && !prior.replyRetired && prior.content.endsWith(legacySuffix)
    ? prior.content.slice(0, -legacySuffix.length) : undefined;
  const followThread = useCallback(() => {
    if (expandedPlan) return;
    const el = scrollRef.current;
    if (el && following.current) {
      // 긴 도구가 나타날 때 마지막 업로드 버튼까지 따라가면, 정작 맨 위의
      // 검색 결과나 도면이 잘린다. 최신 답변의 도구 시작점까지만 자동 이동한다.
      const tools = columnRef.current?.querySelector<HTMLElement>('[data-current-tools]');
      if (tools && tools.offsetHeight > el.clientHeight) {
        if (!tools.contains(document.activeElement)) {
          el.scrollTop += tools.getBoundingClientRect().top - el.getBoundingClientRect().top;
        }
      } else {
        el.scrollTop = el.scrollHeight;
      }
    }
    recomputeAtBottom();
  }, [recomputeAtBottom, expandedPlan]);
  useLayoutEffect(() => {
    if (last?.role === 'user' && last.id !== lastId.current) following.current = true;
    lastId.current = last?.id;
    followThread();
  }, [last, streamingText, activity, error, busy, followThread]);
  // 이미지 로드, 가상 키보드, 입력창 줄 수 변경도 스크롤 가능 영역에 영향을 준다.
  useEffect(() => {
    const observer = new ResizeObserver(followThread);
    if (columnRef.current) observer.observe(columnRef.current);
    if (scrollRef.current) observer.observe(scrollRef.current);
    return () => observer.disconnect();
  }, [followThread]);

  // 마운트 시 보관된 첫 메시지를 1회 전송한다.
  // StrictMode(개발)의 mount→unmount→remount 동안 첫 send 의 fetch 가 useAgentStream
  // 히스토리 effect cleanup 의 abort 에 걸려 취소되고 재전송되지 않던 레이스를 피한다 —
  // setTimeout(0) 으로 마운트가 안정된 뒤(가짜 unmount 이후) 1회만 전송하고, 가짜
  // unmount 시도는 clearTimeout 으로 취소한다. 혹시 중복 전송돼도 send 의 409(이미 활성
  // 런) 경로가 resume 으로 흡수한다.
  useEffect(() => {
    if (!pendingFirstMessage) return;
    const msg = pendingFirstMessage;
    const timer = window.setTimeout(() => {
      if (msg.choice) void send(msg.text, undefined, msg.choice);
      else void send(msg.text);
      onConsumePending?.();
    }, 0);
    return () => window.clearTimeout(timer);
    // onConsumePending 은 매 렌더 새 함수라 deps 에서 제외(재스케줄 루프 방지) —
    // 전송 후 pendingFirstMessage 가 null 이 되어 재진입은 막힌다.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingFirstMessage, send]);

  // 겹친 세션 조회의 역전 방어 — 늦게 시작한 조회가 먼저 저장된 뒤, 먼저 시작한(더
  // 낡은) 응답이 나중에 도착해 브로드캐스트를 되감지 않게 시퀀스로 최신 요청만 반영한다
  // (#session-refresh-sequencing). 카드 두 장이 연달아 업로드하면 refreshSession 이
  // 겹칠 수 있다.
  const sessionFetchSeq = useRef(0);
  const runActive = useRef(busy);
  const refreshSession = useCallback((signal?: AbortSignal) => {
    const seq = ++sessionFetchSeq.current;
    const afterRun = !runActive.current;
    return getSession(sessionId).catch(() => null).then((row) => {
      if (signal?.aborted || seq !== sessionFetchSeq.current) return;
      // 일시적인 갱신 실패로 이미 확인한 도면·리포트 버튼이 사라지지 않게 한다.
      const valid = row && isSessionSnapshot(row, sessionId);
      setSessionRow((known) => valid ? row : known ?? null);
      if (afterRun && !runActive.current) {
        setReviewSync(state => valid || state === 'current' ? 'current' : 'failed');
      }
    });
  }, [sessionId]);

  // 런이 끝날 때마다 세션 메타를 다시 읽는다(#refresh-on-settle) — 리포트 링크와 선택
  // 도면 브로드캐스트가, 이 탭이 재부착으로 기다린 런(useAgentStream #reattach-active-run)
  // 의 결과까지 반영하도록. 카드가 부르는 refreshSession 과 겹쳐도 시퀀스 가드가 정리한다.
  const wasBusy = useRef(false);
  useLayoutEffect(() => {
    runActive.current = busy;
    if (reviewRun) ++sessionFetchSeq.current;
    if (wasBusy.current && !busy) void refreshSession();
    wasBusy.current = busy;
  }, [busy, refreshSession, reviewRun]);

  // 대장 발급은 별도 워커에서 끝난다. 발급을 다시 요청하지 않고 결과만 갱신한다.
  const pendingRegister = sessionRow?.register_state?.status === 'querying';
  useEffect(() => {
    if (!pendingRegister || busy) return;
    let stopped = false;
    const poll = async () => {
      if (document.visibilityState !== 'hidden') await refreshSession();
      if (!stopped) timer = window.setTimeout(poll, 5000);
    };
    let timer = window.setTimeout(poll, 5000);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [pendingRegister, busy, refreshSession]);

  useEffect(() => {
    // 상세 경로에서 방금 소유권과 상태를 확인했다면 같은 요청을 반복하지 않는다.
    if (initial) return;
    const controller = new AbortController();
    void refreshSession(controller.signal);
    return () => controller.abort();
  }, [refreshSession, initial]);

  return (
    <ChatActionsProvider
      value={{
        sessionId,
        session: sessionRow ?? undefined,
        sendMessage: send,
        expandedPlan, setExpandedPlan, setSelectionDraft, setAnswerDraft,
        busy,
        refreshSession,
        selectedFloorplanAssetId,
        hasReport,
        hasConsultation,
        floorplanReplaced
      }}
    >
      <Box
        ref={trap} className="chat-shell"
        data-full-plan={!!expandedPlan || undefined}
        role={expandedPlan ? 'dialog' : undefined}
        aria-modal={expandedPlan ? true : undefined}
        aria-label={expandedPlan ? '크게 연 도면과 대화' : undefined}
        onKeyDown={(event) => {
          if (!expandedPlan || event.key !== 'Escape' || event.nativeEvent.isComposing) return;
          event.preventDefault();
          setExpandedPlan(null);
          event.currentTarget.querySelector<HTMLElement>('[data-close-plan]')?.focus({ preventScroll: true });
        }}
      >
        <Box className="chat-main">
          {hasReport === true ? (
            <Box className="chat-report-banner chat-column" role="status" aria-live="polite">
              <span className="chat-report-banner__icon" aria-hidden>
                <IconReportAnalytics size={18} />
              </span>
              <Text size="sm" fw={600} c="var(--jippin-brand-ink)" style={{ flex: 1 }}>
                리포트가 준비됐어요
              </Text>
              <Button
                className="chat-report-banner__action"
                component={Link}
                href={`/sessions/${sessionId}/report`}
                color="jippin"
                size="sm"
                px="sm"
                mih={44}
                radius="md"
                rightSection={<IconArrowRight size={16} aria-hidden />}
              >
                리포트 보기
              </Button>
            </Box>
          ) : hasAddress !== undefined ? (
            <SessionSteps hasAddress={hasAddress} hasFloorplan={Boolean(selectedFloorplanAssetId)} />
          ) : null}

          <Box
            className="chat-scroll"
            ref={scrollRef}
            onScroll={recomputeAtBottom}
            role="region"
            aria-label="사전검토 대화"
            tabIndex={0}
          >
            <Box className="chat-column" ref={columnRef}>
              {historyState === 'failed' && !busy ? (
                <Alert color="danger" icon={<IconAlertTriangle aria-hidden />} mb="sm">
                  이전 대화를 모두 불러오지 못했어요. 연결을 확인한 뒤 새로고침해 주세요.
                </Alert>
              ) : historyState === 'loading' && !busy && messages.length === 0 ? (
                <Group role="status" gap="xs" justify="center">
                  <Loader size="xs" />
                  <Text size="sm" c="dimmed">대화를 불러오고 있어요.</Text>
                </Group>
              ) : null}
              <MessageThread
                blockReview={blockReview}
                messages={messages}
                awaitingSession={!sessionRow || (historyState === 'loading' && messages.length === 0)}
                restoredWorkId={historyState === 'ready' && initial?.work_attached
                  ? initial.selected_floorplan_asset_id : undefined}
                streamingText={streamingText}
                activity={activity}
                streaming={busy && !stopping}
                plan={plan}
                error={error}
              />
              {sessionRow === null && !busy ? (
                <Group gap="xs">
                  <Text role="alert">도면과 검토 상태를 불러오지 못했어요.</Text>
                  <Button variant="light" mih={44} aria-label="검토 상태 다시 확인" onClick={() => {
                    setSessionRow(undefined);
                    void refreshSession();
                  }}>
                    다시 확인
                  </Button>
                </Group>
              ) : sessionRow === undefined && !busy && historyState === 'ready' && messages.length > 0 ? (
                <Text role="status">검토 상태를 확인하고 있어요.</Text>
              ) : null}
              {reviewSync === 'failed' && !busy && (
                <Group gap="xs">
                  <Text role="alert">최신 검토 상태를 불러오지 못했어요.</Text>
                  <Button variant="light" mih={44} onClick={() => {
                    setReviewSync('waiting');
                    void refreshSession();
                  }}>검토 상태 다시 확인</Button>
                </Group>
              )}
              {reviewSync === 'waiting' && !busy && <Text role="status">최신 검토 상태를 확인하고 있어요.</Text>}
              <div hidden={handoffOpen || blockReview}>
                <ReviewPanel previousMemo={previousMemo} />
              </div>
              {!blockReview && handoffOpen && sessionRow?.review_form?.status === 'questions' && !hasReport && (
                <button type="button" className="chat-inline-link" onClick={() => setReopenedReview(last.id)}>검토 질문으로 돌아가기</button>
              )}
              {stopping || stopNotice ? (
                <Text size="sm" role="status" className="chat-stop-notice">
                  {stopping ? '답변을 멈추고 있어요.' : stopNotice}
                </Text>
              ) : null}
              {!blockReview && !busy && !error && !stopNotice && !choosingAddress && sessionRow && historyState === 'ready' && (
                <FollowUpQuestions last={last} session={sessionRow} send={send} />
              )}
            </Box>
          </Box>

          <Box className="chat-dock">
            <Box className="chat-column">
              {!choosingAddress && sessionRow && (
                <ConversationContext session={sessionRow} draft={selection} answer={blockReview ? null : answer} />
              )}
              <MessageComposer
                onStop={stop}
                stopping={stopping}
                onSend={(text) => {
                  if (expandedPlan) setExpandedPlan(null);
                  // Keep the resident's words intact. Only the server reads the unit
                  // and checks that this is still the address shown when they replied.
                  const revision = sessionRow?.work_detail_revision;
                  const unitReply = /[0-9A-Za-z]\s*동|[0-9]\s*(?:호|라인)|동(?:\s*구분)?(?:이|은)?\s*없/.test(text);
                  if (sessionRow?.work_enabled && !selectedFloorplanAssetId && !hasConsultation && !hasReport &&
                      (unitReply || /(?:도면|평면도)(?:을|를)?\s*(?:좀\s*)?찾아/.test(text)) && choosingAddress) {
                    return send(text, undefined, { awaiting_address: true });
                  }
                  if (sessionRow?.work_enabled && revision && unitReply) {
                    return send(text, undefined, { reply_to_address: revision });
                  }
                  return send(text);
                }}
                busy={busy}
                variant="dock"
                initialValue={pendingFirstMessage?.draft}
                recoverText={error && last?.role === 'user' ? last.content : undefined}
                placeholder={
                  busy
                    ? '다음 질문을 미리 적어 두세요'
                    : !choosingAddress && hasAddress === false && !sessionRow?.work_detail_revision
                      ? '주소나 아파트 이름을 적어 주세요'
                      : '궁금한 점을 적어 주세요'
                }
              />
              <div className="chat-dock__foot">
                <Text size="xs" c="var(--jippin-brand-copy)">
                  시공 전에는 전문가 확인이 필요해요.
                </Text>
                {!atBottom && !expandedPlan && (
                  <ActionIcon
                    className="chat-scroll-btn"
                    onClick={scrollToBottom}
                    size={44}
                    variant="subtle"
                    aria-label="맨 아래로 이동"
                  >
                    <IconArrowDown size={18} />
                  </ActionIcon>
                )}
              </div>
            </Box>
          </Box>
        </Box>
      </Box>
    </ChatActionsProvider>
  );
}

/** 첫 질문과 주소 검색. 선택 전에는 세션을 만들지 않는다. */
function Compose({
  initialQuestion,
  onFirstSend,
  starting,
  startError
}: {
  initialQuestion?: string;
  onFirstSend: (text: string, entry: Entry, choice?: WorkAddressChoice, draft?: string) => void | Promise<void>;
  starting: boolean;
  startError: string | null;
}) {
  // 검색 중에는 키워드만 주소 서비스로 보낸다. 선택하기 전에는 대화를 만들지 않는다.
  const [mode, setMode] = useState<'initial' | 'address' | 'back'>('initial');
  const [draft, setDraft] = useState(initialQuestion ?? '');
  const searching = mode === 'address';
  return (
    <Box className="chat-shell">
      <Box className="chat-compose">
        <section className="chat-column chat-intro" aria-labelledby="chat-intro-title">
          <div className="chat-intro__header">
            <h1 id="chat-intro-title">
              {searching ? '어느 아파트인가요?' : '어떤 공사를 생각하고 계세요?'}
            </h1>
            <Button
              component="a"
              href={USAGE_GUIDE_URLS.precheck}
              target="_blank"
              rel="noopener noreferrer"
              variant="subtle"
              color="jippin"
              mih={44}
              rightSection={<IconExternalLink size={16} aria-hidden />}
            >
              사용 가이드
            </Button>
          </div>
          <Text className="chat-intro__description">
            {searching
              ? '주소를 고른 뒤 동과 호수 또는 라인을 입력해 주세요.'
              : '도면이 없어도 궁금한 점부터 물어보세요.'}
          </Text>

          <Box>
            {searching ? (
              <Stack gap="sm">
                <PlanAddressLookup
                  disabled={starting}
                  onPick={(text, choice) => onFirstSend(text, 'address', choice, draft)}
                  firstScreen
                />
                <Button
                  variant="subtle"
                  leftSection={<IconArrowLeft size={18} aria-hidden />}
                  mih={44}
                  style={{ alignSelf: 'flex-start' }}
                  disabled={starting}
                  onClick={() => setMode('back')}
                >
                  질문으로 돌아가기
                </Button>
              </Stack>
            ) : (
              <MessageComposer
                onSend={(text) => onFirstSend(text, 'typed')}
                onExample={(text) => onFirstSend(text, 'example')}
                onFindAddress={(value) => {
                  setDraft(value);
                  setMode('address');
                }}
                initialValue={draft}
                focusOnMount={mode === 'back' || Boolean(initialQuestion)}
                busy={starting}
                variant="compose"
                placeholder="예) 거실 벽을 철거해도 될까요?"
                examples={EXAMPLE_QUESTIONS}
              />
            )}
            {startError ? (
              <Alert color="danger" icon={<IconAlertTriangle aria-hidden />} mt="sm">
                {startError}
              </Alert>
            ) : null}
            {starting ? (
              <Text role="status" size="sm" ta="center" c="dimmed" mt="xs">
                대화를 준비하고 있어요.
              </Text>
            ) : null}
          </Box>
        </section>
      </Box>
    </Box>
  );
}

export function SessionChat({
  sessionId,
  initialSession,
  initialQuestion
}: {
  sessionId?: string;
  initialSession?: SessionResponse;
  initialQuestion?: string;
}) {
  const [activeId, setActiveId] = useState<string | null>(sessionId ?? null);
  const [pendingFirstMessage, setPendingFirstMessage] = useState<FirstMessage | null>(null);
  const [starting, setStarting] = useState(false);
  const startingRef = useRef(false);
  const [startError, setStartError] = useState<string | null>(null);

  // /sessions/* 진입 시 도면 추론 엔드포인트를 미리 깨운다(콜드스타트 ~26초 체감 제거).
  // 세션이 활성인 동안(대화 화면 + 탭이 보이는 동안)은 10분 간격으로 재핑해 scale-to-
  // zero(15분)로 잠들지 않게 유지한다 — 깨어 있는 시간이 곧 GPU 과금 시간이라 숨김
  // 탭에서는 보내지 않고, 세션을 떠나면(언마운트) 중단해 15분 뒤 자연히 잠들게 한다.
  // best-effort + 백엔드 스로틀. HF 토큰은 백엔드만 가진다(브라우저 비노출).
  useEffect(() => {
    const ping = () => {
      if (document.visibilityState !== 'hidden') void warmupSegmentation();
    };
    ping(); // 진입/세션 시작 시 1회
    if (activeId == null) return undefined; // compose 화면: 진입 핑만, keep-alive 없음
    const intervalId = window.setInterval(ping, WARMUP_KEEPALIVE_INTERVAL_MS);
    // 백그라운드에 있다가 돌아오면 다음 interval 을 기다리지 않고 즉시 재핑 — 자리를
    // 비운 사이 잠들었어도 도면을 만지기 시작할 때는 이미 웨이크가 진행 중이도록.
    document.addEventListener('visibilitychange', ping);
    return () => {
      window.clearInterval(intervalId);
      document.removeEventListener('visibilitychange', ping);
    };
  }, [activeId]);

  // 첫 전송: 익명 세션 보장 → 세션 생성 → URL 교체(리마운트 없음) → 대화 전환.
  const handleFirstSend = useCallback(
    async (text: string, entry: Entry = 'typed', choice?: WorkAddressChoice, draft?: string) => {
      if (startingRef.current) return;
      startingRef.current = true;
      setStarting(true);
      setStartError(null);
      try {
        // 퍼널: 사전검토 세션 시작(예시/직접입력/주소 선택). createSession 직전에 발화.
        trackPrecheckSessionStart(entry);
        await ensureAnonymousSession();
        const session = await createSession();
        // Next 라우터 네비게이션을 트리거하지 않고 URL 만 교체한다(부드러운 전환 유지).
        if (typeof window !== 'undefined') {
          window.history.replaceState(null, '', `/sessions/${session.id}`);
        }
        setPendingFirstMessage({ text, choice, draft });
        setActiveId(session.id);
      } catch {
        setStartError('일시적으로 대화를 시작하지 못했어요. 잠시 후 다시 보내 주세요.');
        startingRef.current = false;
        setStarting(false);
      }
    },
    []
  );

  if (!AGENT_ENABLED) {
    return (
      <Box className="chat-shell">
        <Box className="chat-compose">
          <Stack className="chat-column" gap="sm" align="center">
            <Text fw={600} ta="center">
              AI 도우미는 현재 준비 중이에요.
            </Text>
            <Text c="dimmed" size="sm" ta="center" maw={420} style={{ wordBreak: 'keep-all' }}>
              곧 대화형 사전검토를 만나보실 수 있어요. 조금만 기다려 주세요.
            </Text>
          </Stack>
        </Box>
      </Box>
    );
  }

  return (
    <Box
      className="chat-root"
      onFocusCapture={(event) => {
        // 푸터를 거쳐 Tab으로 돌아오면 브라우저가 대화 상단을 고정 바 뒤에 둔다.
        // 페이지 위치만 복원하고 대화 안의 스크롤과 포털·확대 도면은 그대로 둔다.
        const target = event.target;
        if (window.scrollY > 0 && event.currentTarget.contains(target) &&
            target.matches(':focus-visible') && !target.closest('[data-full-plan]')) {
          restoreChatViewport();
        }
      }}
      data-mode={activeId == null ? 'compose' : 'conversation'}
    >
      {activeId == null ? (
        <Compose
          initialQuestion={initialQuestion}
          onFirstSend={handleFirstSend}
          starting={starting}
          startError={startError}
        />
      ) : (
        <Conversation
          key={activeId}
          sessionId={activeId}
          initialSession={initialSession}
          pendingFirstMessage={pendingFirstMessage}
          onConsumePending={() => setPendingFirstMessage(null)}
        />
      )}
    </Box>
  );
}
