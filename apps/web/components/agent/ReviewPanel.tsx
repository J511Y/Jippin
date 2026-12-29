'use client';

import { Button, Group, Stack, Text, Textarea, TextInput } from '@mantine/core';
import { IconCheck, IconChevronDown, IconChevronUp, IconFileDescription } from '@tabler/icons-react';
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';

import { resolveReviewAnswer } from '@/lib/sessions/api';
import { checkFloor } from '@/lib/sessions/floor-input';
import { placeNameOf, selectedTargetsOf } from '@/lib/sessions/plan-selection';
import type { RegisterState, ReviewForm, ReviewQuestion, SessionResponse } from '@/lib/sessions/api';

import { useChatActions } from './chat-actions';
import { AGENT_MESSAGE_MAX_CHARS } from './MessageComposer';
import { PlanAddressLookup } from './PlanAddressLookup';
import { registerRetry, UnitDetails } from './UnitDetails';

type Questions = Extract<ReviewForm, { status: 'questions' }>;
type Answers = Record<string, string>;

function registerLabel(state: RegisterState | null | undefined) {
  if (!state) return '건축물대장을 확인해 주세요.';
  if (state.status === 'querying') return '건축물대장 확인 중';
  if (state.status === 'needs_input') return '주소와 세대 정보를 확인해 주세요.';
  if (state.status === 'failed') return '대장을 조회하지 못했어요. 입력한 세대 정보를 확인해 다시 요청해 주세요.';
  return state.verified ? '건축물대장을 확인했어요' : '전유부 확인이 필요해요.';
}

function RegisterFacts({ state, single }: { state: RegisterState; single: boolean }) {
  const floor = state.unit_floor?.trim();
  const count = state.dong_households;
  return (
    <dl className="chat-review__facts">
      <div><dt>층</dt><dd>{floor ? (/^\d+$/.test(floor) ? floor + '층' : floor) : '미확인'}</dd></div>
      <div><dt>위반 표시</dt><dd>{state.is_violation == null ? '미확인' : state.is_violation ? '있음' : '없음'}</dd></div>
      <div><dt>이 세대 허가·사용검사 이력</dt><dd>{state.permit_count == null ? '미확인' : state.permit_count + '건'}</dd></div>
      {state.inspection_record && <div><dt>전유부 사용검사</dt><dd>{
        state.inspection_record === 'completed_entry' ? '완료 기재 있음' : state.inspection_record === 'mentioned' ? '관련 기재 있음 · 완료 여부 확인 필요' : '기재 없음'
      }</dd></div>}
      <div>
        <dt>{single ? '세대수' : '이 동 세대수'}</dt>
        <dd>{count && count > 0 ? count.toLocaleString('ko-KR') + '세대 (표제부 기준)' : '미확인'}</dd>
      </div>
    </dl>
  );
}

/** 대장 확인을 건너뛰는 것은 고객이 이 버튼으로만 정한다. 무엇을 확인하지 못하는지 함께 알린다. */
function SkipRegister({ revision }: { revision?: string | null }) {
  const actions = useChatActions();
  if (!actions) return null;
  return (
    <Group gap="xs">
      <Button variant="subtle" size="md" mih={48} disabled={actions.busy}
        onClick={() => void actions.sendMessage('건축물대장 없이 검토를 이어갈게요.', undefined,
          { register_skip: true, ...(revision ? { address_revision: revision } : {}) })}>
        건축물대장 없이 검토 계속
      </Button>
      <Text size="sm">위반건축물 표시와 이 세대 공사 이력은 확인하지 못한 채로 검토해요.</Text>
    </Group>
  );
}

function ExpertHelp({ variant = 'outline' }: { variant?: 'outline' | 'filled' }) {
  const actions = useChatActions();
  if (!actions) return null;
  return (
    <Button variant={variant} size="md" mih={48} disabled={actions.busy}
      onClick={() => void actions.sendMessage('전문가 확인을 받고 싶어요.')}>
      전문가에게 물어보기
    </Button>
  );
}

const WHY: Record<string, string> = {
  scope: '발코니 확장 여부에 따라 확인할 항목이 달라요.',
  boundary: '창이 어디와 맞닿는지에 따라 철거 검토 기준이 달라요.',
  floor: '전유부에서 층을 확인하지 못했어요. 층에 맞는 항목만 확인할게요.',
  sprinkler: '물이 닿는 범위에 따라 바깥 창을 더 확인할 수 있어요.',
  window: '불이 위층으로 번지는 것을 막는 조건을 확인해요.',
  stairs: '계단실 수에 따라 대피공간을 더 확인할 수 있어요.',
  escape: '화재가 났을 때 대피할 수 있는 곳을 확인해요.',
  history: '이미 허가받은 부위와 이번 공사가 겹치는지 확인해요.'
};

