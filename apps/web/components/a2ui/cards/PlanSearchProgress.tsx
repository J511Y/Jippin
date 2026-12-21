'use client';

import { IconCheck, IconCircle } from '@tabler/icons-react';
import { Button, Stack, Text, Title } from '@mantine/core';
import type { RegisterState } from '@/lib/sessions/api';

type Props = {
  target: string;
  typicalWait?: number | null;
  sampleCount?: number | null;
  register?: RegisterState | null;
  unitKnown: boolean;
  noDong: boolean;
  delayed: boolean;
  locked: boolean;
  onUpload?: () => void;
  onWait: () => void;
};

function registerStep(state: RegisterState | null | undefined, unitKnown: boolean) {
  if (!unitKnown) return '건축물대장 확인에는 호수가 필요해요';
  if (state?.status === 'querying') return '건축물대장 확인 중';
  if (state?.status === 'completed') return state.verified ? '건축물대장 확인 완료' : '건축물대장 추가 확인 필요';
  if (state?.status === 'needs_input') return '건축물대장 추가 정보 필요';
  if (state?.status === 'failed') return '건축물대장 확인을 마치지 못했어요';
  return '건축물대장 확인 대기';
}

export function PlanSearchProgress({ target, typicalWait, sampleCount, register, unitKnown, noDong, delayed, locked, onUpload, onWait }: Props) {
  const ready = unitKnown && register?.status === 'completed' && register.verified;
  const querying = unitKnown && register?.status === 'querying';
  return (
    <Stack className="chat-plan__lookup" gap="md">
      <div role="status" aria-live="polite">
        <Title order={3}>
          {delayed ? '생각보다 오래 걸리고 있어요' : target + ' 준공도면을 찾고 있어요'}
        </Title>
        <ol className="chat-plan__steps">
          <li><IconCheck size={18} aria-hidden />주소 확인 완료</li>
          <li aria-current="step"><span className="chat-spinner" aria-hidden />{noDong ? '같은 라인 도면 찾는 중' : '같은 동·라인 도면 찾는 중'}</li>
          <li>{ready ? <IconCheck size={18} aria-hidden /> : querying ? <span className="chat-spinner" aria-hidden /> : <IconCircle size={18} aria-hidden />}{registerStep(register, unitKnown)}</li>
        </ol>
        {typicalWait && sampleCount ? <Text size="sm" c="var(--jippin-brand-copy)">보통 {typicalWait}초쯤 걸려요.</Text> : null}
      </div>
      {delayed && onUpload ? (
        <>
          <Text size="sm">계속 찾고 있어요. 평면도가 있다면 먼저 올려도 돼요.</Text>
          <div className="chat-plan__answers">
            <Button size="md" mih={48} disabled={locked} onClick={onUpload}>갖고 있는 평면도 올리기</Button>
            <Button size="md" mih={48} variant="outline" disabled={locked} onClick={onWait}>계속 기다리기</Button>
          </div>
        </>
      ) : (
        <div className="chat-plan__skeleton" aria-hidden="true">
          <div /><div><span /><span /><span /></div>
        </div>
      )}
    </Stack>
  );
}
