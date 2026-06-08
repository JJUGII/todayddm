# -*- coding: utf-8 -*-
"""후보별 승률·성과 구간 휴리스틱 예측 (TodayDDM 7차)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _topic_tokens(title: str, limit: int = 6) -> List[str]:
    parts = re.split(r"[^\w가-힣]+", title)
    out: List[str] = []
    for p in parts:
        if len(p) >= 2 and p not in out:
            out.append(p)
        if len(out) >= limit:
            break
    return out


def _topic_overlap(a: str, b: str) -> bool:
    ta = set(_topic_tokens(a, 8))
    tb = set(_topic_tokens(b, 8))
    if not ta or not tb:
        return False
    return bool(ta & tb) or (a[:5] in b if len(a) >= 5 else False) or (b[:5] in a if len(b) >= 5 else False)


def _proxy_hook_signal(topic: Dict[str, Any]) -> tuple[int, str]:
    """후보 단계에서 스크립트 없을 때 훅·제목 신호 프록시."""
    hook = str(topic.get("hook", "") or "")
    why = str(topic.get("why_hot", "") or "")
    vcr = str(topic.get("viewer_click_reason", "") or "")
    blob = f"{hook} {why} {vcr}"
    score = 38
    if 12 <= len(hook) <= 56:
        score += 12
    if any(w in blob for w in ["?", "왜", "충격", "반전", "진짜", "속보", "급", "미친", "레전드"]):
        score += 22
    if "오늘은" in hook[:10] or "안녕" in hook[:8]:
        score -= 15
    score = max(0, min(100, score))
    note = "hook 텍스트 기반 추정" if hook else "훅 문구 부족 — 제작 시 첫 자막 보강 권장"
    return score, note


def _db_similar_bonus(topic_title: str) -> tuple[float, str]:
    try:
        from db import fetch_similar_topic_success_signal
    except Exception:
        return 0.0, ""
    sig = fetch_similar_topic_success_signal(topic_title)
    hits = _int(sig.get("hits"), 0)
    max_v = _int(sig.get("max_views"), 0)
    max_vph = _float(sig.get("max_vph"), 0.0)
    bonus = 0.0
    detail = ""
    if hits <= 0:
        return 0.0, ""
    bonus += min(4.0, hits * 0.6)
    if max_v >= 200_000:
        bonus += 4.0
        detail = f"유사 주제 과거 조회수 피크 높음(약 {max_v:,})"
    elif max_v >= 50_000:
        bonus += 2.5
        detail = f"유사 주제 과거 조회수 양호(약 {max_v:,})"
    elif max_v >= 10_000:
        bonus += 1.2
        detail = "유사 주제 과거 조회수 보통"
    if max_vph >= 400:
        bonus += 2.0
        detail = (detail + " / " if detail else "") + "시간당 조회 모멘텀 좋았던 유사 사례"
    bonus = min(8.0, bonus)
    return bonus, detail.strip(" /")


def _failed_similar_penalty(topic_title: str, failed_topics: List[str]) -> tuple[float, str]:
    for ft in failed_topics:
        if not ft:
            continue
        if _topic_overlap(topic_title, str(ft)):
            return 10.0, f"최근 유사 주제 제작 실패 이력: {str(ft)[:40]}…"
    return 0.0, ""


def _source_penalty(pf: Dict[str, Any]) -> tuple[float, str]:
    yt = _int(pf.get("youtube_candidates_count"), 0)
    pv = _int(pf.get("pexels_video_count"), 0)
    loc = _int(pf.get("local_broll_count"), 0)
    web = _int(pf.get("web_image_count"), 0)
    ar = _int(pf.get("asset_ready_score"), 0)
    if ar >= 55:
        return 0.0, ""
    total_src = yt + pv + max(1, loc) // 1 + min(web, 5)
    if yt == 0 and pv == 0 and loc == 0:
        return 12.0, "검증 가능한 영상 소스가 거의 없음"
    if yt == 0 and pv + loc < 2:
        return 8.0, "YouTube·Pexels/로컬 후보가 빈약"
    if total_src < 3:
        return 5.0, "소스 다양성 부족"
    return 0.0, ""


def predict_topic_success(
    topic: Dict[str, Any],
    historical_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    후보별 승률·구간 예측. historical_data 예:
      { "failed_topics": [...], "recent_video_topics": [...] }
    """
    historical_data = historical_data or {}
    failed_topics = [str(x) for x in (historical_data.get("failed_topics") or []) if x]
    recent_topics = [str(x) for x in (historical_data.get("recent_video_topics") or []) if x]

    scores = topic.get("scores") if isinstance(topic.get("scores"), dict) else {}
    ym = _int(topic.get("youtube_metric_score", scores.get("youtube_metric_score")), 0)
    ctr = _int(topic.get("ctr_score", scores.get("ctr_score")), 0)
    res = _int(topic.get("resource_score", scores.get("resource_score")), 0)

    pf = topic.get("asset_preflight") if isinstance(topic.get("asset_preflight"), dict) else {}
    ar = _int(pf.get("asset_ready_score"), 0)
    can_make = bool(pf.get("can_make", True))

    mon = topic.get("monetization") if isinstance(topic.get("monetization"), dict) else {}
    ms = _int(mon.get("monetization_score"), 0)

    f3 = topic.get("first_3_seconds_score")
    hs = topic.get("hook_strength")
    if f3 is None and hs is None and isinstance(topic.get("first_3_pack"), dict):
        fp = topic["first_3_pack"]
        f3 = fp.get("first_3_seconds_score")
        hs = fp.get("hook_strength")
    hook_pts, hook_note = _proxy_hook_signal(topic)
    if f3 is not None:
        hook_pts = max(hook_pts, _int(f3, hook_pts))
    elif hs is not None:
        hook_pts = max(hook_pts, _int(hs, hook_pts))

    risk = str(topic.get("risk_level", "medium") or "medium").lower()
    risk_pen = 0.0
    if risk in {"high", "critical"}:
        risk_pen = 15.0
    elif risk == "low":
        risk_pen = -3.0

    raw = 40.0
    raw += ym * 0.22
    raw += ar * 0.18
    raw += ms * 0.12
    raw += hook_pts * 0.10
    raw += ctr * 0.05
    raw += res * 0.04
    raw -= risk_pen if risk_pen > 0 else 0.0
    if risk_pen < 0:
        raw += 3.0

    src_pen, src_why = _source_penalty(pf)
    raw -= src_pen

    fail_pen, fail_why = _failed_similar_penalty(str(topic.get("topic", "")), failed_topics)
    raw -= fail_pen

    title = str(topic.get("topic", "") or "")
    db_b, db_why = _db_similar_bonus(title)
    raw += db_b

    recent_pen = 0.0
    recent_why = ""
    for rt in recent_topics[-25:]:
        if _topic_overlap(title, rt):
            recent_pen = 4.0
            recent_why = "최근 제작 이력과 주제가 유사 — 중복 피로 가능"
            break
    raw -= recent_pen

    if not can_make:
        raw -= 14.0

    raw = max(5.0, min(96.0, raw))
    success_probability = round(raw / 100.0, 3)

    if ym >= 82 and ar >= 72:
        vr = "viral"
    elif ym >= 68 or ar >= 65:
        vr = "high"
    elif ym >= 42 or ar >= 45:
        vr = "medium"
    else:
        vr = "low"

    base_cr = 0.02 + ym / 2500.0 + ctr / 3500.0 + (ms / 5000.0)
    predicted_comment_rate = round(max(0.005, min(0.18, base_cr)), 4)

    if risk in {"high", "critical"} or ar < 38:
        rr = "high"
    elif ar < 52 or hook_pts < 42:
        rr = "medium"
    else:
        rr = "low"

    why_ok: List[str] = []
    why_bad: List[str] = []
    if ym >= 55:
        why_ok.append(f"YouTube 실측 신호 강함(ym={ym})")
    if ar >= 55:
        why_ok.append(f"소스 준비도 양호(asset_ready={ar})")
    if ms >= 50:
        why_ok.append(f"수익화 잠재력 양호(mon={ms})")
    if hook_pts >= 55:
        why_ok.append("훅·첫인상 신호가 긍정적")
    if db_why:
        why_ok.append(db_why)

    if ym < 38:
        why_bad.append("YouTube 실측 신호가 약함")
    if ar < 48:
        why_bad.append("소스 점수가 낮아 제작 리스크")
    if src_why:
        why_bad.append(src_why)
    if fail_why:
        why_bad.append(fail_why)
    if recent_why:
        why_bad.append(recent_why)
    if risk in {"high", "critical"}:
        why_bad.append(f"risk_level={risk} — 브랜드·정책 리스크")
    if hook_pts < 45:
        why_bad.append(hook_note)
    if not can_make:
        why_bad.append("preflight에서 can_make=false")

    if success_probability >= 0.58 and can_make and risk not in {"high", "critical"}:
        action = "make"
    elif success_probability < 0.38 or not can_make or risk in {"high", "critical"}:
        action = "skip"
    else:
        action = "hold"

    return {
        "success_probability": float(success_probability),
        "predicted_views_range": vr,
        "predicted_comment_rate": float(predicted_comment_rate),
        "predicted_retention_risk": rr,
        "why_might_work": why_ok[:6],
        "why_might_fail": why_bad[:8],
        "recommended_action": action,
    }
