'use client';

import { Accordion, Anchor, Button, Group, Stack, Text, Title } from '@mantine/core';
import {
  IconAlertTriangle,
  IconArrowRight,
  IconChevronRight,
  IconCircleCheck,
  IconDownload,
  IconFileText,
  IconHelpCircle
} from '@tabler/icons-react';
import Link from 'next/link';
import type { ReactNode } from 'react';
import { useId } from 'react';
import type { HomeCheckReport } from '@contracts/home-check';

import { CtaButton } from '@/components/ui';
import { homeCheckLeadHref } from '@/lib/home-check/lead-prefill';
import {
  formatArea,
  isoDate,
  jobAddressLabel,
  resolveVerdict,
  VERDICT_META,
  type Verdict,
  type VerdictTone
} from '@/lib/home-check/display';

/** 변동사항 중 확장·증축·용도변경 신호를 강조하기 위한 매칭 규칙. */
const EXTENSION_CHANGE_RE = /(확장|증축|용도변경)/;

const VERDICT_COLORS: Record<VerdictTone, string> = {
  danger: 'var(--mantine-color-danger-7)',
  warning: 'var(--mantine-color-warning-7)',
  success: 'var(--mantine-color-success-7)',
  gray: 'var(--jippin-brand-copy)'
};

/** verdict 별 CTA 카피(coral 버튼 전용). normal 은 CTA 를 노출하지 않는다. */
const CTA_COPY: Partial<Record<Verdict, { desc: string; label: string }>> = {
  illegal: {
    desc: '위반표시 해소와 사용검사 절차를 안내해요.',
    label: '위반 해소 상담받기'
  },
  unrecorded_ext: {
    desc: '사용검사나 원상복구가 필요한지 전문가와 확인하세요.',
    label: '확장 신고 상담받기'
  },
  caution: {
    desc: '신청서에 조회한 주소가 자동으로 채워져요.',
    label: '전문가 상담받기'
  },
  not_checked: {
    desc: '대장 변동사항을 읽기 어렵다면 전문가에게 문의하세요.',
    label: '전문가 상담받기'
  }
};

/** key-value 한 줄. 값이 없으면 렌더하지 않는다(호출부에서 필터). */
function DetailRow({ label, value }: { label: string; value: string | null | undefined }) {
  if (!value) return null;
  return (
    <Group justify="space-between" wrap="nowrap" gap="md" align="flex-start">
      <Text size="sm" c="dimmed" style={{ flexShrink: 0 }}>
        {label}
      </Text>
      <Text size="sm" ta="right" style={{ wordBreak: 'keep-all' }}>
        {value}
      </Text>
    </Group>
  );
}

/**
 * 우리집 체크 리포트 렌더 (CMP-DIRECT, ADR-0008, schema 1.2.0).
 *
 * 위반표시와 확장 등재 여부를 함께 설명하고, 근거가 되는 대장 원자료는 펼쳐 본다.
 */
