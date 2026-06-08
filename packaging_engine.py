# -*- coding: utf-8 -*-
"""쇼츠 패키징(제목·첫자막·썸네일·고정댓글) 변형 생성 (TodayDDM 9차)."""

from __future__ import annotations

import re
from typing import Any, Dict, List

from common import clean_text


def _lines(script_data: Dict[str, Any]) -> List[str]:
    lines = script_data.get("script_lines")
    if isinstance(lines, list) and lines:
        return [clean_text(str(x)) for x in lines if clean_text(str(x))][:14]
    text = clean_text(str(script_data.get("full_text", "") or ""))
    if not text:
        return []
    parts = [x.strip() for x in re.split(r"(?<=[.!?。！？요다까죠])\s+", text) if x.strip()]
    return parts[:14] if parts else [text[:100]]


def generate_packaging_variants(
    topic: Dict[str, Any],
    script_data: Dict[str, Any],
    ctr_pack: Dict[str, Any],
) -> Dict[str, Any]:
    """
    CTR 메타와 대본 첫 줄을 바탕으로 패키징 스타일별 변형을 만듭니다.
    업로드 기본값은 recommended_variant 한 벌입니다.
    """
    t = clean_text(str(topic.get("topic", "") or ""))
    hook = clean_text(str(topic.get("hook", "") or ""))
    why = clean_text(str(topic.get("why_hot", "") or ""))[:80]
    ct = clean_text(str(topic.get("comment_trigger", "") or ""))
    lines = _lines(script_data or {})
    first = lines[0] if lines else hook or t[:40]

    base_title = clean_text(str(ctr_pack.get("selected_title") or t))[:40]
    thumb0 = clean_text(str(ctr_pack.get("thumbnail_text") or base_title[:12]))[:14]
    pin0 = clean_text(str(ctr_pack.get("pinned_comment") or ct or "여러분은 어떻게 보시나요?"))[:120]
    desc0 = str(ctr_pack.get("description", "") or "")[:200]

    shock_title = (f"충격 {base_title}" if "충격" not in base_title else base_title)[:38]
    info_title = (f"정리 {base_title}" if not base_title.startswith("정리") else base_title)[:38]
    question_title = (f"{base_title} 왜?" if "?" not in base_title and "왜" not in base_title else f"{base_title}?")[:38]
    comm_title = (f"논란 {base_title}" if "논란" not in base_title else base_title)[:38]

    def _cap(s: str, n: int) -> str:
        s = clean_text(s)
        return s[:n] if len(s) > n else s

    variants: List[Dict[str, Any]] = [
        {
            "style": "충격형",
            "title": _cap(shock_title, 38),
            "first_caption": _cap(first if len(first) >= 10 else f"진짜 {first}", 52),
            "thumbnail_text": _cap(f"긴급 {thumb0}" if thumb0 else "긴급", 14),
            "pinned_comment": _cap(f"가장 충격적인 포인트가 뭐라고 생각하세요? {pin0[:40]}", 120),
            "description_angle": "감정·반전 중심으로 호기심 유도",
            "expected_effect": "클릭률·초반 이탈 저하에 유리할 수 있음",
        },
        {
            "style": "정보형",
            "title": _cap(info_title, 38),
            "first_caption": _cap(f"핵심만 말하면, {first}" if first else f"{t[:30]} 요약", 52),
            "thumbnail_text": _cap(f"핵심 {thumb0[:8]}" if thumb0 else "핵심정리", 14),
            "pinned_comment": _cap(f"궁금한 점 댓글로 질문 주세요. {pin0[:50]}", 120),
            "description_angle": "사실·맥락 정리 중심",
            "expected_effect": "검색·공유 의도가 있는 시청자에게 유리",
        },
        {
            "style": "반문형",
            "title": _cap(question_title, 38),
            "first_caption": _cap(f"왜 이런 일이? {first}" if first else f"왜 지금 이 이슈인가요? {t[:24]}", 52),
            "thumbnail_text": _cap("왜?" if len(thumb0) > 6 else thumb0 or "왜?", 14),
            "pinned_comment": _cap(f"여러분이라면 어떻게 하시겠어요? {pin0[:55]}", 120),
            "description_angle": "질문으로 몰입 유도",
            "expected_effect": "댓글 참여 유도",
        },
        {
            "style": "커뮤니티형",
            "title": _cap(comm_title, 38),
            "first_caption": _cap(f"지금 커뮤니티 반응: {first}" if first else f"지금 반응 살펴보기 {t[:28]}", 52),
            "thumbnail_text": _cap(f"반응 {thumb0[:8]}" if thumb0 else "실시간반응", 14),
            "pinned_comment": _cap(f"같은 상황이면 공감 가나요? {pin0[:55]}", 120),
            "description_angle": "댓글·커뮤니티 톤",
            "expected_effect": "공감·댓글 루프 강화",
        },
    ]

    blob = (t + " " + why + " " + hook).lower()
    recommended = "충격형"
    reason = "기본: 이슈성·쇼츠 알고리즘에 무난한 충격형 톤"
    if any(k in blob for k in ["정리", "방법", "꿀팁", "가이드", "설명", "tip"]):
        recommended = "정보형"
        reason = "토픽이 정보·방법형에 가까워 정보형 패키징 권장"
    elif any(k in blob for k in ["왜", "이유", "진짜", "의문", "?"]):
        recommended = "반문형"
        reason = "원인·의문 중심 소재로 반문형이 자연스러움"
    elif any(k in blob for k in ["논란", "댓글", "반응", "커뮤니티", "sns"]):
        recommended = "커뮤니티형"
        reason = "반응·논쟁 신호가 있어 커뮤니티형 권장"

    return {
        "variants": variants,
        "recommended_variant": recommended,
        "reason": reason,
    }


def pick_recommended_packaging_row(packaging: Dict[str, Any]) -> Dict[str, Any]:
    """recommended_variant에 해당하는 variant dict (없으면 첫 행)."""
    if not isinstance(packaging, dict):
        return {}
    want = str(packaging.get("recommended_variant") or "")
    for v in packaging.get("variants") or []:
        if isinstance(v, dict) and str(v.get("style", "")) == want:
            return dict(v)
    rows = packaging.get("variants") or []
    return dict(rows[0]) if rows and isinstance(rows[0], dict) else {}
