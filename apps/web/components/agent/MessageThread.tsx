'use client';

/**
 * 채팅 메시지 스레드 (CMP-DIRECT 채팅 UX 재설계).
 *
 * 한 어시스턴트 턴 = **하나의 아바타** 아래 [도구 활동 → 본문] 순서로 렌더한다(도구가
 * 본문보다 먼저 실행되므로 활동이 위). 활동은 그 턴의 메시지에 귀속되어(라이브는
 * useAgentStream 이 message 커밋 시, 새로고침 뒤에는 대화 이력 API 가 붙인다) 완료 후에도
 * 접힌 한 줄로 본문 위에 남는다. 진행 중 턴(스트리밍)도 같은
 * 한-아바타 블록으로 임시 활동 + 스트리밍 텍스트/타이핑을 보여 준다.
 */

import { Alert, Box, Button, Group, Stack, Text } from '@mantine/core';
import { IconAlertTriangle, IconCheck } from '@tabler/icons-react';
import { useEffect, useId, useMemo, useState } from 'react';

import {
  A2uiSurface,
  type ChatActivityStep,
  type ChatMessage
} from '@/components/a2ui';
import { AttachedWorkPlan } from '@/components/a2ui/cards/AttachedWorkPlan';
import { FloorplanOverlayCard } from '@/components/a2ui/cards/FloorplanOverlayCard';
import { FloorplanRequestCard } from '@/components/a2ui/cards/FloorplanRequestCard';
import { a2uiRootType, hasOverlay, latestPlanRequest, presentThreadCards, requestRevision, type ThreadCard } from '@/components/a2ui/presentation';
import { overlayKey, savedWorkOverlay } from '@/components/a2ui/work-overlay';
import { ConsultationForms } from '@/components/leads/ConsultationForms';
import { readReviewMessage } from '@/lib/agent/review-message';
import { maskStreamingJson } from '@/lib/agent/streaming-text';
import type { PlanTodo, ToolActivityStep } from '@/lib/agent/useAgentStream';

import { ActivitySteps, canRetryAnalysis, showTodo } from './ActivitySteps';
import { ChatMarkdown } from './ChatMarkdown';
import { unitOf } from './ConversationContext';
import { UnitDetails } from './UnitDetails';
import { CurrentAssistantTurn, PastTurn, PlanUnitDraft, hasNoPlanTargets, isSessionSnapshot, useChatActions } from './chat-actions';

/** 본문만 이동한다. 문서까지 스크롤하면 상단 고정 바 아래에 첫 줄이 숨는다. */
function revealInChat(target: HTMLElement) {
  const scroll = target.closest<HTMLElement>('.chat-scroll');
  if (!scroll) return;
  const inset = parseFloat(getComputedStyle(scroll).scrollPaddingTop) || 0;
  scroll.scrollTop += target.getBoundingClientRect().top - scroll.getBoundingClientRect().top - inset;
}

function focusCard(id: string) {
  const target = document.getElementById(id);
  if (!target) return;
  target.focus({ preventScroll: true });
  revealInChat(target);
}

function PreparingReply({ following = false }: { following?: boolean }) {
  return (
    <div className="chat-preparing" role="status">
      <span className="chat-spinner" aria-hidden /> {following ? '이어서 확인하고 있어요' : '질문을 읽고 있어요'}
    </div>
  );
}

/**
 * 이미 화면에 있던 것은 다시 등장시키지 않는다.
 * streamed: 글을 스트리밍하다 확정된 답변 · worked: 작업 단계만 보이다 확정된 답변(글과 카드는 새로 뜬다)
 * · restored: 이전 대화를 불러온 것(전부 그대로 둔다).
 */
type Settled = 'streamed' | 'worked' | 'restored';

/** 스트리밍 중에는 닫히지 않은 굵게 표시(**)가 글자 그대로 보인다. 짝이 맞을 때까지 가린다. */
function hideOpenBold(text: string) {
  const marks = text.split('**').length - 1;
  if (marks % 2 === 0) return text;
  const open = text.lastIndexOf('**');
  return text.slice(0, open) + text.slice(open + 2);
}

