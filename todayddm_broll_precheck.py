# -*- coding: utf-8 -*-
"""후보별 B-roll 인덱스 사전 점검 (rule-based 키워드·감정 → 보유 개수)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from todayddm_broll_selector import load_broll_items

MIN_BROLL_PER_KEYWORD = 3

# (trigger substrings in combined lower text) -> recommended English search keywords
_RULE_KEYWORD_GROUPS: List[Tuple[Tuple[str, ...], List[str]]] = [
    (("ai", "앱", "기능", "업데이트", "update", "feature", "chatgpt", "gpt"), ["phone", "screen", "technology", "social"]),
    (("논란", "반응", "충격", "속보", "긴급", "화제", "issue"), ["reaction", "shock", "crowd", "phone"]),
    (("돈", "경제", "가격", "주식", "매출", "수익", "투자", "금리"), ["money", "business", "office", "trading"]),
    (("사건", "사고", "위험", "경찰", "응급", "화재"), ["police", "emergency", "crowd", "dark"]),
    (("음식", "맛집", "카페", "소비", "제품", "구매", "쇼핑"), ["store", "shopping", "people", "phone"]),
    (("여행", "관광", "해외", "공항", "거리"), ["city", "crowd", "street", "travel"]),
    (("뉴스", "브리핑", "발표", "정부"), ["news", "city", "crowd", "phone"]),
]


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip())


def _candidate_combined_text(c: Dict[str, Any]) -> str:
    parts: List[str] = []
    for key in (
        "topic",
        "hook",
        "topic_detail",
        "summary",
        "title",
        "description",
        "packaging_title",
        "thumbnail_text",
    ):
        v = c.get(key)
        if v:
            parts.append(str(v))
    scores = c.get("scores")
    if isinstance(scores, dict):
        for k in ("hook", "topic_fit", "viral_potential"):
            v = scores.get(k)
            if v:
                parts.append(str(v))
    mon = c.get("monetization")
    if isinstance(mon, dict):
        for k in ("angle", "cta", "risk_notes"):
            v = mon.get(k)
            if v:
                parts.append(str(v))
    lines = c.get("script_lines")
    if isinstance(lines, list):
        parts.extend(str(x) for x in lines[:12] if str(x).strip())
    return _clean(" ".join(parts))


def _infer_emotions(text_lower: str) -> List[str]:
    found: List[str] = []
    checks = [
        ("shock", ("충격", "논란", "속보", "긴급", "shock", "panic", "급등", "급락")),
        ("panic", ("대피", "혼란", "인파", "panic")),
        ("tech", ("ai", "앱", "기능", "업데이트", "gpt", "화면", "스마트폰", "phone")),
        ("money", ("돈", "주식", "매출", "가격", "투자", "money", "business")),
        ("news", ("뉴스", "브리핑", "발표", "news", "이슈")),
        ("calm", ("정리", "요약", "분석", "차분", "calm")),
        ("stress", ("스트레스", "부담", "우려", "stress")),
        ("fear", ("무서", "위험", "사고", "fear")),
    ]
    for label, keys in checks:
        if any(k in text_lower for k in keys) and label not in found:
            found.append(label)
    if not found:
        found.append("news")
    return found[:6]


def _rule_keywords(text_lower: str) -> List[str]:
    out: List[str] = []
    for triggers, kws in _RULE_KEYWORD_GROUPS:
        if any(t in text_lower for t in triggers):
            for k in kws:
                if k not in out:
                    out.append(k)
    return out


def _extra_tokens(text_lower: str, max_n: int = 6) -> List[str]:
    toks = re.findall(r"[가-힣a-z0-9_]{3,}", text_lower)
    stop = {
        "오늘", "지금", "이슈", "영상", "쇼츠", "유튜브", "한국", "관련", "이번", "정리",
        "합니다", "있다", "없다", "되는", "대한", "위해", "통해", "news", "video",
    }
    out: List[str] = []
    for t in toks:
        if t in stop or len(t) < 3:
            continue
        if t not in out:
            out.append(t)
        if len(out) >= max_n:
            break
    return out


def _infer_visual_needs(text_lower: str, emotions: List[str]) -> List[str]:
    tags: List[str] = []
    if "shock" in emotions or "panic" in emotions:
        tags.extend(["fast_motion", "crowd", "reaction"])
    if "money" in emotions:
        tags.extend(["business", "store", "luxury"])
    if "tech" in emotions:
        tags.extend(["phone_sns", "screen", "neon"])
    if "fear" in emotions or "stress" in emotions:
        tags.extend(["dark_footage", "police"])
    if "calm" in emotions:
        tags.extend(["establishing_shot", "city"])
    for t in _rule_keywords(text_lower):
        if t in ("crowd", "city", "phone", "screen", "dark") and t not in tags:
            tags.append(t)
    dedup: List[str] = []
    for t in tags:
        if t not in dedup:
            dedup.append(t)
    return dedup[:8]


def _recommended_keywords_for_candidate(c: Dict[str, Any]) -> Tuple[List[str], List[str], List[str]]:
    text = _candidate_combined_text(c)
    tl = text.lower()
    emotions = _infer_emotions(tl)
    rule_kw = _rule_keywords(tl)
    extra = _extra_tokens(tl)
    merged: List[str] = []
    for k in rule_kw + extra:
        kl = k.lower()
        if kl not in merged:
            merged.append(kl)
    return emotions, _infer_visual_needs(tl, emotions), merged[:16]


def _item_avoid_hero_only(item: Dict[str, Any]) -> bool:
    ru = {x.lower() for x in _to_str_list(item.get("recommended_use"))}
    bvc = item.get("broll_visual_content")
    if isinstance(bvc, dict):
        ru |= {x.lower() for x in _to_str_list(bvc.get("recommended_use"))}
    if not ru:
        return False
    if ru == {"avoid_hero_shot"}:
        return True
    return "avoid_hero_shot" in ru and len(ru) == 1


def _to_str_list(v: Any) -> List[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return []


def _item_search_blob(item: Dict[str, Any]) -> str:
    parts: List[str] = []
    for key in ("keyword", "query", "title", "tags"):
        parts.append(str(item.get(key) or "").lower())
    for key in ("visual_tags", "emotion_tags", "motion_tags", "recommended_use", "broll_visual_tags", "broll_emotion_tags", "broll_motion_tags"):
        parts.extend(x.lower() for x in _to_str_list(item.get(key)))
    bvc = item.get("broll_visual_content")
    if isinstance(bvc, dict):
        parts.extend(x.lower() for x in _to_str_list(bvc.get("visual_tags")))
        parts.extend(x.lower() for x in _to_str_list(bvc.get("recommended_use")))
        for k in ("scene_type", "motion_level", "brightness_level", "orientation"):
            parts.append(str(bvc.get(k) or "").lower())
    try:
        parts.append(Path(str(item.get("local_path") or item.get("path") or "")).stem.lower())
    except Exception:
        pass
    return " ".join(parts)


def _item_is_priority(item: Dict[str, Any]) -> bool:
    ru = {x.lower() for x in _to_str_list(item.get("recommended_use"))}
    bvc = item.get("broll_visual_content")
    if isinstance(bvc, dict):
        ru |= {x.lower() for x in _to_str_list(bvc.get("recommended_use"))}
    if "shorts_primary" in ru:
        return True
    o = str(item.get("orientation") or "").lower()
    if o in ("vertical", "portrait"):
        return True
    if isinstance(bvc, dict) and str(bvc.get("orientation") or "").lower() in ("vertical", "portrait"):
        return True
    try:
        w = int(float(item.get("width") or 0))
        h = int(float(item.get("height") or 0))
        if h > w > 0:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _keyword_matches_item(item: Dict[str, Any], keyword: str) -> bool:
    kw = keyword.lower().strip()
    if not kw:
        return False
    blob = _item_search_blob(item)
    if kw in blob:
        return True
    if " " in kw:
        return all(part in blob for part in kw.split() if part)
    return False


def _count_keyword(items: List[Dict[str, Any]], keyword: str) -> Tuple[int, int]:
    """(전체 매칭 수, priority 매칭 수) — 파일 없음/avoid-only 제외."""
    n_all = 0
    n_pri = 0
    for it in items:
        p = str(it.get("local_path") or it.get("path") or "").strip()
        if not p or not Path(p).exists():
            continue
        if _item_avoid_hero_only(it):
            continue
        if not _keyword_matches_item(it, keyword):
            continue
        n_all += 1
        if _item_is_priority(it):
            n_pri += 1
    return n_all, n_pri


def run_broll_precheck_for_selection(
    candidates: List[Dict[str, Any]],
    indices: List[int],
    *,
    min_per_keyword: int = MIN_BROLL_PER_KEYWORD,
) -> Dict[str, Any]:
    """indices: 1-based 후보 번호."""
    items = load_broll_items()
    titles: List[str] = []
    all_emotions: Set[str] = set()
    all_visual: Set[str] = set()
    all_kw: List[str] = []
    per: List[Dict[str, Any]] = []

    for n in indices:
        idx = n - 1
        if idx < 0 or idx >= len(candidates):
            continue
        c = dict(candidates[idx])
        titles.append(str(c.get("topic") or c.get("title") or f"#{n}")[:120])
        emo, vis, kws = _recommended_keywords_for_candidate(c)
        for e in emo:
            all_emotions.add(e)
        for v in vis:
            all_visual.add(v)
        for k in kws:
            if k.lower() not in [x.lower() for x in all_kw]:
                all_kw.append(k.lower())
        per.append({"select": n, "emotions": emo, "visual_need": vis, "recommended_keywords": kws})

    available: Dict[str, int] = {}
    priority_counts: Dict[str, int] = {}
    for kw in all_kw:
        a, p = _count_keyword(items, kw)
        available[kw] = a
        priority_counts[kw] = p

    missing: List[str] = []
    for kw in all_kw:
        if available.get(kw, 0) < min_per_keyword:
            missing.append(kw)

    enough = len(missing) == 0
    title_join = " / ".join(titles) if titles else ""

    return {
        "select": ",".join(str(n) for n in indices),
        "title": title_join,
        "emotions": sorted(all_emotions),
        "visual_need": sorted(all_visual),
        "recommended_keywords": all_kw,
        "available_counts": available,
        "priority_counts": priority_counts,
        "missing_keywords": missing,
        "enough": enough,
        "min_per_keyword": min_per_keyword,
        "per_selection": per,
    }


def format_precheck_human(payload: Dict[str, Any]) -> str:
    lines = [
        f"후보: {payload.get('select', '')}",
        f"제목 요약: {payload.get('title', '')}",
        f"예상 감정: {', '.join(payload.get('emotions') or [])}",
        f"비주얼 니즈: {', '.join(payload.get('visual_need') or [])}",
        f"추천 키워드: {', '.join(payload.get('recommended_keywords') or [])}",
        "",
        "현재 보유(키워드별, 파일 존재·avoid_hero_only 제외):",
    ]
    ac = payload.get("available_counts") or {}
    for kw in payload.get("recommended_keywords") or []:
        lines.append(f"  - {kw}: {ac.get(kw, 0)}개 (priority: {(payload.get('priority_counts') or {}).get(kw, 0)})")
    miss = payload.get("missing_keywords") or []
    lines.append("")
    if miss:
        lines.append(f"부족 (< {payload.get('min_per_keyword', MIN_BROLL_PER_KEYWORD)}개): {', '.join(miss)}")
        lines.append("충분 여부: 부족")
    else:
        lines.append("부족: 없음")
        lines.append("충분 여부: 충분")
    return "\n".join(lines)
