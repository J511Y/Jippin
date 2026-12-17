'use client';

import { Button, Checkbox, Group, Stack, Text, TextInput } from '@mantine/core';
import { useContext, useState } from 'react';
import { PlanUnitDraft, useChatActions } from './chat-actions';
import { PlanAddressLookup } from './PlanAddressLookup';

function building(value: string) {
  const v = value.trim().toUpperCase().replace(/\s/g, '').replace(/^제(?=[0-9])/, '').replace(/동$/, '');
  if (!/^(?:[0-9]{1,5}|[A-Z가-힣]{1,2}|[A-Z][0-9]{1,4}|[0-9]{1,4}[A-Z])$/.test(v) ||
    ['미정', '모름', '없음', '단지', '건물'].includes(v)) return '';
  return v.replace(/^0+/, '');
}

/** Use an explicit line only to find a plan. A register always requires the complete unit number. */
export function UnitDetails({ revision, disabled, register = false, onUnchanged }: {
  revision: string;
  disabled: boolean;
  register?: boolean;
  onUnchanged?: () => void;
}) {
  const actions = useChatActions();
  const address = actions?.session?.address;
  const draft = useContext(PlanUnitDraft);
  const savedAbsent = address?.building_identity?.dong_absent === true && !address.building_dong;
  const [absent, setAbsent] = useState(savedAbsent);
  const canFill = !savedAbsent && !register && !onUnchanged && !address?.building_dong && !address?.unit_ho && !address?.building_identity?.unit_line;
  const [dong, setDong] = useState(() => building(address?.building_dong ?? (canFill ? draft.dong ?? '' : '')));
  const [unit, setUnit] = useState(() => address?.unit_ho?.replace(/호$/, '') ?? '');
  const [line, setLine] = useState(() => address?.building_identity?.unit_line ?? (canFill ? draft.line ?? '' : ''));
  const [lineOnly, setLineOnly] = useState(() => !register && !unit && Boolean(line));
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState('');
  const locked = disabled || !actions;
  const needsRoad = absent && !address?.road_address?.trim();
  const name = [address?.apartment_name, address?.road_address || address?.jibun_address].filter(Boolean).join(' · ');

  function submit() {
    if (!actions || locked) return;
    const block = building(dong);
    if (!absent && !block) return setError('동을 확인해 주세요. 예를 들어 101 또는 A를 입력할 수 있어요.');
    if (needsRoad) {
      setEditing(true);
      return;
    }
    const n = (lineOnly ? line : unit).trim().replace(lineOnly ? /라인$/ : /호$/, '').trim();
    const base = absent ? { dong_absent: true as const, address_revision: revision }
      : { building_dong: block, address_revision: revision };
    const label = absent ? '동 구분이 없어요.' : block + '동';
    const sameBuilding = absent ? savedAbsent : !savedAbsent && block === building(address?.building_dong ?? '');
    if (lineOnly) {
      if (!/^[0-9]{1,2}$/.test(n) || !Number(n)) return setError('라인은 1부터 99까지 입력해 주세요.');
      const which = n.padStart(2, '0');
      if (onUnchanged && sameBuilding && !address?.unit_ho &&
          which === address?.building_identity?.unit_line) return onUnchanged();
      void actions.sendMessage(label + ' ' + which + '라인의 준공도면을 찾아 주세요.', retry,
        { ...base, unit_line: which });
    } else {
      if (!/^[0-9]{3,5}$/.test(n) || Number(n) < 101 || Number(n) % 100 === 0)
        return setError('층을 포함한 호수를 입력해 주세요. 예를 들어 1203호는 1203이에요.');
      const ho = String(Number(n));
      if (onUnchanged && sameBuilding &&
          ho === address?.unit_ho?.replace(/호$/, '')) return onUnchanged();
      void actions.sendMessage(label + ' ' + ho + '호예요. 건축물대장도 확인해 주세요.', retry,
        { ...base, unit_ho: ho });
    }
  }

  function retry() {
    setError('입력 내용을 보내지 못했어요. 다시 시도해 주세요.');
  }

  return (
    <Stack gap="sm" className="chat-unit">
      <Group gap="xs" justify="space-between" wrap="nowrap">
        <Text size="sm" c="var(--jippin-brand-copy)" style={{ overflowWrap: 'anywhere' }}>
          {name || '우리 집 주소'}
        </Text>
        <Button variant="subtle" size="sm" mih={44} px="xs" style={{ flexShrink: 0 }}
          aria-expanded={editing} disabled={locked} onClick={() => setEditing(!editing)}>
          {editing ? '취소' : '주소 변경'}
        </Button>
      </Group>
      {editing ? (
        <PlanAddressLookup register={register} disabled={locked} onPick={(text, choice) => {
          void actions?.sendMessage(text, retry, choice);
        }} />
      ) : (
        <form onSubmit={(e) => { e.preventDefault(); setError(''); submit(); }}>
          <Group gap="xs" justify="space-between" className="chat-unit__options">
            <Checkbox label="동 구분이 없어요" size="sm" disabled={locked} checked={absent}
              onChange={(e) => { setAbsent(e.currentTarget.checked); setError(''); }} />
            {!register && !needsRoad && (
              <Button type="button" variant="subtle" size="sm" px="xs" mih={44}
                onClick={() => { setLineOnly(!lineOnly); setError(''); }} disabled={locked}>
                {lineOnly ? '호수로 입력' : '라인만 알아요'}
              </Button>
            )}
          </Group>
          {needsRoad ? (
            <Button type="submit" fullWidth size="md" mih={44} disabled={locked}>도로명주소 선택</Button>
          ) : (
            <div className="chat-unit__fields" data-single={absent || undefined}>
              {!absent && <TextInput label="동" placeholder="예) 101" value={dong} maxLength={8} disabled={locked}
                autoFocus={!!onUnchanged} autoComplete="off" size="md" enterKeyHint="next"
                onChange={(e) => { setDong(e.currentTarget.value); setError(''); }} />}
              <TextInput label={lineOnly ? '라인' : '호수'} placeholder={lineOnly ? '예) 03' : '예) 1203'}
                maxLength={7} inputMode="numeric" value={lineOnly ? line : unit}
                autoComplete="off" autoFocus={absent && !!onUnchanged} disabled={locked} size="md" enterKeyHint="done"
                onChange={(e) => { (lineOnly ? setLine : setUnit)(e.currentTarget.value); setError(''); }} />
              <Button type="submit" size="md" mih={44} disabled={locked || (!absent && !dong.trim()) || !(lineOnly ? line : unit).trim()}>
                {register ? '건축물대장 확인' : '준공도면 찾기'}
              </Button>
            </div>
          )}
          {error && <Text role="alert" c="danger.8" size="sm" mt="xs">{error}</Text>}
          {!register && !needsRoad && (
            <Text className="chat-unit__help" size="sm" c="var(--jippin-brand-copy)">
              {lineOnly ? (line.trim() ? '대장 확인에는 호수가 필요해요.' : '예를 들어 1203호는 03라인이에요.')
                : '호수를 입력하면 건축물대장도 확인해요.'}
            </Text>
          )}
        </form>
      )}
    </Stack>
  );
}
