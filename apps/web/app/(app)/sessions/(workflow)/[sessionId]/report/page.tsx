'use client';

/**
 * 사전검토 리포트 화면.
 *
 * 판정, 행위허가 여부, 확인할 조건을 한데 모은다. 큰 화면에서는 선택 도면과 나란히 본다.
 * 예상 견적은 항상 표시하고 법적 근거는 기본으로 펼친다. 법적 고지는 항상 노출한다.
 */

import {
  Accordion,
  Alert,
  Box,
  Button,
  Card,
  Divider,
  Group,
  List,
  SimpleGrid,
  Skeleton,
  Stack,
  Text,
  Title,
  VisuallyHidden
} from '@mantine/core';
import {
  IconAlertTriangle,
  IconArrowLeft,
  IconCircleCheck,
  IconCircleX,
  IconFileDownload,
  IconHelpCircle,
  IconRefresh
} from '@tabler/icons-react';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useEffect, useState, type ReactNode } from 'react';

import { LegalNotice } from '@/components/LegalNotice';
import { LeadCtaButton } from '@/components/analytics/LeadCtaButton';
import {
  FloorplanUnavailable,
  ReportFloorplan,
  selectedIdsOf
} from '@/components/report/ReportFloorplan';
import { PageColumn, PageHeader } from '@/components/ui';
import { trackPrecheckReportView } from '@/lib/analytics/sessions-funnel';
import { friendlyApiMessage, parseApiError } from '@/lib/api/error';
import { placeNameOf, selectedTargetsOf } from '@/lib/sessions/plan-selection';
import {
  getSession,
  getSessionReport,
  issueSessionReportPdf,
  syncExistingToken,
  type EstimateResult,
  type SessionReportResponse,
  type SessionResponse
} from '@/lib/sessions/api';

type Tone = 'success' | 'warning' | 'danger' | 'info';

// 판정 표기 — 색 + 라벨 + 아이콘 셋을 동시에 전달(DESIGN §2.4). 색은 상태 토큰만
// (success/warning/danger/info). HOLD(데이터 부족)는 경고도 실패도 아니어서 info.
const VERDICT: Record<string, { label: string; tone: Tone; icon: ReactNode }> = {
  ALLOW: { label: '가능성 있음', tone: 'success', icon: <IconCircleCheck size={24} /> },
  WARN: { label: '조건부 가능', tone: 'warning', icon: <IconAlertTriangle size={24} /> },
  HOLD: { label: '추가 확인 필요', tone: 'info', icon: <IconHelpCircle size={24} /> },
  DENY: { label: '어려움', tone: 'danger', icon: <IconCircleX size={24} /> }
};

type Facility = { label?: string; measurement_basis?: string };
type LegalBasis = {
  statute?: string;
  article?: string;
  summary?: string;
  url?: string | null;
};
type RuleEval = {
  verdict?: string;
  user_message?: string;
  permit_required?: boolean;
  required_facilities?: Facility[];
  legal_basis?: LegalBasis[];
  additional_checks?: string[];
  ruleset_version?: string;
};

/** 주소 한 줄 — PDF `_address_line` 과 같은 조립 규칙(도로명 + 단지 + 동 + 호). */
export function addressLineOf(address: Record<string, unknown> | null | undefined): string | null {
  if (!address) return null;
  const str = (k: string) => (typeof address[k] === 'string' ? (address[k] as string).trim() : '');
  const base = str('road_address') || str('jibun_address');
  const apt = str('apartment_name');
  // 도로명에 단지명이 이미 들어 있으면 반복하지 않는다(PDF _address_line 과 같은 포함 검사).
  const parts = [base, apt && !base.includes(apt) ? apt : ''].filter(Boolean);
  const dong = str('building_dong');
  if (dong) parts.push(dong.endsWith('동') ? dong : `${dong}동`);
  const ho = str('unit_ho');
  if (ho) parts.push(ho.endsWith('호') ? ho : `${ho}호`);
  const line = parts.join(' ').trim();
  return line || null;
}

