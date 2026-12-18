'use client';

/**
 * 사전검토 세션 전용 **빠른 상담폼** (CMP-DIRECT).
 *
 * 전체 상담폼(ConsultationLeadForm)은 주소 검색·확장위치·일정 등 입력이 많아 사전검토
 * 대화 흐름에 부담스럽다. 사전검토에선 주소 등 현장 정보를 이미 세션이 알고 있으므로,
 * 이 폼은 **이름/연락처(로그인 시 자동 채움)+선택 메모만** 받아 바로 제출한다.
 * source_form='precheck_session' 으로 저장돼 lead_page(전체폼) 인입과 명확히 구분된다.
 *
 * 판정 결과 카드(JudgmentSummary) 하단 CTA, 그리고 리포트 생성 실패 시 상담 전환 카드
 * (ConsultationHandoff)에서 인라인으로 재사용한다.
 */

import { SimpleGrid, Stack, Text, TextInput, Textarea } from '@mantine/core';
import { useForm } from '@mantine/form';
import { IconPhone } from '@tabler/icons-react';
import { useEffect, useRef, useState } from 'react';

import { useChatActions } from '@/components/agent/chat-actions';
import { PhoneInput } from '@/components/inputs/PhoneInput';
import { CtaButton } from '@/components/ui';
import { trackLeadSubmit, type LeadCtaId } from '@/lib/analytics/lead-cta';
import { parseApiError } from '@/lib/api/error';
import { createLead } from '@/lib/leads/api';
import { ensureAnonymousSession } from '@/lib/leads/ensure-anonymous-session';
import { createClient } from '@/lib/supabase/client';
import { formatKoreanPhone, normalizeKoreanPhone, validateKoreanPhone, validateRequiredText } from '@/lib/leads/validation';

import { useConsultationSlot } from './ConsultationForms';
import { ConsultationDetails, maskedPhone, type ConsultationSummary, type Receipt } from './ConsultationReceipt';

export interface QuickPrecheckConsultFormProps {
  /** 세션에서 확정된 현장 주소(도로명) — 그대로 제출하고 읽기전용으로 보여 준다. */
  prefillAddress?: string;
  prefillMessage?: string;
  /** 원천 사전검토 세션 id — 백엔드가 리드에 연결하고 주소 폴백에 쓴다. */
  fromSession?: string;
  /** 이 상담이 유래한 결과의 도면 asset(결과 카드 스탬프) — 제출 시 백엔드가 세션의
   *  현재 도면과 대조해, 폼 작성 중 도면이 교체됐으면 409 로 거절한다
   *  (#judgment-cta-revalidate 의 서버측 마무리). */
  expectedFloorplanAssetId?: string;
  /** 이 상담이 유래한 결과의 벽·창호 선택 지문(결과 카드 스탬프) — 제출 시 백엔드가
   *  세션의 현재 선택과 대조해, 폼 작성 중 다시 골랐으면 409 로 거절한다
   *  (#judgment-selection-stamp 의 서버측 마무리). */
  expectedSelectionKey?: string;
  /** 인입 식별자 — 제출 추적 cta. */
  ctaId?: LeadCtaId;
  /** 제출 성공 콜백 — 카드가 완료 상태로 전환. */
  onSubmitted?: (receipt: Receipt) => void;
  /** 현재 세션에 연결된 정보만 화면에 요약한다. 리드 본문에는 다시 싣지 않는다. */
  context?: Pick<ConsultationSummary, 'targets' | 'verdict'>;
}

interface QuickValues {
  applicant_name: string;
  applicant_phone: string;
  message: string;
}

