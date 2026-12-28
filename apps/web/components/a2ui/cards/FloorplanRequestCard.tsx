'use client';

/**
 * A2UI `floorplan-request` 카드 — 도면 업로드 유도 (CMP-DIRECT).
 *
 * 항상 떠 있던 업로드 입력을 대체한다. 에이전트가 "도면이 필요하다"고 판단하면
 * 이 카드를 방출하고, 사용자가 카드 안에서 이미지를 골라(드래그앤드롭·클릭·모바일
 * 카메라 — `FloorplanDropInput`) 첨부하면 업로드 → asset 등록 → `sendMessage` 로
 * 분석을 이어 가게 한다.
 *
 * 워크 조회가 가능한 세션은 동과 호수 또는 라인을 확인한 뒤 실물 준공도면을 찾는다.
 *
 * `prior_asset_id` 는 서버가 카드 발행 시점의 selected_floorplan_asset_id 를 스탬프한
 * 값(#floorplan-request-prior-asset). "세션에 도면이 하나라도 있으면 첨부 완료"가 아니라
 * "이 카드 발행 **이후** 새 asset 이 붙었는가"로 완료를 판정해야, 분석 불가(벽 후보 0)
 * 등으로 에이전트가 **재업로드**를 요청한 새 카드가 뜨자마자 '받았어요'로 잠기지 않는다.
 * 스탬프가 없는 구 카드도 현재 세션의 출처를 먼저 확인한다. 직접 첨부한 도면만 교체할 수 있다.
 *
 * 업로드 폼 상태에서는 `FloorplanSampleGuide`(도면 전체와 잘린 사진 비교)를
 * 함께 보여 준다 — 부동산 앱의 간이 평면도·흐릿한 사진처럼 벽 구조를 가를 수 없는
 * 도면이 올라와 분석이 실패하던 운영 케이스를 업로드 전에 줄이기 위해서다.
 *
 * A2UI 카탈로그의 기존 계약은 유지한다. 사진 선택 뒤에는 일반 설명 대신 현재 단계만 표시한다.
 */

import { Button, Group, Stack, Text } from '@mantine/core';
import {
  IconBuilding,
  IconCircleCheck,
  IconMapPin,
  IconPhotoUp
} from '@tabler/icons-react';
import { useContext, useEffect, useId, useRef, useState } from 'react';
import { trackPrecheckFloorplanAttach } from '@/lib/analytics/sessions-funnel';
import { ChatActionsProvider, CurrentAssistantTurn, isSessionSnapshot, useChatActions } from '@/components/agent/chat-actions';
import { FloorplanDropInput, formatBytes } from '@/components/inputs/FloorplanDropInput';
import { ensureAnonymousSession } from '@/lib/leads/ensure-anonymous-session';
import { MAX_UPLOAD_BYTES } from '@/lib/leads/upload-policy';
import { createFloorplanAsset, getSession, type SessionResponse } from '@/lib/sessions/api';
import { selectWorkFloorplan } from '@/lib/sessions/work-floorplans';
import {
  deleteSessionFloorplan,
  uploadSessionFloorplan
} from '@/lib/sessions/upload';
import { AttachedWorkPlan } from './AttachedWorkPlan';
import { CardHeader, CardRule, CardShell } from './CardShell';
import { FloorplanSampleGuide } from './FloorplanSampleGuide';
import { NO_PLAN_HELP_MESSAGE, WorkFloorplans } from './WorkFloorplans';