export function HomeCheckReportView({
  report,
  checkId
}: {
  report: HomeCheckReport;
  checkId: string;
}) {
  const verdict = resolveVerdict(report);
  const meta = VERDICT_META[verdict];
  const color = VERDICT_COLORS[meta.tone];
  const addressLabel = jobAddressLabel({ report });
  const heroTitleId = useId();
  const HeroIcon = meta.Icon;

  const ext = report.extension_check ?? null;
  // 표제부는 수집·대장 상세/PDF 정본에 그대로 유지하고(위반 판정에는 쓰지 않음), 사용자가 보는 변동 이력은
  // 해당 세대의 전유부 이력만 보여 준다.
  const changes = (report.change_history ?? []).filter((entry) => entry.source === 'exclusive');
  const documents = (report.documents ?? []).filter((d) => d.url);
  const cautionReasons = report.caution_reasons ?? [];
  const unrecordedAreas = ext?.unrecorded_areas ?? [];

  // verdict=normal 한 줄 요약: 확장 등재는 **실제 매칭된 부위가 있을 때만** 단정한다. matched 가
  // 비면(무확장 응답 또는 부위 누락된 불완전 legal 응답) '확장도 등재됨'/'무확장'을 추정하지 않고
  // 위반표시 없음만 알린다 — 빈 배열로 무확장을 추정하지 않는다(#no-ext-infer).
  const heroOneLiner =
    verdict === 'normal'
      ? (ext?.matched_areas?.length ?? 0) > 0
        ? '위반표시가 없고, 신고하신 확장도 대장에 등재돼 있어요.'
        : '위반표시가 없어요.'
      : meta.oneLiner;

  // 히어로 "확인이 필요한 점" = caution 사유 ∪ 미등재 확장 부위(중복 제거).
  const checkPoints = Array.from(
    new Set([
      ...cautionReasons,
      ...unrecordedAreas.map((area) => `${area} · 대장 기록 미확인`)
    ])
  );

  const exclusiveRows = report.exclusive_part
    ? [
        { label: '전유면적', value: formatArea(report.exclusive_part.area_m2) },
        { label: '용도', value: report.exclusive_part.use_type },
        { label: '구조', value: report.exclusive_part.structure },
        { label: '층', value: report.exclusive_part.floor }
      ].filter((r) => r.value)
    : [];

  const buildingRows = report.building
    ? [
        { label: '주용도', value: report.building.main_use },
        { label: '층수', value: report.building.floors },
        { label: '사용승인일', value: report.building.approval_date },
        { label: '허가일', value: report.building.permit_date }
      ].filter((r) => r.value)
    : [];

  const hasRegisterDetail = exclusiveRows.length > 0 || buildingRows.length > 0;
  const cta = verdict === 'normal' ? null : CTA_COPY[verdict];

  return (
    <Stack gap="xl" className="hc-report" style={{ wordBreak: 'keep-all', overflowWrap: 'anywhere' }}>
      <section aria-labelledby={heroTitleId}>
        <Text size="sm" c="var(--jippin-brand-copy)" mb="md">{addressLabel ?? '조회한 집'}</Text>
        <Group gap="xs" wrap="nowrap" c={color}>
          <HeroIcon size={18} aria-hidden />
          <Text fw={700} c={color}>{meta.label}</Text>
        </Group>
        <Title order={2} mt="xs" id={heroTitleId}>{heroOneLiner}</Title>

        {checkPoints.length > 0 ? (
          <Stack gap={6} mt="md">
            <Text size="sm" fw={600} c="var(--jippin-brand-ink)">
              확인할 점
            </Text>
            <ul className="a2ui-risks">
              {checkPoints.map((point, i) => (
                <li key={i} className="a2ui-risks__item" style={{ wordBreak: 'keep-all' }}>
                  {point}
                </li>
              ))}
            </ul>
          </Stack>
        ) : null}
      </section>

      <ExtensionDiagnosis report={report} />

      {changes.length > 0 ? (
        <ReportSection title="전유부 변동 이력">
          <Stack gap="md">
            {changes.map((entry, i) => (
              <div key={i}>
                <Group gap="sm" mb={4}>
                  <Text size="sm" c="dimmed" style={{ fontVariantNumeric: 'tabular-nums' }}>
                    {isoDate(entry.date) ?? '일자 미상'}
                  </Text>
                  {EXTENSION_CHANGE_RE.test(entry.reason) && (
                    <Text size="sm" fw={600} c="var(--mantine-color-warning-7)">확장 관련</Text>
                  )}
                </Group>
                <Text>{entry.reason}</Text>
              </div>
            ))}
          </Stack>
        </ReportSection>
      ) : null}

      {/* 4. 대장 상세 — 접힘 기본. 전유부/표제부 원자료는 부차 정보로 강등. */}
      {hasRegisterDetail ? (
        <Accordion variant="default" chevronPosition="right">
          <Accordion.Item value="register-detail">
            <Accordion.Control icon={<IconFileText size={18} aria-hidden />}>
              <Text size="md" fw={600}>
                대장 상세 (전유부·표제부)
              </Text>
            </Accordion.Control>
            <Accordion.Panel>
              <Stack gap="lg">
                {exclusiveRows.length > 0 ? (
                  <Stack gap="xs">
                    <Text size="sm" fw={600} c="dimmed">
                      전유부(우리집)
                    </Text>
                    {exclusiveRows.map((row) => (
                      <DetailRow key={row.label} label={row.label} value={row.value} />
                    ))}
                  </Stack>
                ) : null}
                {buildingRows.length > 0 ? (
                  <Stack gap="xs">
                    <Text size="sm" fw={600} c="dimmed">
                      건물(표제부)
                    </Text>
                    {buildingRows.map((row) => (
                      <DetailRow key={row.label} label={row.label} value={row.value} />
                    ))}
                  </Stack>
                ) : null}
              </Stack>
            </Accordion.Panel>
          </Accordion.Item>
        </Accordion>
      ) : null}

      {/* 5. 발급 PDF 다운로드 */}
      {documents.length > 0 ? (
        <ReportSection title="건축물대장 PDF 받기">
          <Group gap="xs">
            {documents.map((doc) => (
              <Button
                key={doc.kind}
                component="a"
                href={doc.url ?? '#'}
                aria-label={doc.kind === 'building_heading' ? '표제부 PDF 받기' : '전유부 PDF 받기'}
                target="_blank"
                rel="noopener noreferrer"
                variant="light"
                color="jippin"
                mih={44}
                leftSection={<IconDownload size={16} aria-hidden />}
              >
                {doc.kind === 'building_heading' ? '표제부' : '전유부'}
              </Button>
            ))}
          </Group>
          <Text size="sm" c="dimmed">링크가 만료되기 전에 저장하세요.</Text>
        </ReportSection>
      ) : null}

      {/* 6. 상담 인입 CTA (coral) — normal 을 제외한 모든 상태에서 노출. */}
      {cta ? (
        <div className="hc-report__section">
          <Text size="sm" c="var(--jippin-brand-copy)" style={{ wordBreak: 'keep-all' }}>
            {cta.desc}
          </Text>
          {/* 전환 CTA 표준(CtaButton, 화면당 1회) — 이 리포트에서 coral 은 여기뿐. */}
          <CtaButton
            component={Link}
            href={homeCheckLeadHref(checkId, addressLabel)}
            mt="sm"
            w="fit-content"
            mih={44}
            rightSection={<IconArrowRight size={16} aria-hidden />}
          >
            {cta.label}
          </CtaButton>
        </div>
      ) : null}

      {/* 7. 조회 참고 안내 — 이 리포트에 한정된 문구다.
          §4.6 법적 고지("본 서비스는 AI 기반 사전 검토 시스템입니다…")는 여기서 되풀이하지
          않는다. 전역 푸터(LegalNotice)가 모든 페이지에 항상 렌더하므로 리포트 화면에도
          그대로 노출돼 §4.6("리포트 화면은 문구를 포함한다")을 충족한다 — 같은 화면에 두 번
          찍히던 중복만 제거한 것이고, 문구 자체는 누락·변형하지 않았다. */}
      <Text className="a2ui-legal" style={{ wordBreak: 'keep-all' }}>
        {report.disclaimer}
      </Text>

      {/* 8. 다른 집 체크하기 — 내부 내비게이션은 next/link 로(전체 리로드 방지). */}
      <Group justify="center">
        <Anchor
          component={Link}
          href="/home-check/new"
          size="md"
          mih={44}
          style={{ display: 'inline-flex', alignItems: 'center' }}
          c="var(--jippin-brand-primary)"
        >
          다른 집 체크하기 →
        </Anchor>
      </Group>
    </Stack>
  );
}

