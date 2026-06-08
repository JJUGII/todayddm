from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from common import clean_text, load_json, save_json

BROLL_CATEGORIES: Tuple[str, ...] = (
    "economy",
    "politics",
    "social",
    "entertainment",
    "sports",
    "ai_tech",
    "food",
    "disaster",
    "generic",
)

# More specific categories first when classifying assets.
ASSET_CATEGORY_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "entertainment": (
        "idol",
        "dance",
        "cosplay",
        "concert",
        "celebrity",
        "kpop",
        "wedding",
        "연예",
        "아이돌",
        "콘서트",
        "댄스",
        "코스프레",
        "웨딩",
        "무대",
        "팬",
    ),
    "sports": (
        "baseball",
        "soccer",
        "basketball",
        "stadium",
        "야구",
        "축구",
        "농구",
        "경기",
        "스포츠",
        "선수",
        "벤치클리어링",
    ),
    "food": (
        "restaurant",
        "cooking",
        "cafe",
        "food",
        "coffee",
        "starbucks",
        "요리",
        "카페",
        "맛집",
        "스타벅스",
        "음식",
        "레스토랑",
    ),
    "ai_tech": (
        "ai",
        "robot",
        "server",
        "coding",
        "monitor",
        "technology",
        "chatgpt",
        "gpt",
        "반도체",
        "chip",
        "semiconductor",
        "코딩",
        "개발",
        "테크",
    ),
    "disaster": (
        "fire",
        "flood",
        "earthquake",
        "accident",
        "disaster",
        "사고",
        "화재",
        "재난",
        "침수",
        "지진",
        "폭발",
    ),
    "economy": (
        "factory",
        "office",
        "company",
        "business",
        "workers",
        "labor",
        "semiconductor",
        "공장",
        "회사",
        "노동",
        "기업",
        "경제",
        "회의",
        "사무실",
        "반도체",
        "주식",
        "금융",
        "은행",
    ),
    "politics": (
        "parliament",
        "government",
        "election",
        "politics",
        "정치",
        "국회",
        "선거",
        "정부",
        "의원",
        "대통령",
    ),
    "social": (
        "crowd",
        "community",
        "protest",
        "strike",
        "union",
        "public",
        "facility",
        "library",
        "park",
        "people",
        "citizen",
        "welfare",
        "education",
        "노조",
        "파업",
        "시위",
        "시민",
        "사회",
        "집회",
        "공공",
        "시설",
        "복지",
        "교육",
        "주민",
        "개선",
    ),
}

TOPIC_CATEGORY_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "economy": (
        "총파업",
        "파업",
        "노조",
        "노동",
        "기업",
        "회사",
        "경제",
        "금융",
        "주식",
        "반도체",
        "삼성",
        "현대",
        "임금",
        "해고",
        "공장",
    ),
    "politics": ("정치", "국회", "대통령", "선거", "정부", "의원", "탄핵", "외교"),
    "social": ("사회", "시민", "논란", "갈등", "인종", "차별", "복지", "교육", "노조", "파업", "시위", "집회", "공공", "시설", "주민", "개선"),
    "entertainment": (
        "영화",
        "드라마",
        "아이돌",
        "연예",
        "칸",
        "콘서트",
        "컴백",
        "신곡",
        "배우",
        "가수",
    ),
    "sports": ("야구", "축구", "농구", "스포츠", "경기", "선수", "벤치클리어링", "올스타"),
    "ai_tech": ("ai", "chatgpt", "gpt", "인공지능", "로봇", "테크", "반도체", "chip", "코딩"),
    "food": ("맛집", "음식", "카페", "스타벅스", "요리", "레스토랑", "먹방", "메뉴"),
    "disaster": ("사고", "화재", "재난", "지진", "침수", "폭발", "붕괴", "참사"),
}

