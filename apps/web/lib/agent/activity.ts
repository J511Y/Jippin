/**
 * 한 턴의 작업 단계 정리 — 다시 시도해 끝난 작업의 옛 실패를 남기지 않는다.
 *
 * 에이전트는 도면 분석이 시간 안에 끝나지 않으면 같은 턴에서 한 번 더 시도한다. 두 시도를
 * 따로 적으면 분석이 끝난 뒤에도 "작업 2개 중 1개를 마치지 못했어요"가 남아, 고객은
 * 결과를 믿어도 되는지 알 수 없다.
 */

type Step = { status: 'started' | 'succeeded' | 'failed' };

/** 같은 작업이 뒤에서 성공했으면 그 앞의 실패는 지운다. key 는 작업을 가르는 이름. */
export function dropSupersededFailures<T extends Step>(steps: T[], key: (step: T) => string): T[] {
  return steps.filter((step, index) => step.status !== 'failed' ||
    !steps.slice(index + 1).some((later) => later.status === 'succeeded' && key(later) === key(step)));
}

/** 이 작업이 이번 턴에서 이미 한 번 실패했는지 — 다시 시도 중임을 알릴 때 쓴다. */
export function failedBefore<T extends Step>(steps: T[], key: (step: T) => string, name: string): boolean {
  return steps.some((step) => step.status === 'failed' && key(step) === name);
}

/** 도면 분석이 보통 걸리는 시간(초). 운영 실측 50~55초. */
export const TYPICAL_ANALYSIS_SECONDS = 60;

export function elapsedLabel(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return s < 60 ? `${s}초 지났어요` : `${Math.floor(s / 60)}분 ${s % 60}초 지났어요`;
}

/**
 * 도면 분석을 기다리는 동안 보여 줄 안내. 실제 진행률은 서버가 알려 주지 않으므로
 * 막대는 보통 걸리는 시간에 견준 경과만 나타내고, 끝나기 전에는 가득 채우지 않는다.
 */
export function analysisWait(elapsedSeconds: number, retry: boolean): { note: string; progress: number } {
  const elapsed = Math.max(0, elapsedSeconds);
  const late = elapsed > TYPICAL_ANALYSIS_SECONDS * 1.25;
  return {
    note: late ? '평소보다 오래 걸리고 있어요. 끝나는 대로 이어서 보여 드릴게요.'
      : retry ? '처음 분석이 길어져 한 번 더 하고 있어요. 보통 1분 안팎 걸려요.'
      : '보통 1분 안팎 걸려요.',
    progress: Math.min(0.95, elapsed / TYPICAL_ANALYSIS_SECONDS)
  };
}

/**
 * 서버가 스스로 다시 시도한다고 알리는 진행 안내인지. 도면 분석은 응답 시간 초과 때 실패를
 * 알리기 전에 한 번 더 시도하고 "분석이 오래 걸려 한 번 더 시도하고 있어요"를 보낸다.
 */
export function isRetryNotice(summary: unknown): boolean {
  return typeof summary === 'string' && /한 번 더 시도|다시 시도/.test(summary);
}
