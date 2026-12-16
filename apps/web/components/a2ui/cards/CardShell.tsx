'use client';

/**
 * A2UI 카드 공통 프리미티브 (CMP-DIRECT).
 *
 * 카드 제목은 다음 행동 또는 검토 대상을 가리킨다. 같은 내용을 반복하는
 * 라벨은 생략하고 카드 강조색은 `accent` prop 으로 주입한다.
 *
 * 시각 스타일 자체는 globals.css 의 `.a2ui-card*` 블록이 소유한다. 본 컴포넌트는
 * 마크업 구조와 접근성(헤더 텍스트 연결)만 담당해 카드들이 일관되게 조립되게 한다.
 */

import type { CSSProperties, ReactNode } from 'react';

/** 카드 강조색 축 — 브랜드 보조(전문)와 상태색을 의미대로만 쓴다. neutral=미판정/보조. */
export type CardAccent =
  | 'blueprint'
  | 'primary'
  | 'success'
  | 'warning'
  | 'danger'
  | 'neutral';

const ACCENT_VARS: Record<CardAccent, { accent: string; soft: string }> = {
  blueprint: {
    accent: 'var(--jippin-brand-professional)',
    soft: 'var(--mantine-color-blueprint-0)'
  },
  primary: {
    accent: 'var(--jippin-brand-primary)',
    soft: 'var(--mantine-color-jippin-0)'
  },
  success: {
    accent: 'var(--mantine-color-success-6)',
    soft: 'var(--mantine-color-success-0)'
  },
  warning: {
    accent: 'var(--mantine-color-warning-6)',
    soft: 'var(--mantine-color-warning-0)'
  },
  danger: {
    accent: 'var(--mantine-color-danger-6)',
    soft: 'var(--mantine-color-danger-0)'
  },
  neutral: {
    accent: 'var(--mantine-color-gray-5)',
    soft: 'var(--mantine-color-gray-1)'
  }
};

type AccentStyle = CSSProperties & {
  '--a2ui-accent': string;
  '--a2ui-accent-soft': string;
};

/** accent → CSS 변수 인라인 스타일. globals.css 의 `.a2ui-card` 가 이 변수를 읽는다. */
export function accentStyle(accent: CardAccent): AccentStyle {
  const { accent: a, soft } = ACCENT_VARS[accent];
  return { '--a2ui-accent': a, '--a2ui-accent-soft': soft };
}

export function CardHeader({
  icon,
  eyebrow,
  title,
  titleId
}: {
  icon: ReactNode;
  /** 제목에 없는 맥락만 추가한다. */
  eyebrow?: string;
  /** 카드 1차 제목 — 지금 사용자가 무엇을 해야/봐야 하는가. */
  title: string;
  /** 제목 element id — 카드 컨테이너의 aria-labelledby 와 연결. */
  titleId?: string;
}) {
  return (
    <div className="a2ui-card__head">
      <span className="a2ui-card__icon" aria-hidden>
        {icon}
      </span>
      <div style={{ minWidth: 0 }}>
        {eyebrow && <span className="a2ui-card__eyebrow">{eyebrow}</span>}
        <h3 className="a2ui-card__title" id={titleId}>
          {title}
        </h3>
      </div>
    </div>
  );
}

/** 헤더와 본문 사이 옅은 구분선. */
export function CardRule() {
  return <div className="a2ui-card__rule" aria-hidden />;
}

/**
 * 에이전트의 도구 섹션. 대화에서는 본문과 같은 좌우 기준선으로 이어진다.
 * `accent` 로 강조색 축을 정하고, 내부는 `a2ui-card__body` 패딩 안에 조립된다.
 */
export function CardShell({
  accent,
  labelledBy,
  children
}: {
  accent: CardAccent;
  /** 카드 제목 element id — figure 의 aria-labelledby 와 연결(스크린리더 맥락). */
  labelledBy?: string;
  children: ReactNode;
}) {
  return (
    <section
      className="a2ui-card"
      role="figure"
      aria-labelledby={labelledBy}
      aria-label={labelledBy ? undefined : 'A2UI 카드'}
      style={accentStyle(accent)}
    >
      <div className="a2ui-card__body">{children}</div>
    </section>
  );
}
