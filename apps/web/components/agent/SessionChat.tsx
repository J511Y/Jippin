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
import {
  IconAlertTriangle,
  IconArrowDown,
  IconArrowRight,
  IconCheck,
  IconChevronRight,
  IconExternalLink,
  IconReportAnalytics
} from '@tabler/icons-react';
import Link from 'next/link';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';

import { ChatActionsProvider } from '@/components/agent/chat-actions';
import { trackPrecheckSessionStart } from '@/lib/analytics/sessions-funnel';
import { ensureAnonymousSession } from '@/lib/leads/ensure-anonymous-session';
import { useAgentStream } from '@/lib/agent/useAgentStream';
import { createSession, getSession, warmupSegmentation } from '@/lib/sessions/api';
import type { WorkAddressChoice } from '@/lib/sessions/work-floorplans';
import { USAGE_GUIDE_URLS } from '@/lib/site';

import { MessageComposer } from './MessageComposer';
import { MessageThread } from './MessageThread';
import { PlanAddressLookup } from './PlanAddressLookup';
import { PlanPanel } from './PlanPanel';

const AGENT_ENABLED = process.env.NEXT_PUBLIC_AGENT_ENABLED === 'true';

type FirstMessage = { text: string; choice?: WorkAddressChoice };
type Entry = 'example' | 'typed' | 'address';

const EXAMPLE_QUESTIONS = [
  '발코니를 확장하고 싶어요',
  '거실 벽을 허물고 싶어요',
  '도면이 없어요. 어떻게 시작하나요?'
];

// 서버에 저장된 주소와 도면을 기준으로 현재 위치를 표시한다.
const STEPS = ['주소 확인', '도면 선택', '사전검토'];

