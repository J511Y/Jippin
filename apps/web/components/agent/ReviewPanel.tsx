'use client';

import { Button, Group, Loader, Stack, Text, TextInput } from '@mantine/core';
import { IconCheck, IconFileDescription } from '@tabler/icons-react';
import { useId, useState } from 'react';

import type { RegisterState, ReviewForm, SessionResponse } from '@/lib/sessions/api';

import { useChatActions } from './chat-actions';
import { PlanAddressLookup } from './PlanAddressLookup';
import { UnitDetails } from './UnitDetails';

type Questions = Extract<ReviewForm, { status: 'questions' }>;
type Answers = Record<string, string>;

function registerLabel(state: RegisterState | null | undefined, single: boolean) {
  if (!state) return '건축물대장 확인';
  if (state.status === 'querying') return '건축물대장 확인 중';
  if (state.status === 'needs_input') return '주소와 세대 정보를 확인해 주세요.';
  if (state.status === 'failed') return '대장을 조회하지 못했어요. 세대 정보를 확인해 주세요.';
  if (!state.verified) return '전유부 미확인';
  const floor = state.unit_floor?.trim();
  return [
    '전유부 확인',
    floor && (/^\d+$/.test(floor) ? floor + '층' : floor),
    state.is_violation && '위반 표시 있음',
    state.permit_count && '행위허가 이력 ' + state.permit_count + '건',
    state.dong_households ? (single ? '표제부 기준 ' : '표제부 기준 이 동 ') + state.dong_households.toLocaleString('ko-KR') + '세대'
      : single ? '세대수 미확인' : '이 동 세대수 미확인'
  ].filter(Boolean).join(' · ');
}

function ExpertHelp({ label = '전문가 상담' }: { label?: string }) {
  const actions = useChatActions();
  return (
    <Button variant="subtle" px="xs" mih={44} disabled={!actions || actions.busy}
      onClick={() => void actions?.sendMessage('전문가 확인을 받고 싶어요.')}>
      {label}
    </Button>
  );
}

/** Keep only the answered prefix of the current branch. Edits discard downstream answers. */
function ReviewQuestions({ form }: { form: Questions }) {
  const actions = useChatActions();
  const [answers, setAnswers] = useState<Answers>({});
  const [floorInput, setFloorInput] = useState('');
  const [failed, setFailed] = useState(false);
  const [unsure, setUnsure] = useState(false);
  const floor = form.floor ?? Number(answers.floor ?? 0);
  const visible = form.questions.filter((question) =>
    Object.entries(question.when).every(([key, value]) =>
      key === 'floor_min' ? floor >= Number(value) : answers[key] === value));
  const current = visible.find((q) => !answers[q.key]);
  const answered = visible.filter((q) => answers[q.key]);
  const summary = answered.map((q) => ({
    key: q.key, label: q.label,
    value: q.key === 'floor' ? answers.floor + '층'
      : q.options.find((o) => o.value === answers[q.key])?.label
  }));
  const conflict = answers.history === 'same' || (form.extrinsic_window && answers.boundary === 'inner');
  const locked = !actions || actions.busy;
  const validFloor = /^[1-9]\d{0,2}$/.test(floorInput) && Number(floorInput) <= 200;

  function back(index: number) {
    setUnsure(false);
    setFailed(false);
    setAnswers(Object.fromEntries(answered.slice(0, index).map((q) => [q.key, answers[q.key]!])));
  }

  function submit() {
    if (!actions || actions.busy || current || conflict || unsure || !summary.length) return;
    setFailed(false);
    const text = summary.map(({ label, value }) => label + ' ' + value).join(' · ') +
      '\n이 내용으로 리포트를 만들어 주세요.';
    void actions.sendMessage(text, () => setFailed(true), { review: { revision: form.revision, answers } });
  }

  if (conflict || unsure) {
    return (
      <Stack gap="xs">
        <Text role="status">{unsure ? '모르는 항목은 전문가와 확인해 주세요.'
          : answers.history === 'same' ? '기존 허가와 같은 부위는 전문가 확인이 필요해요.'
          : '도면과 답변이 달라요. 창호 위치를 다시 확인해 주세요.'}</Text>
        <Group gap="xs">
          <Button variant="light" mih={44} disabled={locked}
            onClick={() => back(answered.length - (unsure ? 0 : 1))}>다시 답하기</Button>
          <ExpertHelp />
        </Group>
      </Stack>
    );
  }

  return (
    <Stack gap="sm" className="chat-review__questions">
      <Text fw={600} aria-live="polite" size="lg">
        {current ? current.title : '검토 내용을 확인해 주세요.'}
      </Text>
      {current ? (
        <>
          {current.key === 'history' && form.history.filter(Boolean).map((item, index) =>
            <Text size="sm" c="var(--jippin-brand-copy)" key={index}>{item}</Text>)}
          {current.key === 'floor' ? (
            <form onSubmit={(e) => {
              e.preventDefault();
              if (validFloor && !locked) setAnswers({ ...answers, floor: floorInput });
            }}>
              <Group gap="sm">
                <TextInput size="md" aria-label="세대 층" placeholder="예) 12" rightSection="층"
                  value={floorInput} inputMode="numeric" w={124} maxLength={3} disabled={locked}
                  onChange={(e) => setFloorInput(e.currentTarget.value.trim())} />
                <Button size="md" type="submit" disabled={!validFloor || locked} mih={44}>다음</Button>
              </Group>
              {floorInput && !validFloor && <Text size="sm" role="alert" c="danger.8" mt="xs">
                지상 1층부터 200층까지 숫자로 입력해 주세요.
              </Text>}
            </form>
          ) : (
            <Group gap="sm" role="group" aria-label={current.title}>
              {current.options.map((option) => (
                <Button key={current.key + option.value} size="md" mih={44} variant="outline"
                  disabled={locked} onClick={() => setAnswers({ ...answers, [current.key]: option.value })}>
                  {option.label}
                </Button>
              ))}
            </Group>
          )}
          <Group gap="xs">
            {answered.length > 0 &&
              <Button variant="subtle" px="xs" mih={44} disabled={locked}
                onClick={() => back(answered.length - 1)}>이전 질문</Button>}
            <Button variant="subtle" px="xs" mih={44} disabled={locked}
              onClick={() => setUnsure(true)}>잘 모르겠어요</Button>
          </Group>
        </>
      ) : (
        <>
          <dl className="chat-review__answers">
            {summary.map(({ key, label, value }, index) => (
              <div key={key}>
                <dt>{label}</dt><dd>{value}</dd>
                <Button variant="subtle" size="sm" px="xs" mih={44} disabled={locked}
                  aria-label={label + ' 수정'} onClick={() => back(index)}>수정</Button>
              </div>
            ))}
          </dl>
          {failed && <Text role="alert" c="danger.8">답변을 보내지 못했어요. 다시 시도해 주세요.</Text>}
          <Group>
            <Button size="md" mih={44} disabled={locked || summary.length === 0} onClick={submit}>
              리포트 만들기
            </Button>
          </Group>
        </>
      )}
    </Stack>
  );
}