const OPTION_NOTE: Record<string, string> = {
  'boundary.inner': '창을 열면 발코니가 나와요.',
  'boundary.outer': '창밖이 곧바로 건물 밖이에요.',
  'scope.expand': '발코니를 실내로 넓혀요.',
  'scope.interior': '발코니는 그대로 둬요.',
  'window.fixed': '창을 열 수 없어요.',
  'window.open': '밀거나 여닫을 수 있어요.'
};

function QuestionOptions({
  question, value, onChange, error, locked
}: {
  question: ReviewQuestion;
  value: string;
  onChange: (value: string) => void;
  error?: string;
  locked: boolean;
}) {
  const name = useId();
  const choices = [
    ...question.options,
    { value: '_unsure', label: '잘 모르겠어요' },
    { value: '_write', label: '직접 적을게요' }
  ];
  return (
    <div className="chat-review__choices" role="radiogroup" aria-label={question.title}
      aria-describedby={error}>
      {choices.map((choice) => {
        const note = OPTION_NOTE[question.key + '.' + choice.value];
        const detail = name + choice.value;
        return (
          <label key={choice.value}>
            <input type="radio" name={name} value={choice.value} checked={value === choice.value}
              aria-label={choice.label} aria-describedby={note ? detail : undefined}
              disabled={locked} onChange={() => onChange(choice.value)} />
            <span>
              <Text component="span" fw={600}>{choice.label}</Text>
              {note && <Text component="span" id={detail} size="sm">{note}</Text>}
            </span>
          </label>
        );
      })}
    </div>
  );
}

