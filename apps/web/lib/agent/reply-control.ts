/** 응답 헤더로 확인한 이번 전송만 취소한다. 저장된 resume id나 다른 탭의 active id는 사용하지 않는다. */
export function createReplyControl(controller: AbortController, runsUrl: string) {
  let ending: Promise<string> | null = null;
  let target: { id: string; token: string } | null = null;
  let awaiting: Promise<void> | undefined;
  let arrived: (() => void) | undefined;
  let posted = false;
  let unclaimed = false;
  let finished = false;

  async function interrupt(): Promise<string> {
    // 서버는 스트림 시작 직전 헤더에 id를 준다. 바로 누른 경우도 그 응답까지만 기다린다.
    if (awaiting) {
      let timer: ReturnType<typeof setTimeout> | undefined;
      await Promise.race([
        awaiting,
        new Promise<void>((resolve) => { timer = setTimeout(resolve, 4000); })
      ]);
      clearTimeout(timer);
    }
    const owned = unclaimed ? null : target;
    controller.abort();
    if (finished) return '이미 답변이 끝났어요.';
    if (!posted) return '이번 요청을 멈췄어요.';
    const unknown = '답변 표시를 멈췄어요. 서버에서 진행한 작업은 대화를 다시 열어 확인해 주세요.';
    if (!owned) return unknown;
    try {
      const signal = AbortSignal.timeout(5000);
      const res = await fetch(runsUrl + '/' + encodeURIComponent(owned.id) + '/interrupt', {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + owned.token },
        signal
      });
      if (!res.ok) return unknown;
      const row: { id?: string; status?: string } = await res.json();
      if (row?.id !== owned.id) return unknown;
      if (row.status === 'cancelled') return '답변을 멈췄어요.';
      if (row.status === 'succeeded') {
        finished = true;
        return '이미 답변이 끝났어요. 대화를 다시 열어 확인해 주세요.';
      }
      return unknown;
    } catch {
      return unknown;
    }
  }

  return {
    get stopped() { return ending !== null; },
    get stopResult() { return ending; },
    get id() { return target?.id; },
    get completed() { return finished; },
    stop() { return ending ??= interrupt(); },
    beforeSend(url: string) {
      controller.signal.throwIfAborted();
      posted = true;
      // resume 헤더는 서버가 기존 실행을 점유하기 전에 도착한다. 다른 탭이
      // 먼저 점유했을 수도 있어 이 스트림의 실제 작업 이벤트가 와야 취소할 수 있다.
      unclaimed = url !== runsUrl;
      target = null;
      finished = false;
      awaiting = new Promise<void>((resolve) => { arrived = resolve; });
    },
    afterSend(res: Response | undefined, token: string) {
      const id = res?.ok ? res.headers.get('X-Agent-Run-Id') : null;
      target = id && /^[a-zA-Z0-9_-]+$/.test(id) ? { id, token } : null;
      arrived?.();
      arrived = undefined;
      awaiting = undefined;
    },
    claimed() { unclaimed = false; },
    done(conflict: boolean) {
      finished = !conflict;
      posted = !conflict;
      target = null;
    }
  };
}
