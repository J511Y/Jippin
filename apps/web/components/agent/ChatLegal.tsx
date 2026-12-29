'use client';

import { Anchor, Box, Text } from '@mantine/core';

import { BUSINESS_INFO, LEGAL_NOTICE_TEXT } from '@/components/LegalNotice';

/**
 * 대화 화면의 고지 — 법적 고지(AGENTS §4.6)와 사업자 표기.
 *
 * 대화 화면은 한 화면을 꽉 채우는 앱 셸이라 사이트 공용 푸터를 두지 않는다
 * (MobileLegalFooter·DesktopLegalFooter). 고지는 화면 종류에 따라 두 자리에 둔다.
 *
 * - 시작 화면: 소개 아래 끝에 전체를 둔다(ChatLegal).
 * - 대화 중: 입력창 아래(ChatFootnote). 대화 끝에 블록으로 두면 진행 중인 답변 바로 밑에
 *   사업자 표기가 붙어 답변의 일부처럼 읽혔다. 다른 대화형 서비스처럼 입력창 아래에 작게
 *   둔다. 법적 고지와 사업자 표기는 눌러서 펼치는 곳에 숨기지 않고 늘 보이게 한다
 *   (DESIGN.md §4.8 — 모바일에서도 상시 노출, compact 허용).
 */
function BusinessLines() {
  return (
    <>
      <Text component="p">
        {BUSINESS_INFO.company} · 대표 {BUSINESS_INFO.representative} · 사업자등록번호{' '}
        <span className="chat-legal__num">{BUSINESS_INFO.businessRegistrationNumber}</span>
      </Text>
      <Text component="p">
        {BUSINESS_INFO.address} · <span className="chat-legal__num">{BUSINESS_INFO.phone}</span>
      </Text>
      <nav aria-label="약관">
        <Anchor href="/terms">이용약관</Anchor>
        <Anchor href="/privacy">개인정보처리방침</Anchor>
        <Anchor href="/faq">자주묻는질문</Anchor>
      </nav>
    </>
  );
}

export function ChatLegal() {
  return (
    <Box component="footer" className="chat-legal" aria-label="서비스 고지">
      <Text component="p" className="chat-legal__notice">{LEGAL_NOTICE_TEXT}</Text>
      <BusinessLines />
    </Box>
  );
}

/** 대화 중 입력창 아래 — 법적 고지 전문과 compact 사업자 표기. 둘 다 늘 보인다. */
export function ChatFootnote() {
  return (
    <Box component="footer" className="chat-dock__foot" aria-label="서비스 고지">
      <Text component="p">{LEGAL_NOTICE_TEXT}</Text>
      <Text component="p">
        {BUSINESS_INFO.company} · 대표 {BUSINESS_INFO.representative} · 사업자등록번호{' '}
        <span className="chat-legal__num">{BUSINESS_INFO.businessRegistrationNumber}</span> ·{' '}
        <span className="chat-legal__num">{BUSINESS_INFO.phone}</span> ·{' '}
        <Anchor href="/terms">이용약관</Anchor> · <Anchor href="/privacy">개인정보처리방침</Anchor>
      </Text>
    </Box>
  );
}