function ReviewQuestions({ form, previousMemo, reread, onReread }: {
  form: Questions; previousMemo?: string;
  /** 도면 재확인은 한 번만. 재확인으로 revision 이 바뀌어 다시 만들어져도 남도록 부모가 든다. */
  reread: boolean; onReread: () => void;
}) {
  const actions = useChatActions();
  const [answers, setAnswers] = useState<Answers>({});
  const [written, setWritten] = useState<Answers>({});
  const [clarify, setClarify] = useState(false);
  const [choice, setChoice] = useState('');
  const [note, setNote] = useState('');
  const [floorInput, setFloorInput] = useState('');
  // 한 번 되물은 층. 같은 값을 다시 내면 그대로 받는다.
  const [floorAsked, setFloorAsked] = useState('');
  const [error, setError] = useState('');
  const [sent, setSent] = useState(false);
  const [sending, setSending] = useState(false);
  const inFlight = useRef(false);
  const root = useRef<HTMLDivElement>(null);
  const focusHeading = useRef(false);
  const headingId = useId();
  const errorId = useId();
  const locked = !actions || actions.busy || sending;

  // 아직 답하지 않은 갈래는 최대치에만 포함한다. 실제 제출은 서버와 같은 when 조건을 쓴다.
  const matches = (q: ReviewQuestion, possible: boolean, values = answers) => {
    const floor = form.floor ?? (values.floor ? Number(values.floor) : null);
    return Object.entries(q.when).every(([key, value]) =>
      key === 'floor_min' ? floor == null ? possible : floor >= Number(value)
        : values[key] === undefined ? possible : values[key] === value);
  };
  const visible = form.questions.filter((q) => matches(q, false));
  const total = form.questions.filter((q) => matches(q, true)).length;
  const answered = visible.filter((q) => answers[q.key]);
  const remaining = visible.filter((q) => !answers[q.key]);
  const current = remaining[0];
  const summary = answered.map((q) => ({
    key: q.key, label: q.label,
    value: answers[q.key]?.startsWith('note:') ? answers[q.key]?.slice(5)
      : answers[q.key] === '_unsure' ? '잘 모르겠어요'
      : answers[q.key] === '_skip' ? '건너뜀'
      : q.key === 'floor' ? answers.floor + '층'
      : q.options.find((o) => o.value === answers[q.key])?.label
  }));
  // 보수적으로 가정할 수 없는 항목의 '모름'은 되묻지 않고 답변과 함께 전문가 확인으로 넘긴다.
  const unresolved = answered.find(q => q.allow_unconfirmed !== true &&
    (answers[q.key] === '_unsure' || answers[q.key] === '_skip' || answers[q.key]?.startsWith('note:')));
  const writtenAnswers = Object.fromEntries(summary.filter(a => written[a.key] && written[a.key] !== a.value).map(a => [a.key, written[a.key]!]));
  const sameWork = answers.history === 'same';
  const conflict = sameWork || (form.extrinsic_window && answers.boundary === 'inner');
  const plan = selectedTargetsOf(actions?.session?.judgment_schema);
  const targetsOf = (key?: string) => plan.filter((target) =>
    key === 'boundary' ? target.kind === 'window' && (!form.uncertain_window_ids || Boolean(target.id && form.uncertain_window_ids.includes(target.id))) : key === 'scope' && target.kind === 'wall');
  const targets = targetsOf(current?.key);

  // 입력칸을 펼칠 때는 대화 안에서만 이동한다. 라디오의 방향키 탐색은 유지한다.
  useLayoutEffect(() => {
    if (choice !== '_write') return;
    const panel = root.current;
    const scroll = panel?.closest<HTMLElement>('.chat-scroll');
    const field = panel?.querySelector('textarea');
    if (!scroll || !field || !panel) return;
    const viewport = scroll.getBoundingClientRect();
    const inset = parseFloat(getComputedStyle(scroll).scrollPaddingBottom) || 0;
    const hidden = panel.getBoundingClientRect().bottom - viewport.bottom + inset;
    const space = field.getBoundingClientRect().top - viewport.top - inset;
    if (hidden > 0 && space > 0) scroll.scrollTop += Math.min(space, hidden);
  }, [choice, error]);

  useLayoutEffect(() => {
    if (!focusHeading.current) return;
    focusHeading.current = false;
    const heading = root.current?.querySelector<HTMLElement>('h3');
    heading?.focus({ preventScroll: true });
    heading?.scrollIntoView?.({ block: 'nearest', behavior: 'instant' });
  });

  function reset(next = '', nextFloor = '') {
    setClarify(false);
    setChoice(next);
    setFloorInput(nextFloor);
    setNote('');
    setError('');
    setSent(false);
    focusHeading.current = true;
  }

  function back(index: number) {
    const last = answered[index];
    if (!last) return;
    const value = answers[last.key];
    if (!value) return;
    const noteAnswer = value.startsWith('note:');
    reset(noteAnswer ? '_write' : last.key === 'floor' ? '' : value, last.key === 'floor' && /^\d+$/.test(value) ? value : '');
    if (written[last.key]) { setChoice('_write'); setNote(written[last.key] ?? ''); }
    else if (noteAnswer) setNote(value.slice(5));
    const next = { ...answers };
    delete next[last.key];
    setAnswers(next);
  }

  function invalid(message: string, selector: string) {
    setError(message);
    root.current?.querySelector<HTMLElement>(selector)?.focus();
  }

  async function send(message: string, review = false, values = answers, mark = true) {
    if (!actions || locked || inFlight.current) return;
    inFlight.current = true;
    setSending(true);
    setError('');
    let failed = false;
    const fail = () => {
      failed = true;
      setSent(false);
      setError('답변을 보내지 못했어요. 작성한 내용은 그대로이니 다시 보내 주세요.');
    };
    try {
      if (review) {
        await actions.sendMessage(message, fail, { review: { revision: form.revision, answers: values, ...(Object.keys(writtenAnswers).length && {written: writtenAnswers}) } });
      } else {
        await actions.sendMessage(message, fail);
        if (!failed && mark) setSent(true);
      }
    } catch {
      fail();
    } finally {
      inFlight.current = false;
      setSending(false);
    }
  }

  const promptFor = (key: string) => ({
    history: '전유부에 적힌 공사와 이번에 철거할 부위가 겹치는지 알려 주세요.',
    scope: '발코니도 넓힐 계획인지 알려 주세요.',
    boundary: '고른 창 중 창밖이 바로 건물 밖인 곳이 있나요?'
  } as Record<string, string>)[key] ?? '공사할 곳에 대해 조금만 더 알려 주세요.';

  async function next() {
    if (!current || locked || sent || inFlight.current) return;
    if (choice === '_unsure') {
      // 모른다는 답도 답이다. 읽지 않은 창호가 남아 있으면 도면에서 한 번 대신 확인한다.
      if (current.key === 'boundary' && form.unread_window_ids?.length && !reread) {
        onReread();
        void send('선택한 위치를 도면에서 확인해 주세요.', false, answers, false);
        return;
      }
      save('_unsure');
      return;
    }
    if (current.allow_unconfirmed !== undefined && choice === '_write') {
      if (!note.trim()) return invalid('답변을 적어 주세요.', 'textarea');
      const original = note.trim().replace(/\s+/g, ' ');
      if (actions && !inFlight.current) {
        inFlight.current = true;
        setSending(true);
        let failed = false;
        try {
          const value = await resolveReviewAnswer(actions.sessionId, form.revision, current.key, original);
          if (value) { save(value, original); return; }
        } catch { failed = true; }
        finally { inFlight.current = false; setSending(false); }
        // 모르겠다고 적은 답은 되묻지 않는다. 그 밖의 서술은 한 번만 안내하고 두 번째에는 그대로 받는다.
        if (!clarify && !/모르|모름|모릅|몰라/.test(original) && (failed || !current.allow_unconfirmed)) {
          setClarify(true);
          invalid(failed ? '답변을 확인하지 못했어요. 다시 누르면 적은 내용 그대로 넘어가요.' : promptFor(current.key), 'textarea');
          return;
        }
      }
      save('note:' + original);
      return;
    }
    if (choice === '_write') {
      if (!note.trim()) return invalid('아직 적은 내용이 없어요. 궁금한 점을 적어 주세요.', 'textarea');
      // 직접 쓴 내용은 일반 대화로만 보낸다. 정해진 답을 대신하거나 검토를 확정하지 않는다.
      void send(current.label + ' 질문이에요. ' + note.trim());
      return;
    }
    if (current.key === 'floor') {
      const check = checkFloor(floorInput, actions?.session?.address?.unit_ho, current);
      // 드물게 높은 층이나 호수와 다른 층은 막지 않는다. 한 번 되묻고, 같은 값을 다시 내면 받는다.
      if (!check.ok && !(check.confirm && floorAsked === floorInput)) {
        setFloorAsked(check.confirm ? floorInput : '');
        return invalid(check.message, 'input[inputmode="numeric"]');
      }
    } else if (!current.options.some((o) => o.value === choice)) {
      return invalid('고른 답이 없어요. 하나를 골라 주세요.', 'input[type="radio"]');
    }
    save(current.key === 'floor' ? floorInput : choice);
  }

  function save(answer: string, original = '') {
    if (!current) return;
    // 수정과 무관한 답은 보존하되, 새 분기에서 필요 없어진 항목은 제출하지 않는다.
    const values = { ...answers, [current.key]: answer };
    const valid: Answers = {};
    for (const q of form.questions) {
      const value = values[q.key];
      if (value && matches(q, false, valid)) valid[q.key] = value;
    }
    setWritten(Object.fromEntries(Object.keys(valid).map(k => [k, k === current.key ? original : written[k] ?? ''])));
    setAnswers(valid);
    reset();
  }

  async function reuseMemo() {
    if (!previousMemo || !actions || inFlight.current) return;
    inFlight.current = true;
    setSending(true);
    try {
      const parts = previousMemo.split(' · ');
      const values: Answers = {};
      const originals: Answers = {};
      for (const q of form.questions) {
        if (!matches(q, false, values)) continue;
        const rows = parts.filter(p => p.startsWith(q.label + ' '));
        if (rows.length !== 1) continue;
        const raw = rows[0]!.slice(q.label.length + 1).trim();
        if (!raw || raw.length > 160) continue;
        const value = q.options.find(o => o.label === raw)?.value ??
          await resolveReviewAnswer(actions.sessionId, form.revision, q.key, raw);
        if (value) { values[q.key] = value; originals[q.key] = raw; }
        else values[q.key] = 'note:' + raw;
      }
      setAnswers(values);
      setWritten(originals);
      focusHeading.current = true;
    } catch { setError('이전 답변을 불러오지 못했어요. 다시 시도해 주세요.'); }
    finally { inFlight.current = false; setSending(false); }
  }

  function reportWithKnownAnswers() {
    const values: Answers = {};
    const parts: string[] = [];
    for (const q of form.questions) {
      if (!matches(q, false, values)) continue;
      const saved = summary.find(a => a.key === q.key);
      if (!saved && !q.allow_unconfirmed) return;
      values[q.key] = answers[q.key] || '_skip';
      parts.push(q.label + ' ' + (saved?.value ?? '건너뜀') +
        (writtenAnswers[q.key] ? ' (직접 입력: ' + writtenAnswers[q.key] + ')' : ''));
    }
    void send(parts.join(' · ') + '\n이 내용으로 리포트를 만들어 주세요.', true, values);
  }

  function submit() {
    if (remaining.length || (!summary.length && !form.drawing_boundary) || conflict || summary.some((a) => !a.value)) return;
    // 검증된 답과 대화 내용이 일치해야 서버가 리포트를 생성한다.
    const text = summary.map(({ key, label, value }) => label + ' ' + value + (writtenAnswers[key] ? ' (직접 입력: ' + writtenAnswers[key] + ')' : '')).join(' · ') +
      (unresolved ? '\n이 항목을 전문가와 확인하고 싶어요.' : '\n이 내용으로 리포트를 만들어 주세요.');
    void send(text.trim(), true);
  }

  const feedback = error && <Text size="sm" c="danger.8" id={errorId} role="alert">{error}</Text>;
  const count = current ? visible.indexOf(current) + 1 : answered.length;
  const heading = (title: string) => <h3 tabIndex={-1} id={headingId}>{title}</h3>;
  const prior = visible.slice(0, count - 1).filter((q) => answers[q.key]).at(-1);
  // 돌아가기는 보조 동작이다. 좁은 화면에서 '다음'보다 넓어지지 않게 글자 폭만 차지한다.
  const previous = prior && (
    <Button type="button" className="chat-review__back" variant="subtle" size="md" mih={48} disabled={locked}
      onClick={() => back(answered.indexOf(prior))}>이전 질문</Button>
  );
  // 남은 질문 수는 답에 따라 달라진다. 정해지지 않았을 때 '최대 6' 같은 상한을 분모로 두면
  // 여섯 개를 모두 답해야 하는 것처럼 읽힌다.
  const exact = visible.length >= total;

  return (
    <div className="chat-review__questions" ref={root}>
      {previousMemo && !answered.length && <Group gap="sm">
        <Text size="sm">앞서 적어 주신 답변이 있어요.</Text>
        <Button variant="light" size="md" mih={48} disabled={locked} onClick={() => void reuseMemo()}>이전 답변으로 검토 계속</Button>
        <Button variant="outline" size="md" mih={48} disabled={locked}
          onClick={() => void actions?.sendMessage(previousMemo + '\n이전 답변으로 상담을 이어가고 싶어요.')}>이전 답변으로 상담하기</Button>
      </Group>}
      {form.drawing_boundary && <Text size="sm">{form.drawing_boundary === 'EXTERIOR'
        ? '도면에서 선택한 창호 중 외부에 직접 닿는 창을 확인했어요.'
        : '도면에서 선택한 창호가 실내와 발코니 사이에 있는 것을 확인했어요.'}</Text>}
      {conflict ? (
        <>
          {heading(sameWork ? '전문가 확인이 필요해요' : '답변을 다시 확인해 주세요')}
          <Text size="sm" role="status">
            {sameWork ? '기존 허가와 같은 부위는 자동으로 검토하기 어려워요.'
              : '도면과 답변이 달라요. 창호 위치를 다시 확인해 주세요.'}
          </Text>
          <Group gap="sm">
            {sameWork && <ExpertHelp variant="filled" />}
            <Button variant={sameWork ? 'outline' : 'filled'} size="md" mih={48} disabled={locked}
              onClick={() => back(answered.findIndex((q) => q.key === (sameWork ? 'history' : 'boundary')))}>
              다시 답하기
            </Button>
            {!sameWork && <ExpertHelp />}
          </Group>
        </>
      ) : current ? (
        <>
          {!choice && !floorInput && !unresolved && current.key !== 'scope' && current.allow_unconfirmed && remaining.every(q => q.allow_unconfirmed) && (
            <Group gap="sm"><Button variant="light" size="md" mih={48} disabled={locked} onClick={reportWithKnownAnswers}>현재 정보로 리포트 만들기</Button>
              <Text size="sm">모르는 설비는 리포트에 확인할 일로 남겨요.</Text></Group>
          )}
          <div className="chat-review__position">
            <Text size="sm" fw={600} aria-live="polite">
              {exact ? `질문 ${count} / ${total}` : `질문 ${count}`}
            </Text>
            {!exact && <Text size="sm" c="var(--jippin-brand-copy)">답에 따라 질문이 줄어들 수 있어요</Text>}
          </div>
          {exact && <progress value={count} max={total} aria-label="질문 진행" />}
          {targets.length > 0 && (
            <div className="chat-review__targets">
              {targets.map(({ number, label, id }) => (
                <span className="plan-target" key={number}>
                  <span className="plan-number">{number}</span> {(id && placeNameOf(actions?.session?.selected_region_evidence?.[id])) || label}
                </span>
              ))}
            </div>
          )}
          <div>
            {heading(current.title)}
            <Text size="sm" c="var(--jippin-brand-copy)">
              {current.key === 'floor' && form.register_unchecked ? '층에 따라 확인할 항목이 달라요.'
                : WHY[current.key] ?? '이번 공사에 필요한 조건을 확인해요.'}
            </Text>
          </div>
          {current.key === 'boundary' && Boolean(form.unread_window_ids?.length) && (
            <Group><Button variant="outline" size="md" mih={48} disabled={locked}
              onClick={() => void actions?.sendMessage('선택한 위치를 도면에서 확인해 주세요.')}>도면에서 위치 확인</Button></Group>
          )}
          {current.key === 'history' && form.history.filter(Boolean).map((item, index) =>
            <Text size="sm" key={index}>{item}</Text>)}
          <form aria-labelledby={headingId} noValidate onSubmit={(e) => { e.preventDefault(); next(); }}>
            {current.key === 'floor' && (
              <TextInput size="md" aria-label="세대 층" placeholder="예: 12" rightSection="층"
                value={floorInput} inputMode="numeric" w={124} maxLength={3} disabled={locked}
                error={Boolean(error && !choice)}
                attributes={{ input: { 'aria-describedby': error && !choice ? errorId : undefined } }}
                onFocus={() => { if (choice) { setChoice(''); setSent(false); setError(''); } }}
                onChange={(e) => { setFloorInput(e.currentTarget.value.trim()); setChoice(''); setError(''); }} />
            )}
            <QuestionOptions key={current.key} question={current} value={choice} locked={locked}
              error={error && !choice ? errorId : undefined}
              onChange={(v) => { setChoice(v); setError(''); setSent(false); }} />
            {choice === '_write' && (
              <Textarea value={note} rows={2} resize="vertical" label={current.allow_unconfirmed === undefined ? "궁금한 점" : "내 답변"}
                maxLength={current.allow_unconfirmed !== undefined ? 160 : AGENT_MESSAGE_MAX_CHARS - (current.label + ' 질문이에요. ').length}
                description={current.allow_unconfirmed ? "적어 주신 내용으로 다음 단계에 반영해요." : current.allow_unconfirmed === false ? "아는 만큼만 적어도 괜찮아요." : "대화로 보내고, 확인한 답은 위에서 골라 주세요."}
                disabled={locked} error={!!error}
                attributes={error ? { input: { 'aria-describedby': errorId } } : undefined}
                onChange={(e) => { setNote(e.currentTarget.value); setError(''); setSent(false); }} />
            )}
            {feedback}
            {clarify && choice === '_write' && <Button variant="outline" size="md" mih={48} disabled={locked}
              onClick={() => void actions?.sendMessage([...summary.map(a => a.label + ' ' + (written[a.key] || a.value)), current.label + ' ' + note.trim()].join(' · ') + '\n이전 답변으로 상담을 이어가고 싶어요.')}>이 내용으로 상담하기</Button>}
            <Group gap="sm">
              {previous}
              {sent ? <Text role="status" size="sm">대화로 보냈어요. 답을 확인한 뒤 골라 주세요.</Text>
                : <Button className="chat-review__next" size="md" mih={48} type="submit" disabled={locked}>
                  {choice === '_write' && current.allow_unconfirmed === undefined ? '대화로 보내기' : '다음'}
                </Button>}
            </Group>
          </form>
        </>
      ) : !summary.length && !form.drawing_boundary ? (
        <>
          <Text size="sm">확인 항목을 불러오지 못했어요.</Text>
          <Group gap="sm"><ExpertHelp /></Group>
        </>
      ) : (
        <>
          {heading(unresolved ? '모르는 항목은 전문가와 확인할게요' : '이대로 리포트를 만들까요?')}
          {unresolved && <Text size="sm">고른 답은 그대로 전달해요.</Text>}
          {form.register_unchecked && !unresolved &&
            <Text size="sm">건축물대장은 확인하지 않았어요. 리포트에 확인할 일로 남겨요.</Text>}
          <dl className="chat-review__answers">
            {summary.map(({ key, label, value }, index) => (
              <div key={key}>
                <dt>
                  {targetsOf(key).map(({ number }) =>
                    <span className="plan-number" key={number}>{number}</span>)} {label}
                </dt>
                <dd>{written[key] || value}{written[key] && written[key] !== value && <Text size="sm">반영한 답 · {value}</Text>}</dd>
                <button type="button" className="chat-inline-link" disabled={locked}
                  aria-label={label + ' 수정'} onClick={() => back(index)}>수정</button>
              </div>
            ))}
          </dl>
          {feedback}
          <Group>
            <Button size="md" mih={48} disabled={locked} onClick={submit}>{unresolved ? '전문가 상담 이어가기' : '리포트 만들기'}</Button>
          </Group>
        </>
      )}
    </div>
  );
}

