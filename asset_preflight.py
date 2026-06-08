# -*- coding: utf-8 -*-
"""후보 소스 preflight (todayddm_trend_factory에서 분리, lazy import로 순환 방지)."""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple, cast

import requests

from common import clean_text, load_json


def _env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "y", "on"}


PEXELS_API_KEY = os.getenv("PEXELS_API_KEY", "").strip()
ENABLE_PEXELS_FALLBACK = _env_bool("ENABLE_PEXELS_FALLBACK", "true")
ENABLE_PEXELS_PHOTO_FALLBACK = _env_bool("ENABLE_PEXELS_PHOTO_FALLBACK", "true")
LOCAL_STOCK_DIR = Path(os.getenv("LOCAL_STOCK_DIR", "todayddm_stock").strip().strip('"').strip("'"))
LOCAL_BROLL_INDEX_PATH = Path(
    os.getenv("LOCAL_BROLL_INDEX_PATH", str(LOCAL_STOCK_DIR / "broll_index.json")).strip().strip('"').strip("'")
)


def _tf() -> Any:
    """스크립트 직접 실행(__main__)과 import 모두 지원."""
    m = sys.modules.get("todayddm_trend_factory")
    if m is not None:
        return m
    main = sys.modules.get("__main__")
    if main is not None and getattr(main, "normalize_topic_candidate", None):
        return main
    import todayddm_trend_factory as m  # noqa: WPS433

    return m


def _as_str_list(value: Any, limit: int = 12) -> List[str]:
    if not isinstance(value, list):
        return []
    out: List[str] = []
    for x in value[:limit]:
        s = clean_text(str(x))
        if s:
            out.append(s)
    return out


def _preflight_level_from_score(score: int) -> str:
    if score >= 75:
        return "good"
    if score >= 50:
        return "usable"
    if score >= 40:
        return "weak"
    return "poor"


def _empty_preflight_shell() -> Dict[str, Any]:
    return {
        "youtube_candidates_count": 0,
        "pexels_video_count": 0,
        "pexels_photo_count": 0,
        "local_broll_count": 0,
        "web_image_count": 0,
        "sample_candidates": {
            "youtube": [],
            "pexels_videos": [],
            "pexels_photos": [],
            "local_broll": [],
            "web_images": [],
        },
        "warnings": [],
    }


def _pexels_api_count_videos(queries: List[str], max_queries: int = 4, per_page: int = 8) -> Tuple[int, List[Dict[str, Any]]]:
    if not PEXELS_API_KEY or not ENABLE_PEXELS_FALLBACK:
        return 0, []
    headers = {"Authorization": PEXELS_API_KEY}
    seen: set[str] = set()
    samples: List[Dict[str, Any]] = []
    for q in queries[:max_queries]:
        try:
            r = requests.get(
                "https://api.pexels.com/videos/search",
                headers=headers,
                params={"query": q, "orientation": "portrait", "per_page": per_page},
                timeout=18,
            )
            r.raise_for_status()
            for v in r.json().get("videos", []) or []:
                vid = str(v.get("id", ""))
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                if len(samples) < 5:
                    samples.append({"id": vid, "query": q, "url": v.get("url", "")})
        except Exception as exc:
            print(f"⚠️ [preflight] Pexels video 검색 실패: {q} / {exc}")
    return len(seen), samples


def _pexels_api_count_photos(queries: List[str], max_queries: int = 4, per_page: int = 8) -> Tuple[int, List[Dict[str, Any]]]:
    if not PEXELS_API_KEY or not ENABLE_PEXELS_PHOTO_FALLBACK:
        return 0, []
    headers = {"Authorization": PEXELS_API_KEY}
    seen: set[str] = set()
    samples: List[Dict[str, Any]] = []
    for q in queries[:max_queries]:
        try:
            r = requests.get(
                "https://api.pexels.com/v1/search",
                headers=headers,
                params={"query": q, "orientation": "portrait", "per_page": per_page},
                timeout=18,
            )
            r.raise_for_status()
            for p in r.json().get("photos", []) or []:
                pid = str(p.get("id", ""))
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                if len(samples) < 5:
                    samples.append({"id": pid, "query": q, "url": p.get("url", "")})
        except Exception as exc:
            print(f"⚠️ [preflight] Pexels photo 검색 실패: {q} / {exc}")
    return len(seen), samples