function SessionSteps({ hasAddress, hasFloorplan }: { hasAddress: boolean; hasFloorplan: boolean }) {
  const current = !hasAddress ? 0 : !hasFloorplan ? 1 : 2;
  return (
    <Box className="chat-column">
      <ol className="chat-steps" aria-label="사전검토 순서">
        {STEPS.map((label, i) => {
          const complete = (i === 0 && hasAddress) || (i === 1 && hasFloorplan);
          return (
            <li key={label} aria-current={i === current ? 'step' : undefined}>
              {i > 0 ? <IconChevronRight size={14} aria-hidden /> : null}
              <span className="chat-steps__number" data-complete={complete}>
                {complete ? <IconCheck size={15} aria-label="완료" /> : i + 1}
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

/** 활성 세션의 대화 레이아웃 — useAgentStream 을 소비한다. key={sessionId} 로 마운트. */
function Conversation({
  sessionId,
  pendingFirstMessage,
  onConsumePending
}: {
  sessionId: string;
  pendingFirstMessage?: FirstMessage | null;
  onConsumePending?: () => void;
}) {
  const { messages, streamingText, activity, plan, status, error, send, historyState } =
    useAgentStream(sessionId);
  const [hasAddress, setHasAddress] = useState<boolean>();
  const [hasConsultation, setHasConsultation] = useState(false);
  // undefined = 아직 조회 전/조회 실패(모름). 카드는 이때 payload.rule_backed 로 폴백한다 —
  // false 를 성급히 브로드캐스트하면 일시적 메타 조회 실패가 리포트 진입점을 전부 지운다.
  const [hasReport, setHasReport] = useState<boolean | undefined>(undefined);
  const [floorplanReplaced, setFloorplanReplaced] = useState<boolean | undefined>(undefined);
  // 선택 도면 asset — 컨텍스트로 카드들에 브로드캐스트한다(#floorplan-cards-broadcast).
  // undefined = 아직 조회 전(카드가 자체 조회로 폴백).
  const [selectedFloorplanAssetId, setSelectedFloorplanAssetId] = useState<
    string | null | undefined
  >(undefined);

  const busy = status === 'streaming';
  const hasPlan = plan.length > 0;

  // 스크롤이 최하단이 아닐 때만 "맨 아래로" 플로팅 버튼을 노출한다(모바일/PC 공통).
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const columnRef = useRef<HTMLDivElement | null>(null);
  const following = useRef(true);
  const lastId = useRef<string | undefined>(undefined);
  const [atBottom, setAtBottom] = useState(true);
  const recomputeAtBottom = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    // 임계값 80px — 거의 바닥이면 버튼을 숨겨 깜빡임을 막는다.
    following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    setAtBottom(following.current);
  }, []);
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
  const followThread = useCallback(() => {
    const el = scrollRef.current;
    if (el && following.current) el.scrollTop = el.scrollHeight;
    recomputeAtBottom();
  }, [recomputeAtBottom]);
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
  const applySessionRow = useCallback(
    (seq: number, row: Awaited<ReturnType<typeof getSession>>) => {
      if (seq !== sessionFetchSeq.current) return; // 더 새 조회가 이미 시작됨 — 폐기.
      setHasAddress(Boolean(row.address_id));
      setHasReport(row.has_report);
      setHasConsultation(row.status === 'handoff');
      setFloorplanReplaced(row.floorplan_replaced === true);
      setSelectedFloorplanAssetId(row.selected_floorplan_asset_id ?? null);
    },
    []
  );

  const refreshSession = useCallback(async () => {
    const seq = ++sessionFetchSeq.current;
    try {
      const row = await getSession(sessionId);
      applySessionRow(seq, row);
    } catch {
      /* 조용히 무시 — 헤더 링크·카드 브로드캐스트만 영향 */
    }
  }, [sessionId, applySessionRow]);

  // 런이 끝날 때마다 세션 메타를 다시 읽는다(#refresh-on-settle) — 리포트 링크와 선택
  // 도면 브로드캐스트가, 이 탭이 재부착으로 기다린 런(useAgentStream #reattach-active-run)
  // 의 결과까지 반영하도록. 카드가 부르는 refreshSession 과 겹쳐도 시퀀스 가드가 정리한다.
  const wasBusy = useRef(false);
  useEffect(() => {
    if (wasBusy.current && !busy) void refreshSession();
    wasBusy.current = busy;
  }, [busy, refreshSession]);

  // has_report·선택 도면을 조용히 조회한다(리포트 링크 + 카드 브로드캐스트용). setState
  // 는 await 이후라 cascading render 가 아니다 — effect 안에서 inline 으로 처리해 lint
  // 규약도 만족한다.
  useEffect(() => {
    let ignore = false;
    const seq = ++sessionFetchSeq.current;
    void (async () => {
      try {
        const row = await getSession(sessionId);
        if (ignore) return;
        applySessionRow(seq, row);
      } catch {
        /* 조용히 무시 — 헤더 링크·카드 브로드캐스트만 영향 */
      }
    })();
    return () => {
      ignore = true;
    };
  }, [sessionId, applySessionRow]);

  return (
    <ChatActionsProvider
      value={{
        sessionId,
        sendMessage: send,
        busy,
        refreshSession,
        selectedFloorplanAssetId,
        hasReport,
        hasConsultation,
        floorplanReplaced
      }}
    >
      <Box className="chat-shell">
        <Box className="chat-main">
          {hasReport === true ? (
            // 리포트 준비 배너 — 판정이 영속되는 순간 사용자가 알아채야 하는 1순위 신호
            // (2026-09 감사: 우상단 14px 텍스트 링크는 아무도 못 봤다). role=status 로
            // 보조기기에도 즉시 알리고, 결과 카드 안의 '리포트 보기' 버튼과 짝을 이룬다.
            <Box className="chat-report-banner" role="status" aria-live="polite">
              <span className="chat-report-banner__icon" aria-hidden>
                <IconReportAnalytics size={18} />
              </span>
              <Box className="chat-report-banner__text">
                <Text size="sm" fw={600} c="var(--jippin-brand-ink)">
                  사전검토 리포트가 준비됐어요
                </Text>
                <Text size="xs" c="dimmed" className="chat-report-banner__sub">
                  {/* 판정별로 섹션이 달라(DENY 는 견적 없음) 중립 문구로 둔다. */}
                  판정과 근거를 한 화면에서 보고 PDF 로 받을 수 있어요.
                </Text>
              </Box>
              {/* 내부 내비게이션은 next/link — 클라이언트 컴포넌트라 RSC 제약 없음. */}
              <Button
                component={Link}
                href={`/sessions/${sessionId}/report`}
                color="jippin"
                size="sm"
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
              {/* 진행 계획은 모바일에서만 접이식으로 노출한다. PC에서는 채팅 폭을
                  온전히 사용하도록 부모와 PlanPanel 양쪽에서 숨긴다. */}
              {hasPlan && busy ? (
                <Box className="plan-mobile-bar">
                  <PlanPanel plan={plan} />
                </Box>
              ) : null}

              <MessageThread
                messages={messages}
                streamingText={streamingText}
                activity={activity}
                streaming={busy}
                error={error}
              />
            </Box>
          </Box>

          <Box className="chat-dock">
            {!atBottom ? (
              <ActionIcon
                className="chat-scroll-btn"
                onClick={scrollToBottom}
                radius="xl"
                size={44}
                variant="default"
                aria-label="맨 아래로 이동"
              >
                <IconArrowDown size={18} />
              </ActionIcon>
            ) : null}
            <Box className="chat-column">
              <MessageComposer
                onSend={send}
                busy={busy}
                variant="dock"
                recoverText={error && last?.role === 'user' ? last.content : undefined}
                placeholder={
                  busy
                    ? '다음 질문을 미리 적어 두세요'
                    : hasAddress === false
                      ? '주소나 아파트 이름을 입력하세요'
                      : '답변이나 궁금한 점을 적어 주세요'
                }
              />
              <Text size="xs" c="dimmed" ta="center" mt={6}>
                집핀은 참고용 정보를 제공해요. 실제 시공 전 전문가 확인이 필요합니다.
              </Text>
            </Box>
          </Box>
        </Box>
      </Box>
    </ChatActionsProvider>
  );
}

/** 비활성(compose) 단계 — 중앙 인사말 + 큰 입력창 + 예시 칩. */
function Compose({
  onFirstSend,
  starting,
  startError
}: {
  onFirstSend: (text: string, entry: Entry, choice?: WorkAddressChoice) => void | Promise<void>;
  starting: boolean;
  startError: string | null;
}) {
  // 검색 중에는 키워드만 주소 서비스로 보낸다. 선택하기 전에는 대화를 만들지 않는다.
  const [mode, setMode] = useState<'initial' | 'address' | 'back'>('initial');
  const searching = mode === 'address';
  return (
    <Box className="chat-shell">
      <Box className="chat-compose">
        <Stack className="chat-column" gap="xl" align="center">
          <Stack gap="xs" align="center">
            {/* 이용가이드 진입 — 예전 브랜드 마크(로고 원형) 자리를 대신한다(2026-09-17
                운영자 지시). PDF 를 새 탭으로 열어 compose 상태를 잃지 않게 한다.
                radius="xl"(pill) 은 같은 지시의 명시 요구 — 기본 radius 규칙의 예외.
                2026-10-14 운영자 지시로 outline(2차 위계)으로 전환. */}
            <Button
              component="a"
              href={USAGE_GUIDE_URLS.precheck}
              target="_blank"
              rel="noopener noreferrer"
              variant="outline"
              color="jippin"
              radius="xl"
              mih={44}
              rightSection={<IconExternalLink size={16} />}
              mb={4}
            >
              사용 가이드
            </Button>
            {/* 원-퀘스천 헤딩 — display 토큰(판정·대화형 헤딩 전용 단계)만 쓴다. */}
            <Text
              component="h1"
              fz="var(--jippin-fz-display)"
              fw={700}
              ta="center"
              style={{ wordBreak: 'keep-all' }}
            >
              {searching ? '어느 아파트인가요?' : '어떤 공사를 생각하고 계세요?'}
            </Text>
            <Text c="dimmed" ta="center" style={{ wordBreak: 'keep-all' }}>
              {searching ? (
                <>동·호수는 입력하지 않아도 돼요.<br />주소를 고르면 새 대화에서 평면도를 찾아봐요.</>
              ) : (
                <>주소와 도면을 확인한 뒤 공사 가능성을 살펴봐요.<br />도면이 없어도 질문부터 시작할 수 있어요.</>
              )}
            </Text>
          </Stack>

          <Box style={{ width: '100%' }}>
            {searching ? (
              <Stack gap="sm">
                <PlanAddressLookup
                  disabled={starting}
                  onPick={(text, choice) => onFirstSend(text, 'address', choice)}
                  firstScreen
                />
                <Button variant="subtle" mih={44} disabled={starting} onClick={() => setMode('back')}>
                  질문으로 돌아가기
                </Button>
              </Stack>
            ) : (
              <MessageComposer
                onSend={(text) => onFirstSend(text, 'typed')}
                onExample={(text) => onFirstSend(text, 'example')}
                onFindAddress={() => setMode('address')}
                focusOnMount={mode === 'back'}
                busy={starting}
                variant="compose"
                placeholder="예) 거실 벽을 허물고 싶어요"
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
        </Stack>
      </Box>
    </Box>
  );
}

export function SessionChat({ sessionId }: { sessionId?: string }) {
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
    async (text: string, entry: Entry = 'typed', choice?: WorkAddressChoice) => {
      if (startingRef.current) return;
      startingRef.current = true;
      setStarting(true);
      setStartError(null);
      try {
        // 퍼널: 사전검토 세션 시작(예시칩/직접입력/주소 선택). createSession 직전에 발화.
        trackPrecheckSessionStart(entry);
        await ensureAnonymousSession();
        const session = await createSession();
        // Next 라우터 네비게이션을 트리거하지 않고 URL 만 교체한다(부드러운 전환 유지).
        if (typeof window !== 'undefined') {
          window.history.replaceState(null, '', `/sessions/${session.id}`);
        }
        setPendingFirstMessage({ text, choice });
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
      data-mode={activeId == null ? 'compose' : 'conversation'}
    >
      {activeId == null ? (
        <Compose onFirstSend={handleFirstSend} starting={starting} startError={startError} />
      ) : (
        <Conversation
          key={activeId}
          sessionId={activeId}
          pendingFirstMessage={pendingFirstMessage}
          onConsumePending={() => setPendingFirstMessage(null)}
        />
      )}
    </Box>
  );
}
