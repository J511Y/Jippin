'use client';

import { Button, Group, Stack, Text, TextInput, UnstyledButton } from '@mantine/core';
import { IconChevronRight } from '@tabler/icons-react';
import { useState } from 'react';
import { searchAddress, type AddressItem } from '@/lib/leads/api';
import type { WorkAddressChoice } from '@/lib/sessions/work-floorplans';

type PlanAddressPick = (text: string, choice: WorkAddressChoice) => void;

export function PlanAddressLookup({ disabled, onPick, firstScreen = false, register = false }: {
  disabled: boolean;
  onPick: PlanAddressPick;
  firstScreen?: boolean;
  register?: boolean;
}) {
  const [keyword, setKeyword] = useState('');
  const [items, setItems] = useState<AddressItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState('');
  const locked = disabled || loading;
  async function lookup() {
    const query = keyword.trim();
    if (locked || query.length < 2) return;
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
      setItems(valid.slice(0, 5));
      if (!valid.length) setNotice('검색 결과가 없어요. 지역과 아파트 이름을 함께 적어 주세요.');
      else if (valid.length > 5 || (valid.length === 5 && result.total_count > 5)) setNotice('처음 5곳을 보여 드려요. 동네 이름을 더하면 결과를 좁힐 수 있어요.');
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
      <form onSubmit={(event) => { event.preventDefault(); void lookup(); }}>
        <Group wrap="nowrap" align="flex-end" gap="xs">
          <TextInput
            label="지역과 아파트 이름"
            autoFocus={firstScreen}
            enterKeyHint="search"
            maxLength={100}
            placeholder="예) 송파구 파크리오"
            autoComplete="off"
            value={keyword}
            size="md"
            style={{ flex: 1, minWidth: 0 }}
            styles={{ input: { minHeight: 44 } }}
            disabled={locked}
            onChange={(event) => {
              setKeyword(event.currentTarget.value);
              setItems([]);
              setNotice('');
            }}
          />
          <Button
            type="submit"
            variant="filled"
            size="md"
            mih={44}
            aria-busy={loading}
            disabled={locked || keyword.trim().length < 2}
          >
            주소 찾기
          </Button>
        </Group>
      </form>
      {(loading || notice) && (
        <Text size="sm" role="status">{loading ? '주소를 찾고 있어요.' : notice}</Text>
      )}
      {items.length > 0 && !firstScreen && (
        <Text size="sm" role="status">우리 집 주소를 선택해 주세요.</Text>
      )}
      {items.length > 0 && (
        <ul className="chat-address__results" aria-label="주소 검색 결과">
          {items.map((item) => {
            const road = item.road_addr_part1.trim();
            const name = item.bd_nm?.trim();
            const label = name ? `${road} (${name})` : road;
            return (
              <li key={label}>
                <UnstyledButton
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
                  </span>
                  <IconChevronRight className="a2ui-option__chevron" size={18} aria-hidden />
                </UnstyledButton>
              </li>
            );
          })}
        </ul>
      )}
    </Stack>
  );
}