def _youtube_preflight_candidates(queries: List[str], max_queries: int = 3, per_query: int = 4) -> Tuple[int, List[Dict[str, Any]]]:
    tf = _tf()
    seen_url: set[str] = set()
    samples: List[Dict[str, Any]] = []
    for q in queries[:max_queries]:
        try:
            items = cast(List[Dict[str, Any]], tf._yt_dlp_search_candidates(q, limit=per_query))
        except Exception as exc:
            print(f"⚠️ [preflight] YouTube 후보 검색 실패: {q} / {exc}")
            items = []
        for it in items:
            u = str(it.get("url", "")).strip()
            if u and u not in seen_url:
                seen_url.add(u)
                if len(samples) < 5:
                    samples.append({"url": u, "title": it.get("title", ""), "query": q})
    return len(seen_url), samples


def _web_image_preflight_count(queries: List[str], max_queries: int = 2, per_q: int = 6) -> Tuple[int, List[Dict[str, Any]]]:
    tf = _tf()
    total = 0
    samples: List[Dict[str, Any]] = []
    for q in queries[:max_queries]:
        try:
            imgs = tf.ddg_image_candidates(q, max_results=per_q)
        except Exception as exc:
            print(f"⚠️ [preflight] 웹 이미지 검색 실패: {q} / {exc}")
            imgs = []
        total += len(imgs)
        for im in imgs[:2]:
            if len(samples) < 5:
                samples.append({"query": q, "image": im.get("image"), "url": im.get("url")})
    return total, samples


def _local_broll_preflight_count(topic: Dict[str, Any]) -> Tuple[int, List[Dict[str, Any]]]:
    tf = _tf()
    idx = load_json(LOCAL_BROLL_INDEX_PATH) or {}
    items = idx.get("items") if isinstance(idx.get("items"), list) else []
    blob = " ".join([
        clean_text(str(topic.get("topic", ""))),
        " ".join(_as_str_list(topic.get("visual_search_queries"), 20)),
        " ".join(_as_str_list(topic.get("real_scene_search_queries"), 10)),
    ]).lower()
    tokens = [x for x in tf._meaningful_tokens(blob) if len(x) >= 2]
    if not tokens:
        return 0, []
    matched: List[Dict[str, Any]] = []
    for it in items:
        bvc = it.get("broll_visual_content") if isinstance(it.get("broll_visual_content"), dict) else {}
        vt_extra = " ".join(
            _as_str_list(bvc.get("visual_tags"), 20)
            + _as_str_list(it.get("visual_tags"), 20)
            + _as_str_list(it.get("broll_visual_tags"), 20)
        )
        em_extra = " ".join(
            _as_str_list(it.get("emotion_tags"), 20)
            + _as_str_list(it.get("broll_emotion_tags"), 20)
        )
        mo_extra = " ".join(
            _as_str_list(it.get("motion_tags"), 20)
            + _as_str_list(it.get("broll_motion_tags"), 20)
        )
        ru_extra = " ".join(_as_str_list(bvc.get("recommended_use"), 12) + _as_str_list(it.get("recommended_use"), 12))
        local_ref = " ".join([
            str(it.get("local_path", "")),
            str(it.get("path", "")),
            Path(str(it.get("local_path") or it.get("path") or "")).stem,
        ])
        hay = clean_text(
            str(it.get("title", ""))
            + " "
            + str(it.get("query", ""))
            + " "
            + local_ref
            + " "
            + vt_extra
            + " "
            + em_extra
            + " "
            + mo_extra
            + " "
            + ru_extra
            + " "
            + str(bvc.get("scene_type", ""))
            + " "
            + str(bvc.get("motion_level", ""))
            + " "
            + str(bvc.get("brightness_level", ""))
        ).lower()
        if any(tok in hay for tok in tokens):
            matched.append({"path": str(it.get("local_path", "")), "title": str(it.get("title", ""))[:80]})
            if len(matched) >= 8:
                break
    return len(matched), matched[:5]


