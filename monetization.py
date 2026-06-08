# -*- coding: utf-8 -*-
"""수익화 잠재력 분류 (TodayDDM 4차). trend_factory와 순환 import 없음."""

from __future__ import annotations

from typing import Any, Dict, List


_AFFILIATE_HINTS = [
    "생활정보", "it", "앱", "어플", "제품", "리뷰", "추천", "가격", "할인", "구매",
    "자동차", "차량", "전기차", "여행", "호텔", "항공", "반려", "강아지", "고양이",
    "쇼핑", "마트", "편의점", "스마트폰", "노트북", "가전", "주방", "화장품",
    "보험", "대출", "금리", "부동산", "전세", "월세",
]
_BRAND_BAD = [
    "정치", "국회", "대통령", "선거", "검찰", "특검", "테러", "살인", "사망", "자살",
    "성범죄", "마약", "불법", "연예", "스캔들", "협박", "폭행", "사고 사망",
]
_SERIES_HINTS = [
    "시리즈", "n편", "1탄", "2탄", "후속", "다음화", "매일", "일주일", "이번 주",
    "오늘의", "데일리", "랭킹", "top", "모음", "총정리",
]
_BUYER_INTENT = [
    "비교", "추천", "살까", "가격", "후기", "리뷰", "어디서", "구매", "할인", "쿠폰",
    "best", "가성비", "스펙", "사양",
]


def _text_blob(t: Dict[str, Any]) -> str:
    parts: List[str] = []
    for k in ("topic", "hook", "why_hot", "content_type", "platform_signal", "viewer_click_reason", "comment_trigger"):
        parts.append(str(t.get(k, "")))
    for k in ("article_search_queries", "real_scene_search_queries", "visual_search_queries"):
        v = t.get(k)
        if isinstance(v, list):
            parts.extend(str(x) for x in v[:12])
    return " ".join(parts).lower()


def classify_monetization_potential(topic: Dict[str, Any]) -> Dict[str, Any]:
    """
    후보별 수익화 잠재력·유형·브랜드 세이프티 휴리스틱 분류.
    """
    t = dict(topic)
    blob = _text_blob(t)
    risk_notes: List[str] = []

    affiliate_possible = any(h in blob for h in _AFFILIATE_HINTS)
    buyer_intent = sum(3 for w in _BUYER_INTENT if w in blob)
    buyer_intent = int(min(100, buyer_intent * 4 + (15 if affiliate_possible else 0)))

    evergreen_score = 40
    if any(x in blob for x in ["뉴스", "속보", "오늘", "방금", "실시간", "급등"]):
        evergreen_score = 22
    elif any(x in blob for x in ["tip", "꿀팁", "정보", "방법", "가이드", "설명"]):
        evergreen_score = 72

    series_score = int(min(100, sum(18 for w in _SERIES_HINTS if w.lower() in blob) + 25))

    brand_safety = "good"
    hits = [w for w in _BRAND_BAD if w in blob]
    if hits:
        brand_safety = "bad" if len(hits) >= 2 or any(w in ("살인", "자살", "테러", "성범죄") for w in hits) else "medium"
        risk_notes.append(f"브랜드 민감 키워드: {', '.join(hits[:6])}")

    monetization_type = "adsense"
    if affiliate_possible and brand_safety == "good":
        monetization_type = "affiliate"
    elif "협찬" in blob or "광고" in blob or "스폰" in blob:
        monetization_type = "sponsorship"
    elif any(x in blob for x in ["무료", "신청", "링크", "폼", "상담", "문의"]):
        monetization_type = "leadgen"
    if brand_safety == "bad":
        monetization_type = "none"
        risk_notes.append("브랜드 세이프티 낮음 — 수익화 유형 none 권고")

    base = 45
    base += min(25, buyer_intent // 4)
    base += 12 if affiliate_possible else 0
    base += evergreen_score // 6
    base += series_score // 8
    if brand_safety == "good":
        base += 12
    elif brand_safety == "medium":
        base += 4
    else:
        base -= 28

    monetization_score = int(max(0, min(100, base)))

    cta = "채널 구독·다음 편 예고로 리텐션"
    if monetization_type == "affiliate":
        cta = "댓글 고정에 관련 링크·비교표 요약(약관 준수)"
    elif monetization_type == "leadgen":
        cta = "프로필 링크·무료 자료 신청 유도(스팸 주의)"
    elif monetization_type == "sponsorship":
        cta = "협찬 고지 자막 + 브랜드 안전 각도 유지"

    return {
        "monetization_score": monetization_score,
        "monetization_type": monetization_type,
        "affiliate_possible": bool(affiliate_possible and brand_safety != "bad"),
        "brand_safety": brand_safety,
        "buyer_intent": buyer_intent,
        "evergreen_score": int(evergreen_score),
        "series_score": int(series_score),
        "recommended_cta": cta,
        "risk_notes": risk_notes[:12],
    }


def blend_total_with_monetization(total_score: int, monetization_score: int) -> int:
    """조회수형 채널 특성 반영: total에 수익 점수 12% 블렌드."""
    old = int(max(0, min(100, total_score)))
    mon = int(max(0, min(100, monetization_score)))
    return int(round(old * 0.88 + mon * 0.12))


def resolve_canonical_total_score(candidate: Dict[str, Any]) -> int:
    """
    latest_candidates.json 기준: 루트 total_score가 있으면 그 값만 사용(단일 기준).
    레거시(루트 없음)만 scores.total_score로 보조.
    """
    if isinstance(candidate, dict) and "total_score" in candidate:
        try:
            return int(candidate.get("total_score") or 0)
        except (TypeError, ValueError):
            pass
    scores = candidate.get("scores") if isinstance(candidate.get("scores"), dict) else {}
    try:
        return int(scores.get("total_score", 0) or 0)
    except (TypeError, ValueError):
        return 0


def attach_monetization_to_topic(topic: Dict[str, Any]) -> Dict[str, Any]:
    """monetization 필드 + total_score 블렌드를 후보 dict에 반영합니다."""
    t = dict(topic)
    existing = t.get("monetization")
    has_mon = isinstance(existing, dict) and existing.get("monetization_score") is not None
    if has_mon:
        t["monetization"] = existing
        if t.get("total_score") is None:
            scores = t.get("scores") if isinstance(t.get("scores"), dict) else {}
            try:
                t["total_score"] = int(scores.get("total_score", 0) or 0)
            except (TypeError, ValueError):
                t["total_score"] = 0
        return t

    mon = classify_monetization_potential(t)
    t["monetization"] = mon
    old_tot = int(t.get("total_score", 0) or 0)
    if t.get("original_total_score") is None:
        t["original_total_score"] = old_tot
    t["total_score"] = blend_total_with_monetization(old_tot, int(mon.get("monetization_score", 0) or 0))
    return t