/**
 * 어시스턴트 한 턴 — [활동 → 본문(마크다운 + A2UI) / 타이핑]. 아바타는 두지 않는다.
 * 확정 메시지와 진행 중 스트리밍 모두 이 컴포넌트로 렌더한다.
 */
function AssistantTurn({
  activity,
  plan,
  streaming = false,
  content,
  cards = [],
  current = false,
  planAnchor,
  resumed = false,
  typing,
  following = false,
  settled,
  bubbleKey
}: {
  activity?: ChatActivityStep[];
  plan?: PlanTodo[];
  streaming?: boolean;
  content?: string;
  cards?: ThreadCard[];
  current?: boolean;
  planAnchor?: string;
  resumed?: boolean;
  typing?: boolean;
  /** 답변을 하나 마친 뒤 이어지는 작업을 기다리는 중. */
  following?: boolean;
  settled?: Settled;
  bubbleKey: string;
}) {
  // 방금 화면에 띄운 검색은 글로만 질문하는 동안 그대로 둔다. 과거 이력으로
  // 처음 마운트한 카드는 사용자가 이어가기를 누르기 전까지 자동으로 조회하지 않는다.
  const [openedHere] = useState(current);
  const allowLookup = current || (Boolean(planAnchor) && (openedHere || resumed));
  const hasActivity = !!activity?.length || (streaming && plan?.some(showTodo));
  const hasContent = content != null && content.length > 0;
  const hasDynamics = cards.length > 0;
  if (!hasActivity && !hasContent && !hasDynamics && !typing) return null;
  return (
    <div className="chat-assistant" data-settled={settled} data-streaming={(streaming && hasContent) || undefined}>
      <Stack gap="xs">
        {hasActivity && <ActivitySteps steps={activity ?? []} plan={plan} streaming={streaming} current={current} />}
        {/* 마크다운은 버블 크롬 없이 본문에 직접 렌더한다(영역 확보·카드 UI 축소). */}
        {hasContent ? content === PLAN_REQUESTED ? (
          // 조회 결과가 같은 턴의 카드에 뜨면 이 줄은 거둔다(globals.css .chat-plan-pending) —
          // 결과 위에 '요청했어요'가 남으면 아직 찾는 중으로 읽힌다.
          <div className="chat-plan-pending"><ChatMarkdown content={content} /></div>
        ) : <ChatMarkdown content={content!} /> : null}
        {/* A2UI 카드(오버레이 등)는 본문 유무와 무관하게 렌더한다 — UI-only 메시지(빈 본문 +
            카드)가 새로고침 시 사라지던 문제 해소(#ui-only-render). */}
        {hasDynamics ? (
          <CurrentAssistantTurn.Provider value={allowLookup}>
            <Stack
              gap="lg"
              className="chat-tools"
              data-current-tools={current || undefined}
              id={planAnchor}
              tabIndex={planAnchor ? -1 : undefined}
            >
              {cards.map(({ component, consultation }, index) => {
                const key = `${bubbleKey}-dyn-${index}`;
                if (!consultation) return (
                  <PastTurn.Provider key={key} value={!current}>
                    <A2uiSurface component={component} />
                  </PastTurn.Provider>
                );
                const { id, duplicate } = consultation;
                return duplicate ? (
                  <Button
                    key={key}
                    variant="light"
                    size="md"
                    mih={48}
                    style={{ alignSelf: 'flex-start' }}
                    aria-controls={id}
                    onClick={() => focusCard(id)}
                  >
                    기존 상담 신청서 보기
                  </Button>
                ) : (
                  <div key={key} id={id} tabIndex={-1}>
                    <A2uiSurface component={component} />
                  </div>
                );
              })}
            </Stack>
          </CurrentAssistantTurn.Provider>
        ) : null}
        {!hasContent && !hasDynamics && !hasActivity && typing && <PreparingReply following={following} />}
      </Stack>
    </div>
  );
}

