import { describe, expect, it } from 'vitest';

import { toolDisplay, toolStepText } from './tool-labels';

describe('toolStepText', () => {
  it('진행 중에는 서버가 보낸 세부 분석 안내를 우선한다', () => {
    expect(
      toolStepText(
        'segment_floorplan',
        'started',
        '벽의 종류와 도면 구성을 확인하고 있어요',
      ),
    ).toBe('벽의 종류와 도면 구성을 확인하고 있어요');
  });

  it('세부 안내가 없으면 기존 생활어 문구로 폴백한다', () => {
    expect(toolStepText('segment_floorplan', 'started')).toBe('도면에서 벽과 창호를 찾고 있어요');
    expect(toolStepText('segment_floorplan', 'started', null, '101동 03라인'))
      .toBe('101동 03라인 도면에서 벽과 창호를 찾고 있어요');
    expect(toolStepText('segment_floorplan', 'failed', 'SECRET_TECHNICAL_MESSAGE'))
      .toBe('첨부한 도면의 분석을 마치지 못했어요');
    expect(toolStepText('constructor', 'started', 'raw')).toBe('필요한 작업을 처리하고 있어요');
    expect(toolStepText('internal_x', 'started', '정보 invalid_data')).not.toContain('invalid');
  });

  it('이름을 붙이지 않은 도구와 내부 단계는 작업 줄로 보이지 않는다', () => {
    for (const name of ['suggest_followups', 'write_todos', 'set_completion_decision',
      'emit_address_candidates', 'some_future_tool', 'constructor']) {
      expect(toolDisplay(name).hidden, name).toBe(true);
    }
    for (const name of ['search_address', 'confirm_address', 'check_building_register',
      'get_building_register', 'segment_floorplan', 'show_floorplan_overlay', 'evaluate_rules',
      'search_knowledge', 'estimate_fire_cost', 'get_district_guide']) {
      expect(toolDisplay(name).hidden, name).toBeFalsy();
      for (const status of ['started', 'succeeded', 'failed'] as const) {
        expect(toolStepText(name, status)).not.toMatch(/[a-z_]{3,}|처리/);
      }
    }
    expect(toolStepText('get_building_register', 'failed')).toBe('건축물대장을 아직 확인하지 못했어요');
  });
});
