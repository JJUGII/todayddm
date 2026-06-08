"""Hook visual scoring, clip rhythm roles, and visual rhythm quality metrics."""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from common import clean_text

HOOK_VISUAL_MODE = str(os.getenv("HOOK_VISUAL_MODE", "true")).strip().lower() in {"1", "true", "yes", "on"}
HOOK_MAX_SECONDS = float(os.getenv("HOOK_MAX_SECONDS", "5.0"))
HOOK_SCENE_MAX_DURATION = float(os.getenv("HOOK_SCENE_MAX_DURATION", "1.8"))
HOOK_SCENE_MIN_DURATION = float(os.getenv("HOOK_SCENE_MIN_DURATION", "1.2"))
HOOK_SCENE_FLOOR_DURATION = float(os.getenv("HOOK_SCENE_FLOOR_DURATION", "1.0"))
HOOK_MIN_VISUAL_CHANGES = max(1, int(os.getenv("HOOK_MIN_VISUAL_CHANGES", "4")))
DEFAULT_SCENE_MAX_DURATION = float(os.getenv("DEFAULT_SCENE_MAX_DURATION", "2.8"))
CTA_SCENE_MAX_DURATION = float(os.getenv("CTA_SCENE_MAX_DURATION", "3.5"))
HOOK_LINE_INDEX_MAX = max(0, int(os.getenv("HOOK_LINE_INDEX_MAX", "2")))

_HOOK_POSITIVE_GROUPS: Tuple[Tuple[str, float], ...] = (
    (("face", "person", "portrait", "closeup", "close_up", "reaction", "talking_head"), 35.0),
    (("crowd", "interview", "news_scene", "press", "microphone", "news", "reporter"), 25.0),
    (("high_motion", "camera_motion", "gesture", "action", "running", "fast_motion"), 18.0),
    (("phone_sns", "comments", "social", "screen", "scrolling"), 12.0),
)
_HOOK_NEGATIVE_GROUPS: Tuple[Tuple[str, float], ...] = (
    (("static_city", "empty_office", "generic_background", "establishing_shot", "low_motion"), 25.0),
    (("dark_footage", "very_dark", "black_screen", "low_brightness"), 15.0),
    (("cosplay", "dance", "idol", "wedding", "concert", "kpop"), 40.0),
)


def _iter_tags(item: Dict[str, Any]) -> Set[str]:
    tags: Set[str] = set()
    for key in (
        "visual_tags",
        "broll_visual_tags",
        "emotion_tags",
        "motion_tags",
        "broll_motion_tags",
        "recommended_use",
        "scene_pick_matched",
    ):
        raw = item.get(key)
        if isinstance(raw, list):
            for x in raw:
                s = clean_text(str(x)).lower()
                if s:
                    tags.add(s)
                    if ":" in s:
                        tags.add(s.split(":", 1)[-1].strip())
    blob = " ".join(
        str(item.get(k) or "")
        for k in ("title", "query", "keyword", "source", "path", "local_path", "asset_category")
    ).lower()
    for tok in re.findall(r"[a-z0-9_]{3,}", blob):
        tags.add(tok)
    return tags


def _tag_blob(item: Dict[str, Any]) -> str:
    return " ".join(sorted(_iter_tags(item)))


def _row_start(row: Dict[str, Any], *, default: float = 0.0) -> float:
    raw = row.get("start")
    if raw is None:
        return default
    try:
        return float(raw)
    except Exception:
        return default


def is_dark_visual_asset(item: Dict[str, Any]) -> bool:
    """Hook/A-roll 선택 시 어두운 scene_clip 판별 (metadata/tag 기반)."""
    blob = _tag_blob(item)
    dark_markers = (
        "black_screen_risk",
        "dark_footage",
        "very_dark",
        "black_screen",
        "low_brightness",
        "low_brightness_scene",
    )
    if any(m in blob for m in dark_markers):
        return True
    if bool(item.get("black_screen_risk")):
        return True
    bp = item.get("brightness_profile")
    if isinstance(bp, dict):
        if bool(bp.get("black_screen_risk")):
            return True
        if float(bp.get("dark_penalty") or 0.0) >= 35.0:
            return True
        dark_tags = [str(x).lower() for x in (bp.get("dark_tags") or [])]
        if any(t in dark_markers for t in dark_tags):
            return True
    return False


