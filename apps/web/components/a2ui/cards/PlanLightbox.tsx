'use client';

/**
 * 세션에서 정지 도면(찾은 준공도면·첨부한 도면·촬영 예시)을 크게 볼 때 쓰는 단 하나의 뷰어.
 * 누르면 바로 전체 화면으로 열리고 핀치·더블탭·휠 확대가 즉시 동작한다 — 창 안에서
 * 확대 버튼을 한 번 더 누르게 하지 않는다. 벽을 고르는 도면만 카드 안 캔버스를 쓴다.
 *
 * yet-another-react-lightbox 가 role=dialog·포커스 트랩·Esc·포커스 복귀를 맡는다.
 * 비공개 서명 URL 도 여기로 들어오므로 모든 이미지는 리퍼러 없이 요청한다.
 */

import { useReducedMotion } from '@mantine/hooks';
import { useEffect } from 'react';
import Lightbox from 'yet-another-react-lightbox';
import Captions from 'yet-another-react-lightbox/plugins/captions';
import Zoom from 'yet-another-react-lightbox/plugins/zoom';
import 'yet-another-react-lightbox/styles.css';
import 'yet-another-react-lightbox/plugins/captions.css';

export type PlanSlide = {
  src: string;
  alt: string;
  title?: string;
  description?: string;
  width?: number;
  height?: number;
};

/** 라이트박스 컨트롤 라벨 — 기본 영문(Close/Next…)을 생활어로. */
const LABELS = {
  Previous: '이전 도면',
  Next: '다음 도면',
  Close: '닫기',
  'Zoom in': '확대',
  'Zoom out': '축소',
  Lightbox: '도면 크게 보기',
  'Photo gallery': '도면',
  Slide: '도면',
  Carousel: '도면 목록',
  '{index} of {total}': '{total}장 중 {index}번째'
};

type Props = {
  slides: PlanSlide[];
  /** 열려 있는 장. -1 이면 닫힘. */
  index: number;
  onClose: () => void;
  onIndexChange?: (index: number) => void;
  /** 열린 이미지를 읽지 못했을 때 — 호출한 쪽이 닫고 다시 불러오게 한다. */
  onImageError?: () => void;
  labels?: Partial<typeof LABELS>;
};

// YARL 의 이미지 속성에는 onError 가 없어, 오류 아이콘 자리에서 실패를 알린다.
function Failed({ report }: { report: () => void }) {
  useEffect(report, [report]);
  return null;
}

export function PlanLightbox({ slides, index, onClose, onIndexChange, onImageError, labels }: Props) {
  const reduced = useReducedMotion();
  const open = index >= 0 && index < slides.length;
  if (!open) return null;
  const captions = slides.some((slide) => slide.title || slide.description);
  const hidden = () => null;
  return (
    <Lightbox
      open
      index={index}
      close={onClose}
      slides={slides}
      plugins={captions ? [Zoom, Captions] : [Zoom]}
      animation={reduced ? { fade: 0, swipe: 0, zoom: 0 } : undefined}
      zoom={{ maxZoomPixelRatio: 4, scrollToZoom: true }}
      carousel={{ finite: true, imageProps: { referrerPolicy: 'no-referrer' } }}
      controller={{ closeOnBackdropClick: true }}
      captions={{ descriptionTextAlign: 'start' }}
      labels={{ ...LABELS, ...labels }}
      on={{ view: ({ index: current }) => onIndexChange?.(current) }}
      render={{
        ...(slides.length <= 1 && { buttonPrev: hidden, buttonNext: hidden }),
        ...(onImageError && { iconError: () => <Failed report={onImageError} /> })
      }}
    />
  );
}
