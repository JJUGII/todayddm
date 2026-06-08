from __future__ import annotations

import json
import os
import random
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from broll_category_index import (
    category_match_score,
    category_pool_for_topic,
    classify_asset_category,
    enrich_pick_category_fields,
    summarize_broll_category_selection,
)

EMOTION_HINT_MAP: Dict[str, List[str]] = {
    "shock": ["shock", "reaction", "panic", "fast", "high_motion", "person_likely", "reaction_or_face_adjacent"],
    "money": ["money", "store", "city", "luxury", "business", "phone_sns"],
    "fear": ["fear", "tension", "dark_footage", "fire_smoke", "police"],
    "panic": ["panic", "crowd", "running", "high_motion", "action_cutaway"],
    "news": ["news", "city", "crowd", "phone_sns", "urban"],
    "tech": ["phone_sns", "screen", "ai", "city", "neon"],
    "calm": ["calm", "city", "low_motion", "establishing_shot"],
    "stress": ["tension", "stress", "phone_sns", "dark_footage", "store"],
}

_LAST_PICK_DETAIL: Dict[str, Any] = {}
_DARK_PENALTY_WEIGHTS: Dict[str, float] = {
    "black_screen_risk": 55.0,
    "very_dark": 32.0,
    "dark_footage": 24.0,
    "low_brightness": 16.0,
}
_BRIGHT_BONUS_WEIGHTS: Dict[str, float] = {
    "bright_scene": 10.0,
    "saturated_color": 6.0,
    "outdoor_hint": 6.0,
}

TOPIC_PROFILE_LABOR_ECONOMY_SOCIAL = "labor_economy_social"
TOPIC_PROFILE_ENTERTAINMENT = "entertainment"
TOPIC_PROFILE_GENERAL = "general"

_SEMANTIC_MIN_ALTERNATIVES = 3
_FORBIDDEN_HARD_PENALTY = 220.0
_ALLOWED_TAG_BONUS = 28.0
RECENT_ASSET_HISTORY_N = max(3, int(os.getenv("RECENT_ASSET_HISTORY_N", "15")))
CROSS_RUN_BROLL_HISTORY_N = max(10, int(os.getenv("CROSS_RUN_BROLL_HISTORY_N", "80")))
_CROSS_RUN_BROLL_PENALTY = 55.0
_CONSECUTIVE_DUPLICATE_PENALTY = 500.0
_RECENT_STEM_PENALTY = 120.0
_AROLL_MODE_GENERIC_BROLL_PENALTY = float(os.getenv("AROLL_MODE_GENERIC_BROLL_PENALTY", "120"))


def _path_looks_like_aroll(path: str) -> bool:
    low = (path or "").lower()
    if not low:
        return False
    if "youtube" in low or "scene_clip" in low or "/scenes/" in low:
        return True
    return False

NEWS_GENERIC_SUBSTITUTION_MODE = "news_generic_replacement"

_NEWS_GENERIC_ALLOWED_KEYWORDS: Tuple[str, ...] = (
    "news",
    "phone",
    "comment",
    "crowd",
    "city",
    "office",
    "meeting",
    "article",
    "search",
    "social",
    "reaction",
    "generic",
    "urban",
    "phone_sns",
    "establishing_shot",
    "business",
    "store",
    "screen",
    "뉴스",
    "스마트폰",
    "폰",
    "댓글",
    "군중",
    "도시",
    "회의",
    "기사",
    "검색",
    "사무실",
    "카페",
)

_NEWS_GENERIC_FORBIDDEN_KEYWORDS: Tuple[str, ...] = (
    "cosplay",
    "idol",
    "dance",
    "wedding",
    "model",
    "celebrity",
    "kpop",
    "concert",
    "lookalike",
    "연예",
    "아이돌",
    "댄스",
    "코스프레",
    "웨딩",
    "무대",
    "fan",
    "portrait",
    "face_close",
    "person_likely",
    "reaction_or_face_adjacent",
    "celebrity",
    "entertainment",
)

_LABOR_ECONOMY_TOPIC_MARKERS: Tuple[str, ...] = (
    "노조",
    "파업",
    "총파업",
    "노동",
    "근로",
    "임금",
    "해고",
    "쟁의",
    "노란봉투",
    "strike",
    "union",
    "labor",
    "labour",
    "economy",
    "economic",
    "기업",
    "회사",
    "경제",
    "금리",
    "물가",
    "실업",
    "반도체",
    "semiconductor",
    "삼성",
    "sk하이닉스",
    "현대차",
    "사회",
    "시위",
    "집회",
    "protest",
    "rally",
    "demonstration",
    "workers",
    "worker",
    "layoff",
    "wage",
    "inflation",
    "recession",
    "gdp",
    "earnings",
    "factory shutdown",
    "산업",
    "industry",
    "corporate",
    "company",
)

_ENTERTAINMENT_TOPIC_MARKERS: Tuple[str, ...] = (
    "아이돌",
    "kpop",
    "k-pop",
    "연예",
    "연예인",
    "cosplay",
    "코스프레",
    "결혼",
    "결혼식",
    "wedding",
    "fashion",
    "패션",
    "idol",
    "celebrity",
    "스타벅스",
    "starbucks",
    "에이핑크",
    "apink",
    "딘딘",
    "윤보미",
    "anime",
    "애니",
    "dance cover",
    "댄스",
    "춤",
    "mexico",
    "멕시코",
    "브랜드",
    "광고",
    "cf",
    "뮤직비디오",
    "music video",
    "entertainment",
)

