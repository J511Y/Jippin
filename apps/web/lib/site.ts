/**
 * 사이트 전역 SEO/GEO 메타데이터 SSOT.
 *
 * - 모든 절대 URL·canonical·sitemap·robots·JSON-LD 가 본 모듈을 단일 소스로 사용한다.
 * - 운영 도메인은 `https://jippin.ai` (ADR-0006: Vercel Pro, apex + www). 프리뷰 등
 *   다른 origin 에서 빌드할 때만 `NEXT_PUBLIC_SITE_URL` 로 덮어쓴다.
 */

/** canonical origin (no trailing slash). */
export const SITE_URL = (
  process.env.NEXT_PUBLIC_SITE_URL ?? 'https://jippin.ai'
).replace(/\/$/, '');

export const SITE_NAME = '집핀';
export const SITE_NAME_FULL = '집핀 (Jippin)';

/**
 * Google Tag Manager 컨테이너 ID. 브라우저로 그대로 노출되는 공개 클라이언트
 * 식별자라 코드에 둔다. GA4 등 실제 태그는 GTM 컨테이너 안에서 관리한다.
 * 프리뷰/스테이징 컨테이너 분리 시에만 `NEXT_PUBLIC_GTM_ID` 로 덮어쓴다.
 */
export const GTM_CONTAINER_ID =
  process.env.NEXT_PUBLIC_GTM_ID ?? 'GTM-TQN3DM5W';

/**
 * Google Ads 태그 ID(`AW-…`). Google Ads 가 안내한 "Google 태그(gtag.js)" 스니펫을
 * GTM 컨테이너와 별개로 직접 설치한다 — 전환 링커 쿠키(`_gcl_aw`)·리마케팅·향상된
 * 전환의 기반 태그. GTM ID 와 같은 공개 식별자 원칙으로 코드에 둔다.
 *
 * gtag.js 와 GTM 은 `window.dataLayer` 를 공유하며 같은 페이지에 공존해도 된다
 * (Google 공식 지원). 다만 GTM 컨테이너 안에도 같은 AW ID 의 전환 태그를 두면
 * 전환이 중복 집계될 수 있으니 전환 이벤트는 한쪽에서만 발화시킨다.
 * 프리뷰/테스트 계정을 분리할 때만 `NEXT_PUBLIC_GOOGLE_ADS_ID` 로 덮어쓴다.
 */
export const GOOGLE_ADS_TAG_ID =
  process.env.NEXT_PUBLIC_GOOGLE_ADS_ID ?? 'AW-18195685986';

/**
 * 네이버 서치어드바이저(웹마스터 도구) 사이트 소유확인 토큰 — HTML 태그 방식.
 * `<meta name="naver-site-verification">` 로 `<head>` 에 그대로 노출되는 공개 값이라
 * 코드에 둔다(GTM ID 와 같은 원칙). 웹마스터 도구에 등록한 `https://jippin.ai` 와
 * 1:1 로 묶인 값이므로 재발급 시 여기만 갱신한다. 프리뷰 origin 에도 렌더되지만
 * 소유확인은 등록 URL 을 직접 크롤해 대조하므로 무해하다.
 */
export const NAVER_SITE_VERIFICATION =
  'e9aa6d7acb921967c5a3ec2b123815c295ca806c';

/**
 * 기능별 이용가이드 PDF 경로 — `public/guides/*.pdf` 정적 파일. 각 기능 진입 화면의
 * "사용 가이드" 버튼이 새 탭(`target="_blank"`)으로 연다. 파일명은 URL 인코딩·CDN
 * 캐시 키 문제를 피하려고 ASCII 로 두고, 원본(한글 제목)은 운영자가 관리한다.
 */
export const USAGE_GUIDE_URLS = {
  /** 사전검토(벽 철거·확장 도면 검토) 이용가이드 — `/sessions` 진입 화면. */
  precheck: '/guides/precheck-guide.pdf',
  /** 우리집 체크(건축물대장 위반건축물 셀프 진단) 이용가이드 — `/home-check`. */
  homeCheck: '/guides/home-check-guide.pdf'
} as const;

