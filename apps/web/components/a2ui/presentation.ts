import type { A2uiComponent, ChatMessage } from './types';
import { toSpec } from './adapt';
import { overlayKey } from './work-overlay';

/** 저장 포맷(native spec/legacy)에 관계없이 카드의 최상위 타입을 읽는다. */
export function a2uiRootType(component: unknown): string | null {
  const spec = toSpec(component);
  if (!spec) return null;

  const root = spec.elements[spec.root];
  return root && typeof root.type === 'string' ? root.type : null;
}

/**
 * 최종 결과와 상담 폼이 같은 턴에 들어온 옛/경합 메시지를 표시용으로 정규화한다.
 * JudgmentSummary 자체가 상담 CTA와 prefill 폼을 소유하므로, 함께 온
 * ConsultationHandoff는 결과를 가리고 중복 lead를 만들 수 있는 중복 UI다.
 */
export function presentTurnDynamics(
  dynamics: readonly A2uiComponent[]
): A2uiComponent[] {
  const types = dynamics.map(a2uiRootType);
  const hasJudgmentSummary = types.includes('JudgmentSummary');
  // 같은 응답에 여러 번 붙은 도면 요청이 검색을 중복 실행하지 않게 한다.
  const lastFloorplan = types.lastIndexOf('FloorplanRequest');
  return dynamics.filter((_, index) => {
    if (types[index] === 'FloorplanRequest') return index === lastFloorplan;
    return !(hasJudgmentSummary && types[index] === 'ConsultationHandoff');
  });
}

export type ThreadCard = {
  component: A2uiComponent;
  consultation?: { id: string; duplicate: boolean };
};

export function hasOverlay(cards: ThreadCard[][], key: string) {
  return cards.some((turn) => turn.some((card) => {
    const spec = toSpec(card.component);
    const root = spec?.elements[spec.root];
    return root?.type === 'FloorplanOverlay' && root.props && overlayKey(root.props) === key;
  }));
}

export function requestRevision(card: ThreadCard): string | null {
  const spec = toSpec(card.component);
  const root = spec?.elements[spec.root];
  const revision = root?.props?.work_address_revision;
  return root?.type === 'FloorplanRequest' && root.props?.prior_asset_id === null &&
    typeof revision === 'string' && revision.length > 0 ? revision : null;
}

/** 첨부 전 단독 검색 요청만 묶는다. 다른 카드와 재첨부 요청은 별도 단계다. */
function planRevision(turn: ThreadCard[]): string | null {
  return turn.length === 1 && turn[0] ? requestRevision(turn[0]) : null;
}

/** 첫 신청서를 유지해 작성 중인 입력과 성공 안내를 보존한다. 주소는 DOM에 쓰지 않는다. */
export function presentThreadCards(messages: ChatMessage[], prefix: string): ThreadCard[][] {
  const forms = new Map<string, string>();
  const rows = messages.map((message) => {
    if (message.role === 'user') return [];
    const visible = presentTurnDynamics(message.dynamics ?? (message.dynamic ? [message.dynamic] : []));
    const inTurn = new Set<string>();
    const cards: ThreadCard[] = [];
    for (const component of visible) {
      const spec = toSpec(component);
      const root = spec?.elements[spec.root];
      if (root?.type !== 'ConsultationHandoff') {
        cards.push({ component });
        continue;
      }
      const session = root.props?.from_session ?? root.props?.session_id;
      const address = root.props?.prefill_address;
      const key = JSON.stringify([
        typeof session === 'string' ? session : '',
        typeof address === 'string' ? address.trim() : '',
        root.props?.prefill_message ?? ''
      ]);
      if (inTurn.has(key)) continue;
      inTurn.add(key);
      const first = forms.get(key);
      const id = first ?? `${prefix}-consult-${forms.size}`;
      if (!first) forms.set(key, id);
      cards.push({ component, consultation: { id, duplicate: Boolean(first) } });
    }
    return cards;
  });

  // 같은 검색을 다시 제안해도 첫 검색창의 단지명·후보와 첨부 대기 파일을 유지한다.
  // 주소가 바뀐 경우에는 이전 폼을 닫는다. 기록 자체와 답변 본문은 보존한다.
  let pending: { index: number; revision: string; options?: string } | undefined;
  for (const [index, turn] of rows.entries()) {
    if (!turn.length) continue;
    const revision = planRevision(turn);
    const spec = revision === 'needs_address' && turn[0] ? toSpec(turn[0].component) : null;
    const options = spec ? JSON.stringify(spec.elements[spec.root]?.props?.address_options) : undefined;
    if (revision === null) {
      pending = undefined;
    } else if (pending?.revision === revision && (!options || options === pending.options)) {
      rows[index] = [];
    } else {
      if (pending) rows[pending.index] = [];
      pending = { index, revision, options };
    }
  }
  return rows;
}

/** 중간에 글로만 질문했다면 마지막 도면 요청으로 이어 갈 수 있다. 이후 다른 카드는 우선한다. */
export function latestPlanRequest(cards: ThreadCard[][]): number {
  for (let index = cards.length - 1; index >= 0; index--) {
    const turn = cards[index];
    if (!turn?.length) continue;
    return planRevision(turn) === null ? -1 : index;
  }
  return -1;
}

/** A new address search can supersede an earlier saved address before the next pick. */
export function awaitingAddressPick(messages: ChatMessage[]): boolean {
  const cards = presentThreadCards(messages, 'check');
  return planRevision(cards[latestPlanRequest(cards)] ?? []) === 'needs_address';
}
