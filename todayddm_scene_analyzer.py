from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

try:
    from todayddm_broll_selector import pick_broll_for_scene
except Exception:
    pick_broll_for_scene = None


EMOTION_HINTS: Dict[str, Sequence[str]] = {
    "shock": ("shock", "panic", "논란", "충격", "긴급", "속보", "breaking", "reaction", "급등", "급락"),
    "money": ("money", "price", "매출", "수익", "주가", "투자", "luxury", "business", "store"),
    "tech": ("ai", "기능", "앱", "업데이트", "update", "feature", "screen", "phone"),
    "sad": ("사건", "슬픔", "추모", "피해", "사망", "우울", "침울", "dark"),
    "news": ("뉴스", "news", "브리핑", "정부", "발표", "이슈", "속보"),
    "calm": ("정리", "요약", "분석", "차분", "calm", "explain"),
}

EMOTION_TO_VISUAL_TAGS: Dict[str, List[str]] = {
    "shock": ["fast_motion", "crowd", "high_motion", "reaction"],
    "money": ["luxury", "business", "store", "city"],
    "tech": ["phone_sns", "screen", "neon", "city"],
    "sad": ["dark_footage", "slow_motion", "city"],
    "news": ["city", "crowd", "phone_sns"],
    "calm": ["establishing_shot", "city", "low_motion"],
}

EMOTION_TO_TRANSITION: Dict[str, str] = {
    "shock": "hard_cut",
    "panic": "hard_cut",
    "news": "quick_cut",
    "money": "quick_cut",
    "tech": "quick_cut",
    "calm": "fade",
    "sad": "fade",
}


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _keywords_from_text(text: str, top_k: int = 4) -> List[str]:
    toks = re.findall(r"[가-힣A-Za-z0-9_]{2,}", text.lower())
    stop = {"오늘", "지금", "정리", "이슈", "그리고", "이번", "대한", "합니다", "있는", "news", "video"}
    out: List[str] = []
    for t in toks:
        if t in stop:
            continue
        if t not in out:
            out.append(t)
        if len(out) >= top_k:
            break
    return out


def _infer_emotion(text: str) -> str:
    low = text.lower()
    for emotion, keys in EMOTION_HINTS.items():
        if any(k.lower() in low for k in keys):
            return emotion
    return "news"


def _infer_intensity(text: str, emotion: str) -> float:
    exclam = text.count("!") + text.count("?")
    length = len(text)
    base = 0.45
    if emotion in {"shock"}:
        base = 0.9
    elif emotion in {"money", "tech"}:
        base = 0.65
    elif emotion in {"sad"}:
        base = 0.55
    elif emotion in {"calm"}:
        base = 0.35
    density = min(0.2, exclam * 0.04 + min(0.1, length / 1000.0))
    return max(0.1, min(1.0, base + density))


def _infer_visual_tags(text: str, emotion: str) -> List[str]:
    tags = list(EMOTION_TO_VISUAL_TAGS.get(emotion, ["city"]))
    low = text.lower()
    if "ai" in low or "앱" in low or "기능" in low:
        for t in ("phone_sns", "screen", "neon"):
            if t not in tags:
                tags.append(t)
    if "매출" in low or "price" in low or "money" in low:
        for t in ("business", "store"):
            if t not in tags:
                tags.append(t)
    if "논란" in low or "panic" in low or "충격" in low:
        for t in ("fast_motion", "crowd"):
            if t not in tags:
                tags.append(t)
    return tags[:6]


def _segments_from_inputs(
    script_lines: List[str],
    subtitle_segments: Optional[Iterable[Dict[str, Any]]] = None,
    tts_segments: Optional[Iterable[Dict[str, Any]]] = None,
    total_duration: Optional[float] = None,
) -> List[Dict[str, Any]]:
    if subtitle_segments:
        out: List[Dict[str, Any]] = []
        for i, seg in enumerate(subtitle_segments):
            text = _clean_text(str(seg.get("text") or ""))
            if not text:
                continue
            start = float(seg.get("start") or 0.0)
            end = float(seg.get("end") or start + 0.1)
            out.append({"scene_index": i, "text": text, "start": start, "end": max(end, start + 0.1)})
        if out:
            return out

    if tts_segments:
        out = []
        for i, seg in enumerate(tts_segments):
            text = _clean_text(str(seg.get("text") or seg.get("word") or ""))
            if not text:
                continue
            start = float(seg.get("start") or 0.0)
            end = float(seg.get("end") or start + 0.1)
            out.append({"scene_index": i, "text": text, "start": start, "end": max(end, start + 0.1)})
        if out:
            return out

    lines = [x for x in script_lines if _clean_text(x)]
    if not lines:
        lines = ["지금 뜨는 이슈 정리"]
    total = float(total_duration or max(8.0, len(lines) * 3.0))
    total_chars = sum(max(1, len(x)) for x in lines)
    out = []
    cursor = 0.0
    for i, line in enumerate(lines):
        span = total * (max(1, len(line)) / max(1, total_chars))
        end = total if i == len(lines) - 1 else min(total, cursor + max(0.8, span))
        out.append({"scene_index": i, "text": _clean_text(line), "start": cursor, "end": end})
        cursor = end
    return out


