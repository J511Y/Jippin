import type { SessionAddress } from '@/lib/sessions/api';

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