TOPIC_ALLOWED_POOLS: Dict[str, Tuple[str, ...]] = {
    "economy": ("economy", "social", "politics", "generic"),
    "politics": ("politics", "social", "economy", "generic"),
    "social": ("social", "economy", "politics", "generic"),
    "entertainment": ("entertainment", "generic"),
    "sports": ("sports", "generic"),
    "ai_tech": ("ai_tech", "economy", "generic"),
    "food": ("food", "generic"),
    "disaster": ("disaster", "social", "generic"),
    "generic": ("generic",),
}

MIN_CATEGORY_CANDIDATES = 3
CATEGORY_PRIMARY_MATCH_SCORE = int(os.getenv("BROLL_CATEGORY_PRIMARY_SCORE", "150"))
CATEGORY_ALLOWED_MATCH_SCORE = int(os.getenv("BROLL_CATEGORY_ALLOWED_SCORE", "40"))
CATEGORY_GENERIC_MATCH_SCORE = int(os.getenv("BROLL_CATEGORY_GENERIC_SCORE", "4"))
CATEGORY_GENERIC_PENALTY_SCORE = int(os.getenv("BROLL_CATEGORY_GENERIC_PENALTY", "-40"))


def default_master_index_path() -> Path:
    stock = Path(os.getenv("LOCAL_STOCK_DIR", "todayddm_stock").strip().strip('"').strip("'"))
    return Path(
        os.getenv("LOCAL_BROLL_INDEX_PATH", str(stock / "broll_index.json"))
        .strip()
        .strip('"')
        .strip("'")
    )


def category_index_dir(master_path: Optional[Path] = None) -> Path:
    return (master_path or default_master_index_path()).parent / "broll_index"


def _asset_text_blob(item: Dict[str, Any]) -> str:
    path = str(item.get("local_path") or item.get("path") or "")
    parts = [
        path,
        Path(path).stem,
        str(item.get("title") or ""),
        str(item.get("query") or ""),
        str(item.get("broll_category") or ""),
        str(item.get("source") or ""),
    ]
    for key in (
        "visual_tags",
        "emotion_tags",
        "motion_tags",
        "broll_visual_tags",
        "broll_emotion_tags",
        "broll_motion_tags",
        "broll_words",
        "tags",
    ):
        val = item.get(key)
        if isinstance(val, list):
            parts.extend(str(x) for x in val)
    bvc = item.get("broll_visual_content")
    if isinstance(bvc, dict):
        for key in ("visual_tags", "recommended_use", "scene_type"):
            val = bvc.get(key)
            if isinstance(val, list):
                parts.extend(str(x) for x in val)
            elif val:
                parts.append(str(val))
    return clean_text(" ".join(parts)).lower()


def classify_asset_category(item: Dict[str, Any]) -> str:
    cached = str(item.get("asset_category") or "").strip().lower()
    if cached in BROLL_CATEGORIES:
        return cached
    blob = _asset_text_blob(item)
    if not blob:
        return "generic"
    best_cat = "generic"
    best_score = 0
    for cat, keywords in ASSET_CATEGORY_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in blob)
        if score > best_score:
            best_score = score
            best_cat = cat
    return best_cat


def resolve_topic_categories(topic: str, script_text: str = "") -> Tuple[str, List[str]]:
    blob = clean_text(f"{topic} {script_text}").lower()
    if not blob:
        return "generic", []
    scores: Dict[str, int] = {}
    for cat, keywords in TOPIC_CATEGORY_KEYWORDS.items():
        sc = sum(1 for kw in keywords if kw in blob)
        if sc:
            scores[cat] = sc
    if not scores:
        return "generic", []
    ordered = sorted(scores.items(), key=lambda x: (-x[1], x[0]))
    primary = ordered[0][0]
    secondary = [cat for cat, _ in ordered[1:3] if cat != primary]
    return primary, secondary


def allowed_categories_for_topic(primary: str, secondary: Sequence[str]) -> Set[str]:
    allowed: Set[str] = set()
    for cat in [primary, *secondary]:
        allowed.update(TOPIC_ALLOWED_POOLS.get(cat, ("generic",)))
    if not allowed:
        allowed.add("generic")
    return allowed