def analyze_scene_timeline(
    script_data: Optional[Dict[str, Any]] = None,
    subtitle_segments: Optional[Iterable[Dict[str, Any]]] = None,
    tts_segments: Optional[Iterable[Dict[str, Any]]] = None,
    total_duration: Optional[float] = None,
) -> List[Dict[str, Any]]:
    script_data = script_data or {}
    raw_lines = script_data.get("script_lines")
    script_lines = [str(x) for x in raw_lines] if isinstance(raw_lines, list) else []
    if not script_lines:
        full_text = _clean_text(str(script_data.get("full_text") or ""))
        if full_text:
            script_lines = [x.strip() for x in re.split(r"(?<=[.!?。！？다요])\s+", full_text) if x.strip()]
    segs = _segments_from_inputs(script_lines, subtitle_segments=subtitle_segments, tts_segments=tts_segments, total_duration=total_duration)

    scenes: List[Dict[str, Any]] = []
    for i, seg in enumerate(segs):
        text = _clean_text(str(seg.get("text") or ""))
        emotion = _infer_emotion(text)
        intensity = _infer_intensity(text, emotion)
        scenes.append(
            {
                "scene_index": int(seg.get("scene_index", i)),
                "start": float(seg.get("start", 0.0)),
                "end": float(seg.get("end", 0.0)),
                "emotion": emotion,
                "intensity": round(float(intensity), 3),
                "keywords": _keywords_from_text(text),
                "visual_tags": _infer_visual_tags(text, emotion),
                "text": text,
            }
        )
    return scenes


def recommend_cut_duration(scene: Dict[str, Any]) -> float:
    start = float(scene.get("start") or 0.0)
    end = float(scene.get("end") or start)
    base = max(3.5, end - start)
    emo = str(scene.get("emotion") or "").lower()
    intensity = float(scene.get("intensity") or 0.5)
    if emo in {"shock", "panic"} or intensity >= 0.8:
        return round(max(3.5, min(4.5, base * 0.8)), 2)
    if emo in {"calm", "sad"} or intensity <= 0.35:
        return round(max(5.0, min(7.0, base * 1.2)), 2)
    return round(max(3.5, min(5.5, base)), 2)


def recommend_transition(prev_scene: Optional[Dict[str, Any]], scene: Dict[str, Any]) -> str:
    emo = str(scene.get("emotion") or "").lower()
    if emo in EMOTION_TO_TRANSITION:
        base = EMOTION_TO_TRANSITION[emo]
    else:
        base = "quick_cut"
    if not prev_scene:
        return base
    prev_emo = str(prev_scene.get("emotion") or "").lower()
    delta = abs(float(scene.get("intensity") or 0.5) - float(prev_scene.get("intensity") or 0.5))
    if prev_emo != emo and delta >= 0.35:
        return "hard_cut"
    if emo in {"calm", "sad"}:
        return "fade"
    return base


def build_scene_broll_plan(scenes: List[Dict[str, Any]], used_paths: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    used_paths = set(used_paths or set())
    plan: List[Dict[str, Any]] = []
    prev_scene: Optional[Dict[str, Any]] = None
    recent_paths: List[str] = []
    prev_path: Optional[str] = None
    for scene in scenes:
        scene_ctx = {
            "emotion": scene.get("emotion"),
            "keywords": scene.get("keywords", []),
            "visual_tags": scene.get("visual_tags", []),
            "duration": max(0.1, float(scene.get("end", 0.0)) - float(scene.get("start", 0.0))),
            "topic": str(scene.get("topic") or ""),
            "script_text": str(scene.get("text") or scene.get("script_text") or ""),
            "visual_substitution_mode": str(scene.get("visual_substitution_mode") or ""),
        }
        item = (
            pick_broll_for_scene(
                scene_ctx,
                used_paths=used_paths,
                recent_paths=recent_paths,
                prev_path=prev_path,
            )
            if pick_broll_for_scene is not None
            else None
        )
        broll_path = str(item.get("local_path") or item.get("path") or "") if isinstance(item, dict) else ""
        if broll_path:
            used_paths.add(broll_path)
            recent_paths.append(broll_path)
            prev_path = broll_path
        row = {
            "scene_index": int(scene.get("scene_index", 0)),
            "broll_path": broll_path,
            "start": float(scene.get("start", 0.0)),
            "end": float(scene.get("end", 0.0)),
            "duration": max(0.1, float(scene.get("end", 0.0)) - float(scene.get("start", 0.0))),
            "emotion": str(scene.get("emotion") or "news"),
            "intensity": float(scene.get("intensity") or 0.5),
            "keywords": list(scene.get("keywords") or []),
            "visual_tags": list(scene.get("visual_tags") or []),
            "cut_duration": recommend_cut_duration(scene),
            "transition": recommend_transition(prev_scene, scene),
        }
        if isinstance(item, dict):
            row["scene_pick_score"] = item.get("scene_pick_score")
            row["scene_pick_matched"] = item.get("scene_pick_matched", [])
            row["topic_visual_profile"] = item.get("scene_pick_topic_visual_profile", "")
            row["forbidden_tag_hits"] = list(item.get("scene_pick_forbidden_tag_hits") or [])
            row["allowed_tag_hits"] = list(item.get("scene_pick_allowed_tag_hits") or [])
            row["semantic_relevance_level"] = item.get("scene_pick_semantic_relevance_level", "")
            row["reject_reason"] = item.get("scene_pick_reject_reason", "")
            row["selected_reason"] = item.get("scene_pick_selected_reason", "")
            row["asset_category"] = item.get("asset_category", "")
            row["matched_topic_category"] = item.get("matched_topic_category", "")
            row["category_fallback_generic"] = bool(item.get("category_fallback_generic"))
            row["category_score"] = item.get("category_score")
            row["rejected_by_category"] = bool(item.get("rejected_by_category"))
        plan.append(row)
        prev_scene = scene
    return plan
