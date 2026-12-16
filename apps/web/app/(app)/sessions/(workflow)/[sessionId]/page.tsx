'use client';

/**
 * 사전검토 세션 상세 (CMP-DIRECT 대화형 UX 재설계).
 *
 * 진행 단계 카드·상시 도면 업로드 카드·큰 리포트 버튼을 제거하고 화면을 거의 채팅
 * 자체로 만든다. 도면 입력은 에이전트가 대화 중 A2UI 카드로 유도한다. 리포트 링크는
 * SessionChat이 has_report를 확인하면 대화 스크롤 영역 위에 고정해 보여 준다.
 *
 * 소유권 가드(#chat-after-ownership): SessionChat 을 마운트하기 전에 getSession 으로
 * 세션 접근을 1회 확인한다 — 로딩/401·404 상태에서 채팅을 마운트하면 stale·공유 URL 로
 * 익명 유저를 만들고 남의 세션을 탐침할 수 있어 이를 막는다.
 */

import { Button, Group, Loader, Text } from '@mantine/core';
import { useParams, useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';

import { SessionChat } from '@/components/agent/SessionChat';
import { isSessionSnapshot } from '@/components/agent/chat-actions';
import { PageColumn } from '@/components/ui/PageColumn';
import { PageHeader } from '@/components/ui/PageHeader';
import { parseApiError } from '@/lib/api/error';
import { getSession, syncExistingToken, type SessionResponse } from '@/lib/sessions/api';

// 에러를 사용자에게 노출할 의미 단위로 분류한다. 백엔드 원문 메시지("Supabase bearer
// token is required." 등)는 내부 구현(Supabase)을 드러내고 영어라 그대로 노출하지
// 않는다(#no-raw-error-leak). 소유권 가드상 404 는 "없음/권한없음"을 구분하지 않는다
// (백엔드가 열거 누수 방지로 둘 다 404 로 합침).
type ErrorKind = 'auth' | 'not_found' | 'generic';

type LoadState =
  | { id: string; state: 'ready'; session: SessionResponse }
  | { id: string; state: 'error'; kind: ErrorKind };

function classifyError(err: unknown): ErrorKind {
  const status = parseApiError(err).status;
  if (status === 401) return 'auth';
  if (status === 403 || status === 404) return 'not_found';
  return 'generic';
}

export default function SessionDetailPage() {
  const params = useParams<{ sessionId: string }>();
  const sessionId = params.sessionId;
  const router = useRouter();
  // sessionId 별 로드 결과를 한 상태로 들고 있어, 동기 setState 리셋 없이도 세션이
  // 바뀌면 (load.id !== sessionId) 자동으로 로딩 상태로 떨어진다.
  const [load, setLoad] = useState<LoadState | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let ignore = false;
    void (async () => {
      try {
        await syncExistingToken();
        const session = await getSession(sessionId);
        if (ignore) return;
        if (isSessionSnapshot(session, sessionId)) {
          setLoad({ id: sessionId, state: 'ready', session });
        } else {
          setLoad({ id: sessionId, state: 'error', kind: 'generic' });
        }
      } catch (err) {
        if (!ignore) {
          setLoad({ id: sessionId, state: 'error', kind: classifyError(err) });
        }
      }
    })();
    return () => {
      ignore = true;
    };
  }, [sessionId, attempt]);

  // 현재 sessionId 의 결과만 인정한다(이전 세션 결과 무시 = 세션 전환 시 로더).
  const current = load?.id === sessionId ? load : null;

  if (current?.state === 'error') {
    const login = current.kind === 'auth';
    const missing = current.kind === 'not_found';
    function resume() {
      if (login) {
        // 본인 인증 후 기존 세션으로 돌아간다. next는 고정된 사이트 내 상대 경로다.
        const next = encodeURIComponent(`/sessions/${sessionId}`);
        router.push(`/login?next=${next}`);
      } else if (missing) {
        router.push('/sessions');
      } else {
        setLoad(null);
        setAttempt((n) => n + 1);
      }
    }
    return (
      <PageColumn width="form" pt="xl">
        <div role="alert">
          <PageHeader
            title={login ? '로그인이 필요해요' : missing ? '대화를 열 수 없어요' : '대화를 불러오지 못했어요'}
            subtitle={login ? '이 대화를 시작한 계정으로 로그인해 주세요.'
              : missing ? '링크와 접근 권한을 확인해 주세요.' : undefined}
          />
        </div>
        <Button size="md" mih={44} onClick={resume}>
          {login ? '로그인하기' : missing ? '사전검토로 돌아가기' : '대화 다시 불러오기'}
        </Button>
      </PageColumn>
    );
  }

  if (current?.state !== 'ready') {
    return (
      <Group role="status" justify="center" py="xl" gap="xs">
        <Loader size="sm" color="jippin" />
        <Text>대화를 불러오고 있어요.</Text>
      </Group>
    );
  }

  // key=sessionId: 세션 변경 시 remount 해 채팅 상태를 깨끗이 리셋한다.
  return <SessionChat key={sessionId} sessionId={sessionId} initialSession={current.session} />;
}
