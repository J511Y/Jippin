'use client';

/**
 * 도면 업로드 카드의 **단위세대 평면도 예시 안내** (CMP-DIRECT).
 *
 * 운영 세션에서 부동산 앱(네이버 등)의 작은 평면도·단지 배치도처럼 벽이 선 하나로만
 * 그려진 그림이나 흐릿한 사진을 올리는 사용자가 반복됐다 — 세그멘테이션이 벽 두께를
 * 읽지 못해 후보 0 / 평면도 아님으로 끝난다. 글로만 "단위세대 평면도"를 설명하면
 * 와닿지 않아, 같은 도면의 전체와 잘린 예시를 나란히 보여 주고(전체 사진은 확대·핀치줌)
 * 촬영 조건(전체가 보이게·선명하게)을 함께 안내한다.
 *
 * 확대는 세션 공용 뷰어(PlanLightbox) — 핀치·휠·더블탭 줌, 키보드(Esc/←→), 포커스 트랩. 이미지는 public 정적
 * 자산(썸네일 긴 변 640px / 확대 1600px)이라 세션·서명 URL 과 무관하고, 별도 요청 없이
 * 카드마다 같은 예시를 보여 준다.
 */

import { IconCheck, IconX, IconZoomIn } from '@tabler/icons-react';
import { useState } from 'react';

import { PlanLightbox } from './PlanLightbox';

export interface FloorplanSample {
  /** 확대(라이트박스) 이미지 — 긴 변 1600px. */
  src: string;
  /** 카드 썸네일 — 긴 변 640px(2x DPR 의 ~300px 표시 폭까지 선명). */
  thumb: string;
  width: number;
  height: number;
  /** 썸네일 아래 짧은 라벨(= 버튼 접근성 이름의 앞부분). */
  label: string;
  /** 라이트박스 이미지 대체 텍스트. */
  alt: string;
  /** 라이트박스 캡션 — 이 예시의 어떤 점이 좋은지. */
  description: string;
}

/** 예시 도면 — 운영자가 고른 실제 단위세대 평면도 2장(public 정적 자산). */
export const FLOORPLAN_SAMPLES: readonly FloorplanSample[] = [
  {
    src: '/precheck/floorplan-samples/unit-plan-1.jpg',
    thumb: '/precheck/floorplan-samples/unit-plan-1-thumb.jpg',
    width: 1600,
    height: 1127,
    label: '예시 1 · 인쇄 도면을 찍은 사진',
    alt: '인쇄된 단위세대 평면도를 찍은 사진. 벽 두께와 치수, 방 이름이 또렷하고 도면 전체가 들어와 있다.',
    description:
      '벽 두께와 방 이름이 선명하고 도면 전체가 보여요.'
  },
  {
    src: '/precheck/floorplan-samples/unit-plan-2.jpg',
    thumb: '/precheck/floorplan-samples/unit-plan-2-thumb.jpg',
    width: 1600,
    height: 1172,
    label: '예시 2 · 청사진 도면',
    alt: '청사진으로 된 단위세대 평면도. 한 세대의 방·거실·발코니 배치와 벽 두께가 그려져 있다.',
    description:
      '방 배치와 벽 두께가 보이는 청사진도 좋아요.'
  }
];

/** 공용 뷰어 라벨에서 '도면'을 '예시'로 바꿔 읽어 준다. */
const LIGHTBOX_LABELS = {
  Previous: '이전 예시',
  Next: '다음 예시',
  Lightbox: '평면도 예시 크게 보기',
  'Photo gallery': '평면도 예시',
  Slide: '예시',
  Carousel: '예시 목록'
};

export function FloorplanSampleGuide() {
  // 열려 있는 예시의 index. -1 = 닫힘.
  const [index, setIndex] = useState(-1);

  const sample = FLOORPLAN_SAMPLES[0]!;
  const photo = (cropped = false) => (
    <span className="a2ui-sample__frame" data-crop={cropped || undefined}>
      {/* eslint-disable-next-line @next/next/no-img-element -- 공개된 촬영 예시 한 장을 동일 조건으로 비교한다. */}
      <img src={sample.thumb} alt="" width={640} height={Math.round(640 * sample.height / sample.width)}
        decoding="async" className="a2ui-sample__img" />
      {!cropped && <span className="a2ui-sample__zoom" aria-hidden><IconZoomIn size={16} /></span>}
    </span>
  );
  return (
    <div className="chat-photo__samples" data-testid="floorplan-sample-guide">
      <div role="group" aria-label="단위세대 평면도 촬영 예시" className="a2ui-samples__grid">
        <button className="a2ui-sample" type="button" onClick={() => setIndex(0)}
          aria-label="집 전체가 선명한 촬영 예시 크게 보기">
          {photo()}
          <span className="chat-photo__caption">
            <IconCheck size={18} aria-hidden />집 전체가 선명해요
          </span>
        </button>
        <div className="a2ui-sample">
          {photo(true)}
          <span className="chat-photo__caption"><IconX size={18} aria-hidden />일부가 잘렸어요</span>
        </div>
      </div>
      <PlanLightbox
        index={index}
        onClose={() => setIndex(-1)}
        slides={FLOORPLAN_SAMPLES.map((s) => ({
          src: s.src,
          alt: s.alt,
          width: s.width,
          height: s.height,
          title: s.label,
          description: s.description
        }))}
        labels={LIGHTBOX_LABELS}
      />
    </div>
  );
}