/**
 * 검색·LLM 인입 키워드. 사용자 지정 핵심 키워드 + 동의어/롱테일.
 * (베란다 확장 / 인테리어 / 아파트 확장 / 화단철거 / 가벽철거 / 사전검토)
 */
export const SITE_KEYWORDS = [
  '베란다 확장',
  '발코니 확장',
  '아파트 확장',
  '인테리어',
  '화단철거',
  '가벽철거',
  '사전검토',
  '확장 가능여부',
  '내력벽 철거',
  '비내력벽',
  '벽 철거',
  '행위허가',
  '입주민 동의서',
  '방화판 시공'
];

/** 홈/기본 메타 설명. 핵심 키워드를 자연스러운 문장에 녹였다. */
export const SITE_DESCRIPTION =
  '베란다(발코니) 확장·벽 철거 전에 구조와 행위허가 필요 여부를 검토하세요. 주소로 평면도를 찾거나 직접 올릴 수 있습니다.';

/** OG/트위터 카드 기본 이미지(루트 public). */
export const SITE_OG_IMAGE = '/logo.png';

/** 절대 URL 헬퍼. */
export function absoluteUrl(path = '/'): string {
  return `${SITE_URL}${path.startsWith('/') ? path : `/${path}`}`;
}

/**
 * JSON-LD 를 ``<script type="application/ld+json">`` 에 인라인하기 위한 직렬화.
 *
 * ``JSON.stringify`` 는 ``<`` 를 이스케이프하지 않아 콘텐츠에 ``</script>`` 가
 * 들어오면(관리자 편집·DB 직접 수정 경로) 스크립트가 조기 종료되어 뒤따르는
 * 마크업이 실행될 수 있다. ``<`` 를 유니코드 이스케이프(backslash-u003c)로 치환해
 * 차단한다(JSON 파싱 결과는 동일).
 */
export function safeJsonLd(data: unknown): string {
  return JSON.stringify(data).replace(/</g, '\\u003c');
}

/**
 * 홈 화면에 주입하는 JSON-LD 그래프.
 * Organization + WebSite + Service(제공 서비스) + FAQPage 를 한 @graph 로 묶어
 * 검색 리치 결과와 LLM 의 사실 추출(GEO) 정확도를 동시에 높인다.
 *
 * 수치·문구는 홈/가격 화면 카피와 일치시킨다(2007년~, 누적 25,000+건).
 */
export const SITE_FAQ: { question: string; answer: string }[] = [
  {
    question: '베란다(발코니) 확장은 합법인가요? 행위허가가 필요한가요?',
    answer:
      '집마다 허가·신고 요건이 달라요. 공사 전에 관리사무소와 관할 지자체에 필요한 절차를 확인하세요.'
  },
  {
    question: '어떤 벽을 철거할 수 있나요? 내력벽도 철거가 되나요?',
    answer:
      '내력벽은 건물을 지탱하므로 철거하지 마세요. 도면에서 비내력벽 후보로 보여도 실제 구조는 전문가와 확인해야 해요.'
  },
  {
    question: '사전검토는 시간이 얼마나 걸리나요?',
    answer:
      '도면 상태와 추가 확인 사항에 따라 달라져요. 평면도가 있다면 바로 올려 주세요.'
  },
  {
    question: '화단철거·가벽철거나 거실 확장 같은 인테리어 공사도 가능한가요?',
    answer:
      '네. 공사 전 검토부터 행위허가 대행, 시공, 사용검사까지 필요한 단계만 의뢰할 수 있어요.'
  },
  {
    question: '발코니 확장 시 방화판·방화유리가 꼭 필요한가요?',
    answer:
      '방화시설 요건은 현장 조건에 따라 달라요. 관할 지자체에 우리 집에 필요한 시설을 확인하세요.'
  }
];