/**
 * 어느 대상 때문에 보류인지, 나머지는 검토할 수 있는지. 벽과 창호를 함께 골랐을 때 벽 하나의
 * 보류가 창호까지 막힌 것처럼 보이지 않게 한다. 구 서버는 이 목록을 보내지 않는다.
 */
function HeldTargets({ form, session }: { form: Extract<ReviewForm, { status: 'hold' | 'unit' | 'pending' }>; session: SessionResponse }) {
  const held = Array.isArray(form.held_targets)
    ? form.held_targets.filter((t) => t && typeof t.region_id === 'string' && typeof t.reason === 'string') : [];
  const open = Array.isArray(form.reviewable_targets)
    ? form.reviewable_targets.filter((t) => t && typeof t.region_id === 'string') : [];
  if (!held.length) return null;
  const targets = selectedTargetsOf(session.judgment_schema);
  const numberOf = (id: string) => targets.find((t) => t.id === id)?.number;
  const name = (kind: string) => kind === 'window' ? '창호' : '벽';
  return (
    <div className="chat-review__held">
      <Text size="sm" fw={600}>전문가 확인이 필요한 곳</Text>
      <ul>
        {held.map((t) => (
          <li key={t.region_id}>
            {numberOf(t.region_id) != null && <span className="plan-number">{numberOf(t.region_id)}</span>}
            <span><strong>{typeof t.location === 'string' && t.location ? t.location : name(t.kind)}</strong> · {t.reason}</span>
          </li>
        ))}
      </ul>
      {open.length > 0 && (
        <>
          <Text size="sm" fw={600}>지금 검토할 수 있는 곳</Text>
          <ul>
            {open.map((t) => (
              <li key={t.region_id}>
                {numberOf(t.region_id) != null && <span className="plan-number">{numberOf(t.region_id)}</span>}
                <span><strong>{name(t.kind)}</strong> · 위 {held.length > 1 ? '벽들' : '벽'}을 선택에서 빼고 다시 제출하면 바로 검토해요</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function RegisterReview({ session, picking, previousMemo, announce, seen }: { session: SessionResponse; picking: boolean; previousMemo?: string; announce: boolean; seen: boolean }) {
  const actions = useChatActions();
  const [edit, setEdit] = useState(false);
  const title = useId();
  const facts = useId();
  const [expanded, setExpanded] = useState(false);
  const [reread, setReread] = useState(false);
  const state = session.register_state;
  const form = session.review_form;
  const attached = Boolean(session.selected_floorplan_asset_id);
  const pending = state?.status === 'querying';
  const complete = state?.status === 'completed' && state.verified;
  // 고객이 대장 없이 검토하기로 하면 서버가 질문이나 대장과 무관한 보류를 바로 준다.
  // 확인한 대장이 있으면 대장이 우선한다.
  const unchecked = form?.register_unchecked === true;
  const retry = !actions?.simulateUploads && actions?.sessionId === session.id ? registerRetry(session) : null;
  const mandatory = !retry && !unchecked && (form?.status === 'unit' || state?.status === 'failed' || state?.status === 'needs_input');
  // 서버는 대장만 남은 단계(unit)에서만 건너뛰기를 받는다.
  const canSkip = Boolean(session.selected_floorplan_asset_id) && form?.status === 'unit';
  const revision = session.work_detail_revision;
  const locked = !actions || actions.busy;
  const address = session.address;
  const needAddress = !address?.road_address?.trim() || !revision;
  const single = address?.building_identity?.dong_absent === true && !address.building_dong;
  const identity = address?.unit_ho && (single || address.building_dong) &&
    (single ? '' : address.building_dong?.replace(/동$/, '') + '동 ') + address.unit_ho.replace(/호$/, '') + '호';
  const editing = attached && (mandatory || edit);
  if (!state && !form) return null;
  // 할 일이 없는 완료 안내는 조회를 알린 턴에서만 보이고, 대화가 넘어가면 따라다니지 않는다.
  if (complete && !edit && !form && !retry && !announce) return null;
  return (
    <section className="chat-review" aria-labelledby={title} data-seen={seen || undefined}
      data-query-only={pending && Boolean(address?.unit_ho) && !attached && !form || undefined}>
      <div className="chat-review__registration">
        <div className="chat-review__register-head">
          {complete ? (
            <button type="button" id={title} aria-expanded={expanded} aria-controls={facts}
              className="chat-review__expand" onClick={() => setExpanded(!expanded)}>
              <IconCheck size={18} aria-hidden />
              <span>{registerLabel(state)}{identity && <small>{identity}</small>}</span>
              {expanded ? <IconChevronUp aria-hidden size={18} /> : <IconChevronDown aria-hidden size={18} />}
            </button>
          ) : (
            <div role="status" className="chat-review__status" id={title}>
              {pending ? <span className="chat-spinner" aria-hidden /> : <IconFileDescription size={18} aria-hidden />}
              <span>{unchecked ? '건축물대장 없이 검토해요'
                : retry ? '대장을 조회하지 못했어요. 도면은 그대로이니 대장만 다시 확인해 주세요.' : registerLabel(state)}
                {unchecked ? <small>위반 표시·공사 이력 미확인</small> : identity && <small>{identity}</small>}</span>
            </div>
          )}
          {attached && !mandatory && (
            <button type="button" className="chat-inline-link" disabled={locked} aria-expanded={editing}
              onClick={() => setEdit(!edit)}>
              {editing ? '취소' : unchecked ? '대장 확인하기' : '주소 수정'}
            </button>
          )}
        </div>
        {complete && <div id={facts} hidden={!expanded}><RegisterFacts state={state} single={single} /></div>}
      </div>
      {editing ? (
        <Stack gap="xs" className="chat-review__body">
          {needAddress ? (
            <PlanAddressLookup register disabled={locked} onPick={(text, choice) => {
              void actions?.sendMessage(text, undefined, choice);
            }} />
          ) : (
            <>
              {!address?.unit_ho &&
                <Text>대장을 확인하려면 라인 대신 호수 전체를 입력해 주세요.</Text>}
              <UnitDetails register revision={revision} disabled={locked} />
            </>
          )}
          {(state?.status === 'failed' || state?.status === 'needs_input') && <Group><ExpertHelp /></Group>}
          {canSkip && <SkipRegister revision={revision} />}
        </Stack>
      ) : (complete || unchecked) && form?.status === 'questions' && (form.questions.length > 0 || form.drawing_boundary) ? (
        <div hidden={picking}>
          <ReviewQuestions key={form.revision} form={form} previousMemo={previousMemo} reread={reread} onReread={() => setReread(true)} />
        </div>
      ) : retry ? (
        <Stack className="chat-review__body" gap="xs">
          <Group gap="xs">
            <Button size="md" mih={48} disabled={locked}
              onClick={() => void actions?.sendMessage(retry.text, undefined, retry.choice)}>
              대장만 다시 확인
            </Button>
            <ExpertHelp />
          </Group>
          {canSkip && <SkipRegister revision={revision} />}
        </Stack>
      ) : !pending && form?.status === 'questions' ? (
        <Group gap="xs" className="chat-review__body">
          <Text>확인 항목을 불러오지 못했어요. 입력한 내용은 남아 있으니 전문가에게 물어보세요.</Text>
          <ExpertHelp />
        </Group>
      ) : form?.status === 'hold' ? (
        <Stack gap="xs" className="chat-review__body">
          <Text>{form.message}</Text>
          <HeldTargets form={form} session={session} />
          <Group gap="xs"><ExpertHelp /></Group>
        </Stack>
      ) : null}
    </section>
  );
}

/** Session data, never an assistant's proposed result, determines which action is available. */
export function ReviewPanel({ picking = false, previousMemo, announce = false }: {
  picking?: boolean; previousMemo?: string;
  /** 마지막 대화가 대장 조회 안내일 때만 true. 완료 안내를 그 턴에만 보여 준다. */
  announce?: boolean;
}) {
  const session = useChatActions()?.session;
  // 대장 상태가 바뀌면 패널을 새로 그리지만(key), 이미 보이던 패널을 다시 등장시키지는 않는다.
  const visible = Boolean(session && !session.has_report && (session.register_state || session.review_form));
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    if (!visible) return;
    const timer = window.setTimeout(() => setSeen(true), 400);
    return () => { window.clearTimeout(timer); setSeen(false); };
  }, [visible]);
  if (!session || session.has_report) return null;
  return <RegisterReview key={session.work_detail_revision + '-' + session.register_state?.status}
    session={session} picking={picking} previousMemo={previousMemo} announce={announce} seen={seen} />;
}
