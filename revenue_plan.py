# -*- coding: utf-8 -*-
"""영상별 수익화 액션 플랜 (TodayDDM 13차). trend_factory와 순환 import 없음."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from common import clean_text, load_json
from monetization import classify_monetization_potential

RESOURCE_DIR = Path(os.getenv("RESOURCE_DIR", "todayddm_resources")).resolve()
LATEST_CANDIDATES_JSON = RESOURCE_DIR / "candidates" / "latest_candidates.json"


def _blob(topic: Dict[str, Any], monetization: Dict[str, Any], video_metadata: Dict[str, Any]) -> str:
    parts: List[str] = []
    for d in (topic, monetization, video_metadata):
        if not isinstance(d, dict):
            continue
        for k in (
            "topic", "hook", "why_hot", "content_type", "title", "description",
            "comment_trigger", "viewer_click_reason",
        ):
            parts.append(str(d.get(k, "")))
        for k in ("tags", "keywords", "hashtags"):
            v = d.get(k)
            if isinstance(v, list):
                parts.extend(str(x) for x in v[:20])
            elif isinstance(v, str):
                parts.append(v)
        for k in ("article_search_queries", "real_scene_search_queries", "visual_search_queries"):
            v = d.get(k)
            if isinstance(v, list):
                parts.extend(str(x) for x in v[:14])
    parts.append(str(monetization.get("monetization_type", "")))
    parts.append(str(monetization.get("brand_safety", "")))
    return clean_text(" ".join(parts)).lower()


_HIGH_RISK = (
    "살인", "자살", "테러", "성범죄", "마약", "불법", "협박", "폭행", "사망",
    "아동", "학대", "총기", "방화",
)
_NEWS_ONLY = (
    "뉴스", "속보", "긴급", "브리핑", "논란", "실검", "화제", "정치", "국회",
    "대통령", "선거", "검찰", "재판", "특검",
)
_LOCAL = (
    "맛집", "축제", "지역", "동네", "근처", "카페", "음식점", "시장", "골목",
    "여행", "관광", "명소", "거리", "로컬", "지자체", "구청", "동대문", "부산", "제주",
    "강남", "홍대", "전주", "대구",
)
_SAAS = (
    "ai", "챗gpt", "gpt", "claude", "gemini", "saas", "구독", "무료체험", "프리미엄",
    "노션", "notion", "미드저니", "midjourney", "cursor", "코파일럿", "copilot",
    "클라우드", "api", "툴", "도구", "앱 추천",
)
_IT_PRODUCT = (
    "it", "테크", "스마트폰", "노트북", "가전", "제품", "리뷰", "앱", "어플",
    "어플리케이션", "주변기기", "케이블", "충전", "블루투스",
)


def build_revenue_action_plan(
    topic: Dict[str, Any],
    monetization: Dict[str, Any],
    video_metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    주제·수익화 분류·영상 메타로 1차 액션 플랜(휴리스틱).
    """
    vm = dict(video_metadata or {})
    mon = dict(monetization or {})
    t = dict(topic or {})
    blob = _blob(t, mon, vm)

    risk_notes: List[str] = list(mon.get("risk_notes") or []) if isinstance(mon.get("risk_notes"), list) else []
    brand = str(mon.get("brand_safety", "good")).lower()
    mon_type = str(mon.get("monetization_type", "adsense")).lower()

    high_risk = brand == "bad" or any(k in blob for k in _HIGH_RISK)
    news_slant = any(k in blob for k in _NEWS_ONLY)
    local_slant = any(k in blob for k in _LOCAL)
    saas_slant = any(k in blob for k in _SAAS)
    it_slant = any(k in blob for k in _IT_PRODUCT)

    primary = "adsense"
    affiliate_category = ""
    sponsor_pitch_angle = ""

    if high_risk:
        primary = "adsense"
        risk_notes.append("고위험 토픽 — 과도한 수익 CTA·외부 링크는 피하고 공익·사실 중심 권고")
    elif local_slant and brand != "bad":
        primary = "local_ad"
        affiliate_category = "regional_services"
    elif saas_slant and brand == "good":
        primary = "affiliate"
        affiliate_category = "saas_tools"
    elif it_slant and brand == "good" and not news_slant:
        primary = "affiliate"
        affiliate_category = "electronics_apps"
    elif news_slant:
        primary = "adsense"
        risk_notes.append("뉴스·이슈형 — 애드센스 중심, 제휴 링크는 정책·출처와 함께 신중히")
    elif mon_type == "affiliate" and brand == "good":
        primary = "affiliate"
        affiliate_category = affiliate_category or "general_commerce"
    elif mon_type == "sponsorship" and brand != "bad":
        primary = "sponsorship"
        sponsor_pitch_angle = "시청 데이터·톤앤매너 맞춤 브랜드 스폰서 제안(고지·비교시험 명시)"
    elif mon_type == "leadgen" and brand != "bad":
        primary = "leadgen"
    elif mon_type == "none":
        primary = "adsense"
        risk_notes.append("수익 유형 none — CTA 최소화 권고")

    topic_short = clean_text(str(t.get("topic", "")))[:42]
    hook = clean_text(str(t.get("hook", "")))[:36]

    if high_risk or mon_type == "none":
        recommended_cta = ""
        pinned_comment = "시청자 의견·추가 사실은 댓글로만 나누어 주세요(링크·홍보성 댓글 자제)."
        desc_ph = ""
    elif primary == "adsense" and news_slant:
        recommended_cta = "구독·알림 설정으로 이슈 후속 편 안내(외부 링크 최소화)"
        pinned_comment = "출처·추가 맥락은 더보기 설명란만 사용하고, 댓글에는 팩트 체크 링크만(선택)."
        desc_ph = "[공식 출처/관련 기사 URL — 애드센스 정책 준수 범위 내]"
    elif primary == "local_ad":
        recommended_cta = "지역 상권·이벤트는 더보기 링크로 안내(허위 위치 정보 금지)"
        pinned_comment = f"이번 영상 근처 추천 코스/메뉴 더 알고 싶다면 댓글로 지역을 알려 주세요 — {topic_short or '로컬'}"
        desc_ph = "[지도·예약·지자체/상점 공식 페이지 링크]"
    elif primary == "affiliate" and affiliate_category == "saas_tools":
        recommended_cta = "무료 체험·가격 비교는 더보기 제휴 링크(고지 문구 필수)"
        pinned_comment = f"쓰는 툴 직접 비교했습니다 — 체험 링크는 더보기: {hook or topic_short}"
        desc_ph = "[SaaS 공식 가입/체험 링크 + 고지]"
    elif primary == "affiliate":
        recommended_cta = "관련 제품 비교표·쿠폰은 더보기(제휴 고지)"
        pinned_comment = f"구매 전 체크리스트는 더보기 링크 — {topic_short or '제품'} 관련 문의는 댓글"
        desc_ph = "[제휴 쇼핑몰/공식 스토어 링크]"
    elif primary == "sponsorship":
        recommended_cta = "협찬·유료 프로모션 고지 자막 유지 + 브랜드 안전 톤"
        pinned_comment = f"이번 편은 OO와 함께합니다 — 제품 질문은 댓글로(협찬)"
        desc_ph = "[브랜드 랜딩 / 캠페인 코드]"
    elif primary == "leadgen":
        recommended_cta = "무료 자료·상담은 프로필 링크 또는 설명란 폼(스팸·개인정보 주의)"
        pinned_comment = "자료 받아보신 분은 어떤 점이 도움이 됐는지 댓글로 알려 주세요."
        desc_ph = "[신청 폼 / 카카오채너 / 뉴스레터]"
    else:
        recommended_cta = str(mon.get("recommended_cta") or "채널 구독·다음 편 예고로 리텐션")
        pinned_comment = str(t.get("comment_trigger") or "여러분 생각은 댓글로 알려 주세요.")
        desc_ph = "[채널 내 관련 영상 링크]"

    risk_notes = list(dict.fromkeys([str(x) for x in risk_notes if str(x).strip()]))[:12]

    return {
        "primary_revenue_model": primary,
        "recommended_cta": recommended_cta,
        "pinned_comment": pinned_comment,
        "description_link_placeholder": desc_ph,
        "affiliate_category": affiliate_category,
        "sponsor_pitch_angle": sponsor_pitch_angle,
        "risk_notes": risk_notes,
    }


