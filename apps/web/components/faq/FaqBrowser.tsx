'use client';

import {
  Box,
  Button,
  Group,
  Highlight,
  Pagination,
  Stack,
  Text,
  TextInput
} from '@mantine/core';
import { IconChevronRight } from '@tabler/icons-react';
import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useEffect, useMemo, useRef, useState } from 'react';

import {
  FAQ_CATEGORY_LABELS,
  FAQ_CATEGORY_ORDER,
  type FaqCategory,
  type FaqItem
} from '@/lib/faq';

/** 한 페이지에 보여줄 질문 수 — 이를 넘으면 페이징 컨트롤을 노출한다. */
const PAGE_SIZE = 10;

type CategoryFilter = FaqCategory | 'all';

function isCategoryFilter(value: string | null): value is CategoryFilter {
  return value === 'all' || (value !== null && Object.hasOwn(FAQ_CATEGORY_LABELS, value));
}

/**
 * 자주묻는질문 목록 브라우저 — 카테고리 필터 + 질문 검색(하이라이팅) + 페이징.
 *
 * 서버 컴포넌트(`/faq`)에서 전체 목록(현재 44건)을 받아 클라이언트에서 필터링한다.
 * 질문을 클릭하면 상세(`/faq/{faqId}`)로 이동한다. 필터·검색어·페이지는 URL 쿼리
 * (`?category=&q=&page=`)와 동기화한다 — SEO 를 위해 SSR 은 기본 상태(전체/1페이지)로
 * 렌더해 질문 링크가 HTML 에 포함되게 하고, URL 쿼리는 마운트 후 적용한다
 * (`useSearchParams` 를 쓰면 정적 프리렌더에서 본문이 통째로 클라이언트 렌더로
 * 밀려 크롤러가 링크를 못 본다).
 */
