import { describe, expect, it } from 'vitest';

import { readReviewMessage } from './review-message';

describe('readReviewMessage', () => {
  it('답 하나를 항목과 답으로 나눈다', () => {
    expect(readReviewMessage('공사 실내 벽만 철거\n이 내용으로 리포트를 만들어 주세요.')).toEqual({
      answers: [{ label: '공사', value: '실내 벽만 철거' }],
      closing: '이 답변으로 리포트를 만들어 주세요.'
    });
  });

  it('여러 답과 띄어쓰기가 있는 항목 이름을 읽는다', () => {
    const text = '창호 실내와 발코니 사이 · 세대 층 7층 · 대피공간·경량칸막이 있어요 · 허가 이력 다른 부위예요\n이 내용으로 리포트를 만들어 주세요.';
    expect(readReviewMessage(text)?.answers).toEqual([
      { label: '창호', value: '실내와 발코니 사이' },
      { label: '세대 층', value: '7층' },
      { label: '대피공간·경량칸막이', value: '있어요' },
      { label: '허가 이력', value: '다른 부위예요' }
    ]);
  });

  it('전문가 확인 요청도 읽는다', () => {
    expect(readReviewMessage('스프링클러 잘 모르겠어요\n이 항목을 전문가와 확인하고 싶어요.')?.closing)
      .toBe('모르는 항목은 전문가와 확인하고 싶어요.');
  });

  it.each([
    '이 내용으로 리포트를 만들어 주세요.',
    '벽을 철거해도 되나요?',
    '공사 실내 벽만 철거\n이전 답변으로 상담을 이어가고 싶어요.',
    '모르는항목 값\n이 내용으로 리포트를 만들어 주세요.',
    '공사 실내 벽만 철거 (직접 입력: 거실 · 주방 사이)\n이 내용으로 리포트를 만들어 주세요.',
    '공사 가 · 공사 나\n이 내용으로 리포트를 만들어 주세요.'
  ])('읽을 수 없는 글은 원문으로 둔다: %s', (text) => {
    expect(readReviewMessage(text)).toBeNull();
  });
});
