"""Stage evidence-led rewrites for the Naver recovery project.

This script deliberately does not enqueue or publish anything.  It writes staged
drafts to data/recovery-rewrites.json, so a human can review text and images
before the private Naver posts are replaced.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app  # noqa: E402


OUTPUT = ROOT / "data" / "recovery-rewrites.json"
RECORDS_DIR = ROOT / "data" / "recovery-rewrites"


def source(title: str, url: str, summary: str) -> dict[str, Any]:
    return {
        "title": title,
        "url": url,
        "summary": summary,
        "type": "official",
        "official": True,
        "freshness": "current",
    }


TARGETS: list[dict[str, Any]] = [
    {
        "logNo": "224350953448",
        "keyword": "위고비 유지기간",
        "title": "위고비 유지기간, 임의로 격주 투여하기 전에 확인할 것",
        "intent": "의약품 안전 정보",
        "outline": [
            "유지기간과 투여 간격은 같은 말이 아니다",
            "허가사항에서 확인되는 주 1회 용법",
            "중단하거나 간격을 바꾸기 전에 기록할 변화",
            "진료실에서 먼저 물어볼 질문",
        ],
        "sources": [
            source(
                "Wegovy prescribing information",
                "https://www.accessdata.fda.gov/drugsatfda_docs/label/2026/215256s029lbl.pdf",
                "2026년 FDA 허가문서는 주사형 위고비를 주 1회 투여하도록 안내하고 유지 용량, 놓친 투여, 주요 경고와 이상반응을 구분해 제시한다. 임의의 격주 투여를 표준 용법으로 제시하지 않는다.",
            )
        ],
    },
    {
        "logNo": "224347711764",
        "keyword": "마운자로 효과",
        "title": "마운자로 효과는 언제부터? 숫자보다 먼저 확인할 변화",
        "intent": "의약품 안전 정보",
        "outline": [
            "효과가 나타나는 시점을 한 날짜로 말하기 어려운 이유",
            "초기에는 체중 외에 무엇을 기록할까",
            "용량을 서둘러 바꾸면 안 되는 이유",
            "바로 의료진과 상의해야 할 증상",
        ],
        "sources": [
            source(
                "Mounjaro prescribing information",
                "https://www.accessdata.fda.gov/drugsatfda_docs/label/2026/215866s009lbl.pdf",
                "2026년 FDA 허가문서는 마운자로의 주 1회 용법, 단계적 증량, 다른 당뇨병 약과 병용할 때의 저혈당 위험, 위장관 이상반응과 주요 경고를 안내한다. 개인별 효과 시점을 보장하지 않는다.",
            )
        ],
    },
    {
        "logNo": "224346413168",
        "keyword": "피부 염증 원인",
        "title": "피부 염증 원인, 새 화장품부터 생활 접촉까지 추적하는 법",
        "intent": "증상 이해와 진료 준비",
        "outline": [
            "피부가 붉고 가렵다고 원인이 하나인 것은 아니다",
            "자극 반응과 알레르기 반응을 나눠 보기",
            "최근 바뀐 접촉물을 시간순으로 적는 방법",
            "자가 관리보다 진료가 먼저인 신호",
        ],
        "sources": [
            source(
                "NHS Contact dermatitis causes",
                "https://www.nhs.uk/conditions/contact-dermatitis/causes/",
                "접촉피부염은 피부 장벽을 직접 손상시키는 자극물 또는 면역 반응을 일으키는 알레르겐 때문에 생길 수 있다. 비누, 세제, 향료, 보존제, 금속 등 일상 접촉물이 원인이 될 수 있다.",
            ),
            source(
                "American Academy of Dermatology: contact dermatitis causes",
                "https://www.aad.org/public/diseases/eczema/types/contact-dermatitis/causes",
                "미국피부과학회는 반복적인 물 접촉도 피부 장벽을 손상시킬 수 있으며 원인을 찾기 어렵거나 발진이 계속되면 피부과 진료가 필요하다고 설명한다.",
            ),
        ],
    },
    {
        "logNo": "224346156229",
        "keyword": "건강팔찌 측정값",
        "title": "건강팔찌 측정값이 병원 검사와 다른 이유, 어디까지 참고할까",
        "intent": "기기 데이터 해석",
        "outline": [
            "손목의 숫자는 진단 결과가 아니다",
            "착용 상태와 움직임이 측정값에 미치는 영향",
            "걸음 수·심박수·혈압 추정값을 같은 정확도로 보면 안 되는 까닭",
            "하루 한 번의 숫자보다 변화 추세를 보는 법",
            "기기와 앱에서 함께 기록해 둘 조건",
            "알림이나 이상 수치가 반복될 때 할 일",
        ],
        "sources": [
            source(
                "FDA post-market evaluation of smartwatch cardiovascular notifications",
                "https://www.fda.gov/science-research/advancing-regulatory-science/post-market-evaluation-smartwatch-cardiovascular-notifications",
                "FDA는 스마트워치 알림이 진단을 제공하도록 만들어진 것은 아니며, 이상 알림은 의료진 상담과 필요한 검사를 검토하는 계기가 될 수 있다고 설명한다.",
            ),
            source(
                "American Heart Association: cuffless blood pressure wearables",
                "https://newsroom.heart.org/news/cuffless-blood-pressure-technologies-in-wearable-devices-show-promise-to-transform-care",
                "미국심장협회는 커프 없는 웨어러블 혈압 측정 기술이 가능성은 있지만 고혈압 진단이나 치료 결정을 내릴 만큼 정확성이 검증되지는 않았다고 설명한다. 기기 숫자를 병원 측정과 같은 값으로 취급하지 않아야 한다.",
            ),
            {
                "title": "Systematic review of commercial wearable measurement reliability",
                "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC7509623/",
                "summary": "상업용 웨어러블의 걸음 수, 심박수, 에너지 소비 측정 신뢰도를 검토한 연구는 정확도가 제조사, 기기 종류, 통제된 실험실과 일상 환경에 따라 달라진다고 보고한다.",
                "type": "research",
                "official": False,
                "freshness": "recent",
            },
        ],
    },
    {
        "logNo": "224347507086",
        "keyword": "NK4146 유산균",
        "title": "",
        "intent": "근거 확인",
        "outline": [],
        "sources": [],
        "status": "hold_private",
        "holdReason": "식약처 또는 공신력 있는 원문에서 NK4146의 정확한 원료·기능성 근거를 확인하지 못해 재발행 보류",
    },
    {
        "logNo": "224349523313",
        "keyword": "국민연금 조회",
        "title": "국민연금 조회, 가입내역·예상연금액을 모바일과 홈페이지에서 확인하는 순서",
        "intent": "공공서비스 이용 안내",
        "outline": [
            "가입내역과 예상연금액은 무엇이 다른가",
            "국민연금 홈페이지에서 찾는 순서",
            "모바일 앱에서 확인할 항목",
            "예상액을 실제 수령액처럼 보면 안 되는 이유",
            "조회가 되지 않을 때 확인할 연락처",
        ],
        "sources": [
            source(
                "국민연금공단 전자민원 서비스",
                "https://www.nps.or.kr/pnsinfo/ntpsklg/getOHAF0097M0.do",
                "국민연금공단 공식 서비스에서 가입내역과 예상연금 관련 정보를 확인할 수 있으며, 예상액은 현재까지의 가입 조건과 가정에 따라 달라질 수 있다.",
            ),
            source(
                "국민연금 모바일 서비스 안내",
                "https://ma.nps.or.kr/apploader.jsp?page_url=%2Fmoba%2FUS_1A0007_00.do",
                "국민연금공단은 모바일 앱을 통한 조회 경로를 제공하며 공식 상담 전화는 국번 없이 1355이다.",
            ),
        ],
    },
    {
        "logNo": "224349811746",
        "keyword": "표준체중 계산",
        "title": "표준체중 계산만으로 부족한 이유, BMI·허리둘레 함께 보기",
        "intent": "건강 지표 해석",
        "outline": [
            "표준체중은 왜 하나의 참고값인가",
            "BMI 계산 결과가 놓칠 수 있는 것",
            "허리둘레와 최근 변화 추세를 함께 보는 이유",
            "숫자보다 생활 기록이 필요한 경우",
        ],
        "sources": [
            source(
                "WHO obesity and overweight fact sheet",
                "https://www.who.int/news-room/fact-sheets/detail/obesity-and-overweight",
                "WHO는 BMI를 키와 체중으로 계산하는 대리 지표로 설명하고, 개인의 건강 상태를 해석할 때 허리둘레 같은 추가 측정값을 함께 고려할 수 있다고 안내한다.",
            ),
            source(
                "WHO waist circumference and waist-hip ratio report",
                "https://iris.who.int/bitstream/handle/10665/44583/9789241501491_eng.pdf?sequence=1",
                "WHO 보고서는 복부 비만 위험을 평가할 때 허리둘레와 허리-엉덩이둘레비의 활용과 측정 표준화 필요성을 설명한다.",
            ),
        ],
    },
    {
        "logNo": "224350601813",
        "keyword": "수지침",
        "title": "수지침 혈자리를 누르기 전, 기대 효과와 안전 기준부터",
        "intent": "보완요법 근거와 안전",
        "outline": [
            "수지침과 침 치료를 같은 근거로 봐도 될까",
            "연구 결과를 읽을 때 놓치기 쉬운 부분",
            "직접 찌르는 행동에서 생길 수 있는 위험",
            "통증이 계속될 때 치료를 미루지 말아야 하는 이유",
        ],
        "sources": [
            source(
                "NCCIH Acupuncture: effectiveness and safety",
                "https://www.nccih.nih.gov/health/acupuncture-effectiveness-and-safety",
                "미국 국립보완통합건강센터는 침 치료의 근거가 증상과 연구에 따라 다르고 비특이적 효과도 일부 관찰된다고 설명한다. 비멸균 기구나 부적절한 시술은 감염과 장기 손상을 일으킬 수 있으며 필요한 진료를 미뤄서는 안 된다.",
            )
        ],
    },
    {
        "logNo": "224349832317",
        "keyword": "마이녹실 사용법",
        "title": "마이녹실 사용법, 두피 상태와 사용 중단 신호부터 확인하기",
        "intent": "일반의약품 안전 사용",
        "outline": [
            "제품 이름보다 유효성분과 농도를 먼저 확인하기",
            "설명서의 사용량과 횟수를 그대로 따라야 하는 이유",
            "사용 전에 상담이 필요한 두피·탈모 상태",
            "사용을 멈추고 진료를 받아야 할 신호",
        ],
        "sources": [
            source(
                "FDA minoxidil topical label",
                "https://www.accessdata.fda.gov/drugsatfda_docs/label/2015/020834orig1s014lbl.pdf",
                "미녹시딜 외용제 허가문서는 외용으로만 사용하고, 갑작스럽거나 군데군데 발생한 탈모, 원인을 모르는 탈모, 붉거나 염증·감염·통증이 있는 두피에는 자가 사용 전 의료진 확인이 필요하다고 안내한다. 용법은 제품 표시를 따라야 한다.",
            ),
            source(
                "DailyMed minoxidil topical solution consumer label",
                "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=acc5ad74-4558-4be9-aab4-94ad9ddad6b2",
                "2026년 갱신된 DailyMed 일반의약품 라벨은 제품별 적용 대상과 부위, 외용 전용, 화기 주의, 사용 전 상담이 필요한 탈모·두피 상태, 사용 중단 후 의사에게 물어야 할 증상을 구분한다. 농도와 제형이 다르면 해당 제품 라벨을 따르는 것이 중요하다.",
            ),
        ],
    },
    {
        "logNo": "224350099313",
        "keyword": "귀 뒤 멍울",
        "title": "귀 뒤 멍울이 만져질 때, 크기보다 먼저 기록할 변화와 진료 신호",
        "intent": "증상 관찰과 진료 기준",
        "outline": [
            "귀 뒤 멍울만으로 원인을 정할 수 없는 이유",
            "통증·열감·움직임·지속 기간을 기록하는 법",
            "귀와 목 증상을 함께 확인할 때",
            "기다리지 말고 진료를 받을 신호",
        ],
        "sources": [
            source(
                "NHS swollen glands",
                "https://www.nhs.uk/symptoms/swollen-glands/",
                "림프절은 감기, 편도염, 귀나 목 감염 등과 함께 붓기도 한다. 단단하고 잘 움직이지 않거나 걱정되는 경우에는 진료가 필요하다.",
            ),
            source(
                "NHS lumps",
                "https://www.nhs.uk/symptoms/lumps/",
                "덩이가 커지거나 아프고 붉거나 뜨겁거나, 단단하고 움직이지 않거나, 2주 이상 남아 있으면 의료진 확인을 받도록 안내한다. 원인을 스스로 확정하지 않는 것이 중요하다.",
            ),
        ],
    },
    {
        "logNo": "224346417015",
        "keyword": "피부염증 연고",
        "title": "피부염증 연고를 고르기 전, 보습제·스테로이드·감염 의심 나누기",
        "intent": "외용제 구분과 안전",
        "outline": [
            "붉고 가렵다는 이유만으로 같은 연고를 쓰면 안 되는 까닭",
            "보습제와 국소 스테로이드의 역할 차이",
            "바르는 부위와 제형에 따라 달라지는 선택",
            "감염이 의심되거나 악화될 때 할 일",
        ],
        "sources": [
            source(
                "NHS Contact dermatitis treatment",
                "https://www.nhs.uk/conditions/contact-dermatitis/treatment/",
                "접촉피부염 치료에는 원인 회피, 보습제와 필요한 경우 국소 코르티코스테로이드가 사용될 수 있다. 치료는 증상과 부위에 따라 달라진다.",
            ),
            source(
                "Guy's and St Thomas' NHS: topical steroids",
                "https://www.guysandstthomas.nhs.uk/health-information/topical-steroids",
                "국소 스테로이드는 강도와 제형이 다양하며 얼굴·피부 접힘 부위처럼 얇은 피부는 더 주의해야 한다. 감염이 있으면 악화될 수 있어 의료진 지시가 중요하다.",
            ),
        ],
    },
]


def load_output() -> dict[str, Any]:
    if not OUTPUT.exists():
        return {"schemaVersion": 1, "targets": []}
    return json.loads(OUTPUT.read_text(encoding="utf-8"))


def save_output(data: dict[str, Any]) -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def save_record(record: dict[str, Any]) -> None:
    RECORDS_DIR.mkdir(parents=True, exist_ok=True)
    path = RECORDS_DIR / f"{record['logNo']}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


def rebuild_manifest() -> dict[str, Any]:
    records: dict[str, dict[str, Any]] = {}
    if RECORDS_DIR.exists():
        for path in RECORDS_DIR.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                records[str(record.get("logNo") or path.stem)] = record
            except (OSError, json.JSONDecodeError):
                continue
    data = {
        "schemaVersion": 1,
        "targets": [records[item["logNo"]] for item in TARGETS if item["logNo"] in records],
    }
    save_output(data)
    return data


def quality_report(draft: dict[str, Any]) -> dict[str, Any]:
    content = str(draft.get("content") or "")
    prompts = [item for item in (draft.get("imagePrompts") or []) if isinstance(item, dict)]
    forbidden = [
        phrase for phrase in ("이 글에서는", "핵심 요약", "자주 묻는 질문", "FAQ") if phrase in content
    ]
    issues = list(draft.get("contentQualityIssues") or [])
    char_count = app.markdown_visible_char_count(content)
    return {
        "passed": char_count >= 2000 and not forbidden and not issues and len(prompts) == 3,
        "charCountNoWhitespace": char_count,
        "forbiddenPhrases": forbidden,
        "contentQualityIssues": issues,
        "imagePromptCount": len(prompts),
        "sourceCount": len(draft.get("sources") or []),
    }


def apply_manual_evidence_corrections(log_no: str, content: str) -> str:
    """Remove recurring model claims that exceed the curated source summaries."""
    text = str(content or "")
    if log_no == "224350953448":
        text = text.replace(
            "FDA 허가문서는 위고비를 주 1회 피하 주사로 사용하도록 규정하며, 유지 용량인 2.4mg에 도달한 후에도 같은 간격을 유지하도록 명확히 안내한다.",
            "FDA 허가문서는 주사형 위고비를 주 1회 사용하도록 안내하고, 유지 용량과 놓친 투여에 관한 지침을 별도로 제시한다.",
        )
        text = re.sub(
            r"(## FDA 허가문서의 주 1회 용법 확인\s+).*?(?=\n## 투여 간격 변경 전 기록할 변화)",
            r"\1허가문서의 핵심은 유지 단계에서도 처방된 주 1회 일정을 임의로 격주 일정으로 바꾸라는 근거가 없다는 점이다. 놓친 투여에 대한 대응은 마지막 투여 시점과 다음 예정일에 따라 달라질 수 있으므로, 기억에 의존해 계산하기보다 현재 제품 설명서와 처방 의료진의 안내를 확인해야 한다. 용량이나 간격을 스스로 조절하지 않고, 변경이 필요한 이유를 의료진에게 구체적으로 설명하는 편이 안전하다. [FDA 허가문서 확인](https://www.accessdata.fda.gov/drugsatfda_docs/label/2026/215256s029lbl.pdf)\n",
            text,
            flags=re.S,
        )
        text = text.replace("최소 2~4주간 정해진 용법을 따르면서", "정해진 용법을 따르는 동안 여러 차례")
        if "상담 메모에는 간격을 바꾸고 싶은 이유" not in text:
            text = text.replace(
                "## 진료실에서 의사와 상담할 질문",
                "상담 메모에는 간격을 바꾸고 싶은 이유, 현재 처방 내용, 마지막 투여 시점, 불편했던 변화와 함께 사용하는 약을 한곳에 적어두는 편이 좋다. 같은 표현이라도 언제 시작됐고 일상에 어떤 영향을 주었는지를 덧붙이면 의료진이 상황을 이해하기 쉽다.\n\n## 진료실에서 의사와 상담할 질문",
            )
    elif log_no == "224347711764":
        text = text.replace(
            "미국 FDA 허가문서는 개인별 효과 시점을 보장하지 않으므로, 약을 시작한 후 변화가 언제 나타날지 특정 날짜로 말하기 어렵습니다",
            "미국 FDA 허가문서는 주 1회 용법과 단계적 증량, 주요 경고를 제시하지만 모든 사람에게 같은 효과 시점을 약속하지는 않습니다",
        )
        text = re.sub(
            r"약물 반응은 사람마다 다릅니다\..*?효과를 느끼는 시점이 모두 다를 수 있습니다\.",
            "처방 목적과 함께 관찰해야 할 지표는 개인의 진료 계획에 따라 달라진다. 따라서 특정 주차에 눈에 띄는 변화가 없다는 이유만으로 효과 유무를 단정하거나 용량을 바꾸지 말고, 기록한 변화를 담당 의료진과 함께 해석해야 한다.",
            text,
            flags=re.S,
        )
    elif log_no == "224346417015":
        text = re.sub(
            r"보습제를 꾸준히 사용했음에도 1~2주 내에 호전되지 않거나 오히려 악화된다면,",
            "보습제를 사용해도 호전되지 않거나 오히려 악화된다면,",
            text,
        )
        text = re.sub(
            r"붉은 테두리가 선명한 원형 병변.*?의료진 진단을 받아야 합니다\.",
            "감염 여부를 스스로 모양만 보고 확정하기는 어렵다. 진물이나 통증처럼 평소와 다른 변화가 있거나 빠르게 악화된다면, 사용 중인 연고의 이름을 기록해 의료진에게 보여주고 다음 사용 여부를 확인해야 한다.",
            text,
            flags=re.S,
        )
        text = re.sub(
            r"보통 강한 스테로이드는 단기간\(예: 1~2주\).*?의료진의 지시에 따라 순서가 달라질 수 있습니다\.",
            "국소 스테로이드의 강도, 횟수, 기간과 보습제를 함께 바르는 순서는 제품과 부위에 따라 달라진다. 임의의 공통 기간이나 순서를 적용하지 말고 처방·제품 설명을 확인해야 한다.",
            text,
            flags=re.S,
        )
    return app.sanitize_generated_draft(text, exclude_faq=True)


SAFE_IMAGE_SCENES: dict[str, list[tuple[str, str, str]]] = {
    "224350953448": [
        ("unbranded prescription injection pen and weekly calendar", "Photorealistic Korean health editorial still life, one unbranded prescription injection pen beside a simple weekly calendar made of seven blank squares, soft daylight, no packaging, no readable text, no logos, no dosage chart, no medical procedure", "주 1회 처방 일정을 상징하는 달력과 브랜드 없는 주사 펜"),
        ("health observation journal", "Photorealistic overhead view of a neutral health journal, bathroom scale and simple meal notes represented by blank lines, warm home setting, no readable text, no numbers, no logos, no medication", "체중과 생활 변화를 기록하는 건강 일지"),
        ("doctor consultation", "Photorealistic Korean adult consulting a physician in a bright clinic, patient holding a blank question sheet, calm eye-level scene, no injection, no visible diagnosis, no readable text, no logos", "투여 간격을 의료진과 상담하는 장면"),
    ],
    "224347711764": [
        ("weekly treatment routine", "Photorealistic Korean home scene with a closed unbranded medicine case near a weekly planner and glass of water, no drug packaging, no readable text, no logos, no injection action", "주간 처방 일정을 확인하는 생활 장면"),
        ("personal change journal", "Photorealistic Korean adult recording appetite, meal and wellbeing observations in a blank notebook at a dining table, balanced meal nearby, no readable text, no scales or charts", "식사와 몸의 변화를 기록하는 장면"),
        ("pharmacist conversation", "Photorealistic Korean adult speaking with a pharmacist across a pharmacy counter, generic blank medicine box kept closed, respectful documentary style, no readable text, no logos", "약 사용 중 궁금한 점을 약사에게 묻는 장면"),
    ],
    "224346413168": [
        ("everyday contact products", "Photorealistic bathroom counter with fragrance-free style unbranded soap dispenser, detergent bottle, gloves and watch strap arranged separately, no skin rash, no readable text, no logos", "피부에 닿는 생활용품을 한곳에 모아 확인하는 장면"),
        ("contact diary", "Photorealistic overhead scene of a person comparing several unbranded skincare containers while writing in a blank diary, soft natural light, healthy skin, no readable text, no logos", "새로 사용한 제품과 시점을 기록하는 접촉 일지"),
        ("dermatology consultation", "Photorealistic Korean adult talking with a dermatologist in a clean clinic, showing photos on a phone held away from camera, no visible lesions, no readable interface, no logos", "반복되는 피부 변화를 피부과에서 상담하는 장면"),
    ],
    "224346156229": [
        ("fitness tracker during walk", "Photorealistic close view of a Korean adult wearing a generic fitness tracker during a relaxed park walk, display blank and unreadable, no brand, natural daylight", "산책 중 건강팔찌를 착용한 모습"),
        ("wearable and cuff monitor comparison", "Photorealistic tabletop comparison of a generic blank-screen fitness tracker and a standard upper-arm blood pressure cuff, separated clearly, no numbers, no medical claim, no logos, no readable text", "건강팔찌와 팔 커프 측정기기를 구분해 놓은 장면"),
        ("measurement notes for consultation", "Photorealistic Korean adult organizing wearable observations in a blank notebook before a clinic visit, tracker beside the notebook with screen off, no readable text, no logos", "반복된 측정값과 상황을 상담 전에 기록하는 모습"),
    ],
    "224349523313": [
        ("retirement records review", "Photorealistic Korean middle-aged adult reviewing blank pension record sheets with a calculator at a home desk, documents have no readable text, no government logo, calm daylight", "가입내역과 예상연금 자료를 구분해 확인하는 장면"),
        ("mobile public service check", "Photorealistic Korean adult holding a smartphone while checking a public service at home, screen angled away and unreadable, no app interface, no logos, no personal information", "모바일로 국민연금 조회를 준비하는 모습"),
        ("official helpline call", "Photorealistic Korean adult making a phone inquiry beside organized blank documents and a closed laptop, helpful calm mood, no readable phone number, no logos", "조회 문제를 공식 상담 창구에 문의하는 장면"),
    ],
    "224349811746": [
        ("weight and waist measures", "Photorealistic neutral wellness still life with bathroom scale, soft measuring tape and blank notebook, no body judgment, no numbers, no readable text, no logos", "체중계와 허리둘레 줄자를 함께 놓은 건강 기록 장면"),
        ("balanced body composition context", "Photorealistic Korean adult in comfortable everyday clothes standing naturally beside walking shoes and groceries, inclusive non-idealized body, no measuring action, no text", "체중 숫자 외 생활과 체성분 차이를 떠올리는 장면"),
        ("long term wellness journal", "Photorealistic overhead view of a blank wellness journal with simple trend marks, measuring tape loosely coiled and fruit nearby, no readable numbers or text, no logos", "체중과 허리둘레 변화를 함께 기록하는 일지"),
    ],
    "224350601813": [
        ("hand acupressure context", "Photorealistic healthy hands resting beside a smooth acupressure ball and unopened sterile supply package, no needles touching skin, no puncture, no wounds, no readable text, no logos", "손 자극 도구와 밀봉된 위생 용품을 구분해 놓은 장면"),
        ("sterile safety check", "Photorealistic close still life of an unopened sterile packet, clean tray and disposable gloves, object-focused medical safety context, no exposed needles, no blood, no readable text, no logos", "침습적 자극 전 위생과 안전을 확인하는 장면"),
        ("pain consultation", "Photorealistic Korean adult discussing persistent hand discomfort with a qualified clinician, hands resting naturally on desk, no procedure, no visible injury, no readable text", "지속되는 통증을 의료진과 상담하는 장면"),
    ],
    "224349832317": [
        ("topical hair product label check", "Photorealistic pharmacy counter with an unbranded topical dropper bottle and completely blank carton being examined by a Korean adult, no readable text, no logos, no application", "브랜드보다 제품 설명과 성분을 확인하는 장면"),
        ("scalp condition observation", "Photorealistic Korean adult gently parting hair with a comb in front of a mirror to observe the scalp, healthy uninjured scalp, respectful framing, no product application, no text", "사용 전 두피 상태를 거울로 확인하는 모습"),
        ("pharmacist safety consultation", "Photorealistic Korean adult consulting a pharmacist about a closed unbranded topical product, pharmacist listening, no readable packaging, no logos, no medical procedure", "미녹시딜 외용제 사용 전 약사와 상담하는 장면"),
    ],
    "224350099313": [
        ("behind ear observation", "Photorealistic Korean adult using a mirror to look behind one ear without squeezing or pressing, normal healthy skin, calm home light, no visible lump exaggeration, no text", "귀 뒤 변화를 거울로 살펴보는 모습"),
        ("symptom timeline journal", "Photorealistic close view of a blank symptom journal beside a small mirror and pen, simple timeline marks without readable words or numbers, no logos", "멍울의 통증과 변화를 시간순으로 기록하는 일지"),
        ("ear and neck clinic exam", "Photorealistic Korean clinician gently examining the area behind an adult patient's ear in a bright clinic, non-invasive routine examination, no dramatic symptoms, no text", "귀 뒤와 목 주변을 의료진이 확인하는 진료 장면"),
    ],
    "224346417015": [
        ("unbranded moisturizer", "Photorealistic clean still life of an unbranded moisturizer pump and plain cream tube beside a soft towel, all labels blank, no skin lesion, no readable text, no logos", "피부 보습에 쓰는 브랜드 없는 보습제와 크림"),
        ("topical product comparison", "Photorealistic Korean adult and pharmacist comparing two closed plain topical tubes with blank labels at a pharmacy counter, no application, no readable text, no logos", "서로 다른 외용제의 용도를 약사에게 확인하는 장면"),
        ("skin consultation before treatment", "Photorealistic Korean adult consulting a dermatologist before choosing a topical product, calm clinic scene, products remain closed, no visible rash close-up, no readable text", "연고를 선택하기 전 피부 상태를 상담하는 장면"),
    ],
}


def apply_safe_image_plan(record: dict[str, Any]) -> None:
    draft = record.get("draft") if isinstance(record.get("draft"), dict) else None
    scenes = SAFE_IMAGE_SCENES.get(str(record.get("logNo") or ""))
    if not draft or not scenes:
        return
    existing = [item for item in (draft.get("imagePrompts") or []) if isinstance(item, dict)]
    prompts: list[dict[str, Any]] = []
    roles = ("context", "detail", "decision")
    for index, (dominant, prompt, alt) in enumerate(scenes):
        base = dict(existing[index]) if index < len(existing) else {}
        prompts.append({
            **base,
            "role": roles[index],
            "prompt": prompt,
            "scene": prompt,
            "alt": alt,
            "dominantSubject": dominant,
            "visualSubjects": [dominant],
            "visibleText": "",
            "promptQuality": 100,
        })
    draft["imagePrompts"] = prompts
    draft["imagePromptProvider"] = "manual-evidence-safe"


def retry_short_draft(draft: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """Give an evidence-rich but short draft one extra expansion pass."""
    current = dict(draft)
    content = str(current.get("content") or "")
    if app.markdown_visible_char_count(content) >= 2000:
        return current
    settings = app.config_data()
    profile = {**(settings.get("contentProfile") or {}), **(settings.get("ai") or {})}
    issue = (
        f"본문 분량 부족: 공백 제외 {app.markdown_visible_char_count(content)}자 / 최소 2000자. "
        "기존 각 소제목의 이유·조건·예외·기록 방법을 허용된 자료 범위에서 구체화해 공백 제외 2200자 이상으로 보강"
    )
    repaired = app.request_ai_draft_repair(
        str(target.get("keyword") or ""),
        str(target.get("title") or ""),
        content,
        [issue],
        list(target.get("sources") or []),
        profile,
    )
    if not repaired:
        return current
    expanded = app.sanitize_generated_draft(
        str(repaired.get("content") or ""), str(target.get("title") or ""), exclude_faq=True
    )
    if app.markdown_visible_char_count(expanded) <= app.markdown_visible_char_count(content):
        return current
    current["content"] = expanded
    current["contentBlocks"] = app.parse_content_blocks(expanded)
    current["contentQualityIssues"] = app.draft_content_quality_issues(expanded)
    current["contentMetrics"] = {
        "charCountNoWhitespace": app.markdown_visible_char_count(expanded),
        "charCount": app.markdown_visible_char_count(expanded, exclude_whitespace=False),
    }
    headings = [
        str(item.get("text") or "").strip()
        for item in current["contentBlocks"]
        if item.get("type") == "heading" and int(item.get("level") or 2) >= 2
    ]
    prompts, provider = app.request_ai_image_prompts(
        str(target.get("keyword") or ""),
        str(target.get("title") or ""),
        expanded,
        headings,
        profile,
        3,
        sources=current.get("sources") if isinstance(current.get("sources"), list) else [],
    )
    if len(prompts) == 3:
        current["imagePrompts"] = [app.optimize_image_alt(str(target.get("keyword") or ""), item) for item in prompts]
        current["imagePromptProvider"] = provider
    return app.enrich_draft(current)


def evidence_only_rewrite(record: dict[str, Any]) -> dict[str, Any]:
    """Rewrite a staged body using only the supplied evidence summaries."""
    draft = record.get("draft") if isinstance(record.get("draft"), dict) else None
    if not draft:
        return record
    api_key = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("BLOGFLOW_DEEPSEEK_API_KEY")
    if not api_key:
        return record
    settings = app.config_data()
    profile = {**(settings.get("contentProfile") or {}), **(settings.get("ai") or {})}
    model = str(profile.get("writingModel") or os.environ.get("DEEPSEEK_MODEL") or "deepseek-v4-flash")
    base_url = (os.environ.get("DEEPSEEK_BASE_URL") or os.environ.get("BLOGFLOW_DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    evidence = "\n".join(
        f"- {item.get('title')}\n  URL: {item.get('url')}\n  허용 사실: {item.get('summary')}"
        for item in record.get("sources", [])
    )
    old_body = str(draft.get("content") or "")
    prompt = f"""다음 건강·생활정보 블로그 초안을 근거 중심의 새 본문으로 전면 편집하세요.
