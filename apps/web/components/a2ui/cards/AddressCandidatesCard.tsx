'use client';

/**
 * A2UI `address-candidates` 카드 — 주소 후보 선택 (CMP-DIRECT).
 *
 * search_address 결과가 여럿일 때 에이전트가 방출한다. 사용자가 후보를 고르면
 * `sendMessage` 로 선택을 대화에 이어 보낸다.
 *
 * payload: { candidates: Array<{ id; road_address; jibun_address?; building_name? }> }
 *
 * 보안/검증: candidates 가 배열이고 각 원소가 최소한 `id`/`road_address` string 을
 * 가졌는지 검증한다. 형태가 어긋나면 카드 렌더러가 null 을 반환해 JSON fallback 으로
 * 떨어진다. 모든 문자열은 React 텍스트 노드로만 렌더한다.
 */

import { Group, Stack, Text, UnstyledButton } from '@mantine/core';
import { IconBuilding, IconChevronRight, IconMapPin } from '@tabler/icons-react';
import { useContext, useId, useState } from 'react';
import { trackPrecheckAddressSelect } from '@/lib/analytics/sessions-funnel';
import { PastTurn, useChatActions } from '@/components/agent/chat-actions';
import { INITIAL_ADDRESS_COUNT, useAddressExpansion } from '@/components/agent/useAddressExpansion';
import { CardHeader, CardRule, CardShell } from './CardShell';

export type AddressCandidate = {
  id: string;
  road_address: string;
  jibun_address?: string;
  building_name?: string;
};

export type AddressCandidatesPayload = {
  candidates: AddressCandidate[];
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isCandidate(value: unknown): value is AddressCandidate {
  if (!isPlainObject(value)) {
    return false;
  }
  const idOk = typeof value.id === 'string' && value.id.length > 0;
  const roadOk =
    typeof value.road_address === 'string' && value.road_address.length > 0;
  const jibunOk =
    value.jibun_address === undefined || typeof value.jibun_address === 'string';
  const nameOk =
    value.building_name === undefined ||
    typeof value.building_name === 'string';
  return idOk && roadOk && jibunOk && nameOk;
}

export function isAddressCandidatesPayload(
  payload: unknown
): payload is AddressCandidatesPayload {
  if (!isPlainObject(payload)) {
    return false;
  }
  const { candidates } = payload;
  if (!Array.isArray(candidates) || candidates.length === 0) {
    return false;
  }
  return candidates.every(isCandidate);
}

export function AddressCandidatesCard({
  payload
}: {
  payload: AddressCandidatesPayload;
}) {
  const actions = useChatActions();
  const titleId = useId();
  const past = useContext(PastTurn);
  const [reopen, setReopen] = useState(false);
  const { expanded, firstExtra, toggle } = useAddressExpansion();
  const interactive = actions !== null;
  const disabled = !interactive || (actions?.busy ?? false);

  function handleSelect(candidate: AddressCandidate) {
    if (!actions) {
      return;
    }
    const detail = candidate.building_name
      ? `${candidate.road_address} (${candidate.building_name})`
      : candidate.road_address;
    setReopen(false);
    trackPrecheckAddressSelect();
    void actions.sendMessage(`이 주소로 진행할게요: ${detail}`);
  }

  const locked = actions?.selectedFloorplanAssetId || actions?.hasReport || actions?.hasConsultation;
  if (past && (!reopen || locked)) {
    return (
      <div className="chat-complete">
        <span>주소 후보 {payload.candidates.length}곳</span>
        {!locked && (
          <button type="button" className="chat-inline-link" onClick={() => setReopen(true)}>
            바꾸기
          </button>
        )}
      </div>
    );
  }
  return (
    <CardShell accent="blueprint" labelledBy={titleId}>
      <CardHeader
        icon={<IconMapPin size={17} aria-hidden />}
        title="우리 집 주소를 골라 주세요"
        titleId={titleId}
      />

      <Stack gap={0} role="group" aria-labelledby={titleId}>
        {payload.candidates.slice(0, expanded ? undefined : INITIAL_ADDRESS_COUNT).map((candidate, index) => (
          <UnstyledButton
            key={candidate.id}
            ref={index === INITIAL_ADDRESS_COUNT ? firstExtra : undefined}
            className="a2ui-option"
            mih={48}
            data-disabled={disabled ? 'true' : undefined}
            disabled={disabled}
            onClick={() => handleSelect(candidate)}
            aria-label={`주소 선택 ${candidate.road_address} ${candidate.building_name ?? ''} ${candidate.jibun_address ?? ''}`.trim()}
          >
            <span className="a2ui-option__index" aria-hidden>
              {index + 1}
            </span>
            <Stack gap="xs" style={{ flex: 1, minWidth: 0 }}>
              <Text
                size="sm"
                fw={600}
                c="var(--jippin-brand-ink)"
                style={{
                  lineHeight: 1.35,
                  wordBreak: 'keep-all',
                  overflowWrap: 'anywhere'
                }}
              >
                {candidate.road_address}
              </Text>
              {candidate.building_name || candidate.jibun_address ? (
                <Group gap="xs" wrap="wrap">
                  {candidate.building_name ? (
                    <Group gap="xs" wrap="nowrap" align="center">
                      <IconBuilding
                        size={13}
                        aria-hidden
                        style={{
                          color: 'var(--jippin-brand-copy)',
                          flexShrink: 0
                        }}
                      />
                      <Text
                        size="xs"
                        fw={600}
                        c="var(--jippin-brand-ink)"
                        style={{ wordBreak: 'keep-all' }}
                      >
                        {candidate.building_name}
                      </Text>
                    </Group>
                  ) : null}
                  {candidate.building_name && candidate.jibun_address ? (
                    <Text size="xs" c="var(--jippin-brand-border)" aria-hidden>
                      ·
                    </Text>
                  ) : null}
                  {candidate.jibun_address ? (
                    <Text size="xs" c="var(--jippin-brand-copy)">
                      지번 {candidate.jibun_address}
                    </Text>
                  ) : null}
                </Group>
              ) : null}
            </Stack>
            <IconChevronRight
              size={16}
              aria-hidden
              className="a2ui-option__chevron"
            />
          </UnstyledButton>
        ))}
      </Stack>

      {past && <button className="chat-inline-link" type="button" onClick={() => setReopen(false)}>닫기</button>}
      {payload.candidates.length > INITIAL_ADDRESS_COUNT && (
        <button className="chat-inline-link" type="button" aria-expanded={expanded} onClick={toggle}>
          {expanded ? '접기' : '주소 ' + (payload.candidates.length - INITIAL_ADDRESS_COUNT) + '곳 더 보기'}
        </button>
      )}
      {!interactive ? (
        <>
          <CardRule />
          <Text className="a2ui-meta">
            대화 화면에서 주소를 선택할 수 있어요.
          </Text>
        </>
      ) : null}
    </CardShell>
  );
}