export function buildHomeJsonLd() {
  const orgId = `${SITE_URL}/#organization`;
  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'Organization',
        '@id': orgId,
        name: SITE_NAME_FULL,
        alternateName: ['집핀', 'Jippin'],
        url: SITE_URL,
        logo: absoluteUrl(SITE_OG_IMAGE),
        description: SITE_DESCRIPTION,
        foundingDate: '2007',
        areaServed: { '@type': 'Country', name: '대한민국' },
        knowsAbout: SITE_KEYWORDS
      },
      {
        '@type': 'WebSite',
        '@id': `${SITE_URL}/#website`,
        url: SITE_URL,
        name: SITE_NAME_FULL,
        inLanguage: 'ko-KR',
        description: SITE_DESCRIPTION,
        publisher: { '@id': orgId }
      },
      {
        '@type': 'Service',
        '@id': `${SITE_URL}/#service`,
        name: '베란다 확장·벽 철거 AI 사전검토 및 행위허가 대행',
        serviceType: '발코니 확장 / 인테리어 행위허가 사전검토',
        provider: { '@id': orgId },
        areaServed: { '@type': 'Country', name: '대한민국' },
        description:
          '평면도로 벽 철거·발코니 확장 가능성을 검토하고, 입주민 동의서와 행위허가 신청을 대행합니다.',
        offers: {
          '@type': 'Offer',
          price: '0',
          priceCurrency: 'KRW',
          description: '로그인 없이 무료 AI 사전검토'
        }
      },
      {
        '@type': 'FAQPage',
        '@id': `${SITE_URL}/#faq`,
        mainEntity: SITE_FAQ.map((f) => ({
          '@type': 'Question',
          name: f.question,
          acceptedAnswer: { '@type': 'Answer', text: f.answer }
        }))
      }
    ]
  };
}

/**
 * `/home-check`(우리집 체크) 랜딩 JSON-LD.
 *
 * 운영에 새로 열린 기능이라 홈 `@graph` 에는 없는 별도 서비스(위반건축물 셀프 진단)다.
 * WebPage + Service + BreadcrumbList 로 LLM(GEO)·검색이 "우리집 체크"를 집핀의 독립
 * 서비스로 인식하게 한다. 지원/미지원 대상(집합건물 vs 단독·다가구)을 description 에
 * 명시해 "오피스텔도 되나요?" 같은 질의에 정확히 답하도록 한다.
 */
export function buildHomeCheckJsonLd() {
  const orgId = `${SITE_URL}/#organization`;
  const pageUrl = absoluteUrl('/home-check');
  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'WebPage',
        '@id': `${pageUrl}#webpage`,
        url: pageUrl,
        name: '우리집 체크 — 위반건축물 셀프 진단',
        inLanguage: 'ko-KR',
        isPartOf: { '@id': `${SITE_URL}/#website` },
        about: { '@id': `${pageUrl}#service` }
      },
      {
        '@type': 'Service',
        '@id': `${pageUrl}#service`,
        name: '우리집 체크 (건축물대장 위반건축물 셀프 진단)',
        serviceType: '건축물대장 전유부·표제부 조회 기반 위반건축물 확인',
        provider: { '@id': orgId },
        areaServed: { '@type': 'Country', name: '대한민국' },
        description:
          '아파트·연립·다세대(빌라)·오피스텔·도시형 생활주택 등 집합건물 세대의 건축물대장(전유부·표제부)을 조회해 위반건축물(노란딱지) 표시 여부와 확장·변경 등재 여부를 로그인 없이 셀프로 확인합니다. 단독주택·다가구주택·상가 단독건물은 일반건축물대장 소관이라 현재 미지원입니다.',
        offers: {
          '@type': 'Offer',
          price: '0',
          priceCurrency: 'KRW',
          description: '우리집 체크 무료 — 로그인 없이 건축물대장 셀프 조회'
        }
      },
      {
        '@type': 'BreadcrumbList',
        itemListElement: [
          { '@type': 'ListItem', position: 1, name: '홈', item: SITE_URL },
          { '@type': 'ListItem', position: 2, name: '우리집 체크', item: pageUrl }
        ]
      }
    ]
  };
}

/**
 * `/prices`(가격) JSON-LD. 가격은 전형적 LLM 질의("베란다 확장 비용", "사전검토
 * 무료냐")라 OfferCatalog 로 단계별 제공물을 구조화한다. 정가가 없는 "문의" 단계는
 * 허위 가격 schema 를 넣지 않고 description 으로만 표기한다(price 미기재).
 */
