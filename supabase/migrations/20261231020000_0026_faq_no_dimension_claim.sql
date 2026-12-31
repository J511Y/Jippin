-- 사전검토는 도면의 치수 숫자를 읽지 않는다. 벽과 창호의 모양만 찾아낸다.
-- FAQ ID는 환경별로 다르다. 게시 상태·분류·순서·질문·기존 답변을 모두 대조하고,
-- 운영자가 이미 고친 문구는 덮어쓰지 않는다. 줄바꿈만 CRLF/LF 동일 취급.

update public.faqs
set answer = $faq$**평면도 이미지 한 장과 주소**면 충분합니다. 분양 카탈로그, 건축물현황도, 관리사무소 단위세대 평면도 등 어떤 형태든 좋고, 사진·캡처 이미지여도 AI 가 벽체와 창호를 찾아냅니다.$faq$,
    updated_at = now()
where is_published
  and categories = array['prereview']::text[]
  and sort_order = 14
  and question = $faq$사전검토에는 무엇을 준비해야 하나요?$faq$
  and replace(answer, chr(13), '') = $faq$**평면도 이미지 한 장과 주소**면 충분합니다. 분양 카탈로그, 건축물현황도, 관리사무소 단위세대 평면도 등 어떤 형태든 좋고, 사진·캡처 이미지여도 AI 가 벽체·개구부·치수를 인식합니다.$faq$;

update public.faqs
set answer = $faq$어느 정도 흐릿하거나 손글씨가 섞인 도면도 인식하지만, 벽선이 또렷하고 집 전체가 잘리지 않을수록 정확합니다. 인식이 어려우면 **관리사무소에서 단위세대 평면도**를 받아 다시 촬영해 올려주시면 됩니다.$faq$,
    updated_at = now()
where is_published
  and categories = array['prereview']::text[]
  and sort_order = 15
  and question = $faq$평면도가 흐릿하거나 오래돼도 인식되나요?$faq$
  and replace(answer, chr(13), '') = $faq$어느 정도 흐릿하거나 손글씨 치수가 섞인 도면도 인식하지만, 벽선과 치수가 또렷할수록 정확합니다. 인식이 어려우면 **관리사무소에서 단위세대 평면도**를 받아 다시 촬영해 올려주시면 됩니다.$faq$;
