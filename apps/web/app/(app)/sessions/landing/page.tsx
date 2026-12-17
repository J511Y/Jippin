import {
  Box,
  Button,
  Container,
  Group,
  SimpleGrid,
  Stack,
  Text,
  ThemeIcon,
  Title
} from '@mantine/core';
import {
  IconAlertTriangle,
  IconArrowRight,
  IconCheck,
  IconChevronDown,
  IconFileCheck,
  IconLock,
  IconUpload
} from '@tabler/icons-react';
import type { Metadata } from 'next';

import { START_QUESTIONS } from '@/lib/agent/start-questions';
import { buildSessionsLandingJsonLd, safeJsonLd, SITE_FAQ } from '@/lib/site';

/**
 * `/sessions/landing` — 사전검토 외부 마케팅 랜딩(색인·LLM 인입 전용, 단일 전환 퍼널).
 *
 * 역할 분리(사용자 결정): 홈(`/`)은 회사·전체 서비스 소개, 이 페이지는 광고/검색으로
 * 들어온 방문자를 **무료 AI 사전검토 시작(`/sessions`)** 한 가지 행동으로 전환시키는
 * 데 특화한다. 따라서 홈과 겹치던 리포트 카드·StatBand·동일 스텝퍼를 의도적으로 쓰지
 * 않고, 예시 대화와 편집할 수 있는 첫 질문, 확인 항목, FAQ를 제공한다.
 *
 * 정적 server component(GSAP 미사용) — 콘텐츠 100% SSR 텍스트(SEO/GEO) + 가벼운 LCP.
 */
export const metadata: Metadata = {
  title: 'AI 사전검토 — 베란다 확장·벽 철거 가능성',
  description:
    '베란다 확장·벽 철거 전 평면도로 구조와 행위허가 필요 여부를 검토하세요. 주소로 도면을 찾거나 직접 올릴 수 있어요.',
  alternates: { canonical: '/sessions/landing' },
  openGraph: {
    title: 'AI 사전검토 — 집핀',
    description:
      '베란다 확장·벽 철거 전 무료 AI 사전검토. 주소로 평면도를 찾거나 직접 올려 보세요.',
    url: '/sessions/landing'
  }
};

// 사전검토 결과 — 색만으로 의미를 전하지 않도록 라벨과 아이콘을 함께 쓴다.
// 상태색은 warning/danger 토큰만 쓴다 — 코랄은 전환 CTA 전용이라 상태에 금지(BRAND).
const VERDICTS = [
  {
    icon: IconCheck,
    color: 'jippin' as const,
    tag: '가능성 있음',
    desc: '도면에서 비내력벽 후보를 표시해요.'
  },
  {
    icon: IconFileCheck,
    color: 'warning' as const,
    tag: '확인 필요',
    desc: '행위허가와 입주민 동의가 필요한지 살펴봐요.'
  },
  {
    icon: IconAlertTriangle,
    color: 'danger' as const,
    tag: '주의',
    desc: '내력벽 후보와 구조상 주의할 곳을 알려 드려요.'
  }
];

// 타입 스케일은 테마 토큰이 SSOT — 페이지별 임의 clamp 발명 금지(TYPOGRAPHY.md §2).
// 히어로 h1 = hero 토큰(32→44px), 섹션 h2 = display 토큰(24→28px).
const DISPLAY = {
  fontSize: 'var(--jippin-fz-hero)',
  lineHeight: 1.1,
  letterSpacing: '-0.03em',
  wordBreak: 'keep-all' as const
};
const H2 = {
  fontSize: 'var(--jippin-fz-display)',
  lineHeight: 1.2,
  letterSpacing: '-0.02em',
  wordBreak: 'keep-all' as const
};
// 랜딩 섹션 세로 패딩 공용 토큰 — 3개 랜딩(홈·가격·사전검토)이 공유.
const SECTION_PY = 'var(--jippin-section-py)';

function Eyebrow({ children }: { children: React.ReactNode }) {
  return (
    <Text
      fw={700}
      fz="sm"
      c="var(--jippin-brand-primary)"
      style={{ letterSpacing: '0.04em', textTransform: 'uppercase' }}
    >
      {children}
    </Text>
  );
}

