"""고객 안내 지식 검색 — 실제 문의 문장이 등록된 안내를 찾아내는지 본다.

문의 문장은 워크 저장소의 채널톡 테스트 데이터셋(가상 치환본)에서 가져왔다. 고객은
"가격이 궁금해요"처럼 묻지 않고 자기 상황을 먼저 깔고 묻는다 — 검색이 그 말투를 견뎌야 한다.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from src.agent import knowledge
from src.agent.knowledge import Index, faq_entries, service_entries

CASES: list[tuple[str, set[str]]] = [
    (
        "안녕하세요, 거실 베란다 확장을 하려고 하는데 구청 허가를 대행해주시는지랑 "
        "비용이 어떻게 되는지 문의드립니다.",
        {"cost-agency-fees", "cost-price-table"},
    ),
    (
        "방화유리로 했을 때 시공비는 얼마인가요? 창 길이가 4500입니다",
        {"cost-fire-materials"},
    ),
    ("방화판으로 하면 비용이 얼마나 들까요?", {"cost-fire-materials"}),
    (
        "동의서 작업은 언제 시작되나요? 계약금이나 착수금 같은 건 먼저 입금 안 해드려도 되나요?",
        {"cost-deposit-timing", "cost-payment-and-cancel"},
    ),
    ("입금하려고 하는데 세금계산서도 끊어주시나요?", {"cost-receipts"}),
    (
        "만약에 동의서가 통과가 안 되면 다시 신청해주시는 건가요? 그때 추가 비용이 "
        "발생하거나 하는 건 없는 거죠?",
        {"cost-supplement-free"},
    ),
    ("절차가 어떻게 돼요? 뭐부터 하면 되는 건지 하나도 몰라서요", {"process-overview"}),
    (
        "10월 중순에 공사 시작 예정인데 행위허가는 언제쯤 신청해야 되나요?",
        {"process-when-to-apply"},
    ),
    (
        "혹시 빠르게 진행하면 동의서 받고 행위허가 받는 데까지 얼마나 걸릴까요? "
        "인테리어 사장님이 이달 말에 공사 시작 가능하다고 하셔서요~",
        {"process-duration"},
    ),
    ("접수는 됐다고 안내받았는데 완료는 언제쯤 되는 건가요?", {"process-duration"}),
    (
        "입주민 동의서는 제가 직접 다 받아놨거든요. 그러면 바로 접수 가능한가요?",
        {"process-consent-ready"},
    ),
    (
        "공사 일정이 아직 확정이 안 됐는데 행위허가 신청을 먼저 해놔도 되나요?",
        {"process-schedule-undecided"},
    ),
    (
        "다음달 초가 잔금인데 그 전에 공사를 시작해야 해서요. 아직 제 명의가 아닌데 "
        "행위허가 신청이 가능한가요?",
        {"eligibility-before-closing"},
    ),
    (
        "매도자 동의서는 필요 없나요? 매매계약서만 있으면 될까요?",
        {"eligibility-seller-consent"},
    ),
    (
        "매도인분이 공사 동의는 해주시는데 직접 만나서 서명하는 건 부담스러워하시네요ㅠ "
        "다른 방법이 있을까요?",
        {"eligibility-seller-remote-sign"},
    ),
    (
        "신청서에 주민번호 뒷자리까지 쓰라고 되어 있던데 왜 필요한 건가요? 좀 찜찜해서요",
        {"eligibility-resident-number"},
    ),
    ("저희 동이 240세대인데 동의서를 몇 세대나 받아야 하나요?", {"consent-how-many"}),
    (
        "동의서 받는 중인데 어떤 세대는 이름 안 쓰고 '동의'라고만 써주셨거든요. "
        "이것도 인정되나요?",
        {"consent-valid-form"},
    ),
    (
        "관리사무소에서 받은 동의서 양식으로 이미 서명을 다 받았는데요, 공사내용을 "
        "써야 한다고 하면 서명을 새로 받아야 하나요?",
        {"consent-missing-description"},
    ),
    (
        "행위허가는 설계사무실에서 진행 중이고요, 입주민 동의서 대행만도 가능하신가요?",
        {"consent-only"},
    ),
    (
        "동의서 작업이 끝나면 원본은 어떻게 받나요? 관리사무소 신고도 해주시는 건가요?",
        {"consent-original-pickup", "consent-management-office"},
    ),
    (
        "방화판이랑 방화유리 차이가 뭔가요? 뭘로 해야 할지 모르겠어요",
        {"fire-panel-vs-glass"},
    ),
    (
        "샤시 공사가 다음주에 끝나는데 방화유리는 언제 실측하고 언제 설치되는 건가요?",
        {"fire-glass-schedule"},
    ),
    ("방화문도 시공해주시나요? 납품 시 색상은 기본이 무슨 색인가요?", {"fire-door"}),
    (
        "화재감지기는 어떤 걸로 달아주시는 건가요? 천장에 전기 공사가 필요한가요?",
        {"fire-detector"},
    ),
    (
        "방화판 설치 전에 저희 쪽에서 미리 준비하거나 확인해야 할 게 있을까요?",
        {"fire-before-install"},
    ),
    (
        "근데 사용검사를 안 받으면 어떻게 되는 건가요? 꼭 해야 하는 거예요?",
        {"inspection-required"},
    ),
    (
        "공사가 거의 마무리돼 가는데요, 저랑 인테리어 업체 쪽에서 제출해야 할 서류를 "
        "전체적으로 알 수 있을까요?",
        {"inspection-documents"},
    ),
    (
        "샤시 업체한테 성적서를 받았는데 열관류율 나온 앞장만 보내드리면 되죠?",
        {"documents-test-report-pages"},
    ),
    ("사용검사는 따로 비용이 드는 걸까요?", {"inspection-cost"}),
    (
        "저희 아파트는 스프링클러가 설치돼 있는데 그러면 방화판 없이 사용검사 받을 수 있는 거죠?",
        {"fire-sprinkler-exemption"},
    ),
    (
        "전체 비용을 견적서 하나로 정리해서 주실 수 있나요? 두 건을 같이 맡기는 거라 "
        "조금 할인도 가능할까요?",
        {"handoff-quote-discount"},
    ),
    (
        "이번주 토요일 오전에 실측 방문 가능하신가요? 그날밖에 시간이 안 돼서요",
        {"handoff-visit-schedule"},
    ),
    (
        "사정이 생겨서 접수한 행위허가를 취하하고 싶은데요, 이미 낸 비용은 어떻게 되나요?",
        {"handoff-withdraw", "cost-payment-and-cancel"},
    ),
    ("안녕하세요. 진행상황은 어떻게 확인이 가능할까요?", {"handoff-progress"}),
    ("햔재 진행싱태가 어떻게 될까요?", {"handoff-progress"}),
    (
        "저번에 행위허가 신고했었는데요, 혹시 기존 접수건에 벽 철거를 추가할 수 있나요?",
        {"handoff-change-after-filing"},
    ),
    (
        "발코니 확장하는 김에 인테리어 공사 전체도 맡아서 해주시나요?",
        {"scope-services"},
    ),
    (
        "공사 끝나고 사용승인은 안 해주시는 건가요? 그리고 사용검사는 따로 비용이 드는 걸까요?",
        {"inspection-included", "inspection-cost"},
    ),
    ("사용검사 꼭 해야되나요?", {"inspection-required"}),
    ("평면도가 없는데 어디서 구하나요?", {"documents-no-unit-plan"}),
    # 운영 검토(2026-12): 푸터에 대표 전화가 있는데 "알려드릴 수 없어요"라고 답했다.
    ("상담원이랑 직접 통화하고 싶은데 전화번호 좀 알려주세요", {"contact-phone-email"}),
    ("고객센터 번호가 어떻게 되나요?", {"contact-phone-email"}),
    ("이메일로 문의하고 싶은데 주소가 뭐예요?", {"contact-phone-email"}),
]


@pytest.fixture(scope="module")
def index() -> Index:
    return Index(service_entries())


@pytest.mark.parametrize(("message", "expected"), CASES)
def test_real_customer_wording_finds_the_registered_answer(
    index: Index, message: str, expected: set[str]
) -> None:
    found = [entry.key for entry in index.search(message)]
    assert expected & set(found[:3]), found


def test_service_knowledge_is_well_formed() -> None:
    entries = service_entries()
    assert len({entry.key for entry in entries}) == len(entries) >= 40
    for entry in entries:
        assert entry.question and entry.answer
        # 채널톡 전용 경로·옛 표현은 이 화면에서 안내하지 않는다.
        for banned in ("sh-innertech", "상담 채팅", "하단 메뉴", "이 채팅"):
            assert banned not in entry.answer, entry.key
        # 집핀 용어 원칙: 항상 '철거'.
        assert not any(word in entry.answer for word in ("헐", "허물")), entry.key


def test_contact_answer_matches_the_site_footer() -> None:
    """에이전트가 말하는 연락처는 누리집 하단 사업자 표기와 같아야 한다."""

    footer = Path(__file__).parents[2] / "web" / "components" / "LegalNotice.tsx"
    if not footer.exists():  # api 만 담긴 이미지에서 돌릴 때
        pytest.skip("web 소스가 없는 환경")
    source = footer.read_text(encoding="utf-8")
    phone = re.search(r"phone: '([^']+)'", source)
    email = re.search(r"email: '([^']+)'", source)
    assert phone and email
    (entry,) = [e for e in service_entries() if e.key == "contact-phone-email"]
    assert phone.group(1) in entry.answer
    assert email.group(1) in entry.answer


def test_unrelated_or_empty_questions_find_nothing(index: Index) -> None:
    assert index.search("") == []
    assert index.search("?!") == []
    assert index.search("오늘 서울 날씨 어때요") == []
    assert index.search("파이썬으로 정렬 알고리즘 짜줘") == []


def test_public_faq_rows_join_the_same_index() -> None:
    rows: list[dict[str, Any]] = [
        {
            "id": 7,
            "question": "사용검사를 꼭 해야되나요?",
            "answer": "행위허가를 받아 진행한 공사는 완료된 뒤 행정청 확인을 거칩니다.",
        },
        {"id": 8, "question": "", "answer": "질문 없는 행은 뺀다"},
        {"id": 9, "question": "긴 답변인가요?", "answer": "가" * 5000},
    ]
    entries = faq_entries(rows)
    assert [entry.key for entry in entries] == ["faq-7", "faq-9"]
    assert entries[0].link == "/faq/7"
    assert len(entries[1].answer) <= knowledge.MAX_ANSWER_CHARS + 2

    found = Index([*entries, *service_entries()]).search("사용검사 꼭 해야되나요?")
    assert {"faq-7", "inspection-required"} <= {entry.key for entry in found}


async def test_search_falls_back_to_service_knowledge_when_faq_is_down(
    monkeypatch,
) -> None:
    from src.services import faq as faq_service

    async def boom() -> list[dict[str, Any]]:
        raise RuntimeError("db down")

    knowledge.reset_cache()
    monkeypatch.setattr(faq_service, "list_published_faqs", boom)
    result = await knowledge.search("계약금이 있나요?")
    assert result["ok"] is True
    assert result["results"][0]["source"] == "서비스 안내"
    assert "계약금은 없습니다" in result["results"][0]["answer"]

    nothing = await knowledge.search("오늘 서울 날씨 어때요")
    assert nothing["results"] == [] and "지어내지" in nothing["guidance"]
    knowledge.reset_cache()


async def test_search_reads_faq_once_within_the_cache_window(monkeypatch) -> None:
    from src.services import faq as faq_service

    calls = 0

    async def rows() -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        return [
            {
                "id": 1,
                "question": "집핀 사전검토는 무료인가요?",
                "answer": "네, 무료예요.",
            }
        ]

    knowledge.reset_cache()
    monkeypatch.setattr(faq_service, "list_published_faqs", rows)
    first = await knowledge.search("사전검토 무료인가요")
    await knowledge.search("사전검토 무료인가요")
    assert calls == 1
    assert first["results"][0] == {
        "source": "집핀 FAQ",
        "question": "집핀 사전검토는 무료인가요?",
        "answer": "네, 무료예요.",
        "link": "/faq/1",
    }
    knowledge.reset_cache()


# --- 도구 등록 ----------------------------------------------------------------


async def test_tools_are_registered_with_labels_and_prompt_rules(monkeypatch) -> None:
    import uuid
    from types import SimpleNamespace

    from src.agent.prompts import SYSTEM_PROMPT
    from src.agent.tools import SILENT_TOOLS, TOOL_KINDS, RunContext, build_tools
    from src.services import faq as faq_service
    from src.services import session_activity

    async def rows() -> list[dict[str, Any]]:
        return []

    knowledge.reset_cache()
    monkeypatch.setattr(faq_service, "list_published_faqs", rows)
    tools = {
        tool.name: tool
        for tool in build_tools(
            session_id=uuid.uuid4(),
            run_id=uuid.uuid4(),
            owner_user_id=uuid.uuid4(),
            owner_is_anonymous=True,
            run_context=RunContext(),
            settings=SimpleNamespace(work_floorplan_enabled=False),
        )
    }
    for name, kind in (
        ("search_knowledge", "retrieval"),
        ("estimate_fire_cost", "other"),
    ):
        assert TOOL_KINDS[name] == kind
        assert name not in SILENT_TOOLS
        assert name in session_activity.LABELS
        assert name in SYSTEM_PROMPT
        # 지식 조회·계산은 답변을 이어 쓰게 한다(턴을 끝내지 않는다).
        assert tools[name].return_direct is False

    found = await tools["search_knowledge"].ainvoke({"query": "사용승인 안 받으면요?"})
    assert found["results"][0]["question"].startswith("사용검사")
    quote = await tools["estimate_fire_cost"].ainvoke(
        {"material": "glass", "length_m": 4.5, "detector_count": 2}
    )
    assert quote["ok"] is True and len(quote["quotes"]) == 2
    knowledge.reset_cache()
