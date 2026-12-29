'use client';

import { Button, Group, Stack, Text, TextInput, UnstyledButton } from '@mantine/core';
import { IconChevronRight } from '@tabler/icons-react';
import { useId, useRef, useState } from 'react';
import { searchAddress, type AddressItem } from '@/lib/leads/api';
import { distinguishingLine, repeatedNames } from '@/lib/agent/address-rows';
import type { WorkAddressChoice } from '@/lib/sessions/work-floorplans';
import { INITIAL_ADDRESS_COUNT, useAddressExpansion } from './useAddressExpansion';

type PlanAddressPick = (text: string, choice: WorkAddressChoice) => void;

export function PlanAddressLookup({ disabled, onPick, initialOptions, firstScreen = false, register = false }: {
  disabled: boolean;
  onPick: PlanAddressPick;
  initialOptions?: { road_address: string; apartment_name?: string; buildings?: string }[];
  firstScreen?: boolean;
  register?: boolean;
}) {
  const [keyword, setKeyword] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const hint = useId();
  const [invalid, setInvalid] = useState(false);
  const [items, setItems] = useState<(Pick<AddressItem, 'road_addr_part1' | 'bd_nm'> & { jibun_addr?: string | null; det_bd_nm?: string | null })[]>(() =>
    (Array.isArray(initialOptions) ? initialOptions : []).flatMap((item) =>
      typeof item?.road_address === 'string' && item.road_address.trim()
        ? [{ road_addr_part1: item.road_address, bd_nm: typeof item.apartment_name === 'string' ? item.apartment_name : null,
            det_bd_nm: typeof item.buildings === 'string' ? item.buildings : null }]
        : []
    ).slice(0, 10));
  const [editing, setEditing] = useState(() => !items.length);
  const { expanded, firstExtra, toggle, collapse } = useAddressExpansion();
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState('');
  const locked = disabled || loading;
  // 같은 단지 이름이 여러 줄이면(동마다 주소가 다른 큰 단지) 그 주소의 동 목록이나 지번을
  // 한 줄 더 보여 줘 가려낼 수 있게 한다.
  const repeated = repeatedNames(items.map((item) => item.bd_nm));
  async function lookup() {
    const query = keyword.trim();
    if (locked) return;
    if (query.length < 2) {
      setInvalid(true);
      input.current?.focus();
      return;
    }
    setInvalid(false);
    setLoading(true);
    setItems([]);
    setNotice('');
    try {
      const result = await searchAddress(query);
      const seen = new Set<string>();
      const valid = result.items.filter((item) => {
        const road = item.road_addr_part1?.trim();
        const key = JSON.stringify([road, item.bd_nm?.trim() || '']);
        if (!road || seen.has(key)) return false;
        seen.add(key);
        return true;
      });
      setItems(valid.slice(0, 10));
      collapse();
      if (!valid.length) setNotice('검색 결과가 없어요. 지역과 아파트 이름을 함께 적어 주세요.');
      else if (result.total_count > valid.length || valid.length > 10) setNotice('동네 이름을 더하면 결과를 좁힐 수 있어요.');
    } catch {
      setNotice(firstScreen
        ? '지금은 주소 검색이 어려워요. 다시 시도하거나 질문으로 돌아가 주소를 적어 주세요.'
        : '지금은 주소 검색이 어려워요. 채팅에 주소를 직접 적어 주세요.');
    } finally {
      setLoading(false);
    }
  }
  return (
    <Stack gap="xs" className="chat-address">
      {editing && <form onSubmit={(event) => { event.preventDefault(); void lookup(); }}>
        <Group wrap="nowrap" align="flex-end" gap="xs" className="chat-address__form">
          <TextInput
            ref={input}
            label="지역과 아파트 이름"
            error={invalid}
            attributes={{ input: { 'aria-describedby': invalid ? hint : undefined } }}
            autoFocus={firstScreen || Boolean(initialOptions?.length)}
            enterKeyHint="search"
            maxLength={100}
            placeholder="예: 송파구 파크리오"
            autoComplete="off"
            value={keyword}
            size="md"
            style={{ flex: 1, minWidth: 0 }}
            styles={{ input: { minHeight: 48 } }}
            disabled={locked}
            onChange={(event) => {
              setKeyword(event.currentTarget.value);
              setInvalid(false);
              setItems([]);
              setNotice('');
            }}
          />
          <Button
            type="submit"
            variant="filled"
            size="md"
            mih={48}
            aria-busy={loading}
            disabled={locked}
          >
            주소 찾기
          </Button>
        </Group>
        {invalid && <Text id={hint} role="alert" c="danger.8" size="sm" mt="xs">
          지역이나 아파트 이름을 두 글자 이상 적어 주세요.
        </Text>}
      </form>}
      {(loading || notice) && (
        <Text size="sm" role="status">{loading ? '주소를 찾고 있어요.' : notice}</Text>
      )}
      {editing && items.length > 0 && !firstScreen && (
        <Text size="sm" role="status">우리 집 주소를 선택해 주세요.</Text>
      )}
      {items.length > 0 && (
        <ul className="chat-address__results" aria-label="주소 검색 결과">
          {items.slice(0, expanded ? 10 : INITIAL_ADDRESS_COUNT).map((item, index) => {
            const road = item.road_addr_part1.trim();
            const name = item.bd_nm?.trim();
            // 도로명주소가 이미 건물 이름을 달고 오면 한 번만 적는다.
            const label = name && !road.endsWith(`(${name})`) ? `${road} (${name})` : road;
            const more = name && repeated.has(name) ? distinguishingLine({ buildings: item.det_bd_nm, jibun: item.jibun_addr }) : '';
            return (
              <li key={label}>
                <UnstyledButton
                  ref={index === INITIAL_ADDRESS_COUNT ? firstExtra : undefined}
                  type="button"
                  className="a2ui-option"
                  aria-label={label}
                  disabled={locked}
                  onClick={() => {
                    onPick(register ? `건축물대장 주소를 선택했어요. ${label}` : `우리 집 주소예요. ${label}`, {
                      road_address: road,
                      ...(name ? { apartment_name: name } : {})
                    });
                  }}
                >
                  <span className="chat-address__result">
                    {name && <strong>{name}</strong>}
                    <span>{road}</span>
                    {more && <span className="chat-address__more">{more}</span>}
                  </span>
                  <IconChevronRight className="a2ui-option__chevron" size={18} aria-hidden />
                </UnstyledButton>
              </li>
            );
          })}
        </ul>
      )}
      {(items.length > INITIAL_ADDRESS_COUNT || !editing) && (
        <Group gap="xs" justify="space-between">
          {items.length > INITIAL_ADDRESS_COUNT && (
            <button type="button" className="chat-inline-link" data-flush disabled={locked}
              aria-expanded={expanded} onClick={toggle}>
              {expanded ? '접기' : '주소 ' + (items.length - INITIAL_ADDRESS_COUNT) + '곳 더 보기'}
            </button>
          )}
          {!editing && (
            <button type="button" className="chat-inline-link" disabled={locked}
              onClick={() => { setItems([]); setEditing(true); collapse(); }}>
              다른 주소 찾기
            </button>
          )}
        </Group>
      )}
    </Stack>
  );
}
