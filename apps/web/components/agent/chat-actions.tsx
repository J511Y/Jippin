'use client';

/**
 * 채팅 액션 컨텍스트 (CMP-DIRECT 채팅 UX 개선).
 *
 * A2UI 동적 컴포넌트(주소 후보 선택, 도면 업로드 유도 카드 등)가 대화 흐름으로
 * 되돌아갈 수 있게, 채팅 컨테이너가 제공하는 액션을 컨텍스트로 내려 준다.
 * 카드에서 사용자가 무언가 선택/업로드하면 `sendMessage` 로 에이전트에 이어 보낸다.
 */

import { createContext, useContext } from 'react';

import type { SessionResponse } from '@/lib/sessions/api';
import type { WorkAddressChoice } from '@/lib/sessions/work-floorplans';

/** 세션 ID와 도면 상태가 모두 일치해야 대화의 도구를 복원한다. */
export function isSessionSnapshot(row: SessionResponse, sessionId: string) {
  const asset = row.selected_floorplan_asset_id;
  if (row.id !== sessionId) return false;
  if (asset === null) return !row.work_attached;
  return typeof asset === 'string' && asset.trim().length > 0 && !row.floorplan_needs_refresh;
}

/** 응답에 두 목록이 모두 있어야 한다. 분석 전이거나 조회하지 못한 경우는 제외한다. */
export function hasNoPlanTargets(session?: SessionResponse) {
  const schema = session?.judgment_schema;
  return Array.isArray(schema?.wall_objects) && schema.wall_objects.length === 0 &&
    Array.isArray(schema?.window_objects) && schema.window_objects.length === 0;
}

export type SelectionDraft = { asset: string; count: number };
export type AnswerDraft = { revision: string; last: string; count: number };

export interface ChatActions {
  /** 대화 안에서만 쓰는 임시 선택과 확대 상태. 대화/서버로 보내지 않는다. */
  expandedPlan?: string | null;
  setExpandedPlan?: (id: string | null) => void;
  setSelectionDraft?: (selection: SelectionDraft | null) => void;
  setAnswerDraft?: (answer: AnswerDraft | null) => void;
  /** 현재 세션 ID. */
  sessionId: string;
  session?: SessionResponse;
  /** 사용자를 대신해 에이전트에 메시지를 보낸다(카드의 선택/완료를 대화로 이어 줌). */
  sendMessage: (text: string, onFailure?: () => void, choice?: WorkAddressChoice) => void | Promise<void>;
  /** 세션 메타(도면 첨부 여부 등)를 다시 읽어 상위 상태를 갱신한다. */
  refreshSession?: () => void | Promise<void>;
  /** 스트리밍 중 여부 — 카드가 액션 버튼 비활성 판단에 쓴다. */
  busy: boolean;
  /**
   * 현재 세션의 선택 도면 asset id(없으면 null, 아직 조회 전이면 undefined).
   * 업로드/교체 후 refreshSession 이 갱신한다 — 스레드에 도면 카드가 여러 장일 때,
   * 한 카드의 업로드를 **다른 카드들도** 이 값 변화로 감지해 상태를 재조정한다
   * (#floorplan-cards-broadcast). 값을 못 주는 호스트(테스트 등)에서는 카드가
   * 자체 조회로 폴백한다.
   */
  selectedFloorplanAssetId?: string | null;
  /**
   * 세션에 리포트(영속 판정)가 준비됐는지 — 호스트가 `getSession().has_report` 를 브로드
   * 캐스트한다. 결과 카드가 '리포트 보기' 1차 액션을 띄울지 판단하는 데 쓴다. 값을 못 주는
   * 호스트(테스트·미리보기)에서는 카드가 payload.rule_backed 로 폴백한다.
   */
  hasReport?: boolean;
  /** 현재 대화에 이전 상담 접수 기록이 있음. 개별 카드의 제출 여부와는 별개다. */
  hasConsultation?: boolean;
  /**
   * 세션의 도면 교체 이력(단건 GET 의 floorplan_replaced) — 스탬프 없는 옛 결과 카드가 리포트
   * 링크를 띄워도 되는지 판단하는 데 쓴다. undefined = 아직 모름(조회 전/실패).
   */
  floorplanReplaced?: boolean;
  /**
   * 미리보기 전용 — true 면 도면 카드가 업로드/등록/전송을 실제로 하지 않고 첨부 완료
   * 상태만 재현한다. `/a2ui-preview` 는 공개 경로라 익명 세션 발급·잘못된 session_id 로의
   * 업로드 호출(422)이 일어나면 안 된다. 실서비스 호스트(SessionChat)는 설정하지 않는다.
   */
  simulateUploads?: boolean;
}

const ChatActionsContext = createContext<ChatActions | null>(null);

export const ChatActionsProvider = ChatActionsContext.Provider;

/** 새 요청, 이미 열어 둔 최신 검색, 고객이 명시적으로 재개한 검색만 활성화한다. */
export const CurrentAssistantTurn = createContext(false);

/** 대화에서 지나간 턴만 접는다. 미리보기와 단독 화면은 항상 펼친다. */
export const PastTurn = createContext(false);

// A draft only pre-fills the visible form. Submission always uses the current
// server revision, and the resident can edit or discard either value.
export const PlanUnitDraft = createContext<{ dong?: string; line?: string }>({});

/** 채팅 컨텍스트 밖에서 호출되면 액션이 없으므로 null 을 돌려준다(카드가 안전 처리). */
export function useChatActions(): ChatActions | null {
  return useContext(ChatActionsContext);
}
