# -*- coding: utf-8 -*-
"""로컬 B-roll 인덱싱 (todayddm_trend_factory에서 분리)."""

from __future__ import annotations

import os
import re
import sys
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image

from common import clean_text, ffprobe_duration, ffprobe_video_size, load_json, run_subprocess, save_json


def _env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_float(name: str, default: str) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


def _env_int(name: str, default: str) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return int(default)


LOCAL_STOCK_DIR = Path(os.getenv("LOCAL_STOCK_DIR", "todayddm_stock").strip().strip('"').strip("'"))
LOCAL_BROLL_INDEX_PATH = Path(
    os.getenv("LOCAL_BROLL_INDEX_PATH", str(LOCAL_STOCK_DIR / "broll_index.json")).strip().strip('"').strip("'")
)
LOCAL_BROLL_FORCE_REINDEX = _env_bool("LOCAL_BROLL_FORCE_REINDEX", "false")
LOCAL_BROLL_ANALYZE_VIDEO = _env_bool("LOCAL_BROLL_ANALYZE_VIDEO", "true")
LOCAL_BROLL_MAX_FILES = _env_int("LOCAL_BROLL_MAX_FILES", "2500")
LOCAL_BROLL_MIN_VIDEO_SECONDS = _env_float("LOCAL_BROLL_MIN_VIDEO_SECONDS", "0.8")
LOCAL_BROLL_MAX_VIDEO_SECONDS = _env_float("LOCAL_BROLL_MAX_VIDEO_SECONDS", "120.0")
SAVE_LOCAL_BROLL_REPORT = _env_bool("SAVE_LOCAL_BROLL_REPORT", "true")


def is_macos_metadata_file(path: Path) -> bool:
    """macOS AppleDouble/metadata files are not real media assets."""
    name = path.name
    return (
        name.startswith("._")
        or name in {".DS_Store", ".localized"}
        or name.startswith(".Spotlight-")
        or name.startswith(".TemporaryItems")
    )


# scene plan용 VISUAL_TAG와 동일 스냅샷 (broll 전용)
VISUAL_TAG_KEYWORD_MAP: Dict[str, List[str]] = {
    "crowd": ["crowd", "people", "인파", "군중", "사람들", "행렬", "웨이팅", "festival", "fans"],
    "running": ["running", "run", "뛰", "도망", "대피", "evacuation", "panic"],
    "police": ["police", "경찰", "patrol", "siren", "crime", "investigation"],
    "fire_smoke": ["fire", "smoke", "연기", "화재", "불", "explosion", "burning"],
    "phone_sns": ["phone", "smartphone", "sns", "social", "media", "comments", "댓글", "커뮤니티", "scrolling"],
    "city": ["city", "street", "도시", "거리", "서울", "night", "road", "traffic"],
    "news": ["news", "breaking", "reporter", "headline", "속보", "뉴스", "현장"],
    "hospital": ["hospital", "ambulance", "응급", "구급", "medical"],
    "store": ["store", "shop", "shopping", "receipt", "cashier", "마트", "매장", "구매"],
}


def _infer_visual_tags_from_words(text: str) -> List[str]:
    found: List[str] = []
    low = clean_text(text).lower()
    for tag, keys in VISUAL_TAG_KEYWORD_MAP.items():
        if any(k.lower() in low for k in keys):
            found.append(tag)
    return found[:5]


def _try_import_numpy() -> Any:
    try:
        import numpy as np  # type: ignore

        return np
    except Exception:
        return None


def _ffprobe_video_stream_meta(path: Path) -> Dict[str, Any]:
    """첫 비디오 스트림 + format duration/fps 근사."""
    out: Dict[str, Any] = {"width": 0, "height": 0, "fps": 0.0, "duration_sec": 0.0}
    try:
        from common import ffprobe_show_json

        data = ffprobe_show_json(path)
    except Exception:
        try:
            out["duration_sec"] = float(ffprobe_duration(path))
        except Exception:
            out["duration_sec"] = 0.0
        w, h = ffprobe_video_size(path)
        out["width"], out["height"] = w, h
        return out
    fmt = data.get("format") or {}
    try:
        out["duration_sec"] = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        out["duration_sec"] = 0.0
    for s in data.get("streams") or []:
        if s.get("codec_type") != "video":
            continue
        try:
            out["width"] = int(s.get("width") or 0)
            out["height"] = int(s.get("height") or 0)
        except (TypeError, ValueError):
            pass
        rfr = str(s.get("r_frame_rate") or "0/1")
        if "/" in rfr:
            a, b = rfr.split("/", 1)
            try:
                fb = float(b)
                out["fps"] = float(a) / fb if fb else 0.0
            except (TypeError, ValueError):
                out["fps"] = 0.0
        break
    if out["duration_sec"] <= 0:
        try:
            out["duration_sec"] = float(ffprobe_duration(path))
        except Exception:
            pass
    if not out["width"] or not out["height"]:
        w, h = ffprobe_video_size(path)
        out["width"], out["height"] = w, h
    return out


