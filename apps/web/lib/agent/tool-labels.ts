/**
 * 도구 활동 화이트라벨 (CMP-DIRECT 채팅 UX 개선).
 *
 * 에이전트 SSE `tool_step` 이벤트의 `tool_name` 은 내부 식별자(write_todos,
 * confirm_address 등)다. 사용자에겐 생활어 라벨/문구로 바꿔 "지금 무엇을 하고 있는지"
 * 를 안심되게 보여 준다. 백엔드가 `summary`(사람이 읽는 요약)를 주면 그걸 우선 쓴다.
 */

export interface ToolDisplay {
  /** 짧은 명사 라벨 (예: "주소 확인"). */
  label: string;
  /** 진행 중 문구 (예: "주소를 확인하고 있어요"). */
  active: string;
  /** 완료 문구 (예: "주소 확인 완료"). */
  done: string;
  /** true 면 활동 UI 에 노출하지 않는다(순수 내부 단계). */
  hidden?: boolean;
}

const TOOL_DISPLAY: Record<string, ToolDisplay> = {
  search_address: {
    label: '주소 검색',
    active: '입력한 지역에서 주소 후보를 찾고 있어요',
    done: '주소 검색을 마쳤어요'
  },
  confirm_address: {
    label: '주소 확인',
    active: '주소를 확인하고 있어요',
    done: '주소를 확인했어요'
  },
  // 내부 보유 도면 조회는 2026-09 부터 에이전트에 등록되지 않는다(카탈로그 미적재 —
  // "보유 도면 없음" 답변이 상담 인력의 답과 어긋나 신뢰를 깎던 문제). 라벨은 그 이전
  // 세션의 활동 이력을 렌더하기 위해 남겨 둔다.
  lookup_floorplan_candidates: {
    label: '보유 도면 확인',
    active: '주소에 맞는 준공도면을 찾고 있어요',
    done: '보유 도면을 확인했어요'
  },
  check_building_register: {
    label: '건축물대장 조회',
    active: '입력한 세대의 건축물대장을 조회하고 있어요',
    done: '건축물대장 조회를 시작했어요'
  },
  get_building_register: {
    label: '건축물대장 확인',
    active: '신청한 건축물대장을 확인하고 있어요',
    done: '신청한 건축물대장을 확인했어요'
  },
  show_floorplan_overlay: {
    label: '도면 열기',
    active: '분석한 도면을 불러오고 있어요',
    done: '분석한 도면을 열었어요'
  },
  segment_floorplan: {
    label: '도면 분석',
    active: '도면에서 벽과 창호를 찾고 있어요',
    done: '도면 분석을 마쳤어요'
  },
  evaluate_rules: {
    label: '사전검토',
    active: '고른 곳에 적용되는 철거 기준을 확인하고 있어요',
    done: '선택한 곳의 사전검토를 마쳤어요'
  },
  emit_ui_component: {
    label: '결과 정리',
    active: '결과를 정리하고 있어요',
    done: '결과를 정리했어요'
  },
  search_knowledge: {
    label: '안내 자료 확인',
    active: '집핀 안내 자료를 찾아보고 있어요',
    done: '안내 자료를 확인했어요'
  },
  get_district_guide: {
    label: '지역 준비사항 확인',
    active: '이 지역의 준비사항을 확인하고 있어요',
    done: '지역 준비사항을 확인했어요'
  },
  estimate_fire_cost: {
    label: '예상 금액 계산',
    active: '예상 금액을 계산하고 있어요',
    done: '예상 금액을 계산했어요'
  },
  // 카드 방출 도구 — 카드 자체가 보이는 결과라 활동 타임라인엔 숨긴다.
  emit_floorplan_request: { label: '', active: '', done: '', hidden: true },
  emit_address_candidates: { label: '', active: '', done: '', hidden: true },
  emit_judgment_summary: { label: '', active: '', done: '', hidden: true },
  // 답변 아래 추천 질문 — 버튼으로 따로 보이므로 작업 단계로는 숨긴다.
  suggest_followups: { label: '', active: '', done: '', hidden: true },
  // 순수 내부 결정 단계 — 사용자에게 노출할 의미가 없어 숨긴다.
  set_completion_decision: { label: '', active: '', done: '', hidden: true },
  // deepagents 내장 계획 도구 — 할 일은 활동 목록에 따로 보여 주므로 활동 타임라인엔
  // 중복 노출하지 않는다(hidden). label/문구는 폴백/접근성용으로 남겨 둔다.
  write_todos: {
    label: '작업 계획',
    active: '필요한 작업을 정리하고 있어요',
    done: '작업 계획을 정리했어요',
    hidden: true
  },
  // 클라이언트 전용 의사 단계(서버 도구 아님) — useAgentStream 이 새로고침/다른 탭 전의
  // 활성 런이 끝나길 기다리는 동안(#wait-active-run) 활동 타임라인에 올리는 한 줄.
  wait_active_run: {
    label: '이전 요청 처리',
    active: '이전 요청을 아직 처리하고 있어요. 끝나는 대로 이어서 진행할게요',
    done: '이전 요청 처리를 마쳤어요'
  }
};

// 목록에 없는 도구는 숨긴다 — 고객에게 뜻이 통하는 이름을 붙인 단계만 보여 준다.
// 새 도구(내부 보조 도구, deepagents 내장 도구 포함)가 "처리하고 있어요" 같은 뜻 없는
// 줄로 새어 나오지 않게 하는 기본값이다. 보여 줄 단계는 위 표에 문구와 함께 등록한다.
const FALLBACK: ToolDisplay = {
  label: '처리',
  active: '필요한 작업을 처리하고 있어요',
  done: '처리를 마쳤어요',
  hidden: true
};

/** 길게는 1분쯤 걸리는 도면 분석 — 대기 시간 안내를 붙이는 유일한 단계다. */
export const ANALYSIS_TOOL = 'segment_floorplan';

/** 한 번 실패한 작업을 같은 턴에서 다시 시작했을 때의 문구. */
export function toolRetryText(toolName: string): string {
  if (toolName === ANALYSIS_TOOL) return '분석이 길어져 도면을 다시 분석하고 있어요';
  const { label } = toolDisplay(toolName);
  return `${label || '처리'} 단계를 다시 시도하고 있어요`;
}

export function toolDisplay(toolName: string): ToolDisplay {
  return Object.hasOwn(TOOL_DISPLAY, toolName) ? TOOL_DISPLAY[toolName]! : FALLBACK;
}

export type ToolStepStatus = 'started' | 'succeeded' | 'failed';

/**
 * 활동 한 줄에 보여 줄 문구를 만든다. 백엔드 `summary`(생활어)가 있으면 우선 사용하고,
 * 없으면 화이트라벨 문구로 폴백한다. 실패는 명확히 알린다.
 */
export function toolStepText(
  toolName: string,
  status: ToolStepStatus,
  summary?: string | null,
  planLine?: string
): string {
  const display = toolDisplay(toolName);
  if (status === 'failed') {
    if (toolName === 'check_building_register' || toolName === 'get_building_register') {
      return '건축물대장을 아직 확인하지 못했어요';
    }
    if (toolName === 'segment_floorplan') return '첨부한 도면의 분석을 마치지 못했어요';
    return `${display.label || '처리'} 단계를 마치지 못했어요`;
  }
  const detail = typeof summary === 'string' ? summary.trim() : '';
  if (display !== FALLBACK && detail && !/[_{}]|https?:/i.test(detail)) return detail;
  if (status === 'succeeded') return display.done;
  return toolName === 'segment_floorplan' && planLine
    ? `${planLine} ${display.active}` : display.active;
}