def _queries_too_abstract(topic: Dict[str, Any]) -> bool:
    tf = _tf()
    all_q = _as_str_list(topic.get("real_scene_search_queries"), 30)
    all_q += _as_str_list(topic.get("visual_search_queries"), 30)
    all_q += _as_str_list(topic.get("pexels_queries"), 30)
    if not all_q:
        return True
    lens = [len(clean_text(q)) for q in all_q if clean_text(q)]
    if not lens:
        return True
    avg = sum(lens) / len(lens)
    generic = sum(1 for q in all_q if tf._is_generic_youtube_query(q))
    return avg < 5 or generic >= max(1, len(all_q) // 2)


def preflight_topic_assets(topic: Dict[str, Any], deep: bool = False) -> Dict[str, Any]:
    """검색어·리스크 기반(또는 deep 시 실제 검색 결과 개수) 자산 준비도."""
    tf = _tf()
    t = tf.normalize_topic_candidate(dict(topic))
    shell = _empty_preflight_shell()
    reasons: List[str] = []
    warnings: List[str] = []
    score = 48

    rsq = _as_str_list(t.get("real_scene_search_queries"))
    vsq = _as_str_list(t.get("visual_search_queries"))
    pex = _as_str_list(t.get("pexels_queries"))
    art = _as_str_list(t.get("article_search_queries"))

    def _bucket(n: int, label: str) -> None:
        nonlocal score
        if n >= 3:
            score += 10
            reasons.append(f"{label} 검색어 {n}개(충분)")
        elif n >= 1:
            score += 5
            reasons.append(f"{label} 검색어 {n}개")
        else:
            score -= 6
            reasons.append(f"{label} 검색어 부족")

    _bucket(len(rsq), "현장/실사")
    _bucket(len(vsq), "비주얼")
    _bucket(len(pex), "Pexels")
    if art:
        score += 4
        reasons.append("기사 검색어 있음")
    else:
        score -= 4
        reasons.append("기사 검색어 없음")

    if bool(t.get("stock_friendly", True)):
        score += 12
        reasons.append("스톡 친화")
    else:
        score -= 14
        reasons.append("스톡 비친화(촬영 난이도↑)")

    needs_exact = bool(t.get("needs_exact_person_footage"))
    if needs_exact:
        score -= 22
        reasons.append("실인물·정확 매칭 영상 필요")

    risk = str(t.get("risk_level", "medium")).lower()
    if risk in {"low", "minimal"}:
        score += 10
        reasons.append("리스크 낮음")
    elif risk in {"high", "critical"}:
        score -= 18
        reasons.append("리스크 높음")
    else:
        reasons.append("리스크 보통")

    topic_len = len(clean_text(str(t.get("topic", ""))))
    if topic_len >= 8:
        score += 4
        reasons.append("주제 문구 충분히 구체적")
    elif topic_len < 5:
        score -= 6
        reasons.append("주제 문구가 짧음")

    yt_c = pex_v = pex_p = loc_c = web_c = 0
    checked_at = ""

    if deep:
        checked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"🔎 소스검사 시작(deep): {t.get('topic', '')[:60]}")
        try:
            yt_c, yt_samples = _youtube_preflight_candidates(rsq)
            shell["sample_candidates"]["youtube"] = yt_samples
        except Exception as exc:
            warnings.append(f"youtube_scan: {exc}")
            yt_samples = []
            yt_c = 0
        try:
            pex_v, pv_samples = _pexels_api_count_videos(pex)
            shell["sample_candidates"]["pexels_videos"] = pv_samples
        except Exception as exc:
            warnings.append(f"pexels_video_scan: {exc}")
            pv_samples = []
            pex_v = 0
        try:
            pex_p, pp_samples = _pexels_api_count_photos(pex)
            shell["sample_candidates"]["pexels_photos"] = pp_samples
        except Exception as exc:
            warnings.append(f"pexels_photo_scan: {exc}")
            pp_samples = []
            pex_p = 0
        try:
            loc_c, loc_samples = _local_broll_preflight_count(t)
            shell["sample_candidates"]["local_broll"] = loc_samples
        except Exception as exc:
            warnings.append(f"local_broll_scan: {exc}")
            loc_samples = []
            loc_c = 0
        try:
            web_c, web_samples = _web_image_preflight_count(vsq)
            shell["sample_candidates"]["web_images"] = web_samples
        except Exception as exc:
            warnings.append(f"web_image_scan: {exc}")
            web_samples = []
            web_c = 0

        shell["youtube_candidates_count"] = yt_c
        shell["pexels_video_count"] = pex_v
        shell["pexels_photo_count"] = pex_p
        shell["local_broll_count"] = loc_c
        shell["web_image_count"] = web_c

        deep_score = 30
        if yt_c >= 3:
            deep_score += 35
            reasons.append(f"YouTube 후보 {yt_c}개(3+)")
        elif yt_c >= 1:
            deep_score += 25
            reasons.append(f"YouTube 후보 {yt_c}개")
        else:
            reasons.append("YouTube 후보 0개")
        if pex_v >= 1:
            deep_score += 20
            reasons.append(f"Pexels 영상 후보 {pex_v}개")
        if pex_p >= 2:
            deep_score += 10
            reasons.append(f"Pexels 사진 후보 {pex_p}개")
        elif pex_p == 1:
            warnings.append("Pexels 사진 후보 1개뿐")
        if loc_c >= 1:
            deep_score += 20
            reasons.append(f"로컬 B-roll 매칭 {loc_c}개")
        if web_c >= 3:
            deep_score += 10
            reasons.append(f"웹 이미지 후보 {web_c}개")
        if bool(t.get("stock_friendly", True)):
            deep_score += 10
        if needs_exact:
            deep_score -= 35
        if risk in {"high", "critical"}:
            deep_score -= 20
        if _queries_too_abstract(t):
            deep_score -= 10
            warnings.append("검색어가 다소 추상적일 수 있음")
        score = int(max(0, min(100, deep_score)))

    score = int(max(0, min(100, score)))
    level = _preflight_level_from_score(score)
    can_make = score >= 40
    if deep and needs_exact and int(shell.get("youtube_candidates_count", 0) or 0) == 0:
        can_make = False
        warnings.append("실인물 매칭 필요한데 YouTube 후보가 없음 → can_make=false")
    if not deep and needs_exact:
        warnings.append("deep 소스검사 미실행: 실인물 매칭 토픽은 'N번 소스검사' 권장")

    if score < 40:
        reasons.append("asset_ready_score < 40 → 제작 전 스킵 권고")

    out: Dict[str, Any] = {
        "asset_ready_score": score,
        "asset_ready_level": level,
        "can_make": can_make,
        "deep_checked": bool(deep),
        "checked_at": checked_at if deep else "",
        "youtube_candidates_count": shell["youtube_candidates_count"],
        "pexels_video_count": shell["pexels_video_count"],
        "pexels_photo_count": shell["pexels_photo_count"],
        "local_broll_count": shell["local_broll_count"],
        "web_image_count": shell["web_image_count"],
        "sample_candidates": shell["sample_candidates"],
        "reasons": reasons,
        "warnings": warnings,
    }
    if deep:
        print(f"✅ 소스검사 완료(deep): asset_ready={score} {level}")
    return out