export type FloorplanRequestPayload = {
  reason?: string;
  work_address_revision?: string;
  address_options?: { road_address: string; apartment_name?: string; buildings?: string }[];
  /** 카드 발행 시점에 세션에 이미 선택돼 있던 asset id (서버 스탬프). null=발행
   *  시점에 도면 없음, undefined=스탬프 없는 구 카드(#floorplan-request-prior-asset). */
  prior_asset_id?: string | null;
  /** 평면도를 이미 갖고 있다는 고객 — 주소로 준공도면을 찾지 않고 올리기부터 연다. 구 서버는 보내지 않는다. */
  direct_upload?: boolean;
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * floorplan-request 는 모든 필드가 optional 이라 빈 객체(`{}`)도 유효하다.
 * 기존 카드의 `reason`은 문자열 여부만 검증하고 현재 상태에 맞춰 안내한다.
 */
export function isFloorplanRequestPayload(
  payload: unknown
): payload is FloorplanRequestPayload {
  if (!isPlainObject(payload)) {
    return false;
  }
  if (payload.reason !== undefined && typeof payload.reason !== 'string') {
    return false;
  }
  if (payload.work_address_revision !== undefined && typeof payload.work_address_revision !== 'string') {
    return false;
  }
  return (
    payload.prior_asset_id === undefined ||
    payload.prior_asset_id === null ||
    typeof payload.prior_asset_id === 'string'
  );
}

/**
 * entry — 고객이 직접 연 올리기 카드(시작 화면·입력창의 '평면도 올리기').
 * 주소로 준공도면을 찾는 단계를 거치지 않고 올리기 폼을 바로 보여 준다.
 */
export function FloorplanRequestCard({ payload, entry = false, onPending }: {
  payload: FloorplanRequestPayload;
  entry?: boolean;
  /** 올리기·등록이 진행 중인지 알린다. 그동안 대화 화면이 이 카드를 거두지 않게 한다. */
  onPending?: (pending: boolean) => void;
}) {
  const actions = useChatActions();
  // 주소가 달라지면 첨부 대기 파일, 재시도, 계속 기다리기 선택까지 함께 초기화한다.
  // 같은 요청을 대화 아래에 다시 보여 줄 때는 입력을 그대로 유지한다.
  const key = JSON.stringify([actions?.sessionId, payload.work_address_revision ?? actions?.session?.work_detail_revision]);
  return (
    <SessionPlanRequest key={key} payload={payload} entry={entry || payload.direct_upload === true} onPending={onPending} />
  );
}

function SessionPlanRequest({ payload, entry, onPending }: {
  payload: FloorplanRequestPayload;
  entry: boolean;
  onPending?: (pending: boolean) => void;
}) {
  const actions = useChatActions();
  const currentTurn = useContext(CurrentAssistantTurn);
  const titleId = useId();
  const [file, setFile] = useState<File | null>(null);
  const [uploadRevision, setUploadRevision] = useState<string | null>(null);
  const errorId = useId();
  const [phase, setPhase] = useState<'uploading' | 'registering' | 'checking' | null>(null);
  const [uncertain, setUncertain] = useState(false);
  const busy = phase !== null;
  useEffect(() => {
    onPending?.(busy);
    return () => onPending?.(false);
  }, [busy, onPending]);
  const uploading = useRef(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const [selecting, setSelecting] = useState(false);
  const [resumeFailed, setResumeFailed] = useState(false);
  const [recoveredAssetId, setRecoveredAssetId] = useState<string>();
  const [error, setError] = useState<string | null>(null);
  // 이 카드에서 방금 업로드에 성공했는지(세션 재조회가 돌아오기 전의 낙관 상태).
  const [locallyAttached, setLocallyAttached] = useState(false);
  // '다른 사진으로 바꾸기'를 누른 시점의 선택 asset — 그 값이 그대로인 동안은
  // 폼을 유지하고, **새로운** asset 변화(형제 카드의 업로드 포함)가 오면 다시 잠근다.
  // undefined = 되연 적 없음.
  const [reopenedAtAssetId, setReopenedAtAssetId] = useState<
    string | null | undefined
  >(undefined);

  const interactive = actions !== null;
  const streaming = actions?.busy ?? false;

  // 새로고침 시 이 카드(과거 메시지의 동적 컴포넌트)가 로컬 state 만으로는 첨부 여부를
  // 몰라 업로드 폼을 다시 보여 주던 문제 — 세션의 selected_floorplan_asset_id 로 영속
  // 상태와 UI 를 동기화한다. 컨텍스트 브로드캐스트(#floorplan-cards-broadcast)가 정본:
  // 형제 카드가 업로드해 값이 바뀌면 이 카드도 함께 재조정된다(한 스레드의 여러 도면
  // 카드가 서로 모순되게 남지 않게). 브로드캐스트가 없을 때(테스트 등)만 1회 자체 조회.
  const sessionId = actions?.sessionId;
  const priorAssetId = payload.prior_asset_id;
  const shared = actions?.session;
  const hasWrongSession = shared !== undefined && shared.id !== sessionId;
  const broadcastAssetId = hasWrongSession ? undefined : actions?.selectedFloorplanAssetId;
  const [snapshot, setSnapshot] = useState<{ id: string; row: SessionResponse | null }>();
  const [attempt, setAttempt] = useState(0);
  const restore = Boolean(
    sessionId && !actions?.simulateUploads &&
    (hasWrongSession || (!shared && broadcastAssetId === undefined))
  );
  useEffect(() => {
    if (!restore || !sessionId) return;
    let ignore = false;
    void (async () => {
      try {
        const row = await getSession(sessionId);
        if (!ignore) setSnapshot({ id: sessionId, row: isSessionSnapshot(row, sessionId) ? row : null });
      } catch {
        if (!ignore) setSnapshot({ id: sessionId, row: null });
      }
    })();
    return () => { ignore = true; };
  }, [sessionId, restore, attempt]);
  const restored = snapshot && snapshot.id === sessionId ? snapshot.row : undefined;
  const session = restore ? restored ?? undefined : shared;
  const currentAssetId = broadcastAssetId !== undefined
    ? broadcastAssetId : session?.selected_floorplan_asset_id;

  // 첨부 완료는 렌더 시 파생한다(효과로 state 미러링 금지 — react-hooks/set-state-in-effect).
  // "도면이 있다"만으로 잠그면 재업로드 요청 카드가 뜨자마자 죽는다 — 카드에 스탬프된
  // prior_asset_id(발행 시점의 asset)와 비교해 **이 카드 이후 새 asset 이 붙었을 때만**
  // 이행된 것으로 본다(#floorplan-request-prior-asset). 스탬프 없는 구 카드는 종전
  // 동작(도면 존재=첨부됨). '다시 올리기'로 되연 카드는 그 시점의 asset 이 그대로인
  // 동안 폼을 유지한다.
  const fulfilledByServer =
    currentAssetId != null &&
    (priorAssetId === undefined || currentAssetId !== priorAssetId);
  const attached =
    locallyAttached ||
    (fulfilledByServer && currentAssetId !== reopenedAtAssetId);
  // 세션에 (어떤 카드로든) 도면이 이미 존재하는지 — 폼 상태에서 "새 도면이 기존 도면을
  // 대체한다"는 안내를 붙일지 결정한다(재제출 UX).
  const hasPriorFloorplan = currentAssetId != null || locallyAttached;
  const disabled = busy || selecting || streaming || attached || !interactive;
  // 세션 조회가 끝나고 실제로 비어 있는 최신 요청에만 연결한다.
  const legacyLookup = !entry && session?.work_enabled && !currentAssetId && !payload.work_address_revision;
  const revision = legacyLookup
    ? !session.work_detail_revision ? 'needs_address'
      : session.work_can_search ? session.work_detail_revision : 'unit:' + session.work_detail_revision
    : payload.work_address_revision;
  const search =
    currentTurn &&
    !actions?.simulateUploads &&
    sessionId &&
    (priorAssetId === null || legacyLookup) &&
    currentAssetId === null &&
    reopenedAtAssetId === undefined &&
    typeof revision === 'string' &&
    revision.length > 0;

  async function requestAnalysis() {
    if (!actions) return;
    setRecoveredAssetId(undefined);
    setResumeFailed(false);
    try {
      await actions.refreshSession?.();
      await actions.sendMessage('도면을 첨부했어요. 분석해 주세요.', () => setResumeFailed(true));
    } catch {
      // 도면 등록은 이미 끝났다. 분석 요청만 재개할 수 있도록 한다.
      setResumeFailed(true);
    }
  }

  async function onRegistered() {
    setLocallyAttached(true);
    setFile(null);
    trackPrecheckFloorplanAttach();
    await requestAnalysis();
  }

  async function handleConfirm(token: string) {
    if (!actions || disabled || !search || file) return;
    setSelecting(true);
    setError(null);
    try {
      await selectWorkFloorplan(actions.sessionId, token);
      await onRegistered();
    } finally {
      setSelecting(false);
    }
  }

  async function checkAttachment(): Promise<'attached' | 'empty' | 'changed'> {
    if (!sessionId || !actions || !search || !revision) return 'changed';
    const row = await getSession(sessionId);
    if (!isSessionSnapshot(row, sessionId) || row.work_detail_revision !== revision || !row.work_can_search ||
        (row.selected_floorplan_asset_id && !row.work_attached)) {
      await actions.refreshSession?.();
      return 'changed';
    }
    if (!row.selected_floorplan_asset_id) return 'empty';
    // 다른 탭에서 첨부했을 수도 있다. 새 선택이나 분석을 자동 전송하지 않는다.
    setLocallyAttached(true);
    setRecoveredAssetId(row.selected_floorplan_asset_id);
    await actions.refreshSession?.();
    return 'attached';
  }

  // 이미지 MIME·용량 검증은 드롭 입력이 한 번만 한다 — 통과한 파일만 여기로 온다.
  function handlePick(picked: File | null) {
    if (!picked || disabled || uploading.current) return;
    setFile(picked);
    void handleSubmit(picked);
  }

  function handleReject(message: string) {
    if (!busy) setError(file ? '사진을 바꾸지 못했어요. 기존 사진을 다시 올리거나 다른 사진을 골라 주세요.' : message);
  }

  async function recoverUpload() {
    if (!actions) return;
    setPhase('checking');
    try {
      const row = await getSession(actions.sessionId);
      if (!isSessionSnapshot(row, actions.sessionId)) throw new Error('session');
      if (!mounted.current) return;
      setUncertain(false);
      const id = row.selected_floorplan_asset_id;
      if (id && id !== currentAssetId) {
        // 응답 유실과 다른 탭에서의 교체를 구별할 수 없다. 현재 첨부를 다시 올리거나 자동 분석하지 않는다.
        setLocallyAttached(true);
        setFile(null);
        setRecoveredAssetId(id);
        // 첨부 자체는 확인됐다. 새로고침이 실패해도 업로드로 되돌리지 않는다.
        await Promise.resolve(actions.refreshSession?.()).catch(() => undefined);
        return;
      }
      setError('사진이 올라가다 끊겼어요. 고른 사진은 그대로 있으니 다시 올려 보세요.');
    } catch {
      if (!mounted.current) return;
      setUncertain(true);
      setError('사진을 골랐지만 첨부 여부를 확인하지 못했어요. 연결되면 첨부 상태를 먼저 확인해 주세요.');
    }
  }

  async function handleSubmit(photo: File) {
    if (!actions || disabled || !allowUpload || uploading.current) return;
    if (actions.simulateUploads) {
      setLocallyAttached(true);
      setFile(null);
      return;
    }
    uploading.current = true;
    setError(null);
    let uploadedKey: string | null = null;
    try {
      if (uncertain) {
        await recoverUpload();
        return;
      }
      setPhase('uploading');
      await ensureAnonymousSession();
      if (!mounted.current) return;
      const uploaded = await uploadSessionFloorplan(actions.sessionId, photo);
      uploadedKey = uploaded.object_key;
      if (!mounted.current) {
        await deleteSessionFloorplan(uploadedKey);
        return;
      }
      setPhase('registering');
      await createFloorplanAsset(actions.sessionId, {
        bucket: uploaded.bucket,
        object_key: uploaded.object_key,
        content_type: uploaded.content_type,
        byte_size: uploaded.byte_size
      });
      uploadedKey = null;
      if (mounted.current) await onRegistered();
    } catch {
      if (uploadedKey) {
        // 기존 정리 경로는 등록된 사진과 조회 불가한 사진을 보호한다.
        await deleteSessionFloorplan(uploadedKey);
        if (mounted.current) await recoverUpload();
      } else if (mounted.current) {
        setError('사진이 올라가다 끊겼어요. 고른 사진은 그대로 있으니 다시 올려 보세요.');
      }
    } finally {
      uploading.current = false;
      if (mounted.current) setPhase(null);
    }
  }

  // 미확인은 미보유가 아니다. 세션 복원 중이거나 실패했을 때 업로드 폼을 먼저 열지 않는다.
  if (restore && !restored) {
    if (!currentTurn) return null;
    if (restored === null) {
      return (
        <Group gap="xs">
          <Text role="alert">도면 정보를 불러오지 못했어요. 기존 첨부를 바꾸지 않았으니 다시 확인해 주세요.</Text>
          <Button size="md" mih={48} aria-label="도면 정보 다시 확인" onClick={() => {
            setSnapshot(undefined);
            setAttempt((n) => n + 1);
          }}>
            다시 확인
          </Button>
        </Group>
      );
    }
    return <Text role="status">도면 정보를 확인하고 있어요.</Text>;
  }

  // 다른 주소의 요청과 오래된 첨부에서 현재 도면을 열거나 업로드를 제안하지 않는다.
  if (session?.work_attached && (!attached || (revision && revision !== session.work_detail_revision))) {
    return null;
  }
  if (revision && !attached && !search && reopenedAtAssetId === undefined && !actions?.simulateUploads) {
    return null;
  }
  // 미보유 또는 실제 조회 지연 때만 고객이 직접 선택해서 검색에서 업로드로 전환한다.
  // 검색 컴포넌트가 닫히면 타이머와 진행 중이던 요청을 함께 취소한다.
  const currentAddress = session?.work_can_search !== false && !session?.floorplan_needs_refresh &&
    (!session?.work_detail_revision || session.work_detail_revision === revision);
  const direct = uploadRevision !== null && uploadRevision === revision && currentAddress;
  const allowUpload = !search || direct;
  const mayReplace = !revision || direct ||
    (fulfilledByServer && !locallyAttached && session?.work_attached === false);

  // 서버가 같은 세션·주소·첨부로 확인한 실물 도면만 다시 연다. 과거 대화도 읽기 전용이다.
  const viewPlan = attached && sessionId && currentAssetId && !actions?.simulateUploads &&
    session?.id === sessionId && session.work_attached === true && !session.floorplan_needs_refresh &&
    session.selected_floorplan_asset_id === currentAssetId && priorAssetId === null &&
    !!revision && revision === session.work_detail_revision;
  const viewer = viewPlan && sessionId && currentAssetId ? (
    <AttachedWorkPlan key={sessionId + ':' + currentAssetId} sessionId={sessionId} assetId={currentAssetId} />
  ) : null;
  const phaseLabel = phase === 'uploading' ? '평면도를 올리고 있어요'
    : phase === 'registering' ? '평면도를 첨부하고 있어요'
    : phase === 'checking' ? '첨부 상태를 확인하고 있어요' : '';
  const heading = (
    <CardHeader
      icon={
        attached ? (
          <IconCircleCheck size={17} aria-hidden />
        ) : search && revision === 'needs_address' ? (
          <IconMapPin size={17} aria-hidden />
        ) : search && revision.startsWith('unit:') ? (
          <IconBuilding size={17} aria-hidden />
        ) : (
          <IconPhotoUp size={17} aria-hidden />
        )
      }
      title={attached ? '도면 첨부 완료' : phase ? phaseLabel
        : uncertain ? '사진이 첨부됐는지 확인해 주세요'
        : file ? '고른 사진을 다시 올릴까요?' : direct ? '평면도 사진을 올려 주세요' : search
        ? revision === 'needs_address' ? (payload.address_options?.length ? '우리 집 주소를 골라 주세요' : '우리 집 주소를 찾아 주세요')
          : revision.startsWith('unit:') ? '몇 동 몇 호인가요?' : '준공도면을 확인해 주세요'
        : '평면도 사진을 올려 주세요'}
      titleId={titleId}
    />
  );

  // 한 번 연결한 사진은 그 자리에서 바꿀 수 있다. 사내 도면에는 교체 경로를 열지 않는다.
  const replacePhoto = interactive && !recoveredAssetId && !session?.work_attached && mayReplace && (
    <button
      type="button" className="chat-inline-link"
      disabled={busy || selecting || streaming}
      onClick={() => {
        setReopenedAtAssetId(currentAssetId ?? null);
        setLocallyAttached(false);
        setFile(null);
        setUncertain(false);
        setResumeFailed(false);
        setError(null);
      }}
    >
      다른 사진으로 바꾸기
    </button>
  );

  if (attached && !resumeFailed && !(recoveredAssetId && currentTurn)) {
    return (
      <div className="chat-complete" role="group" aria-labelledby={titleId}>
        <span id={titleId}>
          <IconCircleCheck size={17} aria-hidden />
          <span>도면 첨부 완료</span>{viewer && ' · 준공도면 1장'}
        </span>
        {viewer || replacePhoto}
      </div>
    );
  }

  return (
    <CardShell accent={attached ? 'success' : 'blueprint'} labelledBy={titleId}>
      {heading}
      <CardRule />

      {attached ? (
        <Stack gap="xs">
          {viewer && <Group>{viewer}</Group>}
          {currentTurn && recoveredAssetId && !session?.has_report &&
            (!session?.work_detail_revision || session.work_detail_revision === revision) &&
            (!currentAssetId || recoveredAssetId === currentAssetId) && (
              <Button size="md" mih={48} disabled={streaming || busy || selecting} onClick={requestAnalysis}>
                첨부된 도면 분석하기
              </Button>
            )}
          {resumeFailed ? (
            <Stack gap="xs">
              <Text size="sm" role="alert">평면도는 첨부됐지만 분석을 마치지 못했어요. 사진은 다시 올리지 말고 분석만 요청해 주세요.</Text>
              <Button size="md" mih={48} disabled={streaming || busy || selecting} onClick={requestAnalysis}>
                분석 다시 요청하기
              </Button>
            </Stack>
          ) : null}
          {replacePhoto}
        </Stack>
      ) : (
        <div className="chat-plan">
          {search && !direct ? (
            <ChatActionsProvider value={restore && actions ? { ...actions, session } : actions}>
              <WorkFloorplans
                key={sessionId + revision}
                sessionId={sessionId}
                revision={revision}
                addressOptions={revision === 'needs_address' ? payload.address_options : undefined}
                disabled={disabled || !!file}
                selecting={selecting}
                onConfirm={handleConfirm}
                onCheckAttachment={checkAttachment}
                onUpload={currentAddress ? () => setUploadRevision(revision) : undefined}
              />
            </ChatActionsProvider>
          ) : null}

          {interactive && allowUpload ? (
            <Stack gap="sm" className="chat-plan__upload chat-photo">
              {!file && (
                <Text c="var(--jippin-brand-copy)" size="sm">
                  {hasPriorFloorplan ? '새 도면을 올리면 이전 도면 대신 새 도면으로 다시 분석해요.'
                    : '관리사무소에서 받은 단위세대 평면도면 돼요.'}
                </Text>
              )}
              {phase && phase !== 'checking' && (
                <Text size="sm" role="status" aria-labelledby={titleId}>
                  다 올라가면 벽과 창호를 자동으로 찾아요.
                </Text>
              )}
              {error && <Text id={errorId} role="alert" size="sm" c="danger.8">{error}</Text>}
              <div className="chat-photo__pair" data-file={file ? true : undefined}>
                <FloorplanDropInput
                  instant
                  retryAction={file && error && (
                    <Button size="md" px="sm" h={48} type="button" disabled={disabled} aria-describedby={errorId}
                      onClick={(event) => {
                        event.stopPropagation();
                        void handleSubmit(file);
                      }}>
                      {uncertain ? '첨부 상태 다시 확인' : '다시 올리기'}
                    </Button>
                  )}
                  value={file}
                  onChange={handlePick}
                  onReject={handleReject}
                  maxBytes={MAX_UPLOAD_BYTES}
                  feedbackId={error ? errorId : undefined}
                  hint={<>고르거나 끌어 놓으면 바로 올라가요.<br />JPG, PNG 등 최대 {formatBytes(MAX_UPLOAD_BYTES)}</>}
                  disabled={disabled || uncertain}
                />
                {!file && <FloorplanSampleGuide />}
              </div>
              {!file && (
                <div className="chat-photo__links">
                  {currentTurn && !hasPriorFloorplan && !actions?.simulateUploads && (
                    <button className="chat-inline-link" type="button" disabled={disabled}
                      onClick={() => void actions?.sendMessage(NO_PLAN_HELP_MESSAGE)}>
                      평면도가 없어요 — 전문가에게 물어보기
                    </button>
                  )}
                  {search && (
                    <Button variant="outline" size="sm" mih={44} type="button" disabled={disabled}
                      onClick={() => { setError(null); setUploadRevision(null); }}>준공도면 다시 찾기</Button>
                  )}
                </div>
              )}
            </Stack>
          ) : !interactive ? (
            <Text className="a2ui-meta">
              대화 화면에서 도면 이미지를 첨부할 수 있어요.
            </Text>
          ) : null}
        </div>
      )}
    </CardShell>
  );
}