def count_hook_visual_changes(
    rows: Sequence[Dict[str, Any]],
    *,
    hook_max_seconds: float = HOOK_MAX_SECONDS,
) -> int:
    ordered = sorted(
        [r for r in rows if _row_start(r, default=999.0) < hook_max_seconds],
        key=lambda x: _row_start(x),
    )
    prev_k = ""
    change_count = 0
    for r in ordered:
        k = str(r.get("clip_identity") or "")
        if not k:
            k = str(r.get("broll_path") or "")
        if prev_k and k and k != prev_k:
            change_count += 1
        if k:
            prev_k = k
    return int(change_count)


def split_hook_visual_durations(
    total_duration: float,
    *,
    line_start: float = 0.0,
    hook_changes_so_far: int = 0,
) -> List[float]:
    """
    Hook line TTS duration은 유지하고 visual만 1.0~1.8s segment로 분할.
    첫 HOOK_MAX_SECONDS 안에서 HOOK_MIN_VISUAL_CHANGES 이상 확보.
    """
    import math

    if total_duration <= HOOK_SCENE_MAX_DURATION + 0.05:
        return [round(total_duration, 3)]

    density_boost = line_start < HOOK_MAX_SECONDS and hook_changes_so_far < HOOK_MIN_VISUAL_CHANGES
    n = max(2, int(math.ceil(total_duration / HOOK_SCENE_MAX_DURATION)))
    if density_boost:
        clips_needed = max(2, HOOK_MIN_VISUAL_CHANGES - hook_changes_so_far + 1)
        n = max(n, clips_needed, int(math.ceil(total_duration / HOOK_SCENE_FLOOR_DURATION)))
    else:
        n = max(n, int(math.ceil(total_duration / HOOK_SCENE_MIN_DURATION)))

    min_seg = HOOK_SCENE_FLOOR_DURATION if density_boost else HOOK_SCENE_MIN_DURATION
    while n > 2 and (total_duration / n) < min_seg - 0.01:
        n -= 1

    durs: List[float] = []
    rem = float(total_duration)
    for idx in range(n):
        remaining_slots = n - idx
        if remaining_slots <= 1:
            durs.append(round(rem, 3))
            break
        ideal = rem / remaining_slots
        piece = min(HOOK_SCENE_MAX_DURATION, max(min_seg, ideal))
        piece = min(piece, rem - min_seg * (remaining_slots - 1))
        piece = round(max(min_seg, piece), 3)
        durs.append(piece)
        rem = round(rem - piece, 3)

    drift = round(total_duration - sum(durs), 3)
    if durs and abs(drift) > 0.01:
        durs[-1] = round(durs[-1] + drift, 3)
    return [d for d in durs if d > 0.05]


