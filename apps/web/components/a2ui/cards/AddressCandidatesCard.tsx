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
import { IconChevronRight, IconMapPin } from '@tabler/icons-react';
import { useContext, useId, useState } from 'react';
import { trackPrecheckAddressSelect } from '@/lib/analytics/sessions-funnel';
import { PastTurn, useChatActions } from '@/components/agent/chat-actions';
import { INITIAL_ADDRESS_COUNT, useAddressExpansion } from '@/components/agent/useAddressExpansion';
import { distinguishingLine, repeatedNames } from '@/lib/agent/address-rows';
import { CardHeader, CardRule, CardShell } from './CardShell';

export type AddressCandidate = {
  id: string;
  road_address: string;
  jibun_address?: string;
  building_name?: string;
  /** 그 주소에 속한 동 목록. 서버가 줄 때만 온다. */
  buildings?: string;
  det_bd_nm?: string | null;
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
  const more = payload.candidates.length > INITIAL_ADDRESS_COUNT;
  // 같은 단지 이름이 여러 줄이면 지번까지 보여 줘 가려낼 수 있게 한다.
  const repeated = repeatedNames(payload.candidates.map((candidate) => candidate.building_name));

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
            data-disabled={disabled ? 'true' : undefined}
            disabled={disabled}
            onClick={() => handleSelect(candidate)}
            aria-label={`주소 선택 ${candidate.road_address} ${candidate.building_name ?? ''} ${candidate.jibun_address ?? ''}`.trim()}
          >
            {/* 직접 검색한 주소 목록(PlanAddressLookup)과 같은 행 모양이다. 건물명이 없으면 지번으로 구분한다. */}
            <span className="chat-address__result">
              <strong>{candidate.building_name || candidate.road_address}</strong>
              {candidate.building_name
                ? <span>{candidate.road_address}</span>
                : candidate.jibun_address && <span>지번 {candidate.jibun_address}</span>}
              {candidate.building_name && repeated.has(candidate.building_name.trim()) && (() => {
                const more = distinguishingLine({
                  buildings: [candidate.buildings, candidate.det_bd_nm].find((v) => typeof v === 'string' && v.trim()),
                  jibun: candidate.jibun_address
                });
                return more && <span className="chat-address__more">{more}</span>;
              })()}
            </span>
            <IconChevronRight size={18} aria-hidden className="a2ui-option__chevron" />
          </UnstyledButton>
        ))}
      </Stack>

      {(more || past) && (
        <Group gap="xs" justify="space-between">
          {more && (
            <button className="chat-inline-link" data-flush type="button" aria-expanded={expanded} onClick={toggle}>
              {expanded ? '접기' : '주소 ' + (payload.candidates.length - INITIAL_ADDRESS_COUNT) + '곳 더 보기'}
            </button>
          )}
          {past && (
            <button className="chat-inline-link" data-flush={!more || undefined} type="button" onClick={() => setReopen(false)}>
              닫기
            </button>
          )}
        </Group>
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
