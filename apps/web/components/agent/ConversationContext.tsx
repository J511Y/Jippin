import type { SessionAddress, SessionResponse } from '@/lib/sessions/api';
import { selectedTargetsOf } from '@/lib/sessions/plan-selection';

import type { AnswerDraft, SelectionDraft } from './chat-actions';

export function planLineOf(address?: SessionAddress | null) {
  const block = address?.building_dong?.trim().replace(/동$/, '');
  const line = address?.building_identity?.unit_line ?? address?.unit_ho?.replace(/호$/, '').slice(-2);
  if ((!block && !address?.building_identity?.dong_absent) || !line ||
      !/^\d{1,2}$/.test(line) || !Number(line)) return '';
  return (block ? block + '동 ' : '') + line.padStart(2, '0') + '라인';
}

export function unitOf(address?: SessionAddress | null) {
  const building = address?.building_dong?.replace(/동$/, '');
  const ho = address?.unit_ho?.replace(/호$/, '');
  const line = address?.building_identity?.unit_line;
  return [
    building && building + '동', ho ? ho + '호' : line && line + '라인'
  ].filter(Boolean).join(' ');
}

/** 상담에 연결할 주소는 서버의 leads.session_address_display와 같은 순서로 읽는다. */
export function leadAddressOf(home?: SessionAddress | null) {
  if (!home) return undefined;
  return home.road_address?.trim() || home.jibun_address?.trim() ||
    [home.apartment_name, home.building_dong, home.unit_ho].map((part) => part?.trim()).filter(Boolean).join(' ');
}

/** 확인한 주소와 서버의 현재 첨부에만 연결한다. 선택을 바꾼 동안은 화면의 값을 우선한다. */
export function ConversationContext({ session, draft, answer }: {
  session: SessionResponse;
  draft: SelectionDraft | null;
  answer: AnswerDraft | null;
}) {
  const address = session.address;
  const place = address?.apartment_name || address?.road_address || address?.jibun_address;
  const unit = unitOf(address);
  const name = [place, unit].filter(Boolean).join(' ');
  const asset = session.selected_floorplan_asset_id;
  const count = !asset ? 0 : draft?.asset === asset
    ? draft.count : selectedTargetsOf(session.judgment_schema).length;
  const last = answer && session.review_form?.status === 'questions' &&
    session.review_form.revision === answer.revision ? answer : null;
  if ((!name && !asset) || session.floorplan_needs_refresh) return null;
  return (
    <ul className="chat-context" aria-label="지금 검토하는 내용">
      {name && (
        <li title={name} className="chat-context__home">
          {place && <span>{place}</span>}{place && unit && ' '}{unit}
        </li>
      )}
      {asset && <li>{session.work_attached ? '준공도면' : '첨부 도면'}{count > 0 && ' · ' + count + '곳'}</li>}
      {last && <li className="chat-context__answer" title={last.last}>답변 {last.count}개 · {last.last}</li>}
    </ul>
  );
}
