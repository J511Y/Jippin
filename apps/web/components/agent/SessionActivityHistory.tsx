'use client';

import { Button, Stack, Text, TextInput } from '@mantine/core';
import { IconChevronDown } from '@tabler/icons-react';
import { useRef, useState } from 'react';
import { isAxiosError } from 'axios';
import { A2uiSurface } from '@/components/a2ui';
import { apiClient } from '@/lib/api-client';
import { useChatActions } from './chat-actions';

type Step = {
  id: string;
  label: string;
  status: 'started' | 'succeeded' | 'failed' | 'cancelled';
  result: string | null;
  retry: 'address' | 'register' | 'overlay' | null;
  asset_id?: string | null;
  overlay?: Record<string, unknown> | null;
  addresses?: string[];
};
const states = { started: '시작됨', succeeded: '완료', failed: '실패', cancelled: '중단' };
const pageSize = 20;

export function SessionActivityHistory({ sessionId }: { sessionId: string }) {
  const actions = useChatActions();
  const [steps, setSteps] = useState<Step[]>([]);
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [words, setWords] = useState<Record<string, string>>({});
  const pending = useRef(false);
  const base = '/sessions/' + sessionId + '/agent/steps';

  async function load(before?: string) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError('');
    try {
      const { data } = await apiClient.get<Step[]>(base, { params: { before, limit: pageSize } });
      setSteps(previous => before ? [...previous, ...data] : data);
      setMore(data.length === pageSize);
    } catch {
      setError('작업 기록을 불러오지 못했어요.');
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  async function retry(step: Step) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError('');
    try {
      const { data } = await apiClient.post<Step>(base + '/' + step.id + '/retry', { keyword: words[step.id]?.trim() || null });
      setSteps(previous => [data, ...previous.map(s => s.id === step.id ? { ...s, retry: null } : s)]);
    } catch (err) {
      const code = isAxiosError(err) && err.response?.data?.error?.code;
      setError(code === 'ACTIVITY_INPUT_CHANGED' ? '처음 입력한 검색어를 확인해 주세요.' : '작업 상태를 다시 불러와 주세요.');
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return (
    <details className="chat-activity" onToggle={e => { if (e.currentTarget.open) void load(); }}>
      <summary><span>지난 작업 보기</span><IconChevronDown size={17} aria-hidden /></summary>
      <Stack gap="xs" aria-busy={busy}>
        {error && <div role="alert">{error} <button type="button" className="chat-inline-link" onClick={() => void load()}>다시 불러오기</button></div>}
        {!busy && !error && !steps.length && <Text size="sm">저장된 작업이 없어요.</Text>}
        {steps.map(step => <div key={step.id}>
          <Text size="sm">{step.label} · {states[step.status]}</Text>
          {step.result && <Text size="sm">{step.result}</Text>}
          {step.overlay && step.asset_id === actions?.session?.selected_floorplan_asset_id && <A2uiSurface component={step.overlay} />}
          {step.addresses?.map(road => <button key={road} type="button" className="chat-inline-link" disabled={actions?.busy}
            onClick={() => void actions?.sendMessage('우리 집 주소예요. ' + road, undefined, { road_address: road })}>{road}</button>)}
          {step.retry && <form onSubmit={e => { e.preventDefault(); void retry(step); }}>
            {step.retry === 'address' && <TextInput required maxLength={120} label="처음 입력한 검색어" value={words[step.id] || ''}
              onChange={e => setWords({ ...words, [step.id]: e.currentTarget.value })} />}
            <Button type="submit" variant="outline" mih={44} disabled={busy || actions?.busy}>이 단계 다시 실행</Button>
          </form>}
        </div>)}
        {more && <button type="button" className="chat-inline-link" disabled={busy}
          onClick={() => void load(steps.at(-1)?.id)}>이전 작업 더 보기</button>}
      </Stack>
    </details>
  );
}
