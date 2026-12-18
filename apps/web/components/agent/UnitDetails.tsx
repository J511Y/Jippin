'use client';

import { Button, Checkbox, Stack, Text, TextInput } from '@mantine/core';
import { IconMapPin } from '@tabler/icons-react';
import { useContext, useId, useRef, useState } from 'react';
import type { SessionResponse } from '@/lib/sessions/api';

import { PlanUnitDraft, useChatActions } from './chat-actions';
import { PlanAddressLookup } from './PlanAddressLookup';

function building(value: string) {
  const v = value.trim().toUpperCase().replace(/\s/g, '').replace(/^제(?=[0-9])/, '').replace(/동$/, '');
  if (!/^(?:[0-9]{1,5}|[A-Z가-힣]{1,2}|[A-Z][0-9]{1,4}|[0-9]{1,4}[A-Z])$/.test(v) ||
    ['미정', '모름', '없음', '단지', '건물'].includes(v)) return '';
  return v.replace(/^0+/, '');
}

function fullUnit(value: string) {
  return /^[0-9]{3,5}$/.test(value) && Number(value) >= 101 && Number(value) % 100 !== 0;
}

function registerRequest(revision: string, block: string, absent: boolean, ho: string) {
  const label = absent ? '동 구분이 없어요.' : block + '동';
  return {
    text: label + ' ' + ho + '호예요. 건축물대장도 확인해 주세요.',
    choice: {
      ...(absent ? { dong_absent: true as const } : { building_dong: block }),
      address_revision: revision, unit_ho: ho
    }
  };
}