_LABOR_FORBIDDEN_HARD: Tuple[str, ...] = (
    "cosplay",
    "코스프레",
    "dance",
    "dancing",
    "댄스",
    "춤",
    "네모춤",
    "kpop",
    "k-pop",
    "idol",
    "아이돌",
    "wedding",
    "결혼",
    "결혼식",
    "fashion",
    "패션",
    "cute",
    "귀여",
    "model",
    "모델",
    "entertainment",
    "연예",
    "연예인",
    "anime",
    "애니",
    "celebrity",
    "starbucks",
    "스타벅스",
    "mexico",
    "멕시코",
    "에이핑크",
    "apink",
    "윤보미",
    "딘딘",
    "남궁민",
    "김빈우",
    "reaction meme",
    "밈",
    "tiktok dance",
    "tiktok_dance",
    "concert fan",
    "fan cam",
    "fancam",
    "브이로그",
    "vlog",
    "selca",
    "셀카",
    "makeup",
    "메이크업",
)

_LABOR_ALLOWED_PREF: Tuple[str, ...] = (
    "factory",
    "공장",
    "office",
    "회사",
    "meeting",
    "회의",
    "workers",
    "worker",
    "노동자",
    "근로자",
    "protest",
    "시위",
    "집회",
    "crowd",
    "company",
    "기업",
    "semiconductor",
    "반도체",
    "삼성",
    "city",
    "news",
    "document",
    "서류",
    "phone_sns",
    "business",
    "industry",
    "산업",
    "경제",
    "economy",
    "labor",
    "union",
    "노조",
    "파업",
    "strike",
    "serious",
    "briefing",
    "브리핑",
    "현장",
    "field",
)


def detect_topic_visual_profile(topic: str, extra_text: str = "") -> str:
    """주제 텍스트 기반 B-roll semantic profile."""
    blob = f"{topic or ''} {extra_text or ''}".strip().lower()
    if not blob:
        return TOPIC_PROFILE_GENERAL
    ent_hits = sum(1 for m in _ENTERTAINMENT_TOPIC_MARKERS if m in blob)
    labor_hits = sum(1 for m in _LABOR_ECONOMY_TOPIC_MARKERS if m in blob)
    if ent_hits >= 2 and labor_hits == 0:
        return TOPIC_PROFILE_ENTERTAINMENT
    if labor_hits >= 1:
        return TOPIC_PROFILE_LABOR_ECONOMY_SOCIAL
    return TOPIC_PROFILE_GENERAL


def labor_economy_social_profile_active(profile: str) -> bool:
    return str(profile or "") == TOPIC_PROFILE_LABOR_ECONOMY_SOCIAL


def _item_search_blob(item: Dict[str, Any]) -> str:
    parts: List[str] = []
    path = _item_path(item)
    if path:
        parts.append(Path(path).name)
        parts.append(Path(path).stem)
    for key in ("keyword", "query", "title", "source", "description"):
        parts.append(str(item.get(key) or ""))
    parts.extend(sorted(_iter_item_tags(item)))
    return " ".join(parts).lower()


def is_news_generic_forbidden_item(item: Dict[str, Any]) -> bool:
    blob = _item_search_blob(item)
    return any(kw in blob for kw in _NEWS_GENERIC_FORBIDDEN_KEYWORDS)


def news_generic_allowed_score(item: Dict[str, Any]) -> int:
    if is_news_generic_forbidden_item(item):
        return -500
    blob = _item_search_blob(item)
    return sum(2 for kw in _NEWS_GENERIC_ALLOWED_KEYWORDS if kw in blob)