def _pick_candidate(index: int, path: Optional[Path]) -> Optional[Dict[str, Any]]:
    p = path or LATEST_CANDIDATES_JSON
    payload = load_json(p) if p else None
    if not payload or not isinstance(payload.get("candidates"), list):
        return None
    cand = None
    for c in payload["candidates"]:
        if int(c.get("original_index", -1)) == int(index):
            cand = c
            break
    if cand is None and 1 <= int(index) <= len(payload["candidates"]):
        cand = payload["candidates"][int(index) - 1]
    return cand if isinstance(cand, dict) else None


def print_revenue_plan_for_candidate(index: int, path: Optional[Path] = None) -> Dict[str, Any]:
    """CLI/텔레그램: 후보 N번 수익화 액션 플랜 출력."""
    cand = _pick_candidate(index, path)
    if not cand:
        print(f"❌ 후보 번호 {index} 없음")
        return {}
    core = {k: v for k, v in cand.items() if k not in {"scores", "search_queries", "asset_preflight"}}
    mon = cand.get("monetization") if isinstance(cand.get("monetization"), dict) else classify_monetization_potential(core)
    vm = cand.get("video_metadata") if isinstance(cand.get("video_metadata"), dict) else {}
    plan = build_revenue_action_plan(core, mon, vm)

    print(f"{index}번 수익화 전략")
    print(f"주제: {str(core.get('topic', ''))[:64]}")
    print(f"모델: {plan.get('primary_revenue_model')}")
    if plan.get("affiliate_category"):
        print(f"제휴 카테고리: {plan.get('affiliate_category')}")
    if plan.get("recommended_cta"):
        print(f"CTA: {plan.get('recommended_cta')}")
    else:
        print("CTA: (비권고/최소화)")
    print(f"고정 댓글 초안: {plan.get('pinned_comment', '')}")
    print(f"설명란 링크 자리: {plan.get('description_link_placeholder', '')}")
    if plan.get("sponsor_pitch_angle"):
        print(f"스폰 각도: {plan.get('sponsor_pitch_angle')}")
    if plan.get("risk_notes"):
        print("리스크·주의:")
        for line in plan["risk_notes"][:8]:
            print(f"  · {line}")
    return plan