/**
 * 리포트(evaluated_at = rule_evaluated_at)와 세션(verdict_revision = 같은 값의 epoch ms)이
 * 같은 판정을 가리키는지. 어느 쪽이든 리비전 정보가 없으면(구 API) 대조 불가 → 통과.
 * ms 반올림 차이(파이썬 int(ts*1000) vs JS Date.parse)를 2ms 허용한다.
 */
export function sameVerdictSnapshot(
  report: Pick<SessionReportResponse, 'evaluated_at'>,
  row: Pick<SessionResponse, 'has_report' | 'verdict_revision'>
): boolean {
  if (row.has_report === false) return false;
  const rev = row.verdict_revision;
  if (typeof rev !== 'number' || !report.evaluated_at) return true;
  const at = Date.parse(report.evaluated_at);
  if (Number.isNaN(at)) return true;
  return Math.abs(at - rev) <= 2;
}

/**
 * 판정 일시 — `2026년 9월 22일 14:31` (KST, 24시간). 부제는 이 일시만 싣는다.
 * 오전/오후 표기는 런타임 ICU 에 따라 'PM' 으로 갈리므로(Node small-icu) 24시간제로 고정.
 */
export function formatDateTimeKr(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return new Intl.DateTimeFormat('ko-KR', {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZone: 'Asia/Seoul'
  }).format(d);
}

/** 판정 카드 3행 요약의 한 줄 — 라벨(좌) · 값(우). */
function FactRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Group justify="space-between" align="center" wrap="nowrap" gap="md">
      <Text c="dimmed">{label}</Text>
      {children}
    </Group>
  );
}

/** 상태 카드(미준비·판정 갱신) — 제목 + 설명 + 액션 1개를 같은 리듬으로. h2 는 판정 전용이라 h3. */
function StatusCard({
  title,
  description,
  action,
  role
}: {
  title: string;
  description: string;
  action: ReactNode;
  role?: 'status';
}) {
  return (
    <Card withBorder role={role}>
      <Stack gap="sm">
        <Title order={3}>{title}</Title>
        <Text c="dimmed" style={{ wordBreak: 'keep-all' }}>
          {description}
        </Text>
        {action}
      </Stack>
    </Card>
  );
}