제목: {record.get('title')}
검색 의도: {record.get('intent')}
원하는 흐름: {', '.join(record.get('outline') or [])}

허용 근거:
{evidence}

기존 초안은 구성 참고용일 뿐 사실 근거가 아닙니다:
{old_body[:16000]}

필수 규칙:
- 공백과 Markdown 기호를 제외한 한국어 본문을 1400~1900자로 쓴다. 근거가 부족하면 1200자까지 짧아도 되며 분량을 위해 사실을 만들지 않는다.
- 허용 근거의 '허용 사실'에 직접 들어 있지 않은 의학적 기전, 수치, 기간, 용량, 빈도, 검사 준비법, 효능, 부작용 인과관계는 모두 삭제한다.
- 약을 시작·중단·증량·감량하거나 특정 제품을 고르라고 지시하지 않는다. 제품 설명서 확인과 의료진·약사 상담 기준만 설명한다.
- 증상만으로 질환이나 원인을 확정하지 않는다. 가능한 원인을 길게 나열하지 않는다.
- 자료에 없는 개인 경험, 환자 사례, '많은 사람이', '자주 본다' 같은 관찰자 행세를 만들지 않는다.
- FAQ, 핵심 요약, 단계별 방법, 주의사항이라는 공통 섹션을 만들지 않는다.
- '이 글에서는', '이번 글에서는', '알아보겠습니다', '정리하면', '도움이 되길' 같은 제작형 문구를 쓰지 않는다.
- 제목을 본문에 다시 쓰지 않고, 작성 보고나 수정 설명을 넣지 않는다.
- 소제목은 제공된 흐름을 주제에 맞게 다듬어 4~6개로 구성하되 모든 글에 같은 패턴을 쓰지 않는다.
- 독자가 할 수 있는 일은 관찰 내용 기록, 공식 설명서 확인, 의료진에게 전달할 질문 준비처럼 저위험 행동으로 제한한다.
- 공식 근거를 언급하는 핵심 문장 끝에 해당 URL을 짧은 Markdown 링크로 붙인다. [1] 같은 각주나 본문 끝 URL 목록은 쓰지 않는다.
- 결론을 과장된 구호나 명령형으로 쓰지 않는다.
- 완성된 Markdown 본문만 출력한다.
"""
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "제공된 근거 밖의 의료 사실을 삭제하는 한국어 편집자입니다. 길이를 채우기 위해 사실을 만들지 않습니다."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.15,
    }
    request = Request(
        f"{base_url}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=90) as response:
            result = json.loads(response.read().decode("utf-8", errors="replace"))
        content = str(result.get("choices", [{}])[0].get("message", {}).get("content", "")).strip()
    except Exception as exc:
        print(f"    evidence rewrite failed: {exc}", flush=True)
        return record
    content = app.sanitize_generated_draft(content, str(record.get("title") or ""), exclude_faq=True)
    if app.markdown_visible_char_count(content) < 1200:
        expansion_prompt = f"""아래 근거 제한형 본문을 공백 제외 1300~1700자로 조금 확장하세요.