export function buildPricesJsonLd() {
  const orgId = `${SITE_URL}/#organization`;
  return {
    '@context': 'https://schema.org',
    '@type': 'Service',
    '@id': `${absoluteUrl('/prices')}#pricing`,
    name: '집핀 서비스 — AI 사전검토·행위허가 대행 가격',
    provider: { '@id': orgId },
    areaServed: { '@type': 'Country', name: '대한민국' },
    hasOfferCatalog: {
      '@type': 'OfferCatalog',
      name: '집핀 서비스 가격',
      itemListElement: [
        {
          '@type': 'Offer',
          name: 'AI 사전검토',
          price: '0',
          priceCurrency: 'KRW',
          description: '평면도로 철거·확장 가능성을 검토해요.'
        },
        {
          '@type': 'Offer',
          name: '전문가 단건 상담',
          priceCurrency: 'KRW',
          description: '담당 전문가가 진행하는 1:1 맞춤 도면 검토·현장 리스크 피드백(가격 문의).'
        },
        {
          '@type': 'Offer',
          name: '행위허가 대행',
          priceCurrency: 'KRW',
          description: '입주민 동의서 징구부터 행위허가 신청·승인까지 전 과정 대행(가격 문의).'
        }
      ]
    }
  };
}

/** 홈의 진행 순서와 사전검토 안내의 HowTo에 같은 문구를 쓴다. */
export const PRECHECK_STEPS = [
  { name: '평면도 찾기', text: '주소로 찾거나 직접 올려 주세요.' },
  { name: '우리 집과 비교', text: '방과 발코니의 위치, 좌우 방향을 확인해요.' },
  { name: '검토할 곳 선택', text: '도면에서 철거하려는 벽이나 창호를 골라요.' },
  { name: '사전검토 리포트', text: '검토 결과와 공사 전 확인할 점을 살펴보세요.' }
];

/**
 * `/sessions/landing`(사전검토 안내) JSON-LD.
 *
 * 인터랙티브 세션(`/sessions/*`)은 noindex 라 GEO 가치가 없으므로, 색인 가능한 서버렌더
 * 랜딩이 사전검토의 사실(무료·로그인 불필요·도면 분석·행위허가)을 LLM·검색에
 * 노출하는 단일 인입면이 된다. WebPage + Service + HowTo + FAQPage + BreadcrumbList.
 */
export function buildSessionsLandingJsonLd() {
  const orgId = `${SITE_URL}/#organization`;
  const pageUrl = absoluteUrl('/sessions/landing');
  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'WebPage',
        '@id': `${pageUrl}#webpage`,
        url: pageUrl,
        name: 'AI 사전검토 — 베란다 확장·벽 철거 가능성',
        inLanguage: 'ko-KR',
        isPartOf: { '@id': `${SITE_URL}/#website` },
        about: { '@id': `${SITE_URL}/#service` }
      },
      {
        '@type': 'Service',
        '@id': `${pageUrl}#service`,
        name: 'AI 사전검토 (벽 철거·확장 가능 여부 진단)',
        serviceType: '평면도·주소 기반 행위허가 가능성 AI 사전검토',
        provider: { '@id': orgId },
        areaServed: { '@type': 'Country', name: '대한민국' },
        description:
          SITE_DESCRIPTION,
        offers: {
          '@type': 'Offer',
          price: '0',
          priceCurrency: 'KRW',
          description: '로그인 없이 무료 AI 사전검토'
        }
      },
      {
        '@type': 'HowTo',
        '@id': `${pageUrl}#howto`,
        name: '평면도로 AI 사전검토 받는 법',
        step: PRECHECK_STEPS.map((s, i) => ({
          '@type': 'HowToStep',
          position: i + 1,
          name: s.name,
          text: s.text
        }))
      },
      {
        '@type': 'FAQPage',
        '@id': `${pageUrl}#faq`,
        mainEntity: SITE_FAQ.map((f) => ({
          '@type': 'Question',
          name: f.question,
          acceptedAnswer: { '@type': 'Answer', text: f.answer }
        }))
      },
      {
        '@type': 'BreadcrumbList',
        itemListElement: [
          { '@type': 'ListItem', position: 1, name: '홈', item: SITE_URL },
          { '@type': 'ListItem', position: 2, name: 'AI 사전검토', item: pageUrl }
        ]
      }
    ]
  };
}