def filter_news_generic_replacement_pool(items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    primary: List[Dict[str, Any]] = []
    neutral: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if is_news_generic_forbidden_item(item):
            continue
        sc = news_generic_allowed_score(item)
        enriched = dict(item)
        enriched["news_generic_score"] = sc
        if sc >= 2:
            primary.append(enriched)
        elif sc >= 0:
            neutral.append(enriched)
    if len(primary) >= 3:
        return primary
    seen = {str(x.get("local_path") or x.get("path") or "") for x in primary}
    pool = list(primary)
    for row in neutral:
        p = str(row.get("local_path") or row.get("path") or "")
        if p and p not in seen:
            pool.append(row)
            seen.add(p)
    if pool:
        return pool
    return [dict(x) for x in items if isinstance(x, dict) and not is_news_generic_forbidden_item(x)]


def _tag_hits(blob: str, markers: Sequence[str]) -> List[str]:
    hits: List[str] = []
    for m in markers:
        token = str(m).strip().lower()
        if token and token in blob:
            hits.append(token)
    return hits


def semantic_tag_hits_for_item(
    item: Dict[str, Any],
    *,
    profile: str,
) -> Dict[str, Any]:
    blob = _item_search_blob(item)
    forbidden_hits = _tag_hits(blob, _LABOR_FORBIDDEN_HARD) if labor_economy_social_profile_active(profile) else []
    allowed_hits = _tag_hits(blob, _LABOR_ALLOWED_PREF) if labor_economy_social_profile_active(profile) else []
    return {
        "forbidden_tag_hits": forbidden_hits,
        "allowed_tag_hits": allowed_hits,
        "forbidden_hard": bool(forbidden_hits) if labor_economy_social_profile_active(profile) else False,
    }


def evaluate_semantic_relevance(
    item: Dict[str, Any],
    scene: Dict[str, Any],
    *,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    topic = str(scene.get("topic") or scene.get("video_topic") or "").strip()
    script = str(scene.get("script_text") or "").strip()
    resolved_profile = profile or detect_topic_visual_profile(topic, script)
    hits = semantic_tag_hits_for_item(item, profile=resolved_profile)
    forbidden = list(hits.get("forbidden_tag_hits") or [])
    allowed = list(hits.get("allowed_tag_hits") or [])
    reject_reason = ""
    level = "high"
    if not labor_economy_social_profile_active(resolved_profile):
        return {
            "topic_visual_profile": resolved_profile,
            "forbidden_tag_hits": forbidden,
            "allowed_tag_hits": allowed,
            "semantic_relevance_level": "high",
            "reject_reason": "",
            "forbidden_hard": False,
            "semantic_penalty": 0.0,
            "semantic_bonus": 0.0,
        }
    if forbidden:
        reject_reason = f"forbidden_semantic_tags:{','.join(forbidden[:6])}"
        level = "rejected"
    elif allowed:
        level = "high" if len(allowed) >= 2 else "medium"
    else:
        level = "medium"
    penalty = _FORBIDDEN_HARD_PENALTY if forbidden else 0.0
    bonus = min(36.0, _ALLOWED_TAG_BONUS * min(3, len(allowed))) if allowed else 0.0
    return {
        "topic_visual_profile": resolved_profile,
        "forbidden_tag_hits": forbidden,
        "allowed_tag_hits": allowed,
        "semantic_relevance_level": level,
        "reject_reason": reject_reason,
        "forbidden_hard": bool(forbidden),
        "semantic_penalty": penalty,
        "semantic_bonus": bonus,
    }


def summarize_broll_semantic_selection(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    seen: Set[str] = set()
    total = 0
    forbidden_count = 0
    mismatch_count = 0
    warnings: List[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        path = str(row.get("selected_path") or row.get("broll_path") or "").strip()
        if not path or path in seen:
            continue
        seen.add(path)
        total += 1
        level = str(row.get("semantic_relevance_level") or "").lower()
        forbidden_hits = row.get("forbidden_tag_hits") if isinstance(row.get("forbidden_tag_hits"), list) else []
        if forbidden_hits or level in {"rejected", "low"}:
            forbidden_count += 1
        if level in {"low", "rejected"} or forbidden_hits:
            mismatch_count += 1
            name = Path(path).name
            tags = ",".join(str(x) for x in forbidden_hits[:4])
            warnings.append(f"{name}: semantic mismatch ({tags or level})")
    ratio = round(forbidden_count / max(1, total), 3)
    return {
        "selected_asset_count": total,
        "forbidden_broll_count": forbidden_count,
        "semantic_mismatch_count": mismatch_count,
        "forbidden_broll_ratio": ratio,
        "semantic_relevance_warnings": warnings[:20],
    }


def _default_index_path() -> Path:
    local_stock_dir = Path(os.getenv("LOCAL_STOCK_DIR", "todayddm_stock").strip().strip('"').strip("'"))
    return Path(
        os.getenv("LOCAL_BROLL_INDEX_PATH", str(local_stock_dir / "broll_index.json"))
        .strip()
        .strip('"')
        .strip("'")
    )


def _to_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def _item_path(item: Dict[str, Any]) -> str:
    return str(item.get("local_path") or item.get("path") or "").strip()


def _iter_item_tags(item: Dict[str, Any]) -> Set[str]:
    tags: Set[str] = set()
    fields = (
        "tags",
        "visual_tags",
        "emotion_tags",
        "motion_tags",
        "broll_visual_tags",
        "broll_emotion_tags",
        "broll_motion_tags",
        "recommended_use",
    )
    for key in fields:
        tags.update(x.lower() for x in _to_list(item.get(key)))
    bvc = item.get("broll_visual_content")
    if isinstance(bvc, dict):
        for key in ("visual_tags", "recommended_use"):
            tags.update(x.lower() for x in _to_list(bvc.get(key)))
        for key in ("scene_type", "motion_level", "brightness_level", "quality_level", "orientation"):
            v = str(bvc.get(key) or "").strip().lower()
            if v:
                tags.add(v)
    for key in ("keyword", "query", "title", "source"):
        text = str(item.get(key) or "").strip().lower()
        if text:
            tags.update(part for part in text.replace(",", " ").split() if part)
    return tags


def broll_brightness_profile(item: Dict[str, Any]) -> Dict[str, Any]:
    """Return dark/bright scoring signals for a B-roll item."""
    tags = set(_iter_item_tags(item))
    bvc = item.get("broll_visual_content") if isinstance(item.get("broll_visual_content"), dict) else {}
    basic = item.get("basic_analysis") if isinstance(item.get("basic_analysis"), dict) else {}
    for raw in (
        item.get("scene_brightness"),
        item.get("broll_brightness"),
        basic.get("brightness"),
        bvc.get("brightness_level"),
    ):
        v = str(raw or "").strip().lower()
        if not v:
            continue
        tags.add(v)
        if v in {"dark", "low", "low_brightness", "dim"}:
            tags.add("low_brightness")
        elif v in {"very_dark", "black"}:
            tags.add("very_dark")
            if v == "black":
                tags.add("black_screen_risk")
        elif v in {"bright", "high", "daylight"}:
            tags.add("bright_scene")

    dark_tags = sorted(t for t in _DARK_PENALTY_WEIGHTS if t in tags)
    bright_tags = sorted(t for t in _BRIGHT_BONUS_WEIGHTS if t in tags)
    dark_penalty = sum(_DARK_PENALTY_WEIGHTS[t] for t in dark_tags)
    if "muted_color" in tags and "dark_footage" in tags:
        dark_tags.append("muted_color")
        dark_penalty += 6.0
    brightness_bonus = min(16.0, sum(_BRIGHT_BONUS_WEIGHTS[t] for t in bright_tags))
    return {
        "dark_tags": dark_tags,
        "bright_tags": bright_tags,
        "dark_penalty": round(min(65.0, dark_penalty), 3),
        "brightness_bonus": round(brightness_bonus, 3),
        "black_screen_risk": "black_screen_risk" in dark_tags,
    }


def _emotion_tags_for_item(item: Dict[str, Any]) -> Set[str]:
    tags = set(x.lower() for x in _to_list(item.get("emotion_tags")))
    tags.update(x.lower() for x in _to_list(item.get("broll_emotion_tags")))
    return tags


def _visual_tags_for_item(item: Dict[str, Any]) -> Set[str]:
    tags = set(x.lower() for x in _to_list(item.get("visual_tags")))
    tags.update(x.lower() for x in _to_list(item.get("broll_visual_tags")))
    bvc = item.get("broll_visual_content")
    if isinstance(bvc, dict):
        tags.update(x.lower() for x in _to_list(bvc.get("visual_tags")))
    return tags


def _motion_tags_for_item(item: Dict[str, Any]) -> Set[str]:
    tags = set(x.lower() for x in _to_list(item.get("motion_tags")))
    tags.update(x.lower() for x in _to_list(item.get("broll_motion_tags")))
    bvc = item.get("broll_visual_content")
    if isinstance(bvc, dict):
        motion_level = str(bvc.get("motion_level") or "").strip().lower()
        if motion_level:
            tags.add(motion_level)
            if motion_level == "high":
                tags.add("high_motion")
            elif motion_level == "low":
                tags.add("low_motion")
    scene_motion = str(item.get("scene_motion") or "").strip().lower()
    if scene_motion:
        tags.add(scene_motion)
    return tags


def _recommended_use_tags(item: Dict[str, Any]) -> Set[str]:
    tags = set(x.lower() for x in _to_list(item.get("recommended_use")))
    bvc = item.get("broll_visual_content")
    if isinstance(bvc, dict):
        tags.update(x.lower() for x in _to_list(bvc.get("recommended_use")))
    return tags


def _quality(item: Dict[str, Any]) -> int:
    try:
        return int(float(item.get("quality_score") or 0))
    except (TypeError, ValueError):
        return 0


def _is_vertical(item: Dict[str, Any]) -> bool:
    orientation = str(item.get("orientation") or "").strip().lower()
    if orientation == "vertical":
        return True
    try:
        w = int(float(item.get("width") or 0))
        h = int(float(item.get("height") or 0))
        if h > 0 and w > 0:
            return h >= w
    except (TypeError, ValueError):
        pass
    bvc = item.get("broll_visual_content")
    if isinstance(bvc, dict):
        return str(bvc.get("orientation") or "").strip().lower() == "vertical"
    return False


def _duration(item: Dict[str, Any]) -> float:
    for key in ("duration", "scene_duration"):
        try:
            value = float(item.get(key) or 0.0)
            if value > 0:
                return value
        except (TypeError, ValueError):
            continue
    return 0.0


def load_broll_items(index_path: Optional[str | Path] = None) -> List[Dict[str, Any]]:
    path = Path(index_path) if index_path else _default_index_path()
    try:
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    raw_items = data.get("items")
    if not isinstance(raw_items, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        p = _item_path(item)
        if not p:
            continue
        if not Path(p).exists():
            continue
        out.append(item)
    return out


def filter_broll_by_tag(tag: str, min_quality: int = 0) -> List[Dict[str, Any]]:
    q = str(tag or "").strip().lower()
    items = load_broll_items()
    if not q:
        return [x for x in items if _quality(x) >= int(min_quality)]
    return [x for x in items if _quality(x) >= int(min_quality) and q in _iter_item_tags(x)]


def filter_broll_by_tags(tags: Iterable[str], match: str = "any", min_quality: int = 0) -> List[Dict[str, Any]]:
    raw = [str(x).strip().lower() for x in (tags or []) if str(x).strip()]
    items = [x for x in load_broll_items() if _quality(x) >= int(min_quality)]
    if not raw:
        return items
    wanted = set(raw)
    mode = str(match or "any").strip().lower()
    out: List[Dict[str, Any]] = []
    for item in items:
        owned = _iter_item_tags(item)
        inter = owned & wanted
        if mode == "all":
            if wanted.issubset(owned):
                out.append(item)
        else:
            if inter:
                out.append(item)
    return out


def filter_broll_by_emotion(emotion: str, min_quality: int = 0) -> List[Dict[str, Any]]:
    em = str(emotion or "").strip().lower()
    if not em:
        return [x for x in load_broll_items() if _quality(x) >= int(min_quality)]
    hints = set([em] + EMOTION_HINT_MAP.get(em, []))
    return filter_broll_by_tags(hints, match="any", min_quality=min_quality)


def pick_random_broll(
    tag: Optional[str] = None,
    emotion: Optional[str] = None,
    keyword: Optional[str] = None,
    min_quality: int = 0,
) -> Optional[Dict[str, Any]]:
    items = [x for x in load_broll_items() if _quality(x) >= int(min_quality)]
    if tag:
        items = [x for x in items if str(tag).strip().lower() in _iter_item_tags(x)]
    if emotion:
        hints = set([str(emotion).strip().lower()] + EMOTION_HINT_MAP.get(str(emotion).strip().lower(), []))
        items = [x for x in items if _iter_item_tags(x) & hints]
    if keyword:
        q = str(keyword).strip().lower()
        items = [x for x in items if q in str(x.get("query") or "").lower() or q in str(x.get("title") or "").lower()]
    if not items:
        return None
    chosen = random.choice(items)
    _LAST_PICK_DETAIL.clear()
    _LAST_PICK_DETAIL.update({"score": None, "matched": [], "type": "random_pick"})
    return chosen


def asset_path_key(item_or_path: Any) -> str:
    if isinstance(item_or_path, dict):
        return str(item_or_path.get("local_path") or item_or_path.get("path") or "").strip()
    return str(item_or_path or "").strip()


def asset_source_id_key(item: Dict[str, Any]) -> str:
    for key in ("video_id", "source_id", "id"):
        val = str(item.get(key) or "").strip()
        if val:
            return val
    url = str(item.get("url") or "").strip()
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})", url)
    if m:
        return m.group(1)
    return asset_path_key(item)


def asset_stem_key(item_or_path: Any) -> str:
    path = asset_path_key(item_or_path)
    if not path:
        return ""
    stem = Path(path).stem.lower()
    m = re.match(r"^(pexels_\d+|youtube_[a-z0-9_-]+|scene_[a-z0-9_-]+)", stem)
    if m:
        return m.group(1)
    parts = [p for p in re.split(r"[_\-.]+", stem) if p and not p.isdigit()]
    if len(parts) >= 2:
        return "_".join(parts[:2])[:48]
    return stem[:48]


def is_consecutive_asset_duplicate(
    item: Dict[str, Any],
    *,
    prev_path: Optional[str],
    prev_source_id: Optional[str] = None,
) -> bool:
    path = asset_path_key(item)
    if prev_path and path and path == prev_path:
        return True
    sid = asset_source_id_key(item)
    if prev_source_id and sid and sid == prev_source_id:
        return True
    return False


def diversity_penalty_for_item(
    item: Dict[str, Any],
    *,
    prev_path: Optional[str] = None,
    prev_source_id: Optional[str] = None,
    recent_paths: Optional[Sequence[str]] = None,
    recent_stems: Optional[Sequence[str]] = None,
    cross_run_paths: Optional[Sequence[str]] = None,
    is_aroll: bool = False,
) -> Tuple[float, List[str]]:
    penalty = 0.0
    notes: List[str] = []
    path = asset_path_key(item)
    stem = asset_stem_key(item)
    sid = asset_source_id_key(item)
    aroll_item = is_aroll or _path_looks_like_aroll(path)
    if is_consecutive_asset_duplicate(item, prev_path=prev_path, prev_source_id=prev_source_id):
        if aroll_item and prev_path and path and path != prev_path:
            pass
        else:
            penalty += _CONSECUTIVE_DUPLICATE_PENALTY
            notes.append("consecutive_duplicate")
    recent_p = [str(x) for x in (recent_paths or []) if str(x).strip()]
    if path and path in recent_p:
        repeat_pen = 45.0 + 12.0 * recent_p.count(path)
        if aroll_item:
            repeat_pen *= 0.25
        penalty += repeat_pen
        notes.append("recent_path_repeat")
    cross_p = [str(x) for x in (cross_run_paths or []) if str(x).strip()]
    if path and path in cross_p and path not in recent_p:
        cross_pen = _CROSS_RUN_BROLL_PENALTY + 8.0 * cross_p.count(path)
        if aroll_item:
            cross_pen *= 0.2
        penalty += cross_pen
        notes.append("cross_run_path_repeat")
    recent_s = [str(x) for x in (recent_stems or []) if str(x).strip()]
    if stem and stem in recent_s:
        stem_pen = _RECENT_STEM_PENALTY * (0.2 if aroll_item else 1.0)
        penalty += stem_pen
        notes.append(f"recent_stem={stem}")
    elif stem and any(stem.startswith(s[:12]) or s.startswith(stem[:12]) for s in recent_s if len(s) >= 4):
        stem_pen = _RECENT_STEM_PENALTY * (0.12 if aroll_item else 0.55)
        penalty += stem_pen
        notes.append(f"near_stem={stem}")
    if sid and prev_source_id and sid == prev_source_id:
        pen = _CONSECUTIVE_DUPLICATE_PENALTY * (0.35 if aroll_item else 1.0)
        penalty += pen
        notes.append("consecutive_source_id")
    return penalty, notes


def analyze_asset_sequence_diversity(rows: Sequence[Any]) -> Dict[str, Any]:
    """Ordered selection rows/paths → repeat metrics for quality_report."""
    paths: List[str] = []
    row_dicts: List[Dict[str, Any]] = []
    for row in rows:
        if isinstance(row, str):
            p = row.strip()
            if p:
                paths.append(p)
                row_dicts.append({"path": p})
        elif isinstance(row, dict):
            p = str(row.get("selected_path") or row.get("broll_path") or row.get("path") or "").strip()
            if p:
                paths.append(p)
                row_dicts.append(row)
        else:
            p = ""

    repeated_paths: List[str] = []
    near_duplicate_paths: List[str] = []
    recent_stems: List[str] = []
    recent_source_ids: List[str] = []
    source_ids: List[str] = []
    for i, path in enumerate(paths):
        if i > 0 and path == paths[i - 1]:
            repeated_paths.append(path)
        row = row_dicts[i] if i < len(row_dicts) and isinstance(row_dicts[i], dict) else {}
        sid = asset_source_id_key(row if row else {"path": path})
        stem = asset_stem_key(path)
        if sid:
            source_ids.append(sid)
        window = recent_stems[-RECENT_ASSET_HISTORY_N:]
        sid_window = recent_source_ids[-RECENT_ASSET_HISTORY_N:]
        if sid and sid in sid_window:
            near_duplicate_paths.append(path)
        elif stem and stem in window:
            near_duplicate_paths.append(path)
        elif stem and any(
            stem.startswith(s[:12]) or s.startswith(stem[:12]) for s in window if len(s) >= 4
        ):
            near_duplicate_paths.append(path)
        if stem:
            recent_stems.append(stem)
        if sid:
            recent_source_ids.append(sid)

    source_counts = Counter(source_ids)
    dominant_sources = [
        {"source_id": sid, "count": count}
        for sid, count in source_counts.most_common()
        if count >= 3
    ]
    source_repeat_count = sum(max(0, count - 2) for count in source_counts.values())

    return {
        "repeated_asset_count": len(repeated_paths),
        "repeated_asset_paths": repeated_paths[:20],
        "near_duplicate_asset_count": len(near_duplicate_paths),
        "near_duplicate_asset_paths": near_duplicate_paths[:20],
        "source_repeat_count": source_repeat_count,
        "dominant_source_ids": dominant_sources[:10],
        "selected_path_count": len(paths),
    }


def _score_scene_item(
    item: Dict[str, Any],
    scene: Dict[str, Any],
    used_paths: Set[str],
    *,
    prev_path: Optional[str] = None,
    prev_source_id: Optional[str] = None,
    recent_paths: Optional[Sequence[str]] = None,
    recent_stems: Optional[Sequence[str]] = None,
    cross_run_paths: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    score = 0.0
    matched: List[str] = []

    emotion = str(scene.get("emotion") or "").strip().lower()
    if emotion:
        emotion_hints = set([emotion] + EMOTION_HINT_MAP.get(emotion, []))
        hit = _emotion_tags_for_item(item) & emotion_hints
        if hit:
            score += 40.0
            matched.append(f"emotion:{','.join(sorted(hit))}")

    scene_visual_tags = set(str(x).strip().lower() for x in (scene.get("visual_tags") or []) if str(x).strip())
    if scene_visual_tags:
        hit = _visual_tags_for_item(item) & scene_visual_tags
        if hit:
            score += 25.0 + 3.0 * min(3, len(hit))
            matched.append(f"visual:{','.join(sorted(hit))}")

    keywords = set(str(x).strip().lower() for x in (scene.get("keywords") or []) if str(x).strip())
    query_text = " ".join(
        [
            str(item.get("keyword") or ""),
            str(item.get("query") or ""),
            str(item.get("title") or ""),
            Path(_item_path(item)).stem,
        ]
    ).lower()
    keyword_hits = [kw for kw in keywords if kw in query_text]
    if keyword_hits:
        score += 20.0 + 2.0 * min(3, len(keyword_hits))
        matched.append(f"keyword:{','.join(sorted(keyword_hits))}")

    motion_hints = set(str(x).strip().lower() for x in (scene.get("motion_tags") or []) if str(x).strip())
    motion_hints.update(scene_visual_tags & {"fast_motion", "slow_motion", "high_motion", "low_motion"})
    if emotion in {"shock", "panic", "fear"}:
        motion_hints.update({"fast", "high_motion", "running"})
    elif emotion in {"calm"}:
        motion_hints.update({"slow", "low_motion"})
    item_motion = _motion_tags_for_item(item)
    motion_hit = item_motion & motion_hints
    if motion_hit:
        score += 15.0
        matched.append(f"motion:{','.join(sorted(motion_hit))}")

    rec_use = _recommended_use_tags(item)
    if "shorts_primary" in rec_use:
        score += 10.0
        matched.append("recommended_use:shorts_primary")

    if _is_vertical(item):
        score += 15.0
        matched.append("orientation:vertical")

    p = _item_path(item)
    if p in used_paths:
        score -= 32.0
        matched.append("reuse_penalty")

    scene_duration = 0.0
    try:
        scene_duration = float(scene.get("duration") or 0.0)
    except (TypeError, ValueError):
        scene_duration = 0.0
    clip_duration = _duration(item)
    if scene_duration > 0 and clip_duration > 0:
        ratio = clip_duration / max(0.1, scene_duration)
        if ratio > 3.0:
            score -= 8.0
            matched.append("duration:too_long")
        elif ratio < 0.55:
            score -= 12.0
            matched.append("duration:too_short")
        elif 0.8 <= ratio <= 1.8:
            score += 6.0
            matched.append("duration:fit")

    brightness_profile = broll_brightness_profile(item)
    dark_penalty = float(brightness_profile.get("dark_penalty") or 0.0)
    brightness_bonus = float(brightness_profile.get("brightness_bonus") or 0.0)
    if dark_penalty:
        score -= dark_penalty
        matched.append(f"dark_penalty=-{dark_penalty:g}")
    if brightness_bonus:
        score += brightness_bonus
        matched.append(f"brightness_bonus=+{brightness_bonus:g}")

    semantic = evaluate_semantic_relevance(item, scene)
    sem_penalty = float(semantic.get("semantic_penalty") or 0.0)
    sem_bonus = float(semantic.get("semantic_bonus") or 0.0)
    if sem_penalty:
        score -= sem_penalty
        matched.append(f"semantic_penalty=-{sem_penalty:g}")
    if sem_bonus:
        score += sem_bonus
        matched.append(f"semantic_bonus=+{sem_bonus:g}")
    if semantic.get("allowed_tag_hits"):
        matched.append(f"allowed:{','.join(semantic['allowed_tag_hits'][:4])}")
    if semantic.get("forbidden_tag_hits"):
        matched.append(f"forbidden:{','.join(semantic['forbidden_tag_hits'][:4])}")

    div_penalty, div_notes = diversity_penalty_for_item(
        item,
        prev_path=prev_path,
        prev_source_id=prev_source_id,
        recent_paths=recent_paths,
        recent_stems=recent_stems,
        cross_run_paths=cross_run_paths,
    )
    if div_penalty:
        score -= div_penalty
        matched.extend(div_notes)

    score += random.uniform(0.0, 1.25)
    return {
        "score": round(score, 3),
        "matched": matched,
        "dark_penalty": round(dark_penalty, 3),
        "brightness_bonus": round(brightness_bonus, 3),
        "brightness_profile": brightness_profile,
        "semantic": semantic,
    }


def pick_broll_for_scene(
    scene: Dict[str, Any],
    used_paths: Optional[Iterable[str]] = None,
    *,
    recent_paths: Optional[Sequence[str]] = None,
    cross_run_paths: Optional[Sequence[str]] = None,
    prev_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    used = set(str(x) for x in (used_paths or []))
    cross_run_p = [str(x) for x in (cross_run_paths or []) if str(x).strip()][-CROSS_RUN_BROLL_HISTORY_N:]
    recent_p = [str(x) for x in (recent_paths or []) if str(x).strip()][-RECENT_ASSET_HISTORY_N:]
    recent_s = [asset_stem_key(p) for p in recent_p if asset_stem_key(p)]
    prev_source_id = None
    if prev_path:
        prev_source_id = asset_source_id_key({"path": prev_path})
    items = load_broll_items()
    if not items:
        return None

    topic = str(scene.get("topic") or scene.get("video_topic") or "")
    script_text = str(scene.get("script_text") or "")
    aroll_pool_count = int(scene.get("aroll_pool_count") or 0)
    min_aroll_needed = int(scene.get("min_aroll_scenes_for_aroll_only") or 3)
    enough_aroll = bool(scene.get("enough_aroll")) or aroll_pool_count >= min_aroll_needed
    sub_mode = str(scene.get("visual_substitution_mode") or "").strip()
    if sub_mode == NEWS_GENERIC_SUBSTITUTION_MODE:
        ng_pool = filter_news_generic_replacement_pool(items)
        if ng_pool:
            items = ng_pool
        pool_meta = {
            "topic_primary_category": "generic",
            "topic_secondary_categories": [],
            "allowed_categories": ["generic"],
            "used_generic_fallback": True,
            "visual_substitution_mode": sub_mode,
        }
        allowed_cats = {"generic"}
        topic_primary = "generic"
    else:
        category_pool, pool_meta = category_pool_for_topic(items, topic, script_text)
        if category_pool:
            items = category_pool
        allowed_cats = set(pool_meta.get("allowed_categories") or [])
        topic_primary = str(pool_meta.get("topic_primary_category") or "generic")
        if enough_aroll and pool_meta.get("category_pool_tier") == "generic_fallback":
            non_generic = [x for x in items if classify_asset_category(x) != "generic"]
            if len(non_generic) >= _SEMANTIC_MIN_ALTERNATIVES:
                items = non_generic
                pool_meta = dict(pool_meta)
                pool_meta["aroll_mode_generic_blocked"] = True

    min_q = 0
    try:
        min_q = int(float(scene.get("min_quality") or 0))
    except (TypeError, ValueError):
        min_q = 0
    candidates = [x for x in items if _quality(x) >= min_q]
    if not candidates:
        candidates = items
    non_black_risk = [x for x in candidates if not bool(broll_brightness_profile(x).get("black_screen_risk"))]
    reject_reason = ""
    if len(non_black_risk) >= _SEMANTIC_MIN_ALTERNATIVES:
        candidates = non_black_risk
        reject_reason = "black_screen_risk_excluded_alternatives_available"

    scored: List[tuple[float, Dict[str, Any], Dict[str, Any]]] = []
    for it in candidates:
        detail = _score_scene_item(
            it,
            scene,
            used,
            prev_path=prev_path,
            prev_source_id=prev_source_id,
            recent_paths=recent_p,
            recent_stems=recent_s,
            cross_run_paths=cross_run_p,
        )
        detail["score"] = float(detail["score"]) + category_match_score(
            it, topic_primary, allowed_cats, pool_meta=pool_meta
        )
        if enough_aroll:
            cat = classify_asset_category(it)
            if cat == "generic":
                detail["score"] = float(detail["score"]) - _AROLL_MODE_GENERIC_BROLL_PENALTY
            elif cat not in allowed_cats and cat != topic_primary:
                detail["score"] = float(detail["score"]) - (_AROLL_MODE_GENERIC_BROLL_PENALTY * 0.5)
        if sub_mode == NEWS_GENERIC_SUBSTITUTION_MODE:
            detail["score"] = float(detail["score"]) + float(news_generic_allowed_score(it))
            if is_news_generic_forbidden_item(it):
                detail["score"] = float(detail["score"]) - 800.0
        scored.append((float(detail["score"]), it, detail))
    scored.sort(key=lambda x: x[0], reverse=True)

    if not scored:
        return None

    topic_profile = detect_topic_visual_profile(
        str(scene.get("topic") or scene.get("video_topic") or ""),
        str(scene.get("script_text") or ""),
    )
    semantic_ok: List[tuple[float, Dict[str, Any], Dict[str, Any]]] = []
    for row in scored:
        sem = row[2].get("semantic") if isinstance(row[2].get("semantic"), dict) else {}
        if sub_mode == NEWS_GENERIC_SUBSTITUTION_MODE and is_news_generic_forbidden_item(row[1]):
            continue
        if not sem.get("forbidden_hard"):
            semantic_ok.append(row)

    pick_pool = semantic_ok if len(semantic_ok) >= _SEMANTIC_MIN_ALTERNATIVES else scored
    selected_reason = "highest_scene_score_after_dark_brightness_semantic_adjustment"
    if labor_economy_social_profile_active(topic_profile) and len(semantic_ok) < _SEMANTIC_MIN_ALTERNATIVES:
        selected_reason = "fallback_forbidden_low_confidence"
        if reject_reason:
            reject_reason = f"{reject_reason};semantic_alternatives_insufficient"
        else:
            reject_reason = "semantic_alternatives_insufficient"

    def _pick_from_pool(pool: List[tuple[float, Dict[str, Any], Dict[str, Any]]]) -> tuple[float, Dict[str, Any], Dict[str, Any]]:
        for row in pool:
            if not is_consecutive_asset_duplicate(row[1], prev_path=prev_path, prev_source_id=prev_source_id):
                return row
        return pool[0]

    best_score, best_item, detail = _pick_from_pool(pick_pool)
    semantic = dict(detail.get("semantic") or {})
    matched = list(detail.get("matched") or [])
    selected = enrich_pick_category_fields(dict(best_item), pool_meta=pool_meta)
    selected["scene_pick_score"] = best_score
    selected["scene_pick_matched"] = matched
    selected["scene_pick_dark_penalty"] = float(detail.get("dark_penalty") or 0.0)
    selected["scene_pick_brightness_bonus"] = float(detail.get("brightness_bonus") or 0.0)
    selected["scene_pick_brightness_profile"] = dict(detail.get("brightness_profile") or {})
    selected["scene_pick_topic_visual_profile"] = str(semantic.get("topic_visual_profile") or topic_profile)
    selected["scene_pick_forbidden_tag_hits"] = list(semantic.get("forbidden_tag_hits") or [])
    selected["scene_pick_allowed_tag_hits"] = list(semantic.get("allowed_tag_hits") or [])
    level = str(semantic.get("semantic_relevance_level") or "high")
    if selected_reason == "fallback_forbidden_low_confidence" and selected["scene_pick_forbidden_tag_hits"]:
        level = "low"
    selected["scene_pick_semantic_relevance_level"] = level
    selected["scene_pick_reject_reason"] = str(semantic.get("reject_reason") or "")
    selected["scene_pick_selected_reason"] = selected_reason
    if reject_reason:
        selected["scene_pick_filter_reject_reason"] = reject_reason
    _LAST_PICK_DETAIL.clear()
    _LAST_PICK_DETAIL.update(
        {
            "score": best_score,
            "matched": matched,
            "dark_penalty": selected["scene_pick_dark_penalty"],
            "brightness_bonus": selected["scene_pick_brightness_bonus"],
            "brightness_profile": selected["scene_pick_brightness_profile"],
            "selected_reason": selected["scene_pick_selected_reason"],
            "reject_reason": selected.get("scene_pick_reject_reason") or selected.get("scene_pick_filter_reject_reason", ""),
            "topic_visual_profile": selected["scene_pick_topic_visual_profile"],
            "forbidden_tag_hits": selected["scene_pick_forbidden_tag_hits"],
            "allowed_tag_hits": selected["scene_pick_allowed_tag_hits"],
            "semantic_relevance_level": selected["scene_pick_semantic_relevance_level"],
            "emotion_tags": sorted(_emotion_tags_for_item(selected)),
            "visual_tags": sorted(_visual_tags_for_item(selected)),
            "motion_tags": sorted(_motion_tags_for_item(selected)),
            "recommended_use": sorted(_recommended_use_tags(selected)),
            "asset_category": selected.get("asset_category", ""),
            "matched_topic_category": selected.get("matched_topic_category", ""),
            "category_fallback_generic": bool(selected.get("category_fallback_generic")),
            "category_score": selected.get("category_score"),
        }
    )
    return selected


def summarize_broll_category_selection_from_index(
    rows: Sequence[Dict[str, Any]],
    topic_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return summarize_broll_category_selection(rows, topic_meta)


def get_last_pick_detail() -> Dict[str, Any]:
    return dict(_LAST_PICK_DETAIL)


def summarize_broll_items(index_path: Optional[str | Path] = None) -> Dict[str, Any]:
    items = load_broll_items(index_path=index_path)
    emotion_counter: Counter[str] = Counter()
    visual_counter: Counter[str] = Counter()
    motion_counter: Counter[str] = Counter()
    rec_counter: Counter[str] = Counter()
    vertical_count = 0
    shorts_primary_count = 0

    for item in items:
        for t in _emotion_tags_for_item(item):
            emotion_counter[t] += 1
        for t in _visual_tags_for_item(item):
            visual_counter[t] += 1
        for t in _motion_tags_for_item(item):
            motion_counter[t] += 1
        rec = _recommended_use_tags(item)
        for t in rec:
            rec_counter[t] += 1
        if _is_vertical(item):
            vertical_count += 1
        if "shorts_primary" in rec:
            shorts_primary_count += 1

    return {
        "count": len(items),
        "vertical_count": vertical_count,
        "shorts_primary_count": shorts_primary_count,
        "emotion_tags_count": dict(emotion_counter.most_common()),
        "visual_tags_count": dict(visual_counter.most_common()),
        "motion_tags_count": dict(motion_counter.most_common()),
        "recommended_use_count": dict(rec_counter.most_common()),
    }