function UserBubble({ message, settled }: { message: ChatMessage; settled?: Settled }) {
  // 확인 질문의 답은 '공사 실내 벽만 철거'처럼 항목과 답이 붙어 전송된다(서버가 그 글을
  // 대조한다). 말풍선에서는 항목과 답을 나눠 읽기 좋게 보여 준다.
  const review = readReviewMessage(message.content);
  return (
    <Box className="chat-user-text" data-settled={settled}>
      {review ? (
        <>
          <dl className="chat-user-answers">
            {review.answers.map(({ label, value }) => (
              <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
            ))}
          </dl>
          {review.closing}
        </>
      ) : message.content}
    </Box>
  );
}

function retiredInput(message?: ChatMessage) {
  return message?.role === 'user' && message.replyRetired === true;
}

const lineReply = /^(0?[1-9]|[1-9]\d)\s*(?:호\s*)?라인(?:인데요?|이에요|이요|입니다|이야|요)?[.!]?$/;
const findPlan = /^(?:준공\s*)?(?:도면|평면도)(?:을|를)?\s*(?:좀\s*)?찾아\s*(?:줘요?|주세요)[.!]?$/;

function inputPosition(messages: ChatMessage[], index: number) {
  // Follow an address/unit instruction, but leave the control with the last
  // relevant answer during unrelated questions or an in-flight turn.
  let position = index;
  for (let i = index + 1; i < messages.length; i++) {
    const message = messages[i];
    if (message?.role !== 'assistant') continue;
    const prompt = message.content.replace(/[*_\n]/g, '');
    const prev = messages[i - 1];
    const answer = prev?.role === 'user' && !prev.replyRetired ? prev.content.trim() : '';
    if (/아래.{0,24}(?:카드|주소|입력)|주소.{0,20}(?:선택|골라)|(?:동과 호수|호수나 라인|몇 동).{0,18}(?:알려|입력)/.test(prompt)
      || lineReply.test(answer) || findPlan.test(answer)) {
      position = i;
    }
  }
  return position;
}

/** Only borrow a building and line from the resident's own words before
 * their first pick of the same apartment. Never infer or submit a unit. */
function unitDraft(messages: ChatMessage[], index: number, street?: string | null, name?: string | null) {
  const pick = messages[index - 1];
  if (!name || !street || pick?.role !== 'user' || pick.replyRetired ||
      pick.content !== '우리 집 주소예요. ' + street + ' (' + name + ')') return {};
  const compact = (value: string) => value.replace(/아파트|[^\p{L}\p{N}]/gu, '').toUpperCase();
  const target = compact(name);
  if (target.length < 2) return {};
  let line: string | undefined;
  for (const turn of messages.slice(Math.max(0, index - 10), index - 1).reverse()) {
    if (turn.role !== 'user') continue;
    const answer = turn.content.trim();
    if (turn.replyRetired || /주소예요|진행할게요|다른|(?:이웃|옆|윗|아랫)\s*집|예시|예를|가령|아니|말고|[?？]/.test(answer)) break;
    if (findPlan.test(answer)) continue;
    const found = lineReply.exec(answer);
    if (found && !line) {
      line = found[1]?.padStart(2, '0');
      continue;
    }
    const home = /^(.{2,70}?)\s+([0-9]{1,5}|[A-Za-z])\s*동(?:인데요?|이에요|이예요|예요|이요|입니다|이야|임|요)?[.!]?$/.exec(answer);
    if (!home?.[1] || !home[2] || /\d\s*동/.test(home[1]) ||
        !home[1].split(/\s+/).some((_, i, parts) => compact(parts.slice(i).join('')) === target)) break;
    return { dong: home[2], line };
  }
  return {};
}

/** 답변이 제외된 연속 입력만 접는다. 전송 중인 질문과 새 답변은 원래 순서를 유지한다. */
function PreviousInputs({ messages, start }: { messages: ChatMessage[]; start: number }) {
  if (retiredInput(messages[start - 1])) return null;
  let end = start + 1;
  while (retiredInput(messages[end])) end++;
  return (
    <details className="chat-previous-inputs" onToggle={(event) => {
      if (event.currentTarget.open) revealInChat(event.currentTarget);
    }}>
      <summary>이전 도면 관련 입력 {end - start}건</summary>
      <ol>
        {messages.slice(start, end).map((message) => <li key={message.id}>{message.content}</li>)}
      </ol>
    </details>
  );
}