def _ffmpeg_extract_frame_png(path: Path, t_sec: float) -> Optional[Image.Image]:
    """단일 시점 PNG 프레임 (실패 시 None)."""
    try:
        proc = run_subprocess(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-ss",
                f"{max(0.0, t_sec):.3f}",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ],
            capture_output=True,
            timeout=55,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        return Image.open(BytesIO(proc.stdout)).convert("RGB")
    except Exception:
        return None


def _resize_small_rgb(im: Image.Image, max_side: int = 320) -> Image.Image:
    im = im.convert("RGB")
    w, h = im.size
    if max(w, h) <= max_side:
        return im
    if w >= h:
        nw, nh = max_side, max(1, int(h * max_side / w))
    else:
        nh, nw = max_side, max(1, int(w * max_side / h))
    return im.resize((nw, nh), Image.Resampling.BILINEAR)


def _mean_luminance(im: Image.Image) -> float:
    g = _resize_small_rgb(im, 360).convert("L")
    np = _try_import_numpy()
    if np is not None:
        return float(np.array(g, dtype=np.float64).mean())
    stat = Image.Stat.Stat(g)
    return float(stat.mean[0])


def _rgb_arrays(im: Image.Image) -> Tuple[Any, Any, Any]:
    np = _try_import_numpy()
    im = _resize_small_rgb(im, 240)
    if np is None:
        px = list(im.getdata())
        n = len(px)
        r = [p[0] for p in px]
        g = [p[1] for p in px]
        b = [p[2] for p in px]
        return r, g, b
    arr = np.array(im, dtype=np.uint8)
    return arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]


def _mean_saturation(im: Image.Image) -> float:
    """H 채널 근사 없이 RGB로 채도 느낌: max-min 평균."""
    r, g, b = _rgb_arrays(im)
    np = _try_import_numpy()
    if np is not None:
        mx = np.maximum(np.maximum(r, g), b).astype(np.float64)
        mn = np.minimum(np.minimum(r, g), b).astype(np.float64)
        return float((mx - mn).mean())
    vals = list(zip(r, g, b)) if isinstance(r, list) else []
    if not vals:
        return 0.0
    s = 0.0
    for rr, gg, bb in vals:
        mx = max(rr, gg, bb)
        mn = min(rr, gg, bb)
        s += float(mx - mn)
    return s / len(vals)


def _gray_diff_mean(a: Image.Image, b: Image.Image) -> float:
    ga = _resize_small_rgb(a, 160).convert("L")
    gb = _resize_small_rgb(b, 160).convert("L")
    if ga.size != gb.size:
        gb = gb.resize(ga.size, Image.Resampling.BILINEAR)
    np = _try_import_numpy()
    if np is not None:
        da = np.array(ga, dtype=np.int16)
        db = np.array(gb, dtype=np.int16)
        return float(np.abs(da - db).mean())
    pa = list(ga.getdata())
    pb = list(gb.getdata())
    n = min(len(pa), len(pb))
    if not n:
        return 0.0
    return sum(abs(int(pa[i]) - int(pb[i])) for i in range(n)) / n


def _laplacian_energy(gray: Image.Image) -> float:
    try:
        np = _try_import_numpy()
        g = gray.resize((min(gray.width, 320), min(gray.height, 180)), Image.Resampling.BILINEAR).convert("L")
        if np is None:
            px = list(g.getdata())
            if len(px) < 4:
                return 0.0
            # 간단 분산으로 선명도 대용
            m = sum(px) / len(px)
            return sum((p - m) ** 2 for p in px) / len(px)
        arr = np.array(g, dtype=np.float64)
        gx = np.diff(arr, axis=1)
        gy = np.diff(arr, axis=0)
        h = min(int(gx.shape[0]), int(gy.shape[0]))
        w = min(int(gx.shape[1]), int(gy.shape[1]))
        if h <= 0 or w <= 0:
            return 0.0
        mag = gx[:h, :w] ** 2 + gy[:h, :w] ** 2
        return float(np.sqrt(np.clip(mag, 0, None)).mean())
    except Exception:
        return 0.0