/** 이미 연결한 도면과 정확한 세대가 있어야 대장만 재조회할 수 있다. */
export function registerRetry(session: SessionResponse) {
  const home = session.address;
  const revision = session.work_detail_revision;
  if (session.register_state?.status !== 'failed' || !session.work_enabled || session.has_report ||
      !session.selected_floorplan_asset_id || session.floorplan_needs_refresh || !revision ||
      !home?.road_address?.trim()) return null;
  const single = home.building_identity?.dong_absent === true;
  const block = building(home.building_dong ?? '');
  const unit = home.unit_ho?.replace(/호$/, '').trim() ?? '';
  if ((single ? !!home.building_dong : !block) || !fullUnit(unit)) return null;
  return registerRequest(revision, block, single, String(Number(unit)));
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
  const [error, setError] = useState<{ field: 'dong' | 'unit' | 'send'; message: string } | null>(null);
  const hintId = useId();
  const buildingInput = useRef<HTMLInputElement>(null);
  const unitInput = useRef<HTMLInputElement>(null);

  function guide(field: 'dong' | 'unit', message: string) {
    setError({ field, message });
    (field === 'dong' ? buildingInput : unitInput).current?.focus();
  }

  const locked = disabled || !actions;
  const needsRoad = absent && !address?.road_address?.trim();
  const road = address?.road_address || address?.jibun_address;
  const apartment = address?.apartment_name;
  const name = [apartment, road].filter(Boolean).join(' · ') || '우리 집 주소';
  const street = apartment ? road?.match(/(?:^|\s)(\S+(?:로|길)\s+\d+(?:-\d+)?)(?=\s|,|$)/)?.[1] : null;

  function submit() {
    if (!actions || locked) return;
    const block = building(dong);
    if (!absent && !block) return guide('dong', '동을 적어 주세요. 동이 없으면 위에 체크해 주세요.');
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
      if (!/^[0-9]{1,2}$/.test(n) || !Number(n)) return guide('unit', '라인은 1부터 99까지 입력해 주세요.');
      const which = n.padStart(2, '0');
      if (onUnchanged && sameBuilding && !address?.unit_ho &&
          which === address?.building_identity?.unit_line) return onUnchanged();
      void actions.sendMessage(label + ' ' + which + '라인의 준공도면을 찾아 주세요.', retry,
        { ...base, unit_line: which });
    } else {
      if (!fullUnit(n))
        return guide('unit', '층을 포함해 호수를 적어 주세요. 12층 3호라면 1203이에요.');
      const ho = String(Number(n));
      if (onUnchanged && sameBuilding &&
          ho === address?.unit_ho?.replace(/호$/, '')) return onUnchanged();
      const request = registerRequest(revision, block, absent, ho);
      void actions.sendMessage(request.text, retry, request.choice);
    }
  }

  function retry() {
    setError({ field: 'send', message: '전송에 실패했지만 입력한 내용은 남아 있어요. 다시 보내 주세요.' });
  }

  const activeError = error?.field;
  return (
    <Stack gap="sm" className="chat-unit">
      <div className="chat-unit__address">
        <IconMapPin size={18} aria-hidden />
        <Text size="sm" title={name} className="chat-unit__location" data-long={editing || undefined}>
          {street && !editing ? (
            <>
              <span className="chat-unit__short"><span>{apartment}</span> · {street}</span>
              <span className="chat-unit__long">{name}</span>
            </>
          ) : name}
        </Text>
        <button className="chat-inline-link" type="button" aria-expanded={editing} disabled={locked}
          onClick={() => { setEditing(!editing); setError(null); }}>
          {editing ? '취소' : '수정'}
        </button>
      </div>
      {editing ? (
        <PlanAddressLookup register={register} disabled={locked} onPick={(text, choice) => {
          void actions?.sendMessage(text, retry, choice);
        }} />
      ) : (
        <form className="chat-unit__form" noValidate onSubmit={(e) => { e.preventDefault(); setError(null); submit(); }}>
          {!register && !needsRoad && (
            <div role="group" aria-label="입력 방식" className="chat-unit__mode">
              {['호수를 알아요', '라인만 알아요'].map((text, i) => (
                <button key={text} type="button" aria-pressed={lineOnly === (i === 1)}
                  disabled={locked} onClick={() => { setLineOnly(i === 1); setError(null); }}>
                  {text}
                </button>
              ))}
            </div>
          )}
          <div className="chat-unit__options">
            <Checkbox label="동 구분이 없어요" size="sm" disabled={locked} checked={absent}
              onChange={(e) => { setAbsent(e.currentTarget.checked); setError(null); }} />
          </div>
          {needsRoad ? (
            <Button type="submit" fullWidth size="md" mih={48} disabled={locked}>도로명주소 선택</Button>
          ) : (
            <>
              <div className="chat-unit__fields" data-single={absent || undefined}>
                {!absent && <TextInput ref={buildingInput} label="동" placeholder="예: 101" value={dong}
                  rightSection={<span aria-hidden>동</span>} rightSectionPointerEvents="none"
                  maxLength={8} disabled={locked} autoFocus={!!onUnchanged} autoComplete="off" size="md"
                  enterKeyHint="next" error={activeError === 'dong'}
                  attributes={{ input: { 'aria-describedby': activeError === 'dong' ? hintId : undefined } }}
                  onChange={(e) => { setDong(e.currentTarget.value); setError(null); }} />}
                <TextInput ref={unitInput} label={lineOnly ? '라인' : '호수'}
                  rightSection={<span aria-hidden>{lineOnly ? '라인' : '호'}</span>}
                  rightSectionPointerEvents="none" placeholder={lineOnly ? '예: 03' : '예: 1203'}
                  maxLength={7} inputMode="numeric" value={lineOnly ? line : unit}
                  autoComplete="off" autoFocus={absent && !!onUnchanged} disabled={locked} size="md" enterKeyHint="done"
                  error={activeError === 'unit'}
                  attributes={{ input: { 'aria-describedby': activeError === 'unit' ? hintId : undefined } }}
                  onChange={(e) => { (lineOnly ? setLine : setUnit)(e.currentTarget.value); setError(null); }} />
              </div>
              {(activeError === 'unit' || activeError === 'dong') ? (
                <Text id={hintId} className="chat-unit__help" role="alert" c="danger.8" size="sm">
                  {error?.message}
                </Text>
              ) : !register && (
                <Text className="chat-unit__help" size="sm" c="var(--jippin-brand-copy)">
                  {lineOnly ? (line.trim() ? '대장 확인에는 호수가 필요해요.' : '예를 들어 1203호는 03라인이에요.')
                    : '호수를 알려 주시면 건축물대장까지 함께 확인해요.'}
                </Text>
              )}
              <Button className="chat-unit__submit" type="submit" size="md" mih={48} fullWidth disabled={locked}>
                {register ? '건축물대장 확인' : '준공도면 찾기'}
              </Button>
            </>
          )}
        </form>
      )}
      {activeError === 'send' && <Text role="alert" c="danger.8" size="sm">{error?.message}</Text>}
    </Stack>
  );
}