export default function SessionsLandingPage() {
  return (
    <Box>
      {/* JSON-LD: WebPage · Service · HowTo · FAQ · BreadcrumbList (SEO 리치결과 + GEO) */}
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: safeJsonLd(buildSessionsLandingJsonLd()) }}
      />

      {/* ── HERO (채팅형 — 실제 제품을 보여 준다) ───────────────── */}
      <Box style={{ borderBottom: '1px solid var(--jippin-brand-border)' }}>
        <Container size="lg" style={{ paddingTop: SECTION_PY, paddingBottom: SECTION_PY }}>
          <SimpleGrid cols={{ base: 1, md: 2 }} spacing={56} verticalSpacing={44}>
            <Stack gap="xl" justify="center">
              <Stack gap="lg">
                <Eyebrow>무료 AI 사전검토</Eyebrow>
                <Title order={1} style={DISPLAY}>
                  베란다 확장, 거실 벽 철거
                  <br />
                  <Text component="span" inherit c="var(--jippin-brand-primary)">
                    우리 집은 될까요?
                  </Text>
                </Title>
                <Text size="lg" c="dimmed" maw={500} style={{ wordBreak: 'keep-all', lineHeight: 1.65 }}>
                  주소로 평면도를 찾거나 직접 올려서, 검토할 벽과 창호를 골라 보세요.
                </Text>
              </Stack>

              <Stack gap="sm">
                <Group gap="sm">
                  {/* 제품 진입 1차 액션 — 이 페이지의 /sessions CTA 는 전부 jippin filled
                      한 가지 모양만 쓴다(버튼 위계 §2). 서버 컴포넌트라 component={Link} 는
                      SSG prerender 를 깨뜨려 네이티브 앵커를 유지한다(not-found.tsx 와 동일). */}
                  <Button
                    component="a"
                    href="/sessions"
                    size="lg"
                    color="jippin"
                    rightSection={<IconArrowRight size={18} />}
                  >
                    무료로 확인하기
                  </Button>
                </Group>
                <Group gap="lg" mt={2}>
                  <Group gap={6} wrap="nowrap">
                    <IconLock size={15} color="var(--jippin-brand-primary)" />
                    <Text size="sm" c="var(--jippin-brand-copy)">로그인 없이</Text>
                  </Group>
                  <Group gap={6} wrap="nowrap">
                    <IconUpload size={15} color="var(--jippin-brand-primary)" />
                    <Text size="sm" c="var(--jippin-brand-copy)">도면 없이도 질문 가능</Text>
                  </Group>
                </Group>
              </Stack>
            </Stack>

            <Stack gap="md" justify="center">
              <Text size="sm" fw={600} c="var(--jippin-brand-copy)">대화 예시</Text>
              <div className="chat-user-text">거실과 주방 사이 벽을 철거해도 될까요?</div>
              <Stack gap="xs" align="flex-start" style={{ wordBreak: 'keep-all' }}>
                <Text fw={700} c="var(--jippin-brand-primary)">집핀</Text>
                <Text>
                  먼저 평면도에서 벽 위치를 알려 주세요. 도면이 없다면 주소로 찾아볼 수 있어요.
                </Text>
              </Stack>
            </Stack>
          </SimpleGrid>
        </Container>
      </Box>

      {/* 주제만 전달하고, 사용자가 직접 보내기 전에는 대화를 만들지 않는다. */}
      <Box style={{ borderBottom: '1px solid var(--jippin-brand-border)' }}>
        <Container size="lg" style={{ paddingTop: SECTION_PY, paddingBottom: SECTION_PY }}>
          <SimpleGrid cols={{ base: 1, md: 2 }} spacing="xl">
            <Title order={2} style={H2}>질문을 골라 시작하세요</Title>
            <Stack gap={0}>
              {START_QUESTIONS.map(({ id, question }) => (
                <a className="landing-question" key={id} href={`/sessions?topic=${id}`}>
                  {question}
                  <IconArrowRight size={18} aria-hidden />
                </a>
              ))}
            </Stack>
          </SimpleGrid>
        </Container>
      </Box>

      {/* 사전검토에서 확인할 항목 */}
      <Box>
        <Container size="lg" style={{ paddingTop: SECTION_PY, paddingBottom: SECTION_PY }}>
          <Stack gap="xl">
            <Stack gap="sm" maw={640}>
              <Eyebrow>사전검토 리포트</Eyebrow>
              <Title order={2} style={H2}>
                공사 전에 확인할 점
              </Title>
            </Stack>

            <SimpleGrid cols={{ base: 1, md: 3 }} spacing="lg">
              {VERDICTS.map((v) => (
                <Stack key={v.tag} gap="xs" pt="md" style={{ borderTop: '1px solid var(--jippin-brand-border)' }}>
                  <Group gap="xs" wrap="nowrap" align="center">
                    <ThemeIcon size={26} variant="transparent" color={v.color} p={0} aria-hidden>
                      <v.icon size={24} />
                    </ThemeIcon>
                    <Text fw={700} size="lg">{v.tag}</Text>
                  </Group>
                  <Text c="var(--jippin-brand-copy)" style={{ wordBreak: 'keep-all' }}>{v.desc}</Text>
                </Stack>
              ))}
            </SimpleGrid>
          </Stack>
        </Container>
      </Box>

      {/* ── FAQ ──────────────────────────────────────────────── */}
      <Box style={{ background: 'var(--mantine-color-jippin-0)' }}>
        <Container size="md" style={{ paddingTop: SECTION_PY, paddingBottom: SECTION_PY }}>
          <Stack gap="xl">
            <Title order={2} style={H2}>자주 묻는 질문</Title>
            <div className="landing-faq">
              {SITE_FAQ.map((faq) => (
                <details key={faq.question}>
                  <summary>
                    {faq.question}
                    <IconChevronDown size={18} aria-hidden />
                  </summary>
                  <Text c="var(--jippin-brand-copy)" pb="md">{faq.answer}</Text>
                </details>
              ))}
            </div>
          </Stack>
        </Container>
      </Box>

      {/* ── 마무리 CTA ───────────────────────────────────────── */}
      {/* 코랄 틴트 그라데이션 제거 — 격자 캔버스가 페이지를 닫는다. 제품 진입 CTA 는
          히어로와 같은 jippin filled 1종(코랄은 상담 전환 전용, 이 페이지엔 없음). */}
      <Box>
        <Container size="md" style={{ paddingTop: SECTION_PY, paddingBottom: SECTION_PY }}>
          <Stack gap="lg" align="center" ta="center">
            <Button component="a" href="/sessions" size="lg" color="jippin" rightSection={<IconArrowRight size={18} />}>
              무료 사전검토 시작
            </Button>
            <Text size="xs" c="dimmed" maw={560} style={{ wordBreak: 'keep-all' }}>
              본 서비스는 AI 기반 사전 검토 시스템입니다. 최종 행위허가 여부는 관할 행정기관 판단에 따라 달라질 수 있습니다.
            </Text>
          </Stack>
        </Container>
      </Box>
    </Box>
  );
}