def category_pool_for_topic(
    items: Sequence[Dict[str, Any]],
    topic: str,
    script_text: str = "",
    *,
    min_candidates: int = MIN_CATEGORY_CANDIDATES,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    primary, secondary = resolve_topic_categories(topic, script_text)
    allowed = allowed_categories_for_topic(primary, secondary)
    strict_primary_pool: List[Dict[str, Any]] = []
    allowed_non_generic_pool: List[Dict[str, Any]] = []
    generic_pool: List[Dict[str, Any]] = []
    rejected_by_category = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        cat = classify_asset_category(item)
        enriched = dict(item)
        enriched["asset_category"] = cat
        if cat == primary:
            strict_primary_pool.append(enriched)
        if cat in allowed and cat != "generic":
            allowed_non_generic_pool.append(enriched)
        elif cat == "generic":
            generic_pool.append(enriched)
        else:
            rejected_by_category += 1

    used_generic_fallback = False
    pool_tier = "strict_primary"
    if len(strict_primary_pool) >= min_candidates:
        pool = list(strict_primary_pool)
    elif len(allowed_non_generic_pool) >= min_candidates:
        pool = list(allowed_non_generic_pool)
        pool_tier = "allowed_non_generic"
    else:
        seen_paths = {
            str(x.get("local_path") or x.get("path") or "")
            for x in strict_primary_pool + allowed_non_generic_pool
        }
        pool = list(strict_primary_pool)
        for item in allowed_non_generic_pool:
            p = str(item.get("local_path") or item.get("path") or "")
            if p and p not in seen_paths:
                pool.append(item)
                seen_paths.add(p)
        for g in generic_pool:
            p = str(g.get("local_path") or g.get("path") or "")
            if p and p not in seen_paths:
                pool.append(g)
                seen_paths.add(p)
        used_generic_fallback = bool(generic_pool)
        pool_tier = "generic_fallback"

    meta = {
        "topic_primary_category": primary,
        "topic_secondary_categories": list(secondary),
        "allowed_categories": sorted(allowed),
        "pool_size_before": len(items),
        "pool_size_after": len(pool),
        "primary_pool_size": len(strict_primary_pool),
        "allowed_non_generic_pool_size": len(allowed_non_generic_pool),
        "generic_pool_size": len(generic_pool),
        "rejected_by_category_count": rejected_by_category,
        "used_generic_fallback": used_generic_fallback,
        "category_pool_tier": pool_tier,
    }
    return pool, meta


def category_match_score(
    item: Dict[str, Any],
    primary: str,
    allowed: Set[str],
    *,
    pool_meta: Optional[Dict[str, Any]] = None,
) -> int:
    cat = classify_asset_category(item)
    tier = str((pool_meta or {}).get("category_pool_tier") or "")
    if cat == primary:
        return CATEGORY_PRIMARY_MATCH_SCORE
    if cat in allowed:
        return CATEGORY_ALLOWED_MATCH_SCORE
    if cat == "generic":
        if tier in ("strict_primary", "allowed_non_generic"):
            return CATEGORY_GENERIC_PENALTY_SCORE
        return CATEGORY_GENERIC_MATCH_SCORE
    return -500


def enrich_pick_category_fields(
    selected: Dict[str, Any],
    *,
    pool_meta: Dict[str, Any],
) -> Dict[str, Any]:
    primary = str(pool_meta.get("topic_primary_category") or "generic")
    allowed = set(pool_meta.get("allowed_categories") or TOPIC_ALLOWED_POOLS.get(primary, ("generic",)))
    cat = classify_asset_category(selected)
    matched = primary if cat == primary else (cat if cat in allowed else "mismatch")
    out = dict(selected)
    out["asset_category"] = cat
    out["matched_topic_category"] = matched
    out["category_fallback_generic"] = bool(pool_meta.get("used_generic_fallback")) and cat == "generic"
    out["rejected_by_category"] = cat not in allowed and cat != "generic"
    out["category_score"] = category_match_score(selected, primary, allowed, pool_meta=pool_meta)
    out["topic_primary_category"] = primary
    out["topic_secondary_categories"] = list(pool_meta.get("topic_secondary_categories") or [])
    return out


def summarize_broll_category_selection(
    rows: Sequence[Dict[str, Any]],
    topic_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    topic_meta = topic_meta or {}
    primary = str(topic_meta.get("topic_primary_category") or "")
    counts: Counter[str] = Counter()
    mismatch = 0
    generic_picks = 0
    broll_total = 0
    aroll_total = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        path = str(row.get("broll_path") or row.get("selected_path") or row.get("path") or "").strip()
        if not path:
            continue
        is_aroll = bool(row.get("is_aroll")) or str(row.get("source_type") or "") in {"youtube", "scene_clip"}
        if is_aroll:
            aroll_total += 1
            cat = str(row.get("asset_category") or "").strip().lower()
            if cat not in BROLL_CATEGORIES or cat == "generic":
                cat = primary if primary and primary != "generic" else classify_asset_category(row)
            counts[cat] += 1
            if row.get("rejected_by_category") or row.get("matched_topic_category") == "mismatch":
                mismatch += 1
            continue
        broll_total += 1
        cat = str(row.get("asset_category") or classify_asset_category(row) or "unknown")
        counts[cat] += 1
        if row.get("rejected_by_category") or row.get("matched_topic_category") == "mismatch":
            mismatch += 1
        if row.get("category_fallback_generic") or (
            cat == "generic" and bool(topic_meta.get("used_generic_fallback"))
        ):
            generic_picks += 1
    return {
        "topic_primary_category": primary,
        "topic_secondary_categories": list(topic_meta.get("topic_secondary_categories") or []),
        "selected_asset_category_counts": dict(counts),
        "category_mismatch_count": mismatch,
        "generic_fallback_ratio": round(generic_picks / max(1, broll_total), 3) if broll_total else 0.0,
        "broll_generic_fallback_ratio": round(generic_picks / max(1, broll_total), 3) if broll_total else 0.0,
        "aroll_selected_count": aroll_total,
        "broll_selected_count": broll_total,
        "selected_asset_count": aroll_total + broll_total,
    }


def rebuild_broll_category_index(master_path: Optional[Path] = None) -> Dict[str, Any]:
    """Classify all items in master broll_index.json and write per-category index files."""
    master = Path(master_path) if master_path else default_master_index_path()
    payload = load_json(master) or {}
    items = list(payload.get("items") or [])
    if not items:
        raise RuntimeError(f"broll index empty or missing: {master}")

    by_category: Dict[str, List[str]] = {cat: [] for cat in BROLL_CATEGORIES}
    for item in items:
        if not isinstance(item, dict):
            continue
        cat = classify_asset_category(item)
        item["asset_category"] = cat
        p = str(item.get("local_path") or item.get("path") or "").strip()
        if p:
            by_category.setdefault(cat, []).append(p)

    out_dir = category_index_dir(master)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    manifest: Dict[str, Any] = {"updated_at": stamp, "master_index": str(master), "categories": {}}
    for cat in BROLL_CATEGORIES:
        paths = by_category.get(cat, [])
        cat_payload = {"category": cat, "paths": paths, "count": len(paths), "updated_at": stamp}
        save_json(out_dir / f"{cat}.json", cat_payload)
        manifest["categories"][cat] = len(paths)

    save_json(out_dir / "manifest.json", manifest)
    payload["items"] = items
    payload["category_index_dir"] = str(out_dir)
    payload["category_index_updated_at"] = stamp
    save_json(master, payload)
    return {
        "master_index": str(master),
        "category_index_dir": str(out_dir),
        "total_items": len(items),
        "category_counts": manifest["categories"],
    }