export function FaqBrowser({ items }: { items: FaqItem[] }) {
  const router = useRouter();
  const pathname = usePathname();

  const [category, setCategory] = useState<CategoryFilter>('all');
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(1);
  const results = useRef<HTMLDivElement>(null);

  // 공유된 URL(`/faq?category=&q=&page=`)의 상태는 마운트 후 한 번만 반영한다.
  // SSR 을 기본 상태로 렌더해 hydration 불일치 없이 질문 링크를 HTML 에 남기기
  // 위한 의도된 1회 동기화라(외부 시스템 = URL), 해당 룰만 이 블록에서 끈다.
  useEffect(() => {
    /* eslint-disable react-hooks/set-state-in-effect */
    const params = new URLSearchParams(window.location.search);
    const rawCategory = params.get('category');
    if (isCategoryFilter(rawCategory)) setCategory(rawCategory);
    const rawQuery = params.get('q');
    if (rawQuery) setQuery(rawQuery);
    const rawPage = Number(params.get('page'));
    if (Number.isInteger(rawPage) && rawPage >= 1) setPage(rawPage);
    /* eslint-enable react-hooks/set-state-in-effect */
  }, []);

  /** 상태 변경을 URL 쿼리에 반영한다(기본값은 쿼리에서 생략해 URL 을 짧게 유지). */
  const syncUrl = (next: { category: CategoryFilter; q: string; page: number }) => {
    const params = new URLSearchParams();
    if (next.category !== 'all') params.set('category', next.category);
    if (next.q.trim()) params.set('q', next.q.trim());
    if (next.page > 1) params.set('page', String(next.page));
    const qs = params.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  };

  const handleCategory = (value: CategoryFilter) => {
    setCategory(value);
    setPage(1);
    syncUrl({ category: value, q: query, page: 1 });
  };

  const handleQuery = (value: string) => {
    setQuery(value);
    setPage(1);
    syncUrl({ category, q: value, page: 1 });
  };

  const handlePage = (value: number) => {
    setPage(value);
    syncUrl({ category, q: query, page: value });
    results.current?.focus({ preventScroll: true });
    results.current?.scrollIntoView({ block: 'start' });
  };

  const keyword = query.trim();
  const filtered = useMemo(() => {
    const lowered = keyword.toLowerCase();
    return items.filter(
      (item) =>
        (category === 'all' || item.categories.includes(category)) &&
        (lowered === '' || item.question.toLowerCase().includes(lowered))
    );
  }, [items, category, keyword]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const currentPage = Math.min(page, totalPages);
  const visible = filtered.slice(
    (currentPage - 1) * PAGE_SIZE,
    currentPage * PAGE_SIZE
  );

  return (
    <Stack gap="md">
      <TextInput
        value={query}
        onChange={(event) => handleQuery(event.currentTarget.value)}
        placeholder="질문 검색"
        aria-label="자주 묻는 질문 검색"
        size="md"
        className="faq-search"
        styles={{ input: { minHeight: 44 } }}
        radius="md"
      />

      {/* 카테고리 필터 칩 — 강조(primary)는 선택된 칩 하나에만 쓴다.
          Button 기반이라 hover·focus-visible(브랜드 primary 링)이 기본 제공되고,
          h=44 로 모바일 터치 타깃 최소치를 확보한다. 칩만 radius 999 허용. */}
      <Group gap="xs" wrap="wrap">
        {(['all', ...FAQ_CATEGORY_ORDER] as CategoryFilter[]).map((value) => {
          const active = category === value;
          return (
            <Button
              key={value}
              onClick={() => handleCategory(value)}
              aria-pressed={active}
              variant={active ? 'filled' : 'default'}
              color="jippin"
              size="sm"
              radius={999}
              h={44}
              px="md"
              fw={active ? 700 : 500}
            >
              {value === 'all' ? '전체' : FAQ_CATEGORY_LABELS[value]}
            </Button>
          );
        })}
      </Group>

      <Box
        ref={results}
        tabIndex={-1}
        style={{ scrollMarginTop: '6rem' }}
      >
        <Text size="sm" c="var(--jippin-brand-copy)" role="status">
          질문 {filtered.length}개
          {totalPages > 1 && ` · ${currentPage} / ${totalPages}페이지`}
        </Text>
      </Box>

      <Stack gap={0} className="faq-rows">
        {visible.length === 0 ? (
          <Text p="xl" c="dimmed" ta="center">
            검색 결과가 없습니다. 다른 검색어나 카테고리를 선택해 보세요.
          </Text>
        ) : (
          visible.map((item) => (
            <Box
              key={item.id}
              component={Link}
              href={`/faq/${item.id}`}
              data-faq-row
              px="sm"
              py="md"
            >
              {/* 우측 chevron — 행이 상세로 이어지는 링크임을 보여주는 affordance. */}
              <Group gap="sm" wrap="nowrap" justify="space-between" align="center">
                <Stack gap={4}>
                  <Text size="sm" c="var(--jippin-brand-copy)">
                    {item.categories.map((slug) => FAQ_CATEGORY_LABELS[slug]).join(' · ')}
                  </Text>
                  <Highlight
                    highlight={keyword}
                    fw={600}
                    c="var(--jippin-brand-ink)"
                    style={{ wordBreak: 'keep-all', overflowWrap: 'anywhere' }}
                  >
                    {item.question}
                  </Highlight>
                </Stack>
                <IconChevronRight
                  size={18}
                  aria-hidden
                  style={{ flexShrink: 0, color: 'var(--jippin-brand-copy)' }}
                />
              </Group>
            </Box>
          ))
        )}
      </Stack>

      {filtered.length > PAGE_SIZE ? (
        <Pagination
          layout="responsive"
          formatLabel={({ page, totalPages }) => `${page} / ${totalPages}페이지`}
          total={totalPages}
          value={currentPage}
          onChange={handlePage}
          radius="md"
          style={{ display: 'flex', justifyContent: 'center' }}
          styles={{ control: { minWidth: 44, height: 44 } }}
          getItemProps={(n) => ({ 'aria-label': `${n}페이지` })}
          getControlProps={(key) => ({
            'aria-label': { first: '첫 페이지', last: '마지막 페이지', previous: '이전 페이지', next: '다음 페이지' }[key]
          })}
        />
      ) : null}
    </Stack>
  );
}