허용 근거:
{evidence}

현재 본문:
{content}

추가 규칙:
- 새 의학 사실·기전·수치·기간·용량·진단·치료법을 추가하지 않는다.
- 각 소제목에서 왜 구분이 필요한지, 독자가 기록할 관찰 범주, 의료진에게 전달할 질문의 맥락을 더 자세히 설명한다.
- 가상의 개인 경험, 사례, FAQ, 공통 요약, 같은 문장 반복으로 늘리지 않는다.
- '이 글에서는', '이번 글에서는', '정리하면'을 쓰지 않는다.
- 완성된 Markdown 본문만 출력한다.
"""
        expansion_body = {
            "model": model,
            "messages": [
                {"role": "system", "content": "근거 제한을 유지하면서 설명 맥락만 보강하는 한국어 편집자입니다."},
                {"role": "user", "content": expansion_prompt},
            ],
            "temperature": 0.1,
        }
        expansion_request = Request(
            f"{base_url}/chat/completions",
            data=json.dumps(expansion_body, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(expansion_request, timeout=90) as response:
                expanded_result = json.loads(response.read().decode("utf-8", errors="replace"))
            expanded = str(expanded_result.get("choices", [{}])[0].get("message", {}).get("content", "")).strip()
            expanded = app.sanitize_generated_draft(expanded, str(record.get("title") or ""), exclude_faq=True)
            if app.markdown_visible_char_count(expanded) > app.markdown_visible_char_count(content):
                content = expanded
        except Exception as exc:
            print(f"    evidence expansion failed: {exc}", flush=True)
    new_draft = dict(draft)
    new_draft["content"] = content
    new_draft["contentBlocks"] = app.parse_content_blocks(content)
    new_draft["contentQualityIssues"] = app.draft_content_quality_issues(content)
    new_draft["contentMetrics"] = {
        "charCountNoWhitespace": app.markdown_visible_char_count(content),
        "charCount": app.markdown_visible_char_count(content, exclude_whitespace=False),
    }
    new_draft["sourceReviewWarning"] = ""
    new_draft = app.enrich_draft(new_draft)
    report = quality_report(new_draft)
    report["passed"] = (
        report["charCountNoWhitespace"] >= 1200
        and not report["forbiddenPhrases"]
        and not report["contentQualityIssues"]
        and report["imagePromptCount"] == 3
    )
    if not report["passed"]:
        print(f"    evidence rewrite rejected: {report['charCountNoWhitespace']}자", flush=True)
        return record
    record["draft"] = new_draft
    record["quality"] = report
    record["status"] = "editorial_safe"
    return record


def stage_drafts(selected: set[str] | None = None) -> None:
    for index, target in enumerate(TARGETS, 1):
        log_no = target["logNo"]
        if selected and log_no not in selected:
            continue
        if target.get("status") == "hold_private":
            save_record(dict(target))
            print(f"[{index}/{len(TARGETS)}] HOLD {log_no} {target['keyword']}", flush=True)
            continue
        print(f"[{index}/{len(TARGETS)}] DRAFT {log_no} {target['keyword']}", flush=True)
        draft = app.generate_draft({
            "keyword": target["keyword"],
            "title": target["title"],
            "intent": target["intent"],
            "outline": target["outline"],
            "sources": target["sources"],
            "length": "long",
            "imageCount": 3,
            "category": "건강·생활정보",
            "excludeFaq": True,
        })
        draft = retry_short_draft(draft, target)
        report = quality_report(draft)
        record = {
            **target,
            "status": "draft_ready" if report["passed"] else "needs_revision",
            "draft": draft,
            "quality": report,
        }
        existing_path = RECORDS_DIR / f"{log_no}.json"
        existing = None
        if existing_path.exists():
            try:
                existing = json.loads(existing_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing = None
        if (
            existing
            and existing.get("quality", {}).get("passed")
            and not report["passed"]
        ):
            record = existing
            print("    새 결과가 기준 미달이라 기존 합격본을 유지합니다.", flush=True)
        save_record(record)
        print(
            f"    {record['status']} / {report['charCountNoWhitespace']}자 / "
            f"문제 {len(report['contentQualityIssues']) + len(report['forbiddenPhrases'])}개",
            flush=True,
        )
    rebuild_manifest()


def stage_images(selected: set[str] | None = None) -> None:
    output = rebuild_manifest()
    for index, record in enumerate(output.get("targets", []), 1):
        log_no = str(record.get("logNo") or "")
        if selected and log_no not in selected:
            continue
        draft = record.get("draft") if isinstance(record.get("draft"), dict) else None
        if not draft or record.get("status") == "hold_private":
            continue
        if not record.get("quality", {}).get("passed"):
            print(f"[{index}] SKIP images {log_no}: text QA failed", flush=True)
            continue
        print(f"[{index}] IMAGES {log_no} {record.get('keyword')}", flush=True)
        result = app.generate_image_assets({"prompts": draft.get("imagePrompts") or []})
        assets = [item for item in (result.get("assets") or []) if item.get("status") == "generated"]
        draft["generatedImages"] = assets
        record["imageQuality"] = {
            "passed": len(assets) == 3,
            "generated": len(assets),
            "errors": [item for item in (result.get("assets") or []) if item.get("status") != "generated"],
        }
        record["status"] = "assets_ready" if len(assets) == 3 else "image_retry_needed"
        save_record(record)
        print(f"    {record['status']} / {len(assets)}장", flush=True)
    rebuild_manifest()


def clean_staged_records(selected: set[str] | None = None) -> None:
    output = rebuild_manifest()
    for record in output.get("targets", []):
        log_no = str(record.get("logNo") or "")
        if selected and log_no not in selected:
            continue
        draft = record.get("draft") if isinstance(record.get("draft"), dict) else None
        if not draft:
            continue
        content = app.sanitize_generated_draft(
            str(draft.get("content") or ""), str(draft.get("title") or ""), exclude_faq=True
        )
        content = apply_manual_evidence_corrections(log_no, content)
        draft["content"] = content
        draft["contentBlocks"] = app.parse_content_blocks(content)
        draft["contentQualityIssues"] = app.draft_content_quality_issues(content)
        draft["contentMetrics"] = {
            "charCountNoWhitespace": app.markdown_visible_char_count(content),
            "charCount": app.markdown_visible_char_count(content, exclude_whitespace=False),
        }
        apply_safe_image_plan(record)
        record["quality"] = quality_report(draft)
        if str(record.get("status") or "").startswith("editorial_") or log_no != "224349523313":
            record["quality"]["passed"] = (
                record["quality"]["charCountNoWhitespace"] >= 1200
                and not record["quality"]["forbiddenPhrases"]
                and not record["quality"]["contentQualityIssues"]
                and record["quality"]["imagePromptCount"] == 3
            )
            record["status"] = "manual_reviewed" if record["quality"]["passed"] else "needs_revision"
        else:
            record["status"] = "draft_ready" if record["quality"]["passed"] else "needs_revision"
        save_record(record)
    rebuild_manifest()


def editorial_staged_records(selected: set[str] | None = None) -> None:
    output = rebuild_manifest()
    for index, record in enumerate(output.get("targets", []), 1):
        log_no = str(record.get("logNo") or "")
        if selected and log_no not in selected:
            continue
        if not record.get("draft"):
            continue
        print(f"[{index}] EDIT {log_no} {record.get('keyword')}", flush=True)
        updated = evidence_only_rewrite(record)
        save_record(updated)
        print(f"    {updated.get('status')} / {updated.get('quality', {}).get('charCountNoWhitespace')}자", flush=True)
    rebuild_manifest()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("drafts", "images", "clean", "editorial", "all"), nargs="?", default="drafts")
    parser.add_argument("--log-no", action="append", dest="log_numbers")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    selected = set(args.log_numbers or []) or None
    if args.mode in {"drafts", "all"}:
        stage_drafts(selected)
    if args.mode in {"images", "all"}:
        stage_images(selected)
    if args.mode == "clean":
        clean_staged_records(selected)
    if args.mode == "editorial":
        editorial_staged_records(selected)


if __name__ == "__main__":
    main()