/** 호수를 보완해 검색 카드의 주소가 만료돼도 서버가 유지한 첨부는 따로 열 수 있다. */
function CurrentWorkPlan({ cards, restoredWorkId, lastActivity, announcing }: {
  /** 대장 조회를 알린 턴. 이때는 대장 패널이 주소 수정을 맡는다. */
  announcing: boolean;
  cards: ThreadCard[][];
  restoredWorkId?: string | null;
  lastActivity?: ChatActivityStep[];
}) {
  const actions = useChatActions();
  const session = actions?.session;
  const [editingRevision, editHome] = useState<string | null>(null);
  const asset = session?.selected_floorplan_asset_id;
  const revision = session?.work_detail_revision;
  const saved = useMemo(() => savedWorkOverlay(session), [session]);
  const key = useMemo(() => saved && overlayKey(saved), [saved]);
  if (!actions || actions.simulateUploads || !asset || !revision || session?.work_attached !== true ||
      session.work_can_search !== true || !isSessionSnapshot(session, actions.sessionId) ||
      asset !== actions.selectedFloorplanAssetId) return null;

  const viewer = !cards.some((turn) => turn.some((card) => requestRevision(card) === revision));
  const canContinue = session.has_report === false && !actions.hasConsultation &&
    !session.review_form && session.completion_decision !== 'HOLD_OR_HANDOFF' &&
    session.register_state?.status !== 'failed' && session.register_state?.status !== 'needs_input' &&
    !cards.at(-1)?.some((card) => card.consultation);
  const help = canContinue && hasNoPlanTargets(session);
  // 첨부와 분석 요청 사이에 창이 닫혔을 때만 재개한다. 이번 탭에서 방금 첨부한
  // 도면의 전송과 오류 복구는 검색 카드가 담당한다.
  const schema = session.judgment_schema;
  const resume = canContinue && !actions.busy && asset === restoredWorkId &&
    !canRetryAnalysis(lastActivity ?? [], actions) &&
    session.status === 'floorplan_selected' && schema && typeof schema === 'object' &&
    !Array.isArray(schema) && !('wall_objects' in schema) &&
    !('window_objects' in schema) && !schema.selected_walls && !schema.selected_windows;
  // 분석은 저장됐지만 연결이 끊겨 선택 카드가 남지 않은 경우만 복원한다.
  // 이미 제출한 위치가 있거나 최신 카드가 있으면 한 번 더 묻지 않는다.
  const recover = canContinue && !actions.busy && asset === restoredWorkId &&
    ![schema?.selected_walls, schema?.selected_windows].some((ids) => Array.isArray(ids) && ids.length) &&
    saved && key && !hasOverlay(cards, key);
  const address = session.address;
  const place = address?.apartment_name || address?.road_address || address?.jibun_address;
  // 라인으로만 찾은 경우에도 대장 패널이 오기 전에 호수를 보완할 수 있다. 대장 확인이 끝나
  // 패널이 접힌 뒤에도(확인 질문이 오기 전) 주소를 고칠 길을 여기에 남긴다.
  const register = session.register_state;
  const change = canContinue && session.work_enabled && session.status !== 'handoff' && !!place &&
    (!register || (register.status === 'completed' && register.verified && !session.review_form && !announcing));
  const edit = change && editingRevision === revision + ':' + asset;
  if (!change && !viewer && !help && !resume && !recover) return null;
  return (
    <Stack className="chat-plan-actions" gap="sm">
      {(change || viewer) && (
        <div>
          {change && (
            <div className="chat-complete">
              <span><IconCheck size={17} aria-hidden />{place} {unitOf(address)}</span>
              <button type="button" className="chat-inline-link" aria-expanded={edit}
                aria-label={edit ? '주소 변경 취소' : '주소 바꾸기'} disabled={actions.busy}
                onClick={() => editHome(edit ? null : revision + ':' + asset)}>
                {edit ? '취소' : '바꾸기'}
              </button>
            </div>
          )}
          {viewer && (
            <div className="chat-complete">
              <span><IconCheck size={17} aria-hidden />준공도면 1장</span>
              <AttachedWorkPlan key={session.id + ':' + asset} sessionId={session.id} assetId={asset} />
            </div>
          )}
        </div>
      )}
      {edit && (
        <Stack className="chat-review" gap="sm" ms={0} mt={0}>
          <Text fw={600}>건축물대장을 확인할 세대가 어디인가요?</Text>
          <UnitDetails register revision={revision} disabled={actions.busy} onUnchanged={() => editHome(null)} />
        </Stack>
      )}
      {!edit && (help || resume) && (
        <Group gap="sm">
          {resume && (
            <Button size="md" mih={48}
              onClick={() => void actions.sendMessage('도면을 첨부했어요. 분석해 주세요.')}>
              첨부된 도면 분석하기
            </Button>
          )}
          {help && (
            <Button variant="outline" size="md" mih={48} disabled={actions.busy}
              onClick={() => void actions.sendMessage('전문가 확인을 받고 싶어요.')}>
              전문가에게 물어보기
            </Button>
          )}
        </Group>
      )}
      {recover && saved && (
        <div className="chat-tools">
          <FloorplanOverlayCard key={key} payload={saved} fromSaved />
        </div>
      )}
    </Stack>
  );
}