function ReportSection({ title, children }: { title: string; children: ReactNode }) {
  const id = useId();
  return (
    <Stack component="section" className="hc-report__section" gap="sm" aria-labelledby={id}>
      <Title order={2} size="h3" id={id}>{title}</Title>
      {children}
    </Stack>
  );
}

function ExtensionDiagnosis({ report }: { report: HomeCheckReport }) {
  const ext = report.extension_check ?? null;

  // 미입력 → 소프트 프롬프트. 강조/coral 없이 담백하게 재입력을 안내한다.
  if (!ext) {
    return (
      <ReportSection title="확장하거나 개조한 곳이 있나요?">
        <Text size="sm" c="var(--jippin-brand-copy)" style={{ wordBreak: 'keep-all' }}>
          공간을 입력하면 건축물대장에 기록됐는지 확인해요.
        </Text>
        <Anchor
          component={Link}
          href="/home-check/new"
          size="md"
          mih={44}
          c="var(--jippin-brand-primary)"
          style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}
        >
          확장 정보 입력하기
          <IconChevronRight size={15} aria-hidden />
        </Anchor>
      </ReportSection>
    );
  }

  const reported = ext.reported_areas ?? [];
  const matched = ext.matched_areas ?? [];
  const unrecorded = ext.unrecorded_areas ?? [];

  return (
    <ReportSection title="신고한 확장과 대장 기록 비교">
      {reported.length > 0 && (
        <table className="hc-report__comparison" aria-label="신고한 확장과 대장 등재 대조">
          <thead>
            <tr>
              <th scope="col">신고한 확장</th>
              <th scope="col">대장 자동 대조</th>
            </tr>
          </thead>
          <tbody>
            {reported.map((area) => {
              const isUnrecorded = unrecorded.includes(area);
              // 동의어(베란다↔발코니)로 matched 라벨이 신고 라벨과 다를 수 있다. legal 판정이고
              // 미등재가 아니면 등재로 본다(exact matched 포함에만 의존하지 않음, #row-synonym).
              const isMatched =
                !isUnrecorded && (matched.includes(area) || ext.verdict === 'legal');
              const tone = isMatched
                ? { color: 'var(--mantine-color-success-7)', Icon: IconCircleCheck, note: '대장 등재 확인' }
                : isUnrecorded
                  ? { color: 'var(--mantine-color-danger-7)', Icon: IconAlertTriangle, note: '대장 미등재' }
                  : { color: 'var(--jippin-brand-copy)', Icon: IconHelpCircle, note: '대조 확인 필요' };
              const RowIcon = tone.Icon;
              return (
                <tr key={area}>
                  <th scope="row">{area}</th>
                  <td>
                    <Group gap={6} wrap="nowrap" c={tone.color}>
                      <RowIcon size={16} aria-hidden style={{ flexShrink: 0 }} />
                      {tone.note}
                    </Group>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {ext.reason && <Text size="sm" c="var(--jippin-brand-copy)">{ext.reason}</Text>}
      {!reported.length && (
        <Text size="sm" c="dimmed">대장 변동사항과 자동으로 대조한 결과예요.</Text>
      )}
    </ReportSection>
  );
}
