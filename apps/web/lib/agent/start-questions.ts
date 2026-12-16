/** 공개 페이지에는 주제 ID만 전달한다. 검색어와 임의 문장은 초안으로 가져오지 않는다. */
export const START_QUESTIONS = [
  { id: 'balcony', question: '베란다를 확장할 수 있나요?' },
  { id: 'room', question: '거실과 방 사이 벽을 허물어도 될까요?' },
  { id: 'wall', question: '내력벽인지 어떻게 확인하나요?' },
  { id: 'garden', question: '화단이나 가벽을 철거해도 될까요?' },
  { id: 'permit', question: '행위허가는 언제 필요한가요?' }
] as const;