export function QuickPrecheckConsultForm({
  prefillAddress,
  prefillMessage,
  fromSession,
  expectedFloorplanAssetId,
  expectedSelectionKey,
  ctaId,
  context,
  onSubmitted
}: QuickPrecheckConsultFormProps) {
  const actions = useChatActions();
  const preview = actions?.simulateUploads === true;
  const slot = useConsultationSlot();
  const formRef = useRef<HTMLFormElement>(null);
  const sending = useRef(false);
  const focusOnOpen = useRef(ctaId === 'precheck_report');
  useEffect(() => {
    if (!slot.active || !focusOnOpen.current) return;
    focusOnOpen.current = false;
    formRef.current?.querySelector<HTMLElement>('input:not([readonly]), textarea')?.focus();
  }, [slot.active]);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [nameLocked, setNameLocked] = useState(false);
  const [phoneLocked, setPhoneLocked] = useState(false);
  const summary: ConsultationSummary = {
    address: prefillAddress?.trim() || undefined,
    linked: Boolean(fromSession),
    plan: Boolean(fromSession && expectedFloorplanAssetId),
    targets: context?.targets ?? [],
    verdict: context?.verdict
  };
  const hasDetails = !!summary.address || summary.linked;
  const contextKey = JSON.stringify([fromSession, summary.address, expectedFloorplanAssetId, expectedSelectionKey]);
  const [draftKey, setDraftKey] = useState<string | null>(null);
  const updateRef = useRef<HTMLButtonElement>(null);
  const changed = draftKey !== null && draftKey !== contextKey;
  const form = useForm<QuickValues>({
    initialValues: { applicant_name: '', applicant_phone: '', message: prefillMessage ?? '' },
    validate: {
      applicant_name: validateRequiredText('이름을 적어 주세요.'),
      applicant_phone: (value) => validateKoreanPhone(value) ? '전화받을 번호를 확인해 주세요.' : null
    }
  });

  // 뒤늦게 계정 정보가 도착해도 방금 적은 내용은 보존한다.
  useEffect(() => {
    if (preview) return;
    const supabase = createClient();
    let active = true;
    void supabase.auth.getSession().then(({ data: { session } }) => {
      if (!active) return;
      const user = session?.user;
      if (!user || user.is_anonymous) return;
      const name = user.user_metadata?.name ?? user.user_metadata?.display_name;
      const phone = user.app_metadata?.phone;
      if (typeof name === 'string' && name.trim() && name.trim().length <= 100 &&
          !form.getValues().applicant_name && !form.isTouched('applicant_name')) {
        form.setFieldValue('applicant_name', name.trim());
        setNameLocked(true);
      }
      if (typeof phone === 'string' && normalizeKoreanPhone(phone) &&
          !form.getValues().applicant_phone && !form.isTouched('applicant_phone')) {
        form.setFieldValue('applicant_phone', formatKoreanPhone(phone));
        setPhoneLocked(true);
      }
    }).catch(() => { /* 자동 입력이 안 되면 같은 칸에 직접 적는다. */ });
    return () => { active = false; };
    // 계정 조회는 폼을 열 때 한 번만 한다.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preview]);

  async function submit(values: QuickValues) {
    if (sending.current) return;
    if (changed) {
      updateRef.current?.focus();
      return;
    }
    if (preview) {
      setError('미리보기에서는 접수되지 않아요. 실제 사전검토에서 신청해 주세요.');
      return;
    }
    if (fromSession && actions?.sessionId && fromSession !== actions.sessionId) {
      setError('이전 대화의 신청서예요. 접수되지 않았으니 이 대화에서 새 신청서를 열어 주세요.');
      return;
    }
    sending.current = true;
    setSubmitting(true);
    setError('');
    let delivered: Receipt['attachments'];
    try {
      await ensureAnonymousSession();
      const lead = await createLead({
        source_form: 'precheck_session',
        applicant_kind: 'individual',
        applicant_name: values.applicant_name.trim(),
        applicant_phone: normalizeKoreanPhone(values.applicant_phone) ?? values.applicant_phone,
        road_addr_part1: summary.address ?? null,
        session_id: fromSession ?? null,
        expected_floorplan_asset_id: expectedFloorplanAssetId ?? null,
        expected_selection_key: expectedSelectionKey ?? null,
        message: values.message.trim() || null
      });
      delivered = lead?.attachments;
    } catch (err) {
      const code = parseApiError(err).code;
      setError(code === 'LEAD_FLOORPLAN_STALE'
        ? '도면이 바뀌어 접수되지 않았어요. 새 도면의 검토 결과에서 신청해 주세요.'
        : code === 'LEAD_SELECTION_STALE'
          ? '고른 곳이 바뀌어 접수되지 않았어요. 새 검토 결과에서 신청해 주세요.'
          : '접수 여부를 확인하지 못했어요. 입력은 그대로이니 접수 기록을 확인한 뒤 다시 시도해 주세요.');
      return;
    } finally {
      sending.current = false;
      setSubmitting(false);
    }
    onSubmitted?.({ phone: maskedPhone(values.applicant_phone), summary, ...(delivered && { attachments: delivered }) });
    trackLeadSubmit('precheck_session', ctaId);
  }

  if (!slot.active) {
    return <button type="button" className="chat-inline-link" data-flush onClick={() => {
      focusOnOpen.current = true;
      slot.open();
    }}>
      이 신청서 열기
    </button>;
  }

  return (
    <form
      ref={formRef}
      className="chat-consult"
      noValidate
      onChange={() => setDraftKey((key) => key ?? contextKey)}
      onSubmit={(event) => form.onSubmit(submit, (errors) => {
        setError('');
        const first = errors.applicant_name ? 'applicant_name' : 'applicant_phone';
        formRef.current?.querySelector<HTMLInputElement>('input[name="' + first + '"]')?.focus();
      })(event)}
    >
      <Stack gap="xs">
        {hasDetails && (
          <div className="consult-together">
            <Text size="sm" fw={600}>함께 전달돼요</Text>
            <ConsultationDetails summary={summary} />
          </div>
        )}
        {changed && (
          <div role="alert">
            <Text size="sm">검토 내용이 바뀌었어요. 입력은 그대로이니 새 내용을 확인해 주세요.</Text>
            <button
              type="button" ref={updateRef} className="chat-inline-link"
              onClick={() => {
                setError('');
                setDraftKey(contextKey);
                formRef.current?.querySelector<HTMLElement>('button[type="submit"]')?.focus();
              }}
            >
              새 내용으로 계속하기
            </button>
          </div>
        )}
        <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md" verticalSpacing="xs">
          <TextInput
            label="이름"
            name="applicant_name"
            size="md"
            autoComplete="name"
            maxLength={100}
            required
            readOnly={nameLocked}
            disabled={submitting}
            {...form.getInputProps('applicant_name')}
          />
          <PhoneInput
            label="연락처"
            name="applicant_phone"
            size="md"
            required
            description={phoneLocked ? undefined : '숫자만 적어도 돼요.'}
            inputWrapperOrder={['label', 'description', 'input', 'error']}
            readOnly={phoneLocked}
            disabled={submitting}
            {...form.getInputProps('applicant_phone')}
          />
        </SimpleGrid>
        <Textarea
          label="더 알리고 싶은 점 (선택)"
          name="message"
          size="md"
          placeholder="궁금한 점을 적어 주세요"
          autosize
          minRows={1}
          maxRows={5}
          maxLength={5000}
          disabled={submitting}
          {...form.getInputProps('message')}
        />
        {error && <Text role="alert" c="danger.8" size="sm">{error}</Text>}
        <div className="consult-footer">
          <div className="consult-timing">
            <IconPhone size={18} aria-hidden />
            <Text size="sm">영업일 기준 1일 안에 전화드려요. 연락처는 상담에만 써요.</Text>
          </div>
          <CtaButton type="submit" h={48} loading={submitting}>
            {submitting ? '신청하고 있어요…' : '상담 신청하기'}
          </CtaButton>
        </div>
      </Stack>
    </form>
  );
}