export default function SessionReportPage() {
  const params = useParams<{ sessionId: string }>();
  const sessionId = params.sessionId;
  const [report, setReport] = useState<SessionReportResponse | null>(null);
  const [session, setSession] = useState<SessionResponse | null>(null);
  // 세션 메타(도면·판단스키마) 조회 실패 — 리포트는 성립하되 도면 구역은 '불러올 수 없음'으로.
  const [sessionFailed, setSessionFailed] = useState(false);
  // 리포트·세션 스냅샷이 재시도 뒤에도 어긋남 — 다른 탭에서 판정이 막 바뀐 상황. 옛 결론을
  // 보여주지 않고 다시 불러오기를 권한다.
  const [verdictChanged, setVerdictChanged] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [notReady, setNotReady] = useState(false);
  const reload = () => {
    setReport(null);
    setSession(null);
    setSessionFailed(false);
    setVerdictChanged(false);
    setError(null);
    setNotReady(false);
    setAttempt((n) => n + 1);
  };
  const [error, setError] = useState<string | null>(null);
  const [pdfLoading, setPdfLoading] = useState(false);
  const [pdfError, setPdfError] = useState<string | null>(null);

  // PDF 리포트 발부 — 서버가 생성·보관한 PDF 의 단기 서명 URL 을 받아 새 탭으로 연다.
  // 팝업 차단 회피: 생성(await)을 기다린 뒤 window.open 을 호출하면 사용자 제스처가
  // 끊긴 것으로 보여 차단될 수 있다. 클릭 즉시 빈 탭을 먼저 열고 URL 도착 후 이동한다.
  const handleIssuePdf = async () => {
    setPdfLoading(true);
    setPdfError(null);
    const pdfTab = window.open('about:blank', '_blank');
    try {
      const { url } = await issueSessionReportPdf(sessionId);
      if (pdfTab) {
        // 역-탭내빙 방지: opener 끊고 신뢰된 서명 URL 로 이동.
        pdfTab.opener = null;
        pdfTab.location.href = url;
      } else {
        // 빈 탭이 막혔으면(차단/모바일) 현재 탭에서 연다.
        window.location.href = url;
      }
    } catch (err) {
      pdfTab?.close();
      setPdfError(friendlyApiMessage(err, 'PDF 리포트를 발부하지 못했어요. 잠시 후 다시 시도해 주세요.'));
    } finally {
      setPdfLoading(false);
    }
  };

  useEffect(() => {
    let ignore = false;
    void (async () => {
      try {
        await syncExistingToken();
        // 리포트(판정)와 세션 메타(선택 도면·판단스키마)를 **한 스냅샷**으로 맞춘다 — 두 요청
        // 사이에 다른 탭에서 벽을 다시 고르거나 도면을 바꾸면 옛 결론 위에 새 도면이 얹힐 수
        // 있다. 세션의 verdict_revision(rule_evaluated_at epoch ms)이 리포트의 evaluated_at 과
        // 다르거나 has_report 가 꺼져 있으면 리포트를 다시 읽는다(1회 재시도). 그래도 어긋나면
        // 옛 결론을 띄우지 않고 '판정이 갱신됨 · 다시 불러오기' 상태로 멈춘다.
        let data = await getSessionReport(sessionId);
        let row: SessionResponse | null = null;
        let rowFailed = false;
        let mismatch = false;
        for (let i = 0; i < 2; i += 1) {
          try {
            row = await getSession(sessionId);
          } catch {
            row = null;
            rowFailed = true; // 도면 구역은 '불러올 수 없음'으로 렌더(리포트는 성립)
            break;
          }
          if (sameVerdictSnapshot(data, row)) {
            mismatch = false;
            break;
          }
          mismatch = true;
          if (i === 0) data = await getSessionReport(sessionId);
        }
        if (ignore) return;
        if (mismatch) {
          setVerdictChanged(true);
          return;
        }
        setReport(data);
        setSession(row);
        setSessionFailed(rowFailed);
        // 퍼널: 리포트 진입(판정 준비됨).
        trackPrecheckReportView(true);
      } catch (err) {
        const parsed = parseApiError(err);
        if (ignore) return;
        if (parsed.code === 'REPORT_NOT_READY') {
          setNotReady(true);
          // 퍼널: 리포트 진입(아직 판정 미준비).
          trackPrecheckReportView(false);
        } else setError(friendlyApiMessage(err, '리포트를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.'));
      }
    })();
    return () => {
      ignore = true;
    };
  }, [sessionId, attempt]);

  const result = report?.rule_eval_result as RuleEval | undefined;
  const verdict = result?.verdict ? VERDICT[result.verdict] : undefined;
  const tone: Tone = verdict?.tone ?? 'info';
  const additionalChecks = [...new Set(
    (result?.additional_checks ?? [])
      .filter((c): c is string => typeof c === 'string')
      .map((c) => c.trim())
      .filter(Boolean)
  )];
  const facilities = result?.required_facilities ?? [];
  const legalBasis = result?.legal_basis ?? [];
  const evaluatedKr = formatDateTimeKr(report?.evaluated_at);
  const selectedCount = selectedIdsOf(session?.judgment_schema).length;
  // 무엇을 검토했는지 — 주소와 고른 곳의 위치. 세션을 읽지 못했으면 비워 둔다.
  const addressLine = addressLineOf(
    (report?.address ?? session?.address) as Record<string, unknown> | null | undefined
  );
  const targets = selectedTargetsOf(session?.judgment_schema);
  // HOLD(데이터 부족)면 엔진이 permit_required 를 보수적으로 true 로 직렬화하지만 실제
  // 행위허가 필요 여부는 미정이다. boolean 만 보고 '필요'로 단정하지 않는다.
  const permit =
    result?.verdict === 'HOLD' || typeof result?.permit_required !== 'boolean'
      ? '미정 · 추가 확인 필요'
      : result.permit_required
        ? '필요'
        : '불요(또는 신고 대상)';
  const withPlan = sessionFailed || !!session?.selected_floorplan_asset_id;

  return (
    <PageColumn width={withPlan ? 'full' : 'prose'} className="session-report">
      {/* 결론이 준비되면 결론이 이 화면의 제목(h1)이다 — 문서 이름은 그 위의 작은 표시로 내린다.
          결론보다 큰 '리포트' 제목이 화면 맨 위를 차지하던 것을 바꿨다. */}
      {report !== null && result ? null : (
        <PageHeader
          title="AI 사전검토 리포트"
          subtitle={report !== null && evaluatedKr ? evaluatedKr : undefined}
        />
      )}
      <Stack gap="lg">

        {error && (
          // 일시 오류(네트워크·5xx)에도 복구 경로를 준다 — 다시 시도(전체 재조회) + 대화 복귀.
          <Alert color="danger" variant="light" radius="md">
            <Stack gap="sm">
              <Text size="sm">{error}</Text>
              <Group gap="xs">
                <Button
                  size="sm"
                  mih={44}
                  color="jippin"
                  radius="md"
                  leftSection={<IconRefresh size={16} aria-hidden />}
                  onClick={reload}
                >
                  다시 시도
                </Button>
                <Button
                  component={Link}
                  href={`/sessions/${sessionId}`}
                  size="sm"
                  mih={44}
                  variant="light"
                  color="jippin"
                  radius="md"
                  leftSection={<IconArrowLeft size={16} aria-hidden />}
                >
                  대화로 돌아가기
                </Button>
              </Group>
            </Stack>
          </Alert>
        )}

        {verdictChanged && (
          <StatusCard
            role="status"
            title="판정이 방금 갱신됐어요"
            description="도면이나 선택이 바뀌었어요. 최신 결과를 확인해 주세요."
            action={
              <Button
                color="jippin"
                radius="md"
                mih={44}
                w="fit-content"
                leftSection={<IconRefresh size={16} aria-hidden />}
                onClick={reload}
              >
                최신 리포트 불러오기
              </Button>
            }
          />
        )}

        {notReady && (
          <StatusCard
            title="리포트가 아직 준비되지 않았어요"
            description="대화에서 검토를 마치면 결과가 표시돼요."
            action={
              <Button
                component={Link}
                href={`/sessions/${sessionId}`}
                color="jippin"
                radius="md"
                mih={44}
                w="fit-content"
                leftSection={<IconArrowLeft size={16} aria-hidden />}
              >
                대화로 돌아가기
              </Button>
            }
          />
        )}

        {report === null && !notReady && !error && !verdictChanged && (
          <Stack gap="lg" aria-busy="true" aria-label="리포트 불러오는 중">
            <Skeleton height={200} radius="lg" />
            <Skeleton height={260} radius="lg" />
            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
              <Skeleton height={44} radius="md" />
              <Skeleton height={44} radius="md" />
            </SimpleGrid>
          </Stack>
        )}

        {report !== null && result && (
          <>
            <div className={withPlan ? 'report-overview report-overview--plan' : 'report-overview'}>
              <section aria-labelledby="report-verdict">
                <Stack gap="md">
                  <Stack gap="xs">
                    <Text size="sm" fw={600} c="var(--jippin-brand-copy)">
                      AI 사전검토 리포트{evaluatedKr ? ` · ${evaluatedKr}` : ''}
                    </Text>
                    <Group gap="xs" align="center" wrap="nowrap">
                      <Box component="span" display="inline-flex" c={`${tone}.7`} aria-hidden>
                        {verdict?.icon ?? <IconHelpCircle size={24} />}
                      </Box>
                      <Title order={1} id="report-verdict" className="report-verdict">
                        <VisuallyHidden>사전검토 결과: </VisuallyHidden>
                        {verdict?.label ?? result.verdict ?? '판정'}
                      </Title>
                    </Group>
                  </Stack>
                  {result.user_message && <Text>{result.user_message}</Text>}
                  {/* 다음 행동은 결론 바로 아래에 둔다 — 도면과 견적 아래로 밀려 모바일에서
                      두 화면을 내려야 보였다. */}
                  <Stack gap="xs">
                    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                      <LeadCtaButton
                        cta="report_bottom"
                        fromSession={sessionId}
                        size="md"
                        mih={48}
                        color="coral"
                        radius="md"
                      >
                        전문가 상담 신청하기
                      </LeadCtaButton>
                      <Button
                        variant="outline"
                        color="jippin"
                        radius="md"
                        size="md"
                        mih={48}
                        onClick={handleIssuePdf}
                        loading={pdfLoading}
                        leftSection={<IconFileDownload size={18} aria-hidden />}
                      >
                        PDF 리포트 받기
                      </Button>
                    </SimpleGrid>
                    {pdfError && (
                      <Alert color="danger" variant="light" radius="md" py="xs">
                        {pdfError}
                      </Alert>
                    )}
                  </Stack>
                  <Stack gap="xs" className="report-facts">
                    {addressLine && (
                      <FactRow label="검토한 집">
                        <Text fw={600} ta="right">{addressLine}</Text>
                      </FactRow>
                    )}
                    <FactRow label="대상 벽체·창호">
                      <Text fw={600}>
                        {sessionFailed
                          ? '불러올 수 없음'
                          : selectedCount > 0
                            ? `${selectedCount}곳 선택`
                            : '선택 정보 없음'}
                      </Text>
                    </FactRow>
                    {targets.length > 0 && (
                      <ol className="report-targets" aria-label="검토한 곳">
                        {targets.map(({ number, label, id }) => {
                          const where = id ? placeNameOf(session?.selected_region_evidence?.[id]) : undefined;
                          return (
                            <li key={number}>
                              <span className="plan-number">{number}</span>
                              <span>
                                <strong>{label}</strong>
                                {where ? ` · ${where}` : withPlan ? ' · 아래 도면의 같은 번호' : ''}
                              </span>
                            </li>
                          );
                        })}
                      </ol>
                    )}
                    <FactRow label="행위허가">
                      <Text fw={600} ta="right">{permit}</Text>
                    </FactRow>
                    {facilities.length > 0 && (
                      <FactRow label="필요 시설">
                        <Text fw={600} ta="right">
                          <a href="#report-facilities" className="report-jump">{facilities.length}가지 · 아래에서 확인</a>
                        </Text>
                      </FactRow>
                    )}
                    <FactRow label="추가 확인">
                      <Text fw={600}>{additionalChecks.length ? `${additionalChecks.length}건` : '없음'}</Text>
                    </FactRow>
                    {additionalChecks.length > 0 && (
                      <ul className="a2ui-risks">
                        {additionalChecks.map((check) => (
                          <li key={check} className="a2ui-risks__item">{check}</li>
                        ))}
                      </ul>
                    )}
                  </Stack>
                </Stack>
              </section>

              {/* 세션 조회 실패와 실제로 도면이 없는 검토는 구분한다. */}
              {withPlan && (
                <div className="report-drawing">
                  {sessionFailed ? (
                    <FloorplanUnavailable onRetry={reload} />
                  ) : session?.selected_floorplan_asset_id ? (
                    <ReportFloorplan
                      sessionId={sessionId}
                      assetId={session.selected_floorplan_asset_id}
                      judgment={session.judgment_schema}
                    />
                  ) : null}
                </div>
              )}

            </div>

            {report.estimate && result.verdict !== 'DENY' && (
              <section aria-labelledby="estimated-cost" className="report-estimate">
                <Title order={3} id="estimated-cost" mb="sm">예상 견적</Title>
                <EstimateBody estimate={report.estimate} />
              </section>
            )}

            {/* 결론이 '필요 시설을 확인해 주세요'라고 안내하므로 접어 두지 않고 같은 이름으로 보여 준다. */}
            {facilities.length > 0 && (
              <section aria-labelledby="report-facilities-title" id="report-facilities" className="report-facilities">
                <Title order={3} id="report-facilities-title" mb="sm">필요 시설</Title>
                <List listStyleType="none" spacing="sm">
                  {facilities.map((f, i) => (
                    <List.Item key={i} style={{ wordBreak: 'keep-all' }}>
                      <Text component="span" fw={600}>
                        {f.label}
                      </Text>
                      {f.measurement_basis ? (
                        <Text component="span" c="var(--jippin-brand-copy)">
                          {' '}
                          — {f.measurement_basis}
                        </Text>
                      ) : null}
                    </List.Item>
                  ))}
                </List>
              </section>
            )}

            <Accordion
              multiple
              defaultValue={legalBasis.length ? ['legal'] : []}
              variant="default"
              order={3}
              styles={{
                item: { borderColor: 'var(--jippin-brand-border)' },
                control: { paddingInline: 0, minHeight: 48 },
                label: {
                  fontSize: 'var(--mantine-h3-font-size)',
                  fontWeight: 600,
                  color: 'var(--jippin-brand-ink)'
                },
                content: { paddingInline: 0 }
              }}
            >
              {legalBasis.length > 0 && (
                <Accordion.Item value="legal">
                  <Accordion.Control>법적 근거</Accordion.Control>
                  <Accordion.Panel>
                    <Stack gap="sm">
                      <List listStyleType="none" spacing="sm">
                        {legalBasis.map((l, i) => {
                          const cite = [l.statute, l.article].filter(Boolean).join(' ');
                          return (
                            <List.Item key={i} style={{ wordBreak: 'keep-all' }}>
                              {l.url ? (
                                // FR-REPORT-009 — 법령 원문 링크가 있으면 조문 표기를 링크로 연다.
                                <a
                                  href={l.url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  style={{ color: 'var(--jippin-brand-primary)', fontWeight: 600 }}
                                >
                                  {cite}
                                </a>
                              ) : (
                                <Text component="span" fw={600}>
                                  {cite}
                                </Text>
                              )}
                              {l.summary ? (
                                <Text component="span" c="dimmed">
                                  {' '}
                                  — {l.summary}
                                </Text>
                              ) : null}
                            </List.Item>
                          );
                        })}
                      </List>
                      {result.ruleset_version && (
                        // RULE-003 — 판정 결정성 추적 키(적용 룰셋 버전) 노출.
                        <Text size="xs" c="dimmed">
                          검토 기준 {result.ruleset_version}
                        </Text>
                      )}
                    </Stack>
                  </Accordion.Panel>
                </Accordion.Item>
              )}

            </Accordion>
          </>
        )}

        {/* AGENTS.md §4.6: 리포트 화면 안에 inline LegalNotice 를 보장. */}
        <LegalNotice variant="inline" />

        {/* 보조 내비 — 미준비 상태는 위 카드가 '대화로 돌아가기'를 이미 제공하므로 생략. */}
        {report !== null ? (
          <Group justify="space-between">
            <Button
              component={Link}
              href={`/sessions/${sessionId}`}
              variant="subtle"
              color="jippin"
              radius="md"
              mih={44}
              leftSection={<IconArrowLeft size={16} aria-hidden />}
            >
              대화로 돌아가기
            </Button>
            <Button
              component={Link}
              href="/sessions"
              variant="subtle"
              color="jippin"
              radius="md"
              mih={44}
            >
              새 검토 시작
            </Button>
          </Group>
        ) : null}
      </Stack>
    </PageColumn>
  );
}

/** 원(KRW) 표기 — 천 단위 구분. */
function won(amount: number): string {
  return `${amount.toLocaleString('ko-KR')}원`;
}

/** 견적 항목 1줄의 금액 문구 — 정액/전제 범위/단가/별도견적을 구분해 표기. */
function amountText(item: NonNullable<EstimateResult['items']>[number]): string {
  if (typeof item.amount_min === 'number') {
    if (typeof item.amount_max === 'number' && item.amount_max > item.amount_min) {
      return `${won(item.amount_min)}~${won(item.amount_max)}`;
    }
    return won(item.amount_min);
  }
  if (typeof item.unit_amount === 'number') {
    return `${won(item.unit_amount)}${item.unit ? ` / ${item.unit.replace(/^원\//, '')}` : ''}~`;
  }
  return '별도 견적';
}

/** 예상 견적(REPORT-003) — estimate-result 계약(1.1.0) 기반 예비 안내. */
function EstimateBody({ estimate }: { estimate: EstimateResult }) {
  const items = estimate.items ?? [];
  // 배포 스큐 방어: 구(1.0.0) API 응답엔 1.1.0 필드가 없다 — 전부 옵셔널로 접근한다.
  const assumptions = estimate.assumptions ?? [];
  const total = estimate.total_range;
  const hasTotal = total && total.max > 0;
  const partial = items.some((item) => item.amount_min == null);
  const footnotes = [
    ...(estimate.variance_notes ?? []),
    ...(estimate.disclaimer ? [estimate.disclaimer] : [])
  ];
  return (
    <Stack gap="md">
      <Text size="sm" c="var(--jippin-brand-copy)">
        참고용{estimate.vat_included ? ' · 부가세 포함' : ''}
      </Text>

      <Stack component="dl" gap="sm" m={0} className="report-estimate__items">
        {items.map((item) => (
          <div key={item.code}>
            <Text component="dt" fw={500}>{item.label}</Text>
            <Text component="dd" m={0} fw={600} ta="right">
              {amountText(item)}
            </Text>
            {item.note && (
              <Text component="dd" m={0} size="sm" c="var(--jippin-brand-copy)" className="report-estimate__note">
                {item.note}
              </Text>
            )}
          </div>
        ))}
      </Stack>

      {hasTotal && (
        <>
          <Divider />
          <Group justify="space-between" align="center" gap="xs" className="report-estimate__sum">
            <Text fw={600}>{partial ? '소계 (별도 견적 제외)' : '예상 합계'}</Text>
            {/* 금액 강조는 굵기만 — coral 은 전환 CTA 전용이라 금액에 쓰지 않는다. */}
            <Text fw={700} ta="right" ml="auto" style={{ fontVariantNumeric: 'tabular-nums' }}>
              {total.max > total.min ? `${won(total.min)}~${won(total.max)}` : won(total.min)}
            </Text>
          </Group>
        </>
      )}

      {assumptions.length > 0 && (
        <List listStyleType="none" size="sm" spacing="xs" c="var(--jippin-brand-copy)">
          {assumptions.map((assumption, i) => (
            <List.Item key={i} style={{ wordBreak: 'keep-all' }}>
              {assumption}
            </List.Item>
          ))}
        </List>
      )}

      {footnotes.length > 0 && (
        <Stack gap="xs">
          {footnotes.map((note, i) => (
            <Text key={i} size="sm" c="var(--jippin-brand-copy)" style={{ wordBreak: 'keep-all' }}>
              {note}
            </Text>
          ))}
        </Stack>
      )}

      {estimate.source_url && (
        <Button
          component={Link}
          href={estimate.source_url}
          variant="subtle"
          color="jippin"
          size="sm"
          mih={44}
          w="fit-content"
        >
          비용 안내 자세히 보기 →
        </Button>
      )}
    </Stack>
  );
}