def _skin_ratio(im: Image.Image) -> float:
    """중앙 크롭에서 단순 피부색 범위 비율 (휴리스틱)."""
    im = im.convert("RGB")
    w, h = im.size
    cx0, cy0 = int(w * 0.25), int(h * 0.25)
    cx1, cy1 = int(w * 0.75), int(h * 0.75)
    crop = im.crop((cx0, cy0, cx1, cy1))
    r, g, b = _rgb_arrays(crop)
    np = _try_import_numpy()
    if np is not None:
        mask = (
            (r > 95)
            & (g > 40)
            & (b > 20)
            & (r > g)
            & (r > b)
            & ((r.astype(np.int16) - g.astype(np.int16)) > 15)
        )
        return float(mask.mean())
    cnt = tot = 0
    for i in range(len(r)):
        rr, gg, bb = int(r[i]), int(g[i]), int(b[i])
        tot += 1
        if rr > 95 and gg > 40 and bb > 20 and rr > gg and rr > bb and (rr - gg) > 15:
            cnt += 1
    return cnt / max(1, tot)


def _outdoor_indoor_guess(im: Image.Image) -> str:
    """상단 스트립 청색·채도·하단 대비로 실외/실내 추정."""
    im = im.convert("RGB")
    w, h = im.size
    if h < 16 or w < 16:
        return "unknown"
    strip_h = max(2, int(h * 0.12))
    top = im.crop((0, 0, w, strip_h))
    bot = im.crop((0, h - strip_h, w, h))
    rt, gt, bt = _rgb_arrays(top)
    rb, gb, bb = _rgb_arrays(bot)
    np = _try_import_numpy()
    if np is not None:
        mean_b_top = float(np.mean(bt))
        mean_g_top = float(np.mean(gt))
        mean_r_bot = float(np.mean(rb))
        sat_top = _mean_saturation(top)
        sat_bot = _mean_saturation(bot)
    else:
        mean_b_top = sum(bt) / max(1, len(bt))
        mean_g_top = sum(gt) / max(1, len(gt))
        mean_r_bot = sum(rb) / max(1, len(rb))
        sat_top = _mean_saturation(top)
        sat_bot = _mean_saturation(bot)
    if mean_b_top > mean_g_top + 18 and mean_b_top > 70:
        return "outdoor"
    if mean_r_bot > 110 and sat_bot < sat_top * 0.85:
        return "indoor"
    if sat_top - sat_bot > 22 and mean_b_top > 60:
        return "outdoor"
    return "unknown"


