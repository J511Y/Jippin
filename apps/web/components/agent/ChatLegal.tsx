'use client';

import { Anchor, Box, Text } from '@mantine/core';
import type { Ref } from 'react';

import { BUSINESS_INFO, LEGAL_NOTICE_TEXT } from '@/components/LegalNotice';

/**
 * 대화 화면의 고지 — 법적 고지(AGENTS §4.6)와 사업자 표기.
 *
 * 대화 화면은 한 화면을 꽉 채우는 앱 셸이라 사이트 공용 모바일 푸터를 두지 않는다
 * (MobileLegalFooter). 그 결과 모바일에서는 고지가 메뉴 안에만 남았다. 입력창 위에 늘
 * 띄우면 좁은 화면의 대화 자리를 빼앗으므로, 대화 내용의 맨 끝에 작게 둔다 — 끝까지
 * 내리면 보이고 평소에는 대화를 가리지 않는다. 데스크톱도 같다 — 공용 푸터를 대화 화면
 * 아래에 붙이면 대화 스크롤 바깥에 페이지 스크롤이 하나 더 생긴다(DesktopLegalFooter).
 */
export function ChatLegal({ ref }: { ref?: Ref<HTMLDivElement> }) {
  return (
    <Box ref={ref} component="footer" className="chat-legal" aria-label="서비스 고지">
      <Text component="p" className="chat-legal__notice">{LEGAL_NOTICE_TEXT}</Text>
      <Text component="p">
        {BUSINESS_INFO.company} · 대표 {BUSINESS_INFO.representative} · 사업자등록번호{' '}
        {BUSINESS_INFO.businessRegistrationNumber}
      </Text>
      <Text component="p">
        {BUSINESS_INFO.address} · {BUSINESS_INFO.phone}
      </Text>
      <nav aria-label="약관">
        <Anchor href="/terms">이용약관</Anchor>
        <Anchor href="/privacy">개인정보처리방침</Anchor>
        <Anchor href="/faq">자주묻는질문</Anchor>
      </nav>
    </Box>
  );
}
