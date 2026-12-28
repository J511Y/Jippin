/**
 * 확인 질문의 답을 보낸 말풍선을 읽기 좋게 나눈다(화면 표시 전용).
 *
 * 보내는 글은 `공사 실내 벽만 철거 · 세대 층 7층\n이 내용으로 리포트를 만들어 주세요.` 꼴이고,
 * 서버가 이 글을 답과 글자 그대로 대조한 뒤에만 리포트를 만든다(apps/api review.py).
 * 그래서 보내는 글은 바꾸지 않고, 말풍선에서만 항목과 답을 나눠 보여 준다.
 */

// 서버 review.py `_LABELS` 와 같은 항목 이름. 긴 이름부터 맞춘다.
const LABELS = ['대피공간·경량칸막이', '스프링클러', '허가 이력', '세대 층', '바깥 창', '계단실', '공사', '창호'];

const CLOSINGS: Record<string, string> = {
  '이 내용으로 리포트를 만들어 주세요.': '이 답변으로 리포트를 만들어 주세요.',
  '이 항목을 전문가와 확인하고 싶어요.': '모르는 항목은 전문가와 확인하고 싶어요.'
};

export type ReviewMessage = { answers: { label: string; value: string }[]; closing: string };

/** 답변 제출 글이 아니거나 하나라도 읽지 못하면 null — 그때는 원문을 그대로 보여 준다. */
export function readReviewMessage(content: string): ReviewMessage | null {
  const [head, tail, ...rest] = content.split('\n');
  const closing = tail === undefined ? undefined : CLOSINGS[tail.trim()];
  if (!head || !closing || rest.length) return null;
  const answers: ReviewMessage['answers'] = [];
  for (const part of head.split(' · ')) {
    const label = LABELS.find((name) => part.startsWith(name + ' '));
    const value = label && part.slice(label.length + 1).trim();
    if (!label || !value || answers.some((answer) => answer.label === label)) return null;
    answers.push({ label, value });
  }
  return { answers, closing };
}