// 발급은 대화가 끝난 뒤에도 진행된다. 현재 상태는 ReviewPanel에서만 갱신하고
// 지난 요청에는 다른 주소의 결과를 연결하지 않는다. 추가 안내와 카드는 그대로 둔다.
const PLAN_REQUESTED = '입력한 동·라인으로 준공도면 조회를 요청했어요.';

function assistantText(message: ChatMessage, current: boolean, registerVisible: boolean) {
  if (message.role === 'assistant' && message.content.trim() === '준공도면이 나오면 방 배치와 좌우 방향을 확인해 주세요.') {
    return PLAN_REQUESTED;
  }
  if (message.role !== 'assistant' || message.content.trim() !== '건축물대장을 조회하고 있어요.') {
    return message.content;
  }
  return current && registerVisible ? undefined : '건축물대장 조회를 요청했어요.';
}

type Props = {
  messages: ChatMessage[];
  awaitingSession?: boolean;
  blockReview?: boolean;
  restoredWorkId?: string | null;
  streamingText: string;
  /** 진행 중 턴의 임시 활동(아직 메시지에 귀속되기 전). */
  activity: ToolActivityStep[];
  plan?: PlanTodo[];
  streaming: boolean;
  error: string | null;
};

export function MessageThread({
  messages, awaitingSession, blockReview = false, restoredWorkId, streamingText, activity, streaming, error, plan: todos
}: Props) {
  // 스트리밍 프리뷰는 JSON 덤프(내부 LLM 누수/모델 오동작)를 가린 표시용 텍스트를 쓴다 —
  // 카드는 완료 message 의 ui_components 채널로만 렌더한다(#raw-json-mask).
  const displayText = hideOpenBold(maskStreamingJson(streamingText));
  const prefix = useId();
  // 대화 본문은 바로 보여 주되, 이전 도면·결과 카드는 세션을 한 번 확인한 뒤에만 복원한다.
  const cards = awaitingSession ? [] : presentThreadCards(messages, prefix);
  const actions = useChatActions();
  const registerVisible = !!actions?.session?.register_state && !actions.session.has_report;
  const [resumedId, setResumedId] = useState<string>();
  const planIndex = actions?.selectedFloorplanAssetId === null && !actions.simulateUploads
    ? latestPlanRequest(cards)
    : -1;
  const plan = messages[planIndex];
  const input = cards[planIndex]?.[0];
  const step = input && requestRevision(input);
  const moveInput = step === 'needs_address' || step?.startsWith('unit:');
  const position = moveInput ? inputPosition(messages, planIndex) : planIndex;
  const currentHome = actions?.session?.address;
  const anchor = prefix + '-plan';
  const recovery = !awaitingSession && actions?.session?.floorplan_needs_refresh && !plan && !streaming;
  const revision = actions?.session?.work_detail_revision;
  // 진행 중(스트리밍) 턴을 보여 줄지: 임시 활동이 있거나 스트리밍 텍스트가 있거나,
  // 아직 둘 다 없지만 응답 대기 중일 때. 메시지가 커밋되면 활동은 메시지로 귀속되고
  // 임시 활동/스트리밍 텍스트가 비워져 이 블록은 사라진다(아바타 중복 방지).
  const lastMessage = messages.at(-1);
  const idle = streaming && !displayText && activity.length === 0;
  // 스트리밍 턴은 확정되면 메시지로 다시 마운트된다. 그 답변은 이미 화면에 있던 것이라
  // 등장 애니메이션을 다시 걸면 깜빡인다 — 무엇이 보이던 답변인지 메시지별로 적어 둔다.
  const shown: Settled | undefined = displayText ? 'streamed' : activity.length > 0 ? 'worked' : undefined;
  const [track, setTrack] = useState(() => ({
    last: lastMessage?.id,
    shown,
    running: streaming,
    // 이 실행이 시작될 때의 마지막 메시지. 그 뒤에 답변이 확정됐는지 가르는 기준이다.
    base: lastMessage?.id,
    // 처음부터 있던 대화(새로고침·화면 복귀)는 한꺼번에 떠오르지 않게 그대로 둔다.
    settled: Object.fromEntries(messages.map((m) => [m.id, 'restored'])) as Record<string, Settled>
  }));
  const started = streaming && !track.running;
  const base = started ? lastMessage?.id : track.base;
  if (track.last !== lastMessage?.id || track.running !== streaming || (shown && shown !== track.shown && track.shown !== 'streamed')) {
    const changed = track.last !== lastMessage?.id;
    const from = changed ? messages.findIndex((m) => m.id === track.last) : messages.length - 1;
    const fresh = messages.slice(from + 1);
    // 여러 메시지가 실행 없이 한꺼번에 들어오면 이전 대화를 불러온 것이다.
    const kind = track.shown ?? (!streaming && !track.running && fresh.length > 1 ? 'restored' : undefined);
    setTrack({
      last: lastMessage?.id,
      shown: changed ? shown : track.shown === 'streamed' ? 'streamed' : shown ?? track.shown,
      running: streaming,
      base,
      // 한 번 확정된 답변은 다음 메시지가 와도 계속 표시해 둔다 — 표시가 풀리면 다시 등장한다.
      settled: kind && fresh.length
        ? { ...track.settled, ...Object.fromEntries(fresh.map((m) => [m.id, kind])) }
        : track.settled
    });
  }
  // 답변이 확정된 직후 잠깐(종료 신호가 오기 전)은 대기 표시를 다시 띄우지 않는다.
  // 그 뒤로도 실행이 이어지면 멈춘 것처럼 보이지 않게 늦게 한 번 알린다.
  const answered = lastMessage?.role === 'assistant' && lastMessage.id !== base;
  const [lateFor, setLateFor] = useState<string>();
  useEffect(() => {
    if (!idle || !answered || !lastMessage) return;
    const timer = window.setTimeout(() => setLateFor(lastMessage.id), 1500);
    return () => window.clearTimeout(timer);
  }, [idle, answered, lastMessage]);
  const following = answered && lateFor === lastMessage?.id;
  const showTyping = idle && (!answered || following);
  const showInProgress = displayText.length > 0 || activity.length > 0 || showTyping;

  return (
    <ConsultationForms>
      <Stack gap="lg" className="chat-thread">
        {messages.flatMap((message, index) => {
          const current = index === messages.length - 1 && message.role === 'assistant';
          const turnCards = cards[index];
          const hasJudgment = turnCards?.some(card => a2uiRootType(card.component) === 'JudgmentSummary');
          const hideJudgment = blockReview && hasJudgment;
          const turn = retiredInput(message) ? (
            <PreviousInputs key={message.id} messages={messages} start={index} />
          ) : message.role === 'user' ? (
            <UserBubble key={message.id} message={message} settled={track.settled[message.id]} />
          ) : null;
          // 답변 없이 끝난 요청이 마친 작업은 그 입력 바로 아래에 남긴다.
          if (turn && message.activity?.length) {
            return [turn, <AssistantTurn key={message.id + '-work'} bubbleKey={message.id + '-work'}
              settled={track.settled[message.id]} activity={message.activity} />];
          }
          const reply = turn ?? (
            <AssistantTurn
              key={message.id}
              bubbleKey={message.id}
              current={current}
              planAnchor={!moveInput && index === planIndex ? anchor : undefined}
              resumed={resumedId === message.id}
              settled={track.settled[message.id]}
              activity={message.activity}
              content={hideJudgment || (blockReview && message.content.trim() === '리포트가 준비됐어요.') ? undefined : assistantText(message, current, registerVisible)}
              cards={moveInput && index === planIndex ? [] : hideJudgment ? turnCards?.filter(card => a2uiRootType(card.component) !== 'JudgmentSummary') : turnCards}
            />
          );
          if (!moveInput || !input || !plan || index !== position) return [reply];
          // A stable sibling key moves the very same input, including edited
          // text, results and focus. Never re-mount a plan search or upload here.
          return [reply, (
            <CurrentAssistantTurn.Provider key={'plan-input-' + plan.id} value>
              <PlanUnitDraft.Provider value={unitDraft(messages, planIndex, currentHome?.road_address, currentHome?.apartment_name)}>
                <Box className="chat-tools" id={anchor} tabIndex={-1}
                  data-current-tools={index === messages.length - 1 || undefined}
                  mt="calc(-1 * var(--mantine-spacing-sm))">
                  <A2uiSurface component={input.component} />
                </Box>
              </PlanUnitDraft.Provider>
            </CurrentAssistantTurn.Provider>
          )];
        })}

        {/* 진행 중인 답변은 대화 바로 뒤에 둔다 — 완료될 때 위로 튀지 않게. */}
        {showInProgress ? (
          <AssistantTurn
            bubbleKey="__streaming__"
            plan={todos}
            streaming={streaming}
            current
            activity={activity}
            content={blockReview && '리포트가 준비됐어요.'.startsWith(displayText.trim()) ? undefined : displayText || undefined}
            typing={showTyping}
            following={following}
          />
        ) : null}

        {error ? (
          <Alert color="danger" variant="light" radius="md" icon={<IconAlertTriangle aria-hidden />}>
            {error}
          </Alert>
        ) : null}

        {plan?.role === 'assistant' && position < messages.length - 1 &&
          messages.at(-1)?.role === 'assistant' && !showInProgress && !streaming && !error ? (
          <Button
            variant="light"
            size="md"
            mih={48}
            style={{ alignSelf: 'flex-start' }}
            aria-controls={anchor}
            onClick={() => {
              setResumedId(plan.id);
              focusCard(anchor);
            }}
          >
            평면도 찾기 이어가기
          </Button>
        ) : null}

        {recovery && (
          <CurrentAssistantTurn.Provider value>
            <Stack gap="sm" className="chat-tools" data-current-tools>
              <Text>이전 도면은 제외하고 준공도면을 다시 찾아요.</Text>
              <FloorplanRequestCard payload={{
                prior_asset_id: null,
                work_address_revision: revision ? 'unit:' + revision : 'needs_address'
              }} />
            </Stack>
          </CurrentAssistantTurn.Provider>
        )}

        {!awaitingSession && <CurrentWorkPlan cards={cards} restoredWorkId={restoredWorkId} lastActivity={messages.at(-1)?.activity}
          announcing={messages.at(-1)?.role === 'assistant' && messages.at(-1)?.content.trim() === '건축물대장을 조회하고 있어요.'} />}
      </Stack>
    </ConsultationForms>
  );
}
