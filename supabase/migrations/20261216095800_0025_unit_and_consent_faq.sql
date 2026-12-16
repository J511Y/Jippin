-- 상담과 비용 안내가 같은 동·호수 및 표제부 기준을 사용한다.
-- FAQ ID는 환경별로 다르다. 게시 상태와 원문을 대조하고 다른 운영 편집은 그대로 둔다.

update public.faqs
set answer = $faq$**주소로 평면도 찾기**에서 아파트를 고른 뒤 **동과 호수 또는 라인**을 입력하세요. 방 배치와 방향이 같은 준공도면을 선택하세요.

도면이 없으면 관리사무소에서 받은 **단위세대 평면도**를 올려 주세요. 도면 없이 상담도 가능해요.$faq$,
    updated_at = now()
where is_published
  and categories = array['prereview']::text[]
  and sort_order = 2
  and question = $faq$평면도가 없으면 어떻게 하나요?$faq$
  and replace(answer, chr(13), '') = $faq$**주소로 평면도 찾기**에서 지역과 아파트 이름을 검색하세요. 방 배치와 좌우 방향, 발코니가 모두 같은 도면만 선택하세요.

맞는 도면이 없으면 관리사무소의 **단위세대 평면도**를 올리거나 도면 없이 상담을 신청할 수 있어요.$faq$;

update public.faqs
set answer = $faq$도면과 건축물대장 확인 시간에 따라 달라요. 필요한 답변을 마치면 대화창 상단에 **리포트 보기**가 나타나요.$faq$,
    updated_at = now()
where is_published
  and categories = array['prereview']::text[]
  and sort_order = 13
  and question = $faq$사전검토는 시간이 얼마나 걸리나요?$faq$
  and replace(answer, chr(13), '') = $faq$도면 상태와 확인할 항목에 따라 달라요. 검토가 끝나면 대화창에 **사전검토 리포트 보기**가 나타나요.$faq$;

-- 비용표는 시드와 운영 환경의 다른 행이 다르다. 기존 동의서 한 행만 교체한다.
update public.faqs
set answer = replace(answer,
        $faq$| 입주민 동의서 대행 | 165,000원~ (120세대 이하) |$faq$,
        $faq$| 입주민 동의서 대행 | 165,000원부터 (표제부상 해당 동 120세대 미만) |$faq$),
    updated_at = now()
where is_published
  and categories = array['cost']::text[]
  and sort_order = 8
  and question = $faq$발코니 확장, 전체 비용이 얼마나 드나요?$faq$
  and $faq$| 입주민 동의서 대행 | 165,000원~ (120세대 이하) |$faq$ = any(string_to_array(replace(answer, chr(13), ''), chr(10)));
