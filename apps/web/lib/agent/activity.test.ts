import { describe, expect, it } from 'vitest';

import { dropSupersededFailures, failedBefore } from './activity';

type Step = { tool: string; status: 'started' | 'succeeded' | 'failed' };
const tool = (step: Step) => step.tool;

describe('dropSupersededFailures', () => {
  it('다시 시도해 성공한 작업의 앞선 실패를 지운다', () => {
    const steps: Step[] = [
      { tool: 'segment_floorplan', status: 'failed' },
      { tool: 'segment_floorplan', status: 'succeeded' }
    ];
    expect(dropSupersededFailures(steps, tool)).toEqual([{ tool: 'segment_floorplan', status: 'succeeded' }]);
  });

  it('끝내 성공하지 못한 실패와 다른 작업의 실패는 남긴다', () => {
    const steps: Step[] = [
      { tool: 'check_building_register', status: 'failed' },
      { tool: 'segment_floorplan', status: 'failed' },
      { tool: 'segment_floorplan', status: 'started' },
      { tool: 'evaluate_rules', status: 'succeeded' }
    ];
    expect(dropSupersededFailures(steps, tool)).toEqual(steps);
  });

  it('성공한 뒤에 다시 실패한 것은 지우지 않는다', () => {
    const steps: Step[] = [
      { tool: 'segment_floorplan', status: 'succeeded' },
      { tool: 'segment_floorplan', status: 'failed' }
    ];
    expect(dropSupersededFailures(steps, tool)).toEqual(steps);
  });
});

describe('failedBefore', () => {
  it('같은 작업의 실패가 있을 때만 다시 시도로 본다', () => {
    const steps: Step[] = [{ tool: 'segment_floorplan', status: 'failed' }];
    expect(failedBefore(steps, tool, 'segment_floorplan')).toBe(true);
    expect(failedBefore(steps, tool, 'evaluate_rules')).toBe(false);
  });
});

describe('analysisWait', () => {
  it('처음에는 보통 걸리는 시간을 알린다', async () => {
    const { analysisWait } = await import('./activity');
    expect(analysisWait(5, false)).toEqual({ note: '보통 1분 안팎 걸려요.', progress: 5 / 60 });
  });

  it('다시 시도 중이면 그 사실을 먼저 알린다', async () => {
    const { analysisWait } = await import('./activity');
    expect(analysisWait(10, true).note).toBe('처음 분석이 길어져 한 번 더 하고 있어요. 보통 1분 안팎 걸려요.');
  });

  it('보통보다 길어지면 안내를 바꾸고 막대는 가득 채우지 않는다', async () => {
    const { analysisWait } = await import('./activity');
    const late = analysisWait(90, false);
    expect(late.note).toBe('평소보다 오래 걸리고 있어요. 끝나는 대로 이어서 보여 드릴게요.');
    expect(late.progress).toBe(0.95);
  });

  it('경과 시간을 분·초로 읽는다', async () => {
    const { elapsedLabel } = await import('./activity');
    expect(elapsedLabel(23.9)).toBe('23초 지났어요');
    expect(elapsedLabel(75)).toBe('1분 15초 지났어요');
  });
});

describe('isRetryNotice', () => {
  it('서버의 자동 재시도 안내를 알아본다', async () => {
    const { isRetryNotice } = await import('./activity');
    expect(isRetryNotice('분석이 오래 걸려 한 번 더 시도하고 있어요')).toBe(true);
    expect(isRetryNotice('도면에서 벽과 공간을 찾고 있어요')).toBe(false);
    expect(isRetryNotice(null)).toBe(false);
  });
});