function RegisterReview({ session }: { session: SessionResponse }) {
  const actions = useChatActions();
  const [edit, setEdit] = useState(false);
  const title = useId();
  const state = session.register_state;
  const form = session.review_form;
  const attached = Boolean(session.selected_floorplan_asset_id);
  const pending = state?.status === 'querying';
  const mandatory = form?.status === 'unit' || state?.status === 'failed' || state?.status === 'needs_input';
  const revision = session.work_detail_revision;
  const locked = !actions || actions.busy;
  const address = session.address;
  const needAddress = !address?.road_address?.trim() || !revision;
  const single = address?.building_identity?.dong_absent === true && !address.building_dong;
  const identity = address?.unit_ho && (single || address.building_dong) &&
    (single ? '' : address.building_dong?.replace(/동$/, '') + '동 ') + address.unit_ho.replace(/호$/, '') + '호';
  const editing = attached && (mandatory || edit);
  if (!state && !form) return null;
  return (
    <section className="chat-review" aria-labelledby={title}
      data-query-only={pending && Boolean(address?.unit_ho) && !attached && !form || undefined}>
      <Group gap="xs" wrap="nowrap">
        {pending ? <Loader size="xs" /> : state?.verified ? <IconCheck size={19} aria-hidden />
          : <IconFileDescription size={19} aria-hidden />}
        <Text id={title} size="sm" fw={600} role="status" style={{ flex: 1 }}>
          {identity && <>{identity} · </>}{registerLabel(state, single)}
        </Text>
        {attached && !mandatory && (
          <Button variant="subtle" px="xs" mih={44} disabled={locked} aria-expanded={editing}
            onClick={() => { setEdit(!edit); }}>
            {editing ? '취소' : '주소 수정'}
          </Button>
        )}
      </Group>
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
        </Stack>
      ) : form?.status === 'questions' ? (
        <ReviewQuestions key={form.revision} form={form} />
      ) : form?.status === 'hold' ? (
        <Group gap="xs" className="chat-review__body"><Text>{form.message}</Text><ExpertHelp /></Group>
      ) : null}
    </section>
  );
}

/** Session data, never an assistant's proposed result, determines which action is available. */
export function ReviewPanel() {
  const session = useChatActions()?.session;
  if (!session || session.has_report) return null;
  return <RegisterReview key={session.work_detail_revision + '-' + session.register_state?.status}
    session={session} />;
}