def analyze_broll_visual_content(
    video_path: Path,
    *,
    duration_sec: Optional[float] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    progress_log: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """
    ffprobe 메타 + ffmpeg로 3~5장 샘플 프레임 분석.
    반환: visual_tags, scene_type, motion_level, brightness_level, orientation, quality_level, recommended_use
    """
    empty: Dict[str, Any] = {
        "visual_tags": [],
        "scene_type": "unknown",
        "motion_level": "low",
        "brightness_level": "normal",
        "orientation": "horizontal",
        "quality_level": "usable",
        "recommended_use": [],
    }
    vp = Path(video_path)
    if not vp.is_file():
        if progress_log:
            progress_log("skip not_a_file")
        return dict(empty)

    ext = vp.suffix.lower()
    image_exts = {".jpg", ".jpeg", ".png", ".webp"}
    video_exts = {".mp4", ".mov", ".mkv", ".webm"}

    meta_w = int(width or 0)
    meta_h = int(height or 0)
    dur = float(duration_sec or 0.0)

    if ext in image_exts:
        if progress_log:
            progress_log("metadata_scan static_image start")
        try:
            with Image.open(vp) as im_open:
                frames = [im_open.convert("RGB").copy()]
            meta_w, meta_h = frames[0].size
            dur = 0.0
        except Exception:
            if progress_log:
                progress_log("metadata_scan static_image_fail")
            return dict(empty)
        if progress_log:
            progress_log(f"metadata_scan static_image done size={meta_w}x{meta_h}")
    elif ext in video_exts:
        if not LOCAL_BROLL_ANALYZE_VIDEO:
            if progress_log:
                progress_log("skip LOCAL_BROLL_ANALYZE_VIDEO=false (probe_only)")
            probe = _ffprobe_video_stream_meta(vp)
            mw, mh = int(probe.get("width") or 0), int(probe.get("height") or 0)
            orient = "vertical" if mw and mh and mh > mw * 1.08 else "horizontal"
            return {
                "visual_tags": ["ffmpeg_analysis_disabled"],
                "scene_type": "unknown",
                "motion_level": "low",
                "brightness_level": "normal",
                "orientation": orient,
                "quality_level": "usable",
                "recommended_use": [],
            }
        probe = _ffprobe_video_stream_meta(vp)
        if dur <= 0:
            dur = float(probe.get("duration_sec") or 0.0)
        if not meta_w or not meta_h:
            meta_w = int(probe.get("width") or 0)
            meta_h = int(probe.get("height") or 0)
        if dur <= 0.05:
            if progress_log:
                progress_log(f"skip video_too_short dur_sec={dur:.4f}")
            return dict(empty)

        n_samples = 5 if dur >= 6.0 else 4 if dur >= 3.0 else 3
        if progress_log:
            progress_log(f"metadata_scan ffprobe_ok dur={dur:.2f}s {meta_w}x{meta_h} samples={n_samples}")
        t_pf = time.monotonic()
        if progress_log:
            progress_log("ffmpeg_preview start")
        times: List[float] = []
        for i in range(n_samples):
            t = (0.08 + (0.84 * i / max(1, n_samples - 1))) * dur
            times.append(min(max(0.05, t), max(0.05, dur - 0.05)))
        frames = []
        for t in times:
            fr = _ffmpeg_extract_frame_png(vp, t)
            if fr is not None:
                frames.append(fr)
        if len(frames) < 2:
            fr0 = _ffmpeg_extract_frame_png(vp, min(0.5, dur * 0.5))
            if fr0 is not None:
                if not frames:
                    frames.append(fr0)
                else:
                    frames.append(fr0)
        frames = [f for f in frames if f is not None]
        if progress_log:
            progress_log(f"ffmpeg_preview done extracted={len(frames)} elapsed={time.monotonic() - t_pf:.2f}s")
        if not frames:
            if progress_log:
                progress_log("skip no_frames_after_ffmpeg")
            return dict(empty)
    else:
        if progress_log:
            progress_log(f"skip unsupported_ext={ext!r}")
        return dict(empty)

    if meta_w > 0 and meta_h > 0:
        orientation = "vertical" if meta_h > meta_w * 1.08 else "horizontal"
    else:
        fw, fh = frames[0].size
        orientation = "vertical" if fh > fw * 1.08 else "horizontal"

    lumas = [_mean_luminance(f) for f in frames]
    avg_l = sum(lumas) / max(1, len(lumas))
    if avg_l < 48:
        brightness_level = "dark"
    elif avg_l > 185:
        brightness_level = "bright"
    else:
        brightness_level = "normal"

    motion_vals: List[float] = []
    for i in range(1, len(frames)):
        motion_vals.append(_gray_diff_mean(frames[i - 1], frames[i]))
    avg_m = sum(motion_vals) / max(1, len(motion_vals)) if motion_vals else 0.0
    if avg_m >= 14.0:
        motion_level = "high"
    elif avg_m >= 5.5:
        motion_level = "medium"
    else:
        motion_level = "low"

    sharp = _laplacian_energy(frames[len(frames) // 2].convert("L"))
    pixels = max(1, meta_w * meta_h)
    min_side = min(meta_w, meta_h) if meta_w and meta_h else 0
    blackish = avg_l < 22 and max(lumas) < 38

    if blackish or min_side and min_side < 200:
        quality_level = "poor"
    elif min_side >= 720 and sharp > 12.0 and not blackish:
        quality_level = "good"
    else:
        quality_level = "usable"

    sat_ref = _mean_saturation(frames[len(frames) // 2])
    scene_type = _outdoor_indoor_guess(frames[len(frames) // 2])
    skin = _skin_ratio(frames[len(frames) // 2])

    visual_tags: List[str] = []
    if blackish:
        visual_tags.append("black_screen_risk")
    if skin >= 0.08:
        visual_tags.append("person_likely")
    if motion_level == "high":
        visual_tags.append("high_motion")
    elif motion_level == "low":
        visual_tags.append("low_motion")
    if brightness_level == "dark":
        visual_tags.append("dark_footage")
    elif brightness_level == "bright":
        visual_tags.append("bright_scene")
    if sat_ref > 52:
        visual_tags.append("saturated_color")
    elif sat_ref < 22:
        visual_tags.append("muted_color")
    if scene_type == "outdoor":
        visual_tags.append("outdoor_hint")
    elif scene_type == "indoor":
        visual_tags.append("indoor_hint")
    if orientation == "vertical":
        visual_tags.append("vertical_footage")
    else:
        visual_tags.append("horizontal_footage")

    recommended_use: List[str] = []
    if orientation == "vertical":
        recommended_use.extend(["shorts_primary", "vertical_ugc"])
    else:
        recommended_use.append("wide_b_roll")
    if motion_level == "high":
        recommended_use.append("action_cutaway")
    elif motion_level == "low":
        recommended_use.append("talking_head_plate")
    if brightness_level == "dark":
        recommended_use.append("mood_tension_b_roll")
    if skin >= 0.08:
        recommended_use.append("reaction_or_face_adjacent")
    if quality_level == "good" and motion_level != "high":
        recommended_use.append("establishing_shot")
    if quality_level == "poor":
        recommended_use.append("avoid_hero_shot")
    recommended_use = list(dict.fromkeys(recommended_use))[:8]

    visual_tags = list(dict.fromkeys(visual_tags))[:12]

    return {
        "visual_tags": visual_tags,
        "scene_type": scene_type,
        "motion_level": motion_level,
        "brightness_level": brightness_level,
        "orientation": orientation,
        "quality_level": quality_level,
        "recommended_use": recommended_use,
    }


def _tf() -> Any:
    m = sys.modules.get("todayddm_trend_factory")
    if m is not None:
        return m
    main = sys.modules.get("__main__")
    if main is not None and getattr(main, "analyze_scene_clip_basic", None):
        return main
    import todayddm_trend_factory as m  # noqa: WPS433

    return m


def _safe_file_signature(path: Path) -> Dict[str, Any]:
    try:
        stat = path.stat()
        return {"size": int(stat.st_size), "mtime": float(stat.st_mtime)}
    except OSError:
        return {"size": 0, "mtime": 0.0}


def _folder_words_for_broll(path: Path) -> List[str]:
    try:
        rel = path.relative_to(LOCAL_STOCK_DIR)
        parts = list(rel.parts[:-1]) + [path.stem]
    except ValueError:
        parts = [path.parent.name, path.stem]
    words: List[str] = []
    for part in parts:
        part = clean_text(part.replace("_", " ").replace("-", " "))
        for token in re.findall(r"[가-힣A-Za-z0-9]{2,}", part):
            if token not in words:
                words.append(token)
    return words[:30]


def infer_local_broll_tags(
    path: Path,
    asset_type: str,
    basic: Optional[Dict[str, Any]] = None,
    visual_content: Optional[Dict[str, Any]] = None,
    *,
    progress_log: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """폴더명/파일명·프레임 분석(visual_content)으로 로컬 B-roll 태그를 자동 생성합니다."""
    basic = basic or {}
    visual_content = visual_content or {}
    if progress_log:
        progress_log("infer_tags start (heuristic+path_keywords+visual_metadata; no OpenAI)")
    words = _folder_words_for_broll(path)
    text = clean_text(" ".join(words)).lower()

    visual_tags: List[str] = []
    emotion_tags: List[str] = []
    motion_tags: List[str] = []

    for tag, keys in VISUAL_TAG_KEYWORD_MAP.items():
        if any(str(k).lower() in text for k in keys):
            visual_tags.append(tag)

    manual_visual_map: Dict[str, List[str]] = {
        "crowd": ["crowd", "people", "인파", "군중", "사람", "거리", "행렬", "웨이팅"],
        "running": ["run", "running", "runner", "대피", "도망", "뛰", "panic"],
        "police": ["police", "경찰", "siren", "patrol", "crime", "investigation"],
        "fire_smoke": ["fire", "smoke", "flame", "burn", "화재", "불", "연기", "폭발"],
        "phone_sns": ["phone", "mobile", "smartphone", "sns", "comment", "댓글", "커뮤니티", "scroll"],
        "city": ["city", "street", "road", "night", "도시", "거리", "도로", "서울", "야경"],
        "news": ["news", "breaking", "report", "headline", "속보", "뉴스", "기자"],
        "hospital": ["hospital", "ambulance", "medical", "응급", "병원", "구급"],
        "store": ["store", "shop", "mall", "shopping", "receipt", "마트", "매장", "계산"],
        "weather": ["rain", "snow", "storm", "비", "눈", "폭우", "날씨"],
        "transport": ["subway", "train", "bus", "car", "traffic", "지하철", "버스", "차", "교통"],
    }
    for tag, keys in manual_visual_map.items():
        if any(k.lower() in text for k in keys) and tag not in visual_tags:
            visual_tags.append(tag)

    manual_emotion_map: Dict[str, List[str]] = {
        "tension": ["긴장", "danger", "warning", "dark", "night", "비상", "위험", "불안"],
        "shock": ["shock", "surprise", "놀람", "충격", "reaction", "반응"],
        "panic": ["panic", "run", "running", "crowd", "대피", "도망", "혼란", "인파"],
        "fear": ["fear", "horror", "fire", "smoke", "siren", "무서", "소름", "화재", "연기"],
        "conflict": ["protest", "fight", "debate", "논란", "시위", "싸움", "충돌"],
        "reaction": ["reaction", "phone", "sns", "comment", "반응", "댓글", "커뮤니티"],
        "calm": ["calm", "quiet", "city", "street", "정적", "거리", "도시"],
    }
    for tag, keys in manual_emotion_map.items():
        if any(k.lower() in text for k in keys):
            emotion_tags.append(tag)

    motion = str(basic.get("motion", "")).lower()
    if motion in {"fast", "medium", "slow"}:
        motion_tags.append(motion)
    elif any(k in text for k in ["run", "running", "panic", "대피", "도망", "뛰"]):
        motion_tags.append("fast")
    elif any(k in text for k in ["still", "calm", "quiet", "정적", "느림"]):
        motion_tags.append("slow")
    else:
        motion_tags.append("medium" if asset_type == "video" else "slow")

    brightness = str(basic.get("brightness", "")).lower()
    vc_bright = str(visual_content.get("brightness_level") or "").lower()
    if vc_bright in {"dark", "normal", "bright"}:
        brightness = vc_bright
    if brightness == "dark" and "tension" not in emotion_tags:
        emotion_tags.append("tension")
    if brightness == "dark" and "city" in visual_tags and "fear" not in emotion_tags:
        emotion_tags.append("fear")

    vc_ml = str(visual_content.get("motion_level") or "").lower()
    if vc_ml == "high" and "fast" not in motion_tags:
        motion_tags.insert(0, "fast")
    elif vc_ml == "low" and "slow" not in motion_tags:
        motion_tags.insert(0, "slow")
    elif vc_ml == "medium" and not motion_tags:
        motion_tags.append("medium")

    for t in visual_content.get("visual_tags") or []:
        ts = str(t).strip()
        if ts and ts not in visual_tags:
            visual_tags.append(ts)

    if not visual_tags:
        visual_tags = _infer_visual_tags_from_words(" ".join(words))
    if not visual_tags:
        visual_tags = ["city" if asset_type == "video" else "phone_sns"]
    if not emotion_tags:
        emotion_tags = ["tension"] if asset_type == "video" else ["reaction"]

    motion_tags = list(dict.fromkeys(motion_tags))[:3]
    category = visual_tags[0] if visual_tags else "general"
    if progress_log:
        progress_log(
            "infer_tags done "
            f"visual={visual_tags[:8]!s} emotion={emotion_tags[:6]!s} motion={motion_tags!s}"
        )
    return {
        "broll_category": category,
        "broll_words": words,
        "broll_visual_tags": visual_tags[:10],
        "broll_emotion_tags": emotion_tags[:6],
        "broll_motion_tags": motion_tags,
        "broll_brightness": brightness or "unknown",
    }


def _motion_level_to_legacy_sample(motion_level: str) -> str:
    return {"high": "fast", "medium": "medium", "low": "slow"}.get(motion_level, "medium")


def analyze_local_broll_frame_tags(
    video_path: Path,
    *,
    progress_log: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """로컬 B-roll: 경로 키워드 + ffprobe + ffmpeg 샘플 프레임 기반 비주얼 메타(broll_visual_content)."""
    vp = Path(video_path)
    stem_kw = [w for w in re.split(r"[\s_\-,\.]+", vp.stem) if len(w) > 1][:28]
    folder_kw: List[str] = []
    cur = vp.parent
    for _ in range(6):
        if not cur or not cur.name:
            break
        folder_kw.extend([w for w in re.split(r"[\s_\-,\.]+", cur.name) if len(w) > 1])
        cur = cur.parent
    folder_kw = folder_kw[:24]
    vision_reserved = {
        "vision_tags": None,
        "vision_model": None,
        "vision_caption": None,
        "vision_objects": None,
        "vision_raw": None,
    }
    ext = vp.suffix.lower()
    image_exts = {".jpg", ".jpeg", ".png", ".webp"}
    video_exts = {".mp4", ".mov", ".mkv", ".webm"}

    if ext in image_exts:
        w = h = 0
        try:
            with Image.open(vp) as im:
                w, h = im.size
        except Exception:
            pass
        orient = "unknown"
        if w and h:
            orient = "square" if abs(w - h) <= 2 else ("portrait" if h > w else "landscape")
        vc = analyze_broll_visual_content(vp, width=w or None, height=h or None, progress_log=progress_log)
        bright = str(vc.get("brightness_level") or "unknown")
        motion = "still" if vc.get("motion_level") == "low" else _motion_level_to_legacy_sample(str(vc.get("motion_level") or "low"))
        return {
            "filename_keywords": stem_kw,
            "folder_keywords": folder_kw,
            "duration_sec": 0.0,
            "width": w,
            "height": h,
            "orientation": orient,
            "sample_brightness_level": bright,
            "sample_motion_level": motion,
            "broll_visual_content": vc,
            **vision_reserved,
        }

    if ext not in video_exts:
        return {
            "filename_keywords": stem_kw,
            "folder_keywords": folder_kw,
            "duration_sec": 0.0,
            "width": 0,
            "height": 0,
            "orientation": "unknown",
            "sample_brightness_level": "unknown",
            "sample_motion_level": "medium",
            "broll_visual_content": analyze_broll_visual_content(vp, progress_log=progress_log),
            **vision_reserved,
        }

    duration_sec = 0.0
    try:
        duration_sec = float(ffprobe_duration(vp))
    except Exception:
        duration_sec = 0.0
    w, h = ffprobe_video_size(vp)
    orient = "unknown"
    if w and h:
        orient = "square" if abs(w - h) <= 2 else ("portrait" if h > w else "landscape")

    vc = analyze_broll_visual_content(vp, duration_sec=duration_sec, width=w, height=h, progress_log=progress_log)
    bright = str(vc.get("brightness_level") or "unknown")
    motion = _motion_level_to_legacy_sample(str(vc.get("motion_level") or "medium"))
    if LOCAL_BROLL_ANALYZE_VIDEO and not (vc.get("visual_tags") or []):
        try:
            samp = _tf().analyze_scene_clip_basic(vp)
            bright = str(samp.get("brightness", bright))
            motion = str(samp.get("motion", motion))
        except Exception:
            pass

    return {
        "filename_keywords": stem_kw,
        "folder_keywords": folder_kw,
        "duration_sec": round(duration_sec, 3),
        "width": w,
        "height": h,
        "orientation": orient,
        "sample_brightness_level": bright,
        "sample_motion_level": motion,
        "broll_visual_content": vc,
        **vision_reserved,
    }


def analyze_local_broll_video(path: Path) -> Dict[str, Any]:
    """로컬 영상의 duration/밝기/움직임 (프레임 샘플 우선, 실패 시 OpenCV 보조)."""
    info: Dict[str, Any] = {"duration": 0.0, "brightness": "unknown", "motion": "medium", "analysis_ok": False}
    try:
        info["duration"] = float(ffprobe_duration(path))
    except Exception:
        info["duration"] = 0.0
    w, h = ffprobe_video_size(path)
    if LOCAL_BROLL_ANALYZE_VIDEO:
        vc = analyze_broll_visual_content(
            path,
            duration_sec=float(info["duration"] or 0),
            width=w,
            height=h,
        )
        info["brightness"] = str(vc.get("brightness_level") or "unknown")
        info["motion"] = {"high": "fast", "medium": "medium", "low": "slow"}.get(
            str(vc.get("motion_level") or ""),
            "medium",
        )
        info["analysis_ok"] = bool(vc.get("visual_tags"))
        if not vc.get("visual_tags"):
            try:
                basic = _tf().analyze_scene_clip_basic(path)
                info.update(basic)
            except Exception:
                pass
    return info


def build_local_broll_index(asset_dir: Path) -> Dict[str, Any]:
    """LOCAL_STOCK_DIR 전체를 스캔해서 태그 인덱스를 생성/갱신합니다."""
    video_exts = {".mp4", ".mov", ".mkv", ".webm"}
    image_exts = {".jpg", ".jpeg", ".png", ".webp"}
    index_path = LOCAL_BROLL_INDEX_PATH
    index_path.parent.mkdir(parents=True, exist_ok=True)

    cached = load_json(index_path) if not LOCAL_BROLL_FORCE_REINDEX else None
    cached_items: Dict[str, Dict[str, Any]] = {}
    if cached and isinstance(cached.get("items"), list):
        for item in cached.get("items", []):
            p = str(item.get("local_path", ""))
            if p:
                cached_items[p] = dict(item)

    items: List[Dict[str, Any]] = []
    scanned = 0
    skipped_appledouble = 0
    for p in sorted(LOCAL_STOCK_DIR.glob("**/*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext not in video_exts and ext not in image_exts:
            continue
        if is_macos_metadata_file(p):
            skipped_appledouble += 1
            continue
        scanned += 1
        if scanned > LOCAL_BROLL_MAX_FILES:
            break

        signature = _safe_file_signature(p)
        cached_item = cached_items.get(str(p))
        if cached_item and cached_item.get("signature") == signature:
            items.append(cached_item)
            continue

        asset_type = "video" if ext in video_exts else "image"
        frame_tags = analyze_local_broll_frame_tags(p)
        vc = dict(frame_tags.get("broll_visual_content") or {})

        basic: Dict[str, Any] = {}
        if asset_type == "video":
            try:
                dur = float(ffprobe_duration(p))
            except Exception:
                dur = 0.0
            mo = {"high": "fast", "medium": "medium", "low": "slow"}.get(str(vc.get("motion_level") or ""), "medium")
            br = str(vc.get("brightness_level") or "unknown")
            basic = {
                "duration": dur,
                "brightness": br,
                "motion": mo,
                "analysis_ok": bool(vc.get("visual_tags")),
            }
            if dur and (dur < LOCAL_BROLL_MIN_VIDEO_SECONDS or dur > LOCAL_BROLL_MAX_VIDEO_SECONDS):
                basic["duration_warning"] = True
        else:
            basic = {
                "duration": 0.0,
                "brightness": str(vc.get("brightness_level") or "unknown"),
                "motion": "slow",
                "analysis_ok": bool(vc.get("visual_tags")),
            }

        tags = infer_local_broll_tags(p, asset_type, basic, visual_content=vc)
        title = clean_text(" ".join([
            p.stem,
            p.parent.name,
            tags.get("broll_category", ""),
            " ".join(tags.get("broll_visual_tags", [])),
            " ".join(tags.get("broll_emotion_tags", [])),
            " ".join(tags.get("broll_motion_tags", [])),
            str(tags.get("broll_brightness", "")),
            str(vc.get("scene_type", "")),
            " ".join(vc.get("recommended_use") or []),
            " ".join(vc.get("visual_tags") or []),
            str(vc.get("quality_level", "")),
        ]))
        item = {
            "local_path": str(p),
            "path": str(p),
            "source": "local_broll_tagged",
            "source_group": "local_stock",
            "asset_type": asset_type,
            "title": title,
            "query": " ".join(tags.get("broll_words", [])),
            "signature": signature,
            "basic_analysis": basic,
            "broll_frame_tags": frame_tags,
            "broll_visual_content": vc,
            **tags,
        }
        item["emotion_tags"] = tags.get("broll_emotion_tags", [])
        item["visual_tags"] = tags.get("broll_visual_tags", [])
        item["motion_tags"] = tags.get("broll_motion_tags", [])
        item["scene_motion"] = tags.get("broll_motion_tags", ["medium"])[0] if tags.get("broll_motion_tags") else "medium"
        item["scene_brightness"] = tags.get("broll_brightness", "unknown")
        items.append(item)

    payload = {
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "local_stock_dir": str(LOCAL_STOCK_DIR),
        "items": items,
        "count": len(items),
        "note": "12차 패치: ffmpeg 프레임 샘플 기반 broll_visual_content + 인덱스",
        "index_stats": {
            "scanned_media_files": scanned,
            "skipped_appledouble": skipped_appledouble,
        },
    }
    save_json(index_path, payload)
    if SAVE_LOCAL_BROLL_REPORT:
        try:
            save_json(asset_dir / "local_broll_tagging_report.json", payload)
        except Exception as exc:
            print(f"⚠️ local_broll_tagging_report 저장 실패: {exc}")
    return payload