def score_hook_visual_asset(
    asset: Dict[str, Any],
    scene_context: Optional[Dict[str, Any]] = None,
    topic_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Metadata/tag 기반 hook visual score (하드코딩 키워드 목록 없음)."""
    tags = _iter_tags(asset)
    blob = _tag_blob(asset)
    hook_score = 0.0
    matched: List[str] = []
    for group, weight in _HOOK_POSITIVE_GROUPS:
        hits = [g for g in group if g in blob or g in tags]
        if hits:
            hook_score += weight
            matched.append(f"+{','.join(hits[:4])}")
    for group, weight in _HOOK_NEGATIVE_GROUPS:
        hits = [g for g in group if g in blob or g in tags]
        if hits:
            hook_score -= weight
            matched.append(f"-{','.join(hits[:4])}")

    if is_dark_visual_asset(asset):
        hook_score -= 90.0
        matched.append("-dark_visual")

    sem = asset.get("scene_pick_semantic_relevance_level") or asset.get("semantic_relevance_level")
    if str(sem).lower() in {"rejected", "low"}:
        hook_score -= 80.0
        matched.append("semantic_mismatch")

    ctx = scene_context or {}
    if ctx.get("forbidden_hard") or ctx.get("forbidden_tag_hits"):
        hook_score -= 80.0
        matched.append("forbidden_profile")

    return {
        "hook_visual_score": round(hook_score, 2),
        "hook_visual_matched": matched,
    }


def resolve_clip_role(
    *,
    line_index: int,
    scene_start: float,
    total_lines: int,
    is_cta_line: bool = False,
) -> str:
    if is_cta_line or line_index >= max(0, total_lines - 2):
        return "cta"
    if HOOK_VISUAL_MODE and (scene_start < HOOK_MAX_SECONDS or line_index <= HOOK_LINE_INDEX_MAX):
        return "hook"
    return "body"


def target_clip_duration_for_role(role: str) -> float:
    if role == "hook":
        return HOOK_SCENE_MAX_DURATION
    if role == "cta":
        return CTA_SCENE_MAX_DURATION
    return DEFAULT_SCENE_MAX_DURATION


def choose_rhythm_scene_segment(
    clip_duration: float,
    *,
    target_duration: float,
    clip_role: str = "body",
    hint_start: Optional[float] = None,
    hint_end: Optional[float] = None,
    prefer_motion: bool = False,
) -> Tuple[float, float, str]:
    """Center-weighted trim; hook은 짧게, random start 금지."""
    if clip_duration <= 0:
        return 0.0, 0.0, "invalid"

    use_dur = min(max(1.0, target_duration), clip_duration)
    if clip_role == "hook":
        use_dur = min(use_dur, HOOK_SCENE_MAX_DURATION, clip_duration)
    elif clip_role == "body":
        use_dur = min(use_dur, DEFAULT_SCENE_MAX_DURATION, clip_duration)
    else:
        use_dur = min(use_dur, CTA_SCENE_MAX_DURATION, clip_duration)

    if clip_duration <= use_dur + 0.05:
        return 0.0, round(clip_duration, 3), f"{clip_role}_full"

    hint_center: Optional[float] = None
    if hint_start is not None and hint_end is not None and float(hint_end) > float(hint_start):
        hint_center = (float(hint_start) + float(hint_end)) / 2.0
        if clip_role == "hook" and prefer_motion:
            span = float(hint_end) - float(hint_start)
            hint_center = float(hint_start) + span * 0.35
    if hint_center is None:
        hint_center = clip_duration / 2.0

    half = use_dur / 2.0
    hc = max(half, min(hint_center, clip_duration - half))
    start = max(0.0, hc - half)
    end = min(clip_duration, start + use_dur)
    if end - start < use_dur - 1e-4:
        end = clip_duration
        start = max(0.0, end - use_dur)

    reason = f"{clip_role}_center_trim"
    if clip_role == "hook" and end - start > HOOK_SCENE_MAX_DURATION:
        end = start + HOOK_SCENE_MAX_DURATION
        reason = "hook_max_duration"
    return round(start, 3), round(end, 3), reason


def asset_clip_identity(item: Dict[str, Any]) -> str:
    path = str(item.get("path") or item.get("local_path") or "").strip()
    meta = item.get("scene_cut_metadata") if isinstance(item.get("scene_cut_metadata"), dict) else {}
    start = item.get("start", meta.get("start"))
    end = item.get("end", meta.get("end"))
    clip_id = str(item.get("clip_id") or item.get("scene_index") or "")
    if start is not None and end is not None:
        return f"{path}|{start}|{end}|{clip_id}"
    if clip_id:
        return f"{path}|{clip_id}"
    return path


def is_same_clip_repeat(prev_identity: str, item: Dict[str, Any]) -> bool:
    if not prev_identity:
        return False
    return prev_identity == asset_clip_identity(item)


def compute_visual_rhythm_score(row: Dict[str, Any]) -> int:
    role = str(row.get("clip_role") or "body")
    actual = float(row.get("actual_clip_duration") or row.get("duration") or 0.0)
    target = float(row.get("target_clip_duration") or actual or 1.0)
    hook_bonus = float(row.get("hook_visual_score") or 0.0)
    static_pen = 20.0 if row.get("is_static_clip") else 0.0
    ratio_pen = abs(actual - target) * 8.0
    base = 70.0 if role == "hook" else 60.0
    return int(max(0, min(100, round(base + hook_bonus * 0.15 - ratio_pen - static_pen))))


def summarize_visual_rhythm(
    rows: Sequence[Dict[str, Any]],
    *,
    hook_max_seconds: float = HOOK_MAX_SECONDS,
) -> Dict[str, Any]:
    if not rows:
        return {
            "avg_clip_duration": 0.0,
            "hook_visual_change_count": 0,
            "hook_avg_clip_duration": 0.0,
            "hook_motion_score": 0,
            "hook_impact_score": 0,
            "viral_visual_score": 0,
            "static_clip_ratio": 0.0,
        }

    durations = [float(r.get("actual_clip_duration") or r.get("duration") or 0.0) for r in rows]
    avg_dur = sum(durations) / max(1, len(durations))

    hook_rows = [
        r
        for r in rows
        if str(r.get("clip_role") or "") == "hook"
        or _row_start(r, default=999.0) < hook_max_seconds
    ]
    hook_durs = [float(r.get("actual_clip_duration") or r.get("duration") or 0.0) for r in hook_rows]
    hook_avg = sum(hook_durs) / max(1, len(hook_durs)) if hook_durs else 0.0

    ordered_hook = sorted(hook_rows, key=lambda x: _row_start(x))
    change_count = count_hook_visual_changes(ordered_hook, hook_max_seconds=hook_max_seconds)

    static_n = sum(1 for r in rows if r.get("is_static_clip"))
    static_ratio = static_n / max(1, len(rows))

    hook_motion_scores: List[float] = []
    hook_impact_scores: List[float] = []
    rhythm_scores: List[int] = []
    for r in rows:
        rs = compute_visual_rhythm_score(r)
        rhythm_scores.append(rs)
        if r in hook_rows or _row_start(r, default=999.0) < hook_max_seconds:
            hook_motion_scores.append(float(r.get("hook_motion_score") or (0 if r.get("is_static_clip") else 70)))
            hook_impact_scores.append(float(r.get("hook_visual_score") or 0.0))

    return {
        "avg_clip_duration": round(avg_dur, 3),
        "hook_visual_change_count": int(change_count),
        "hook_avg_clip_duration": round(hook_avg, 3),
        "hook_motion_score": int(round(sum(hook_motion_scores) / max(1, len(hook_motion_scores)))) if hook_motion_scores else 0,
        "hook_impact_score": int(round(sum(hook_impact_scores) / max(1, len(hook_impact_scores)))) if hook_impact_scores else 0,
        "viral_visual_score": int(round(sum(rhythm_scores) / max(1, len(rhythm_scores)))) if rhythm_scores else 0,
        "static_clip_ratio": round(static_ratio, 3),
    }


def is_static_asset(item: Dict[str, Any]) -> bool:
    blob = _tag_blob(item)
    static_markers = ("low_motion", "static_city", "empty_office", "generic_background", "establishing_shot")
    return any(m in blob for m in static_markers)


def is_high_motion_asset(item: Dict[str, Any]) -> bool:
    blob = _tag_blob(item)
    return any(m in blob for m in ("high_motion", "camera_motion", "fast_motion", "gesture", "action"))
