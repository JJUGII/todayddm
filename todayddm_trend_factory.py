# -*- coding: utf-8 -*-
"""
TodayDDM Hot Shorts Factory v10
- 하루 1회 트렌드 수집 캐시
- 핫토픽 20개 추천
- 조회수형 자동 필터링
- CTR 높은 제목 자동 생성
- 선택 모드 / 자동 상위 N개 제작 모드
- 실제 현장 영상 후보 검색
- YouTube CC / 허용 시 일반 YouTube 다운로드
- Pexels / 로컬 스톡 보완
- PIL 기반 한글 자막
- 싸구려 TikTok 우측 UI 제거
- YouTube 업로드 및 예약 publishAt 지원

설치:
pip install openai python-dotenv ddgs edge-tts moviepy requests beautifulsoup4 google-api-python-client google-auth-oauthlib google-auth-httplib2 pillow numpy

선택 설치:
- yt-dlp: ./venv311/bin/python -m pip install -U yt-dlp (또는 pip install yt-dlp)
- ffmpeg 설치 필요 (macOS: brew install ffmpeg)
- YouTube 다운로드 경고 감소: Windows winget Deno/NodeJS; macOS: brew install deno 또는 node

주의:
- YouTube, Naver, TikTok, Instagram 원본 영상은 저작권/약관 이슈가 있을 수 있습니다.
- 기본값은 CC 영상, Pexels, 로컬 스톡 중심입니다.
- 일반 YouTube 자동 다운로드는 .env에서 명시적으로 켜야 합니다.
"""

import gc
import os
import re
import json
import unicodedata
import hashlib
import math
import time
import pickle
import random
import asyncio
import shutil
import sys
import tempfile
import subprocess
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, cast

import requests
from dotenv import load_dotenv
from ddgs import DDGS
from openai import OpenAI
import edge_tts

try:
    from bs4 import BeautifulSoup
    BS4_AVAILABLE = True
except ImportError:
    BeautifulSoup = None
    BS4_AVAILABLE = False

from PIL import Image, ImageDraw, ImageFont
import numpy as np

# =========================================================
# Pillow 10+ compatibility
# MoviePy 구버전은 Image.ANTIALIAS를 참조합니다.
# Pillow 10 이상에서는 ANTIALIAS가 제거되어 Resampling.LANCZOS로 대체해야 합니다.
# =========================================================
if not hasattr(Image, "ANTIALIAS"):
    Image.ANTIALIAS = Image.Resampling.LANCZOS

if not hasattr(Image, "LANCZOS"):
    Image.LANCZOS = Image.Resampling.LANCZOS

from moviepy.editor import (
    VideoFileClip,
    CompositeVideoClip,
    AudioFileClip,
    CompositeAudioClip,
    concatenate_audioclips,
    ColorClip,
    ImageClip,
    concatenate_videoclips,
)
from moviepy.video.VideoClip import VideoClip

from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request

from youtube_metrics import (
    build_performance_learning_context,
    fetch_youtube_shorts_metrics,
    fetch_youtube_video_metrics,
    save_upload_context_for_performance,
    track_uploaded_video_performance,
)

from common import clean_subtitle_text, clean_text, ffprobe_duration, ffprobe_video_size, load_json, run_subprocess, save_json, slugify
from pipeline_progress import (
    heartbeat_while,
    log_pipeline_step,
    pline,
    progress_span,
    reset_pipeline_clock,
    set_pipeline_stage,
)

from source_safety import (
    build_ytdlp_extraction_args,
    ensure_ytdlp_youtube_extraction_gate,
    filter_safe_url,
    is_blocked_source_url,
    is_night_render_test,
    log_external_source_failure,
    log_whisper_missing_once,
    should_skip_youtube_api_call,
    should_skip_ytdlp_youtube_extraction,
    YTDLP_DEFAULT_FORMAT,
)
from monetization import attach_monetization_to_topic, classify_monetization_potential, resolve_canonical_total_score
from success_predictor import predict_topic_success
from pd_reviewer import PDReviewBlock, critique_video_plan, pd_review_should_block, stamp_visual_substitution_meta
from packaging_engine import generate_packaging_variants, pick_recommended_packaging_row
from hook_scoring import score_first_3_seconds
from source_license import generate_source_license_report
from asset_preflight import preflight_topic_assets
from quality_checker import generate_quality_report
from script_sentence_completion import (
    finalize_shorts_script,
    is_incomplete_script_line as _is_incomplete_script_line,
    merge_hanging_line_pairs,
    merge_tts_speech_fragments,
    script_uses_informal_speech,
)
from channel_planner import build_channel_upload_plan, print_channel_upload_plan
from broll_indexer import (
    analyze_local_broll_frame_tags,
    analyze_local_broll_video,
    build_local_broll_index,
    infer_local_broll_tags,
)
from todayddm_scene_analyzer import analyze_scene_timeline, build_scene_broll_plan
from scene_planner import build_scene_plan as build_scene_plan_from_script
# Patch 15: 두 import를 분리. broll_category_index 한 함수(annotate_selected_asset_category)가
# 존재하지 않아 한 try 블록에 묶이면 todayddm_broll_selector 함수들까지 모두 None 처리되었음.
# 분리하면 selector 함수들은 살아남아 per-source 컷 제한 등이 정상 작동.
try:
    from todayddm_broll_selector import analyze_asset_sequence_diversity as analyze_asset_sequence_diversity_from_index
    from todayddm_broll_selector import asset_path_key as broll_asset_path_key_from_index
    from todayddm_broll_selector import asset_source_id_key as broll_asset_source_id_key_from_index
    from todayddm_broll_selector import asset_stem_key as broll_asset_stem_key_from_index
    from todayddm_broll_selector import broll_brightness_profile as broll_brightness_profile_from_index
    from todayddm_broll_selector import diversity_penalty_for_item as diversity_penalty_for_item_from_index
    from todayddm_broll_selector import evaluate_semantic_relevance as evaluate_semantic_relevance_from_index
    from todayddm_broll_selector import is_consecutive_asset_duplicate as is_consecutive_asset_duplicate_from_index
    from todayddm_broll_selector import pick_broll_for_scene as pick_broll_for_scene_from_index
    from todayddm_broll_selector import pick_random_broll as pick_random_broll_from_index
    from todayddm_broll_selector import summarize_broll_category_selection as summarize_broll_category_selection_from_index
    from todayddm_broll_selector import summarize_broll_semantic_selection as summarize_broll_semantic_selection_from_index
except Exception:
    analyze_asset_sequence_diversity_from_index = None
    broll_asset_path_key_from_index = None
    broll_asset_source_id_key_from_index = None
    broll_asset_stem_key_from_index = None
    broll_brightness_profile_from_index = None
    diversity_penalty_for_item_from_index = None
    pick_broll_for_scene_from_index = None
    evaluate_semantic_relevance_from_index = None
    is_consecutive_asset_duplicate_from_index = None
    summarize_broll_semantic_selection_from_index = None
    summarize_broll_category_selection_from_index = None
    pick_random_broll_from_index = None

try:
    from broll_category_index import annotate_selected_asset_category as annotate_selected_asset_category_from_index
except Exception:
    annotate_selected_asset_category_from_index = None

try:
    from broll_category_index import classify_asset_category as classify_asset_category_from_index
except Exception:
    classify_asset_category_from_index = None


def _scene_dir_source_id(item: Dict[str, Any]) -> str:
    """per-source 컷 제한용 source_id. 같은 mp4에서 scene-detect로 분리된 컷들이
    같은 ID를 반환하도록 scene 디렉토리(s_xxx)를 우선 사용.

    asset_source_id_key는 path를 그대로 반환할 수 있어서 scene_001/002/003이 다른 id로
    인식되는 문제(Patch 3 작동 안 함의 근본 원인)를 해결.
    """
    path = str(item.get("path", "") or item.get("local_path", ""))
    parts = path.split("/")
    for i, part in enumerate(parts):
        if part == "scenes" and i + 1 < len(parts):
            return parts[i + 1]  # s_xxx
    # scene-detect로 안 만들어진 자산(YouTube 원본 등)은 기존 함수로 위임
    if broll_asset_source_id_key_from_index:
        return broll_asset_source_id_key_from_index(item) or ""
    # 마지막 fallback: 파일명 stem
    return parts[-1].rsplit(".", 1)[0] if parts else ""

_YTDLP_CHECKED = False
_YTDLP_AVAILABLE = False
_YTDLP_CMD_PREFIX: List[str] = []


def ensure_ytdlp_available() -> bool:
    """yt-dlp 사용 가능 여부를 프로세스당 1회만 검사. venv python -m yt_dlp 만 사용."""
    global _YTDLP_CHECKED, _YTDLP_AVAILABLE, _YTDLP_CMD_PREFIX
    if _YTDLP_CHECKED:
        return _YTDLP_AVAILABLE
    _YTDLP_CHECKED = True
    _YTDLP_AVAILABLE = False
    _YTDLP_CMD_PREFIX = []
    # Keep the venv launcher path. On macOS, resolving the symlink can jump to
    # the Homebrew base interpreter and lose venv site-packages such as yt_dlp.
    py = sys.executable
    try:
        proc = run_subprocess(
            [py, "-m", "yt_dlp", "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        if proc.returncode == 0:
            _YTDLP_CMD_PREFIX = [py, "-m", "yt_dlp"]
            _YTDLP_AVAILABLE = True
            ver = (proc.stdout or proc.stderr or "").strip().splitlines()
            ver_s = ver[0].strip() if ver else "ok"
            pline("yt-dlp", f"ok using {py} -m yt_dlp ({ver_s[:120]})")
            return True
    except Exception:
        pass
    print(
        "[yt-dlp] unavailable; skip youtube broll search/download. "
        "install: ./venv311/bin/python -m pip install -U yt-dlp",
        flush=True,
    )
    return False


def _ytdlp_extraction_args(*, include_format: bool = True) -> List[str]:
    return build_ytdlp_extraction_args(include_format=include_format)


def _ytdlp_base_cmd() -> Optional[List[str]]:
    if not ensure_ytdlp_available():
        return None
    return list(_YTDLP_CMD_PREFIX)


# =========================================================
# 0. ENV / CONFIG
# =========================================================

load_dotenv()


def _default_safe_temp_dir() -> Path:
    if sys.platform == "win32":
        return Path("C:/Shorts_Temp")
    return Path(tempfile.gettempdir()) / "todayddm_shorts_work"


def _default_logo_path() -> str:
    if sys.platform == "win32":
        return r"D:\#TEMP\AI_Team\logo.png"
    candidate = Path(__file__).resolve().parent / "template_assets" / "logo.png"
    return str(candidate) if candidate.exists() else ""


def _resolve_optional_env_path(name: str, default: str | Path | None = None) -> Optional[Path]:
    raw = os.getenv(name, "").strip().strip('"').strip("'")
    default_path = Path(default).expanduser() if default else None
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.exists() or sys.platform == "win32":
            return candidate
        return default_path
    return default_path


def _resolve_custom_font(repo_root: Path, env_value: str) -> str:
    custom = env_value.strip().strip('"').strip("'")
    if not custom:
        custom = str(repo_root / "myfont.ttf")
    if Path(custom).exists():
        return custom
    if sys.platform == "win32":
        w = Path(r"C:\Windows\Fonts\malgunbd.ttf")
        if w.exists():
            return str(w)
    elif sys.platform == "darwin":
        for p in (
            Path("/System/Library/Fonts/AppleSDGothicNeo.ttc"),
            Path("/Library/Fonts/AppleGothic.ttf"),
            Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
        ):
            if p.exists():
                return str(p)
    else:
        for p in (
            Path("/usr/share/fonts/truetype/nanum/NanumGothic.ttf"),
            Path("/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        ):
            if p.exists():
                return str(p)
    raise RuntimeError(f"폰트 파일 없음: {custom}")


def env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "y", "on"}

def env_int(name: str, default: str) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return int(default)

def env_float(name: str, default: str) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
PEXELS_API_KEY = os.getenv("PEXELS_API_KEY", "").strip()
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()
YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

if not OPENAI_API_KEY:
    raise RuntimeError(".env에 OPENAI_API_KEY가 없습니다.")

client = OpenAI(api_key=OPENAI_API_KEY)

CHANNEL_NAME = os.getenv("CHANNEL_NAME", "지금뭐뜸?").strip()
CHANNEL_HANDLE = os.getenv("CHANNEL_HANDLE", "@Todayddm").strip()

# 브랜딩: 로고 파일을 지정하면 영상 좌측 상단에 로고가 우선 표시됩니다.
_logo_path = _resolve_optional_env_path("LOGO_PATH", _default_logo_path())
LOGO_PATH = str(_logo_path) if _logo_path else ""
LOGO_WIDTH = env_int("LOGO_WIDTH", "120")
LOGO_OPACITY = env_float("LOGO_OPACITY", "0.92")
LOGO_POSITION = os.getenv("LOGO_POSITION", "top-left").strip().lower()
SHOW_CHANNEL_NAME_IN_VIDEO = env_bool("SHOW_CHANNEL_NAME_IN_VIDEO", "true")
CHANNEL_NAME_POSITION = os.getenv("CHANNEL_NAME_POSITION", "bottom-right").strip().lower()

# 영상 내부 구간 탐색: 다운로드한 영상의 자막/음성 전사를 분석해 대본과 맞는 구간을 우선 사용합니다.
ENABLE_VIDEO_TRANSCRIPTION = env_bool("ENABLE_VIDEO_TRANSCRIPTION", "true")
ENABLE_ASR_SEGMENTATION = env_bool("ENABLE_ASR_SEGMENTATION", "true")
WHISPER_MODEL_SIZE = os.getenv("WHISPER_MODEL_SIZE", "base").strip().strip('"').strip("'")
MIN_TRANSCRIPT_RELEVANCE_SCORE = env_int("MIN_TRANSCRIPT_RELEVANCE_SCORE", "2")
MIN_SEGMENT_RELEVANCE_SCORE = env_int("MIN_SEGMENT_RELEVANCE_SCORE", str(MIN_TRANSCRIPT_RELEVANCE_SCORE))
YTDLP_SKIP_VIDEO_DOWNLOAD_IF_TRANSCRIPT_FAIL = env_bool("YTDLP_SKIP_VIDEO_DOWNLOAD_IF_TRANSCRIPT_FAIL", "false")
PREFER_YOUTUBE_SHORTS_ONLY = env_bool("PREFER_YOUTUBE_SHORTS_ONLY", "false")
MAX_YOUTUBE_DURATION_SECONDS = env_int("MAX_YOUTUBE_DURATION_SECONDS", "900")
MIN_YOUTUBE_DURATION_SECONDS = env_int("MIN_YOUTUBE_DURATION_SECONDS", "3")


def has_logo() -> bool:
    return bool(LOGO_PATH) and Path(LOGO_PATH).exists()

OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", "todayddm_output").strip())
RESOURCE_DIR = Path(os.getenv("RESOURCE_DIR", "todayddm_resources").strip())
EXPORT_DIR = Path(os.getenv("EXPORT_DIR", "todayddm_export").strip())
_st_env = os.getenv("SAFE_TEMP_DIR", "").strip().strip('"').strip("'")
SAFE_TEMP_DIR = Path(_st_env) if _st_env else _default_safe_temp_dir()
LOCAL_STOCK_DIR = Path(os.getenv("LOCAL_STOCK_DIR", "todayddm_stock").strip().strip('"').strip("'"))

for d in [OUTPUT_DIR, RESOURCE_DIR, EXPORT_DIR, SAFE_TEMP_DIR, LOCAL_STOCK_DIR]:
    d.mkdir(parents=True, exist_ok=True)

tempfile.tempdir = str(SAFE_TEMP_DIR)

CURRENT_DIR = Path(__file__).resolve().parent
CUSTOM_FONT = _resolve_custom_font(CURRENT_DIR, os.getenv("CUSTOM_FONT", ""))

TARGET_W = 1080
TARGET_H = 1920
FPS = env_int("FPS", "30")
TARGET_MIN_SECONDS = env_int("TARGET_MIN_SECONDS", "35")
TARGET_MAX_SECONDS = env_int("TARGET_MAX_SECONDS", "58")
MIN_SCRIPT_CHARS = env_int("MIN_SCRIPT_CHARS", "180")
MAX_SCRIPT_CHARS = env_int("MAX_SCRIPT_CHARS", "350")
PD_PASS_THRESHOLD = env_int("PD_PASS_THRESHOLD", "50")

EDGE_TTS_VOICE = os.getenv("EDGE_TTS_VOICE", "ko-KR-InJoonNeural").strip()
EDGE_TTS_RATE = os.getenv("EDGE_TTS_RATE", "+24%").strip()
# M0 rhythm: per-line TTS + audio-offset subtitles (기본 legacy 유지)
USE_PER_UNIT_TTS = env_bool("USE_PER_UNIT_TTS", "false")
USE_SUBTITLE_AUDIO_OFFSETS = env_bool("USE_SUBTITLE_AUDIO_OFFSETS", "false")
YOUTUBE_AROLL_MAX_CUTS = max(1, env_int("YOUTUBE_AROLL_MAX_CUTS", "999"))
# 같은 source mp4(같은 인물·장소)에서 뽑을 수 있는 최대 컷 수. 시청자에게 '같은 영상 반복'으로
# 보이는 것을 방지합니다. scene-detect로 컷이 여러 개로 분리되어도 source가 같으면 동일 영상.
# Patch 17.5: 너무 엄격하면 자산 0개로 영상 깨짐. per-source 2회 + recent 3컷이 균형점.
# 같은 mp4 최대 2회 + 직전 3컷에는 같은 source 안 나옴.
AROLL_PER_SOURCE_MAX_CUTS = max(1, env_int("AROLL_PER_SOURCE_MAX_CUTS", "2"))
AROLL_RECENT_SOURCE_BLOCK_WINDOW = max(0, env_int("AROLL_RECENT_SOURCE_BLOCK_WINDOW", "3"))
AROLL_ONLY_WHEN_AVAILABLE = env_bool("AROLL_ONLY_WHEN_AVAILABLE", "true")
MIN_AROLL_SCENES_FOR_AROLL_ONLY = max(
    1,
    env_int(
        "MIN_AROLL_SCENES_FOR_AROLL_ONLY",
        os.getenv("AROLL_ONLY_MIN_POOL", "3"),
    ),
)
AROLL_ONLY_MIN_POOL = MIN_AROLL_SCENES_FOR_AROLL_ONLY
BROLL_ONLY_WHEN_AROLL_EMPTY = env_bool("BROLL_ONLY_WHEN_AROLL_EMPTY", "true")
AROLL_DIVERSITY_PENALTY_FACTOR = env_float("AROLL_DIVERSITY_PENALTY_FACTOR", "0.08")
CROSS_RUN_BROLL_HISTORY_N = max(10, env_int("CROSS_RUN_BROLL_HISTORY_N", "80"))
SUBTITLE_FONT_SIZE = env_int("SUBTITLE_FONT_SIZE", "84")
SUBTITLE_HIGHLIGHT_FONT_SIZE = env_int("SUBTITLE_HIGHLIGHT_FONT_SIZE", "96")
SUBTITLE_FONT_SIZE_MIN = env_int("SUBTITLE_FONT_SIZE_MIN", "48")
SUBTITLE_FONT_SCALE = env_float("SUBTITLE_FONT_SCALE", "1.0")
SUBTITLE_DYNAMIC_EMPHASIS = env_bool("SUBTITLE_DYNAMIC_EMPHASIS", "false")
SUBTITLE_EMPHASIS_MAX_TERMS = max(0, env_int("SUBTITLE_EMPHASIS_MAX_TERMS", "5"))
SUBTITLE_EMPHASIS_SCALE = env_float("SUBTITLE_EMPHASIS_SCALE", "1.06")
# Patch #41-A: 강조어 컬러 (빈 string이면 기본 흰색 유지, "#FFD700" 노란색 권장)
SUBTITLE_EMPHASIS_COLOR = (os.getenv("SUBTITLE_EMPHASIS_COLOR") or "").strip()
HOOK_AROLL_FULL_DIVERSITY = env_bool("HOOK_AROLL_FULL_DIVERSITY", "true")
HOOK_MIN_SCENE_SCORE = env_int("HOOK_MIN_SCENE_SCORE", "28")
# Patch #5: 자막 최대 2줄로 축소 (3 → 2). 폰트는 동적 축소되어 잘림 방지.
SUBTITLE_MAX_VISUAL_LINES = max(1, env_int("SUBTITLE_MAX_VISUAL_LINES", "2"))
SUBTITLE_SAFE_AREA_SCALE = env_float("SUBTITLE_SAFE_AREA_SCALE", "1.0")
SUBTITLE_DISPLAY_MAX_LINES = env_int("SUBTITLE_DISPLAY_MAX_LINES", "5")
SUBTITLE_PARAGRAPH_LINES = max(0, env_int("SUBTITLE_PARAGRAPH_LINES", "2"))
SCRIPT_LINE_MAX_CHARS = env_int("SCRIPT_LINE_MAX_CHARS", "72")
# 한 줄에 들어갈 글자 수 fallback (pixel-aware wrap 우선 적용). 2줄×15자=30자 — 대본 평균 25-32자에 맞음
SUBTITLE_LINE_CHARS = env_int("SUBTITLE_LINE_CHARS", "15")
# Patch #7: 자막 chunk 자동 분할 임계. 한 문장이 N자 초과면 2개 chunk로 split해서 전체 표시 보장 (truncate 방지)
SUBTITLE_CHUNK_MAX_CHARS = env_int("SUBTITLE_CHUNK_MAX_CHARS", "28")

TOTAL_RECOMMEND_TOPICS = env_int("TOTAL_RECOMMEND_TOPICS", "20")
TREND_CACHE_HOURS = env_int("TREND_CACHE_HOURS", "24")
AUTO_SELECT_TOPICS = env_bool("AUTO_SELECT_TOPICS", "false")
AUTO_SELECT_COUNT = env_int("AUTO_SELECT_COUNT", "5")
MIN_VIRAL_SCORE = env_int("MIN_VIRAL_SCORE", "70")
MAX_RISK_LEVEL = os.getenv("MAX_RISK_LEVEL", "medium").strip().lower()
ALLOW_POLITICAL_TOPICS = env_bool("ALLOW_POLITICAL_TOPICS", "true")
ALLOW_CELEBRITY_TOPICS = env_bool("ALLOW_CELEBRITY_TOPICS", "true")
AVOID_NEEDING_EXACT_FACE_VIDEO = env_bool("AVOID_NEEDING_EXACT_FACE_VIDEO", "false")

ENABLE_PLATFORM_CANDIDATE_SEARCH = env_bool("ENABLE_PLATFORM_CANDIDATE_SEARCH", "true")
ENABLE_REAL_SCENE_YOUTUBE_SEARCH = env_bool("ENABLE_REAL_SCENE_YOUTUBE_SEARCH", "true")
# DEPRECATED: 다음 3개는 정의만 남아 있고 실제 YouTube 검색/다운로드 게이트에는 사용되지 않습니다.
# 실제 게이트는 ENABLE_YTDLP_SEARCH_DOWNLOAD + ALLOW_NON_CC_PLATFORM_AUTO_USE (download_youtube_by_search).
# .env 호환을 위해 정의는 유지하지만 향후 제거 가능. 신규 운영은 위 두 변수를 사용하세요.
ENABLE_YOUTUBE_CC_SEARCH = env_bool("ENABLE_YOUTUBE_CC_SEARCH", "true")
ALLOW_YOUTUBE_CC_DOWNLOAD = env_bool("ALLOW_YOUTUBE_CC_DOWNLOAD", "true")
ALLOW_YOUTUBE_PUBLIC_DOWNLOAD = env_bool("ALLOW_YOUTUBE_PUBLIC_DOWNLOAD", "false")
ALLOW_NON_CC_PLATFORM_AUTO_USE = env_bool("ALLOW_NON_CC_PLATFORM_AUTO_USE", "false")
YOUTUBE_DOWNLOAD_MAX = env_int("YOUTUBE_DOWNLOAD_MAX", "2")
MAX_CC_VIDEOS = env_int("MAX_CC_VIDEOS", "4")
YTDLP_JS_RUNTIME = os.getenv("YTDLP_JS_RUNTIME", "auto").strip()
YTDLP_FORMAT = os.getenv(
    "YTDLP_FORMAT",
    YTDLP_DEFAULT_FORMAT,
).strip()
YTDLP_COOKIES_FILE = os.getenv("YTDLP_COOKIES_FILE", "").strip().strip('"').strip("'")

ENABLE_PEXELS_FALLBACK = env_bool("ENABLE_PEXELS_FALLBACK", "true")
ENABLE_PEXELS_PHOTO_FALLBACK = env_bool("ENABLE_PEXELS_PHOTO_FALLBACK", "true")
# 한국어 토픽에 대해 Pexels(글로벌 stock) 검색을 비활성화. 멕시코·인도·외국 generic 영상
# 끌어옴 방지 (사용자 정책: 토픽 명시적 매칭만 사용)
PEXELS_REQUIRE_TOPIC_MATCH = env_bool("PEXELS_REQUIRE_TOPIC_MATCH", "true")
# local_stock B-roll 사용 시 파일명에 토픽 한글 단어 매칭 강제
LOCAL_STOCK_REQUIRE_TOPIC_MATCH = env_bool("LOCAL_STOCK_REQUIRE_TOPIC_MATCH", "true")
ALLOW_PEXELS_GENERIC_BACKGROUND = env_bool("ALLOW_PEXELS_GENERIC_BACKGROUND", "true")
MAX_PEXELS_VIDEOS = env_int("MAX_PEXELS_VIDEOS", "4")
MAX_PEXELS_PHOTOS = env_int("MAX_PEXELS_PHOTOS", "6")

ENABLE_WEB_IMAGE_CANDIDATES = env_bool("ENABLE_WEB_IMAGE_CANDIDATES", "true")
MAX_WEB_IMAGE_CANDIDATES = env_int("MAX_WEB_IMAGE_CANDIDATES", "60")
MAX_ARTICLE_URLS = env_int("MAX_ARTICLE_URLS", "5")

STRICT_RESOURCE_MODE = env_bool("STRICT_RESOURCE_MODE", "true")
MIN_REAL_ASSETS = env_int("MIN_REAL_ASSETS", "2")
STRICT_TOPIC_RELEVANCE = env_bool("STRICT_TOPIC_RELEVANCE", "false")
ALLOW_GENERIC_STOCK = env_bool("ALLOW_GENERIC_STOCK", "true")

UPLOAD_TO_YOUTUBE = env_bool("UPLOAD_TO_YOUTUBE", "false")
YOUTUBE_PRIVACY = os.getenv("YOUTUBE_PRIVACY", "private").strip()
SCHEDULE_UPLOADS = env_bool("SCHEDULE_UPLOADS", "false")
SCHEDULE_START_DATE = os.getenv("SCHEDULE_START_DATE", "").strip()
SCHEDULE_START_HOUR = env_int("SCHEDULE_START_HOUR", "18")
SCHEDULE_INTERVAL_HOURS = env_int("SCHEDULE_INTERVAL_HOURS", "3")
SCHEDULE_TIMEZONE_OFFSET = os.getenv("SCHEDULE_TIMEZONE_OFFSET", "+09:00").strip()
EXPORT_FOR_TIKTOK = env_bool("EXPORT_FOR_TIKTOK", "true")

# UI: 싸구려 느낌 제거 기본값
SHOW_RIGHT_ACTION_BAR = env_bool("SHOW_RIGHT_ACTION_BAR", "false")
SHOW_TOP_HOOK_BADGE = env_bool("SHOW_TOP_HOOK_BADGE", "false")
SHOW_BOTTOM_COMMENT_CTA = env_bool("SHOW_BOTTOM_COMMENT_CTA", "false")
SHOW_CHANNEL_TAG = env_bool("SHOW_CHANNEL_TAG", "true")
SHOW_HEADLINE_TEXT = env_bool("SHOW_HEADLINE_TEXT", "false")

# 레이아웃 안정화: 상단 훅/헤드라인과 본자막 겹침 방지
NO_TOP_TEXT_OVERLAY = env_bool("NO_TOP_TEXT_OVERLAY", "true")
SUBTITLE_PLACEMENT = os.getenv("SUBTITLE_PLACEMENT", "bottom").strip().lower()

# 고퀄 편집/자막/오디오 옵션
ENABLE_PIXEL_AWARE_SUBTITLES = env_bool("ENABLE_PIXEL_AWARE_SUBTITLES", "true")
SUBTITLE_SAFE_TOP = env_int("SUBTITLE_SAFE_TOP", "1290")
SUBTITLE_SAFE_BOTTOM = env_int("SUBTITLE_SAFE_BOTTOM", "1580")
# Patch #5: 3 → 2. wrap_korean·wrap_korean_pixel_aware의 줄 수 한도.
SUBTITLE_MAX_LINES = env_int("SUBTITLE_MAX_LINES", "2")

ENABLE_HOOK_TEMPLATE = env_bool("ENABLE_HOOK_TEMPLATE", "false")
HOOK_TEMPLATE_DURATION = env_float("HOOK_TEMPLATE_DURATION", "3.0")
HOOK_MAIN_FONT_SIZE = env_int("HOOK_MAIN_FONT_SIZE", "110")
HOOK_SUB_FONT_SIZE = env_int("HOOK_SUB_FONT_SIZE", "64")

ENABLE_DYNAMIC_ZOOM_PAN = env_bool("ENABLE_DYNAMIC_ZOOM_PAN", "true")
ZOOM_PAN_PROBABILITY = env_float("ZOOM_PAN_PROBABILITY", "0.65")
ZOOM_PAN_MIN = env_float("ZOOM_PAN_MIN", "1.01")
ZOOM_PAN_MAX = env_float("ZOOM_PAN_MAX", "1.05")
# Patch #30/#38: BROLL_BASE_ZOOM
#  · > 1.0  — 확대 + crop (방송사 로고 잘림, 검정 띠 X)
#  · = 1.0  — contain (rect 가득)
#  · < 1.0  — 축소 + 검정 띠 (영상 답답함 ↓)
BROLL_BASE_ZOOM = max(0.3, env_float("BROLL_BASE_ZOOM", "1.0"))

ENABLE_BGM = env_bool("ENABLE_BGM", "false")
BGM_PATH = Path(os.getenv("BGM_PATH", str(RESOURCE_DIR / "bgm_short_upbeat.mp3")).strip().strip('"').strip("'"))
BGM_VOLUME = env_float("BGM_VOLUME", "0.13")
TTS_VOLUME = env_float("TTS_VOLUME", "1.0")

# 자막 배경 박스: 고정 하단 박스 대신 자막 크기에 맞춰 동적으로 생성
ENABLE_SUBTITLE_BACKGROUND = env_bool("ENABLE_SUBTITLE_BACKGROUND", "true")
SUBTITLE_BACKGROUND_COLOR = os.getenv("SUBTITLE_BACKGROUND_COLOR", "black").strip().strip('"').strip("'")
SUBTITLE_BACKGROUND_OPACITY = env_float("SUBTITLE_BACKGROUND_OPACITY", "0.42")
SUBTITLE_BACKGROUND_PADDING_X = env_int("SUBTITLE_BACKGROUND_PADDING_X", "40")
SUBTITLE_BACKGROUND_PADDING_Y = env_int("SUBTITLE_BACKGROUND_PADDING_Y", "25")

# 에셋 관련성: 무관한 배경영상 자동 사용 방지
MIN_ASSET_RELEVANCE_SCORE = env_int("MIN_ASSET_RELEVANCE_SCORE", "2")
ENABLE_GENERIC_FILLER_VIDEO = env_bool("ENABLE_GENERIC_FILLER_VIDEO", "false")

# 1차 패치: 감정 태그 + 장면 선택 점수화
ENABLE_EMOTION_SCENE_SCORING = env_bool("ENABLE_EMOTION_SCENE_SCORING", "true")
EMOTION_SCORE_WEIGHT = env_int("EMOTION_SCORE_WEIGHT", "4")
VISUAL_SCORE_WEIGHT = env_int("VISUAL_SCORE_WEIGHT", "3")
MOTION_SCORE_WEIGHT = env_int("MOTION_SCORE_WEIGHT", "2")
SOURCE_SCORE_WEIGHT = env_int("SOURCE_SCORE_WEIGHT", "2")
MIN_EMOTION_SCENE_SCORE = env_int("MIN_EMOTION_SCENE_SCORE", "4")
SAVE_SCENE_SELECTION_REPORT = env_bool("SAVE_SCENE_SELECTION_REPORT", "true")

# 2차 패치: PySceneDetect 기반 영상 컷 분리
ENABLE_SCENE_DETECTION = env_bool("ENABLE_SCENE_DETECTION", "true")
SCENE_DETECT_THRESHOLD = env_float("SCENE_DETECT_THRESHOLD", "27.0")
SCENE_MIN_DURATION = env_float("SCENE_MIN_DURATION", "1.1")
SCENE_MAX_DURATION = env_float("SCENE_MAX_DURATION", "5.5")
SCENE_MAX_PER_ASSET = env_int("SCENE_MAX_PER_ASSET", "8")
SCENE_REUSE_CACHE = env_bool("SCENE_REUSE_CACHE", "true")
SCENE_DETECT_FALLBACK_CHUNK_SECONDS = env_float("SCENE_DETECT_FALLBACK_CHUNK_SECONDS", "3.5")
SAVE_SCENE_DETECTION_REPORT = env_bool("SAVE_SCENE_DETECTION_REPORT", "true")
# scene-detect 대상 상한(YouTube+Pexels 우선, local_stock은 키워드 상위만). TODAYDDM_NIGHT_RENDER_TEST 시 NIGHT_RENDER_SCENE_DETECT_MAX와 min.
SCENE_DETECT_MAX_SOURCE_VIDEOS = env_int("SCENE_DETECT_MAX_SOURCE_VIDEOS", "64")
NIGHT_RENDER_SCENE_DETECT_MAX = env_int("NIGHT_RENDER_SCENE_DETECT_MAX", "36")
# Shorts 친화 컷 길이 (SceneDetect 이후 merge/split)
MIN_SCENE_CUT_SECONDS = env_float("MIN_SCENE_CUT_SECONDS", "4.0")
TARGET_SCENE_SECONDS = env_float("TARGET_SCENE_SECONDS", "6.0")
MAX_MERGED_SCENE_SECONDS = env_float("MAX_MERGED_SCENE_SECONDS", "8.0")
MIN_SCENE_EXTRACT_SECONDS = env_float("MIN_SCENE_EXTRACT_SECONDS", "2.5")

# 3차 패치: 로컬 B-roll 라이브러리 자동 태깅/인덱싱
ENABLE_LOCAL_BROLL_AUTO_TAGGING = env_bool("ENABLE_LOCAL_BROLL_AUTO_TAGGING", "true")
LOCAL_BROLL_INDEX_PATH = Path(os.getenv("LOCAL_BROLL_INDEX_PATH", str(LOCAL_STOCK_DIR / "broll_index.json")).strip().strip('"').strip("'"))
LOCAL_BROLL_FORCE_REINDEX = env_bool("LOCAL_BROLL_FORCE_REINDEX", "false")
LOCAL_BROLL_ANALYZE_VIDEO = env_bool("LOCAL_BROLL_ANALYZE_VIDEO", "true")
LOCAL_BROLL_MAX_FILES = env_int("LOCAL_BROLL_MAX_FILES", "2500")
LOCAL_BROLL_MIN_VIDEO_SECONDS = env_float("LOCAL_BROLL_MIN_VIDEO_SECONDS", "0.8")
LOCAL_BROLL_MAX_VIDEO_SECONDS = env_float("LOCAL_BROLL_MAX_VIDEO_SECONDS", "120.0")
SAVE_LOCAL_BROLL_REPORT = env_bool("SAVE_LOCAL_BROLL_REPORT", "true")

# 4차 패치: 자막 줄별 최적 영상 자동 배치
ENABLE_LINE_LEVEL_ASSET_PLACEMENT = env_bool("ENABLE_LINE_LEVEL_ASSET_PLACEMENT", "true")
LINE_PLACEMENT_MAX_CLIPS = env_int("LINE_PLACEMENT_MAX_CLIPS", "32")
LINE_PLACEMENT_MIN_CLIP_SECONDS = env_float("LINE_PLACEMENT_MIN_CLIP_SECONDS", "4.5")
LINE_LEVEL_MIN_PLANNED_SECONDS = env_float("LINE_LEVEL_MIN_PLANNED_SECONDS", "3.5")
LINE_LEVEL_SHORT_PREV_THRESHOLD = env_float("LINE_LEVEL_SHORT_PREV_THRESHOLD", "2.5")
LINE_LEVEL_MIN_AFTER_SHORT = env_float("LINE_LEVEL_MIN_AFTER_SHORT", "3.75")
RENDER_VALIDATE_MIN_BYTES = env_int("RENDER_VALIDATE_MIN_BYTES", str(500 * 1024))
RENDER_VALIDATE_ABS_MIN_SECONDS = env_float("RENDER_VALIDATE_ABS_MIN_SECONDS", "5.0")
LINE_PLACEMENT_SAVE_REPORT = env_bool("LINE_PLACEMENT_SAVE_REPORT", "true")
LINE_PLACEMENT_USE_SUBTITLE_TIMING = env_bool("LINE_PLACEMENT_USE_SUBTITLE_TIMING", "true")

# 리소스 관련성 검증: 첫 검색결과를 무조건 쓰지 않고 제목/검색어 매칭 후 사용
ENABLE_YTDLP_SEARCH_DOWNLOAD = env_bool("ENABLE_YTDLP_SEARCH_DOWNLOAD", "true")
YTDLP_SEARCH_CANDIDATES = env_int("YTDLP_SEARCH_CANDIDATES", "8")
YTDLP_SEARCH_QUERY_LIMIT = env_int("YTDLP_SEARCH_QUERY_LIMIT", "4")
MIN_YOUTUBE_TITLE_MATCH_SCORE = env_int("MIN_YOUTUBE_TITLE_MATCH_SCORE", "4")
# 한국어 토픽인데 제목에 한국어가 1글자도 없으면 외국 generic 영상으로 보고 강제 reject
REQUIRE_KOREAN_TITLE_FOR_KOREAN_TOPIC = env_bool("REQUIRE_KOREAN_TITLE_FOR_KOREAN_TOPIC", "true")
SKIP_GENERIC_YOUTUBE_QUERIES = env_bool("SKIP_GENERIC_YOUTUBE_QUERIES", "true")
DISABLE_PEXELS_WHEN_YOUTUBE_FOUND = env_bool("DISABLE_PEXELS_WHEN_YOUTUBE_FOUND", "true")


# =========================================================
# 트렌드 수집 안정화 / 최신성 / 중복 방지 옵션
# =========================================================
# 핵심 방향:
# - 검색엔진이 주는 애매한 "오늘" 결과를 그대로 믿지 않습니다.
# - YouTube/Shorts/실시간 반응 신호를 우선 사용합니다.
# - 최근 24~48시간 느낌의 소재를 우선 점수화합니다.
# - 지난 며칠간 이미 추천/제작한 주제는 후보에서 제외합니다.
# - GPT 추천 temperature를 낮춰 매번 제멋대로 바뀌는 현상을 줄입니다.
TREND_WINDOW_HOURS = env_int("TREND_WINDOW_HOURS", "48")
TREND_CACHE_HOURS = env_int("TREND_CACHE_HOURS", "6")
TREND_STABLE_RECOMMEND_TEMPERATURE = env_float("TREND_STABLE_RECOMMEND_TEMPERATURE", "0.25")
TREND_USE_YOUTUBE_SIGNAL = env_bool("TREND_USE_YOUTUBE_SIGNAL", "true")
TREND_USE_DDG_FALLBACK = env_bool("TREND_USE_DDG_FALLBACK", "true")
TREND_STRICT_TODAY_FILTER = env_bool("TREND_STRICT_TODAY_FILTER", "true")
TREND_REQUIRE_RECENCY_SIGNAL = env_bool("TREND_REQUIRE_RECENCY_SIGNAL", "false")
TREND_EXCLUDE_RECENT_TOPICS = env_bool("TREND_EXCLUDE_RECENT_TOPICS", "true")
TREND_HISTORY_DAYS = env_int("TREND_HISTORY_DAYS", "5")
TREND_MIN_SOURCE_SCORE = env_int("TREND_MIN_SOURCE_SCORE", "2")
TREND_MAX_SOURCES_FOR_GPT = env_int("TREND_MAX_SOURCES_FOR_GPT", "90")
TREND_YOUTUBE_SEARCH_LIMIT = env_int("TREND_YOUTUBE_SEARCH_LIMIT", "8")
TREND_HISTORY_PATH = RESOURCE_DIR / "trend_history" / "recent_topics.json"


# =========================================================
# 쇼츠 프레임 템플릿 / 중앙 영상 영역 설정
# - 첨부한 9:16 쇼츠 템플릿을 상단/하단 배너로 사용합니다.
# - 가운데 검정 영역에만 영상과 자막을 배치합니다.
# - 좌측 로고는 별도 노출하지 않습니다. 템플릿 안의 브랜딩만 사용합니다.
# =========================================================
USE_SHORTS_FRAME_TEMPLATE = env_bool("USE_SHORTS_FRAME_TEMPLATE", "true")
SHORTS_TEMPLATE_PATH = _resolve_optional_env_path(
    "SHORTS_TEMPLATE_PATH",
    CURRENT_DIR / "template_assets" / "shorts_template.png",
) or (CURRENT_DIR / "template_assets" / "shorts_template.png")
SHOW_STANDALONE_LOGO = env_bool("SHOW_STANDALONE_LOGO", "false")

# 첨부 템플릿 기준: 상단 약 0~366px, 중앙 영상 366~1565px, 하단 1565~1920px
# 필요하면 .env에서 조정 가능
FRAME_TOP_H = env_int("FRAME_TOP_H", "366")
FRAME_BOTTOM_Y = env_int("FRAME_BOTTOM_Y", "1565")
VIDEO_AREA_X = env_int("VIDEO_AREA_X", "0")
VIDEO_AREA_Y = env_int("VIDEO_AREA_Y", str(FRAME_TOP_H))
VIDEO_AREA_W = env_int("VIDEO_AREA_W", str(TARGET_W))
VIDEO_AREA_H = env_int("VIDEO_AREA_H", str(FRAME_BOTTOM_Y - FRAME_TOP_H))

# 자막은 중앙 영상 영역 하단부에만 표시
TEMPLATE_SUBTITLE_SAFE_TOP = env_int("TEMPLATE_SUBTITLE_SAFE_TOP", str(max(VIDEO_AREA_Y + 620, FRAME_BOTTOM_Y - 290)))
TEMPLATE_SUBTITLE_SAFE_BOTTOM = env_int("TEMPLATE_SUBTITLE_SAFE_BOTTOM", str(FRAME_BOTTOM_Y - 45))

# 가로형 리소스는 크롭하지 않고 중앙 영상 영역 안에 contain 방식으로 맞춥니다.
FIT_MEDIA_CONTAIN_IN_TEMPLATE = env_bool("FIT_MEDIA_CONTAIN_IN_TEMPLATE", "true")
MAX_SAME_ASSET_USES = env_int("MAX_SAME_ASSET_USES", "1")

# 쇼츠 장면 길이(스마트 컷 보정 · choose_safe_scene_segment와 동기화)
MIN_SCENE_SEC_FOR_EDIT = 4.0
TARGET_SCENE_SEC_FOR_EDIT = 6.0
MAX_SCENE_SEC_FOR_EDIT = 8.0
MIN_SCENE_CUT_SEC = env_float("MIN_SCENE_CUT_SEC", "3.5")



# =========================================================
# 1. DATA / UTIL
# =========================================================

@dataclass
class SourceItem:
    title: str
    summary: str
    url: str
    query: str
    source_type: str = "search"

@dataclass
class SubtitleChunk:
    text: str
    start: float
    end: float


def group_subtitle_chunks_by_paragraph(
    chunks: Sequence[SubtitleChunk],
    lines_per_paragraph: int = SUBTITLE_PARAGRAPH_LINES,
) -> List[SubtitleChunk]:
    """연속 대본 줄을 문단 단위 자막으로 묶어, 구간 동안 전체 문장을 함께 표시."""
    cleaned = [ch for ch in chunks if clean_text(str(ch.text))]
    if lines_per_paragraph <= 1 or len(cleaned) <= 1:
        return list(cleaned)
    grouped: List[SubtitleChunk] = []
    buf: List[SubtitleChunk] = []
    for ch in cleaned:
        buf.append(ch)
        if len(buf) >= lines_per_paragraph:
            texts = [clean_text(c.text) for c in buf if clean_text(c.text)]
            grouped.append(
                SubtitleChunk(
                    text="\n".join(texts),
                    start=float(buf[0].start),
                    end=float(buf[-1].end),
                )
            )
            buf = []
    if buf:
        texts = [clean_text(c.text) for c in buf if clean_text(c.text)]
        grouped.append(
            SubtitleChunk(
                text="\n".join(texts),
                start=float(buf[0].start),
                end=float(buf[-1].end),
            )
        )
    return grouped or list(cleaned)


def now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def today_key() -> str:
    return datetime.now().strftime("%Y%m%d")


def safe_json_loads(text: Optional[str]) -> Dict[str, Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.replace("```json", "").replace("```", "").strip()
    try:
        return cast(Dict[str, Any], json.loads(raw))
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            return cast(Dict[str, Any], json.loads(raw[start:end + 1]))
        raise


def request_get(url: str, timeout: int = 10) -> Optional[requests.Response]:
    blocked, matched = is_blocked_source_url(url)
    if blocked:
        from source_safety import log_blocked_unsafe_domain

        log_blocked_unsafe_domain(url, matched=matched)
        return None
    try:
        response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
        if response.status_code == 200 and (response.text or response.content):
            return response
    except requests.RequestException as exc:
        dom = url.split("/")[2] if "://" in url else "unknown"
        if is_night_render_test():
            log_external_source_failure("http_get", domain=dom, reason=str(exc))
        else:
            print(f"⚠️ 요청 실패: {url} / {exc}")
    return None


def download_file(url: str, path: Path, timeout: int = 60) -> bool:
    blocked, matched = is_blocked_source_url(url)
    if blocked:
        from source_safety import log_blocked_unsafe_domain

        log_blocked_unsafe_domain(url, matched=matched)
        return False
    tmp_path = path.with_suffix(path.suffix + ".part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 0:
            return True
        with requests.get(url, stream=True, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"}) as response:
            if response.status_code == 429:
                dom = url.split("/")[2] if "://" in url else "unknown"
                log_external_source_failure("download", domain=dom, reason="HTTP 429")
                return False
            response.raise_for_status()
            with open(tmp_path, "wb") as f:
                for chunk in response.iter_content(1024 * 256):
                    if chunk:
                        f.write(chunk)
        if tmp_path.exists() and tmp_path.stat().st_size > 0:
            tmp_path.replace(path)
            return True
        return False
    except Exception as exc:
        dom = url.split("/")[2] if "://" in url else "unknown"
        if is_night_render_test():
            log_external_source_failure("download", domain=dom, reason=str(exc))
        else:
            print(f"⚠️ 다운로드 실패: {url} / {exc}")
        return False
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def risk_value(risk: str) -> int:
    return {"low": 1, "medium": 2, "high": 3}.get(str(risk).lower(), 2)


def max_risk_value() -> int:
    return risk_value(MAX_RISK_LEVEL)


# =========================================================
# 2. GPT
# =========================================================

def ask_gpt_json(
    role_name: str,
    prompt: str,
    model: str = "gpt-5.5",  # Patch #49: 전 모델 gpt-5.5 통일
    temperature: float = 0.5,
    timeout: int = 300,  # Patch #52: gpt-5.5 reasoning 모델이라 단순 호출도 3분+ 걸림 (60→300)
    fallback: Optional[Dict[str, Any]] = None,
    max_attempts: int = 1,  # Patch #62: 2 → 1 (retry 1회로 비용 절감)
    required_keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    set_pipeline_stage("openai", role_name)
    max_attempts = max(1, int(max_attempts))
    pline(
        "openai",
        f"request start role={role_name} model={model} timeout={timeout}s "
        f"chars={len(prompt)} max_attempts={max_attempts}"
        + (f" required_keys={required_keys}" if required_keys else ""),
    )
    print(f"\n🤖 [{role_name}] 작업 중...", flush=True)
    last_error_summary: Optional[str] = None
    for attempt in range(1, max_attempts + 1):
        try:
            with heartbeat_while(8.0, tag="heartbeat"):
                response = cast(Any, client.chat.completions.create(
                    model=model,
                    messages=cast(Any, [
                        {"role": "system", "content": (
                            "너는 한국 쇼츠 수익화 채널 자동화 에이전트다. "
                            "반드시 JSON만 출력한다. 원본 콘텐츠를 베끼지 않고 요약, 해설, 비평, 정보 재구성 방식으로 작성한다. "
                            "확인되지 않은 사실은 단정하지 않는다. 클릭률은 높게, 법적 리스크는 낮게 설계한다."
                        )},
                        {"role": "user", "content": prompt},
                    ]),
                    response_format=cast(Any, {"type": "json_object"}),
                    # Patch #46: gpt-5* 모델은 temperature=1.0(default)만 허용 — kwargs 분기
                    **({"temperature": temperature} if not str(model).startswith("gpt-5") else {}),
                    timeout=timeout,
                ))
            data = safe_json_loads(response.choices[0].message.content)
            if required_keys:
                missing = [
                    k for k in required_keys
                    if k not in data or data.get(k) in (None, "", [], {})
                ]
                if missing:
                    last_error_summary = f"schema_invalid missing_or_empty={missing}"
                    pline(
                        "openai",
                        f"request invalid role={role_name} attempt={attempt}/{max_attempts} {last_error_summary}",
                    )
                    if attempt < max_attempts:
                        time.sleep(min(2.0, 0.5 * attempt))
                        continue
                    print(
                        f"⚠️ GPT JSON 스키마 부족 [{role_name}] {last_error_summary} → fallback 사용",
                        flush=True,
                    )
                    return fallback or {}
            pline("openai", f"request done role={role_name} model={model} attempt={attempt}/{max_attempts}")
            return data
        except Exception as exc:
            last_error_summary = f"{type(exc).__name__}: {exc}"
            print(
                f"❌ GPT JSON 오류 [{role_name}] attempt={attempt}/{max_attempts}: {exc}",
                flush=True,
            )
            pline(
                "openai",
                f"request FAIL role={role_name} attempt={attempt}/{max_attempts} err={type(exc).__name__}",
            )
            if attempt < max_attempts:
                time.sleep(min(2.0, 0.5 * attempt))
                continue
    print(
        f"⚠️ GPT JSON 모든 시도 실패 [{role_name}] → fallback 사용 (마지막 오류: {last_error_summary or 'unknown'})",
        flush=True,
    )
    return fallback or {}


# =========================================================
# 3. SEARCH / TREND CACHE
# =========================================================

def ddg_text_search(query: str, max_results: int = 8, timelimit: str = "d") -> List[SourceItem]:
    items: List[SourceItem] = []
    try:
        ddgs = DDGS(timeout=10)
        try:
            results = ddgs.text(query, max_results=max_results, timelimit=timelimit)
        except TypeError:
            results = ddgs.text(query, max_results=max_results)
        for r in results:
            title = clean_text(cast(Optional[str], r.get("title", "")))
            summary = clean_text(cast(Optional[str], r.get("body", r.get("summary", ""))))
            url = filter_safe_url(clean_text(cast(Optional[str], r.get("href", r.get("url", "")))))
            if not url:
                continue
            if title or summary:
                items.append(SourceItem(title=title, summary=summary, url=url, query=query))
    except Exception as exc:
        if is_night_render_test():
            log_external_source_failure("ddg_text", domain="duckduckgo", reason=str(exc))
        else:
            print(f"⚠️ 검색 실패: {query} / {exc}")
    return items


def ddg_image_candidates(query: str, max_results: int = 6) -> List[Dict[str, Any]]:
    try:
        ddgs = DDGS(timeout=10)
        return [cast(Dict[str, Any], item) for item in ddgs.images(query, max_results=max_results)]
    except Exception as exc:
        if is_night_render_test():
            log_external_source_failure("ddg_image", domain="duckduckgo", reason=str(exc))
        else:
            print(f"⚠️ 이미지 후보 검색 실패: {query} / {exc}")
        return []


def trend_cache_path(seed_keyword: Optional[str]) -> Path:
    key = slugify(seed_keyword or "today", 30)
    return RESOURCE_DIR / "trend_cache" / f"trend_{today_key()}_{key}.json"


def _trend_now() -> datetime:
    return datetime.now()


def _trend_cutoff() -> datetime:
    return _trend_now() - timedelta(hours=max(1, TREND_WINDOW_HOURS))


def _parse_korean_or_iso_date(text: str) -> Optional[datetime]:
    """검색 결과 제목/요약/URL에서 보이는 날짜를 느슨하게 파싱합니다."""
    raw = text or ""
    now = _trend_now()

    patterns = [
        r"(20\d{2})[-./년\s]+(\d{1,2})[-./월\s]+(\d{1,2})",
        r"(\d{1,2})\s*월\s*(\d{1,2})\s*일",
        r"(\d{1,2})[-./](\d{1,2})",
    ]

    m = re.search(patterns[0], raw)
    if m:
        y, mo, d = map(int, m.groups())
        try:
            return datetime(y, mo, d)
        except ValueError:
            return None

    m = re.search(patterns[1], raw)
    if m:
        mo, d = map(int, m.groups())
        try:
            return datetime(now.year, mo, d)
        except ValueError:
            return None

    m = re.search(patterns[2], raw)
    if m:
        mo, d = map(int, m.groups())
        if 1 <= mo <= 12 and 1 <= d <= 31:
            try:
                return datetime(now.year, mo, d)
            except ValueError:
                return None

    return None


def _recency_score_from_text(text: str) -> int:
    """오늘성/최신성 신호 점수. 날짜가 오래되면 음수."""
    raw = (text or "").lower()
    score = 0

    hot_words = [
        "오늘", "방금", "속보", "실시간", "현재", "지금", "최신", "new", "today", "live",
        "shorts", "쇼츠", "릴스", "틱톡", "급상승", "인기", "화제", "난리", "반응", "댓글",
    ]
    for w in hot_words:
        if w in raw:
            score += 1

    old_words = ["지난주", "작년", "2024", "2023", "2022", "한달 전", "1개월 전", "2개월 전", "년 전"]
    for w in old_words:
        if w in raw:
            score -= 3

    parsed = _parse_korean_or_iso_date(raw)
    if parsed:
        cutoff_date = _trend_cutoff().date()
        if parsed.date() < cutoff_date:
            score -= 6
        elif parsed.date() == _trend_now().date():
            score += 4
        else:
            score += 2

    return score


def _source_score(item: SourceItem) -> int:
    text = f"{item.title} {item.summary} {item.url} {item.query} {item.source_type}"
    score = _recency_score_from_text(text)

    url = (item.url or "").lower()
    title = (item.title or "").lower()
    summary = (item.summary or "").lower()

    if "youtube.com/shorts" in url or "shorts" in title:
        score += 5
    elif "youtube.com" in url or "youtu.be" in url:
        score += 3
    if any(x in url for x in ["news.naver.com", "n.news.naver.com", "daum.net", "yna.co.kr", "news"]):
        score += 2
    if any(x in title + summary for x in ["조회수", "댓글", "급상승", "인기", "화제", "논란", "반응"]):
        score += 2
    if any(x in title + summary for x in ["모르면", "이유", "왜", "정리", "충격", "반전"]):
        score += 1

    return score


def _is_fresh_enough(item: SourceItem) -> bool:
    if not TREND_STRICT_TODAY_FILTER:
        return True
    score = _source_score(item)
    if score >= TREND_MIN_SOURCE_SCORE:
        return True
    # DDG가 날짜를 안 주는 경우가 많으므로, 강제 옵션이 아닐 때는 완전 배제하지 않습니다.
    return not TREND_REQUIRE_RECENCY_SIGNAL


def _load_recent_topic_history() -> List[Dict[str, Any]]:
    data = load_json(TREND_HISTORY_PATH)
    items = data.get("items", []) if isinstance(data, dict) else []
    if not isinstance(items, list):
        return []
    cutoff_epoch = time.time() - max(1, TREND_HISTORY_DAYS) * 86400
    return [x for x in items if float(x.get("epoch", 0) or 0) >= cutoff_epoch]


def _save_recent_topic_history(topics: List[Dict[str, Any]]) -> None:
    if not TREND_EXCLUDE_RECENT_TOPICS:
        return
    old = _load_recent_topic_history()
    existing_keys = {str(x.get("key", "")) for x in old}
    new_items = []
    for t in topics:
        topic = clean_text(str(t.get("topic", "")))
        if not topic:
            continue
        key = slugify(topic.lower(), 60)
        if key in existing_keys:
            continue
        new_items.append({
            "topic": topic,
            "key": key,
            "epoch": time.time(),
            "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        existing_keys.add(key)
    merged = (new_items + old)[:300]
    save_json(TREND_HISTORY_PATH, {"items": merged})


def _is_recent_topic_duplicate(topic: str, history: Optional[List[Dict[str, Any]]] = None) -> bool:
    if not TREND_EXCLUDE_RECENT_TOPICS:
        return False
    key = slugify(clean_text(topic).lower(), 60)
    if not key:
        return False
    history = history if history is not None else _load_recent_topic_history()
    for item in history:
        old_key = str(item.get("key", ""))
        old_topic = clean_text(str(item.get("topic", ""))).lower()
        if not old_key and not old_topic:
            continue
        if key == old_key:
            return True
        # 너무 비슷한 제목 반복 방지
        if old_topic and (key in slugify(old_topic, 80) or slugify(old_topic, 80) in key):
            return True
    return False


def _youtube_signal_search(seed_keyword: Optional[str] = None) -> List[SourceItem]:
    """YouTube/Shorts 검색 신호를 수집합니다. 다운로드가 아니라 후보 신호만 봅니다."""
    if not TREND_USE_YOUTUBE_SIGNAL:
        return []

    if seed_keyword:
        queries = [
            f"{seed_keyword} shorts 오늘",
            f"{seed_keyword} 쇼츠 반응",
            f"{seed_keyword} 급상승 영상",
            f"{seed_keyword} 현장 영상",
        ]
    else:
        queries = [
            "한국 유튜브 쇼츠 급상승 오늘",
            "오늘 쇼츠 인기 한국 반응",
            "오늘 커뮤니티 화제 쇼츠",
            "오늘 릴스 틱톡 화제 한국",
            "오늘 조회수 급상승 영상 한국",
            "오늘 현장 영상 화제 한국",
        ]

    items: List[SourceItem] = []

    # 1) yt-dlp가 있으면 YouTube 검색 후보를 직접 봅니다.
    from source_safety import ensure_ytdlp_youtube_extraction_gate

    base = _ytdlp_base_cmd() if ensure_ytdlp_youtube_extraction_gate() else None
    if base:
        for q in queries[:5]:
            cmd = base + _ytdlp_extraction_args(include_format=False) + [
                f"ytsearch{max(3, TREND_YOUTUBE_SEARCH_LIMIT)}:{q}",
                "--dump-json",
                "--flat-playlist",
                "--no-playlist",
            ]
            try:
                proc = run_subprocess(
                    cmd,
                    subprocess_log_tag="yt-dlp-signal",
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=90,
                )
                for line in (proc.stdout or "").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    title = clean_text(str(data.get("title", "")))
                    video_id = clean_text(str(data.get("id", "")))
                    url = clean_text(str(data.get("url") or data.get("webpage_url") or ""))
                    if video_id and not url.startswith("http"):
                        url = f"https://www.youtube.com/watch?v={video_id}"
                    duration = data.get("duration")
                    summary_bits = []
                    if duration:
                        summary_bits.append(f"duration={duration}")
                    if data.get("view_count"):
                        summary_bits.append(f"views={data.get('view_count')}")
                    if data.get("upload_date"):
                        summary_bits.append(f"upload_date={data.get('upload_date')}")
                    if title:
                        items.append(SourceItem(
                            title=title,
                            summary=" / ".join(summary_bits) or "YouTube search candidate",
                            url=url,
                            query=q,
                            source_type="youtube_signal",
                        ))
            except Exception as exc:
                if is_night_render_test():
                    log_external_source_failure("yt-dlp-signal", domain="youtube.com", reason=str(exc))
                else:
                    print(f"⚠️ YouTube 신호 검색 실패: {q} / {exc}")

    # 2) yt-dlp가 없거나 결과가 부족하면 DDG의 YouTube/Shorts 검색으로 보강합니다.
    if len(items) < 12:
        for q in queries:
            ddg_q = f"site:youtube.com/shorts {q}"
            items.extend(ddg_text_search(ddg_q, max_results=6, timelimit="d"))
            ddg_q2 = f"site:youtube.com {q}"
            items.extend(ddg_text_search(ddg_q2, max_results=4, timelimit="d"))

    return items


def _ddg_trend_fallback_search(seed_keyword: Optional[str] = None) -> List[SourceItem]:
    if not TREND_USE_DDG_FALLBACK:
        return []

    today_str = datetime.now().strftime("%Y년 %-m월 %-d일") if os.name != "nt" else datetime.now().strftime("%Y년 %m월 %d일")

    if seed_keyword:
        queries = [
            f"{seed_keyword} 오늘 실시간 반응",
            f"{seed_keyword} 최근 24시간 화제",
            f"{seed_keyword} 쇼츠 릴스 틱톡 반응",
            f"{seed_keyword} 현장 영상 오늘",
            f"{seed_keyword} 댓글 반응 최신",
        ]
    else:
        queries = [
            f"{today_str} 한국 실시간 화제 반응",
            "최근 24시간 한국 커뮤니티 화제 반응",
            "오늘 유튜브 쇼츠 인기 이슈 한국",
            "오늘 틱톡 릴스 화제 한국 반응",
            "오늘 네이버 많이 본 뉴스 반응",
            "오늘 생활정보 모르면 손해 반응",
            "오늘 IT 신기능 반응",
            "오늘 소비자 반응 논란",
            "오늘 현장 영상 화제 한국",
            "오늘 밈 유행 이유 한국",
        ]

    all_items: List[SourceItem] = []
    for q in queries:
        all_items.extend(ddg_text_search(q, max_results=8, timelimit="d"))
    return all_items


def collect_today_trends(seed_keyword: Optional[str] = None, force_refresh: bool = False) -> Dict[str, Any]:
    cache = trend_cache_path(seed_keyword)
    if not force_refresh:
        cached = load_json(cache)
        if cached:
            ts = cached.get("collected_epoch", 0)
            if time.time() - float(ts or 0) < TREND_CACHE_HOURS * 3600:
                print(f"\n♻️ [트렌드 캐시] 최근 수집 결과 재사용: {cache}")
                return cached

    print("\n🔥 [트렌드 수집] 최신성/조회수 신호 중심으로 소재 수집 중...")
    print(f"   - 기준 시간창: 최근 {TREND_WINDOW_HOURS}시간 우선")
    print(f"   - YouTube/Shorts 신호: {'ON' if TREND_USE_YOUTUBE_SIGNAL else 'OFF'}")
    print(f"   - DDG 보강 검색: {'ON' if TREND_USE_DDG_FALLBACK else 'OFF'}")
    print(f"   - 최근 주제 중복 제외: {'ON' if TREND_EXCLUDE_RECENT_TOPICS else 'OFF'}")

    all_items: List[SourceItem] = []
    all_items.extend(_youtube_signal_search(seed_keyword))
    all_items.extend(_ddg_trend_fallback_search(seed_keyword))

    scored: List[Tuple[int, SourceItem]] = []
    seen = set()
    for item in all_items:
        key = (item.title[:80].lower(), item.url.lower())
        if key in seen:
            continue
        seen.add(key)
        if not item.title and not item.summary:
            continue
        if not _is_fresh_enough(item):
            continue
        scored.append((_source_score(item), item))

    scored.sort(key=lambda x: x[0], reverse=True)
    deduped = [item for score, item in scored[:TREND_MAX_SOURCES_FOR_GPT]]

    # 결과가 너무 적으면 엄격 필터를 완화해 최소 후보를 확보합니다.
    if len(deduped) < 20 and all_items:
        print("⚠️ 최신성 필터 후 결과가 부족해 필터를 완화합니다.")
        fallback_scored: List[Tuple[int, SourceItem]] = []
        seen2 = set()
        for item in all_items:
            key = (item.title[:80].lower(), item.url.lower())
            if key in seen2:
                continue
            seen2.add(key)
            fallback_scored.append((_source_score(item), item))
        fallback_scored.sort(key=lambda x: x[0], reverse=True)
        deduped = [item for score, item in fallback_scored[:TREND_MAX_SOURCES_FOR_GPT]]

    pack = {
        "collected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "collected_epoch": time.time(),
        "seed_keyword": seed_keyword or "",
        "trend_window_hours": TREND_WINDOW_HOURS,
        "sources": [asdict(i) | {"source_score": _source_score(i)} for i in deduped],
        "recent_topic_history": _load_recent_topic_history()[:80],
        "rule": (
            "검색 결과는 참고용. YouTube/Shorts/댓글/조회수/최근성 신호를 우선한다. "
            "오래된 기사/지난주 유행/날짜 불명 소재는 낮게 평가한다. "
            "대본은 새 구조로 재작성하고 원본 영상/자막/문장 복사는 금지한다."
        ),
    }
    save_json(cache, pack)
    return pack


# =========================================================
# 4. TOPIC RECOMMEND / FILTER / CTR TITLE
# =========================================================

def recommend_hot_topics(trend_pack: Dict[str, Any]) -> Dict[str, Any]:
    recent_history = trend_pack.get("recent_topic_history", [])
    perf_ctx = build_performance_learning_context(20)
    perf_block = json.dumps(perf_ctx, ensure_ascii=False, indent=2) if perf_ctx else "[]"
    prompt = f"""
너는 '{CHANNEL_NAME}' 채널의 수익화형 쇼츠 편집장이다.

[핵심 방향]
- 이 작업은 뉴스 요약이 아니라 "지금 사람들이 실제로 끝까지 보는 쇼츠 소재"를 고르는 작업이다.
- 단순히 "오늘"이라는 단어가 들어간 검색결과를 믿지 않는다.
- YouTube/Shorts/릴스/틱톡/댓글/조회수/급상승/현장 영상 신호가 있는 소재를 우선한다.
- 지난주 유행, 오래된 뉴스, 날짜가 애매한 재탕 소재는 제외한다.
- 이미 최근에 추천/제작한 소재와 유사하면 제외한다.
- 확인되지 않은 사실은 단정하지 않는다.

[목표]
- 반드시 {TOTAL_RECOMMEND_TOPICS}개 이상의 후보를 생성한다.
- 각 후보는 실제 영상/사진 후보를 찾을 수 있는 검색어를 포함한다.
- 각 후보에는 "오늘성/최신성 근거"와 "조회수 신호"를 명확히 적는다.
- 소재가 추상적이면 버리고, 구체 대상/장면/행동/상품/장소/사건이 있는 후보만 남긴다.

[좋은 후보]
- 최근 24~48시간 안에 반응이 붙은 소재
- 조회수, 댓글, 쇼츠/릴스/틱톡 확산, 커뮤니티 반응, 현장 영상 신호가 있는 소재
- 실제 B-roll/현장 영상/사진으로 시각화 가능한 소재
- 첫 줄만 봐도 '왜?'가 생기는 소재

[나쁜 후보]
- '오늘 커뮤니티에서 난리난 이유'처럼 구체성이 없는 제목
- 지난주/지난달/작년 뉴스 재탕
- 날짜가 불명확한 오래된 사건
- 얼굴/원본 방송 장면 없으면 설명이 불가능한 소재
- 명예훼손 위험이 높은 단정형 소재

[최근 추천/제작 이력 - 유사 소재 제외]
{json.dumps(recent_history, ensure_ascii=False, indent=2)[:6000]}

[최근 업로드 영상 성과 피드백 — 아래 유형·훅·제목 패턴을 다음 추천에 가중 반영]
{perf_block[:8000]}

[수집 자료]
{json.dumps(trend_pack, ensure_ascii=False, indent=2)[:20000]}

[출력 JSON]
{{
  "topic_candidates": [
    {{
      "topic": "구체 소재명",
      "hook": "첫 2초 훅",
      "why_hot": "지금 사람들이 볼 이유",
      "freshness_reason": "최근 24~48시간 소재라고 판단한 근거",
      "platform_signal": "YouTube/Shorts/릴스/틱톡/댓글/조회수/검색 반응 신호",
      "content_type": "반응형/논란형/반전형/생활정보형/밈형/현장형/언박싱형/연예형/IT형",
      "viewer_click_reason": "시청자가 누를 이유",
      "retention_device": "끝까지 보게 만드는 장치",
      "comment_trigger": "댓글이 달릴 질문",
      "safe_angle": "안전하게 다룰 관점",
      "article_search_queries": ["기사/근거 찾을 검색어"],
      "real_scene_search_queries": ["실제 현장 영상 검색어", "오늘 현장 영상 검색어", "유튜브 검색어"],
      "visual_search_queries": ["영상/사진 검색어"],
      "pexels_queries": ["Pexels 영어 검색어"],
      "must_extract": ["확인해야 할 사실"],
      "must_avoid": ["피해야 할 표현"],
      "risk_level": "low/medium/high",
      "needs_exact_person_footage": false,
      "stock_friendly": true,
      "freshness_score": 0,
      "platform_score": 0,
      "viral_score": 0,
      "ctr_score": 0,
      "resource_score": 0,
      "youtube_view_score": 0,
      "youtube_comment_score": 0,
      "youtube_recency_score": 0,
      "youtube_velocity_score": 0,
      "youtube_metric_score": 0,
      "total_score": 0
    }}
  ]
}}
"""
    fallback = {"topic_candidates": []}
    return ask_gpt_json(
        "최신성/조회수 신호 기반 핫토픽 추천",
        prompt,
        model="gpt-5.5",  # Patch #78-A: 트렌드 추천은 영상 흥행 좌우 — gpt-5.5로 롤백
        fallback=fallback,
        required_keys=["topic_candidates"],
    )

def normalize_topic_candidate(t: Dict[str, Any]) -> Dict[str, Any]:
    t = dict(t)
    t.setdefault("topic", "")
    t.setdefault("hook", "")
    t.setdefault("why_hot", "")
    t.setdefault("content_type", "반응형")
    t.setdefault("viewer_click_reason", "")
    t.setdefault("retention_device", "")
    t.setdefault("freshness_reason", "")
    t.setdefault("platform_signal", "")
    t.setdefault("comment_trigger", "여러분은 어떻게 보시나요?")
    t.setdefault("safe_angle", "확인된 내용 기준으로 반응을 정리")
    t.setdefault("article_search_queries", [str(t.get("topic", ""))])
    t.setdefault("real_scene_search_queries", [f"{t.get('topic', '')} 오늘 영상", f"{t.get('topic', '')} 현장"])
    t.setdefault("visual_search_queries", [str(t.get("topic", ""))])
    t.setdefault("pexels_queries", ["people watching phone", "social media reaction"])
    t.setdefault("must_extract", ["핵심 사실", "반응"])
    t.setdefault("must_avoid", ["확인 안 된 단정"])
    t.setdefault("risk_level", "medium")
    t.setdefault("needs_exact_person_footage", False)
    t.setdefault("stock_friendly", True)
    for k in [
        "freshness_score",
        "platform_score",
        "viral_score",
        "ctr_score",
        "resource_score",
        "youtube_view_score",
        "youtube_comment_score",
        "youtube_recency_score",
        "youtube_velocity_score",
        "youtube_metric_score",
        "total_score",
    ]:
        try:
            t[k] = int(t.get(k, 0))
        except Exception:
            t[k] = 0
    if not t["total_score"]:
        base = int(
            t["freshness_score"] * 0.25
            + t["platform_score"] * 0.25
            + t["viral_score"] * 0.25
            + t["ctr_score"] * 0.15
            + t["resource_score"] * 0.10
        )
        ym = int(t.get("youtube_metric_score", 0) or 0)
        if ym > 0:
            t["total_score"] = int(min(100, round(base * 0.78 + ym * 0.22)))
        else:
            t["total_score"] = base
    return t


def filter_viral_topics(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    filtered: List[Dict[str, Any]] = []
    recent_history = _load_recent_topic_history()
    blocked_political = ["대통령", "국회", "검찰", "특검", "장관", "정당", "선거"]
    blocked_celebrity = ["아이돌", "배우", "가수", "연예인"]

    for raw in candidates:
        t = normalize_topic_candidate(raw)
        topic = clean_text(str(t.get("topic", "")))
        text = " ".join([
            topic,
            str(t.get("why_hot", "")),
            str(t.get("content_type", "")),
            str(t.get("freshness_reason", "")),
            str(t.get("platform_signal", "")),
        ])

        if len(topic) < 4:
            continue
        if _is_recent_topic_duplicate(topic, recent_history):
            print(f"⏭️ 최근 중복 주제 제외: {topic}")
            continue
        if t["total_score"] < MIN_VIRAL_SCORE:
            continue
        if risk_value(t.get("risk_level", "medium")) > max_risk_value():
            continue
        if TREND_STRICT_TODAY_FILTER:
            freshness_score = int(t.get("freshness_score", 0) or 0)
            platform_score = int(t.get("platform_score", 0) or 0)
            freshness_text = str(t.get("freshness_reason", "")) + " " + str(t.get("platform_signal", ""))
            if freshness_score < 45 and platform_score < 35 and _recency_score_from_text(freshness_text) < 1:
                print(f"⏭️ 최신성/플랫폼 신호 부족 제외: {topic}")
                continue
        if not ALLOW_POLITICAL_TOPICS and any(w in text for w in blocked_political):
            continue
        if not ALLOW_CELEBRITY_TOPICS and any(w in text for w in blocked_celebrity):
            continue
        if AVOID_NEEDING_EXACT_FACE_VIDEO and bool(t.get("needs_exact_person_footage")):
            continue

        filtered.append(t)

    filtered.sort(key=lambda x: int(x.get("total_score", 0)), reverse=True)
    if filtered:
        _save_recent_topic_history(filtered[:TOTAL_RECOMMEND_TOPICS])
    return filtered


# =========================================================
# 후보 preflight / latest JSON / CLI 요약 (1차 고도화)
# =========================================================

LATEST_CANDIDATES_JSON = RESOURCE_DIR / "candidates" / "latest_candidates.json"
LATEST_MAKE_RESULT_JSON = RESOURCE_DIR / "run_history" / "latest_make_result.json"
RECENT_VIDEOS_JSON = RESOURCE_DIR / "run_history" / "recent_videos.json"
RECENT_BROLL_PATHS_JSON = RESOURCE_DIR / "run_history" / "recent_broll_paths.json"
SHORTS_ANALYSIS_DIR = RESOURCE_DIR / "shorts_analysis"
LATEST_SHORTS_ANALYSIS_JSON = SHORTS_ANALYSIS_DIR / "latest_shorts_analysis.json"


def _as_str_list(value: Any, limit: int = 12) -> List[str]:
    if not isinstance(value, list):
        return []
    out: List[str] = []
    for x in value[:limit]:
        s = clean_text(str(x))
        if s:
            out.append(s)
    return out


def enrich_topic_candidates_youtube_metrics(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """검색어 기준 YouTube Data API 실측으로 후보 점수를 보강합니다."""
    if not YOUTUBE_API_KEY or should_skip_youtube_api_call():
        return candidates
    out: List[Dict[str, Any]] = []
    for raw in candidates:
        t = normalize_topic_candidate(dict(raw))
        if should_skip_youtube_api_call():
            out.append(t)
            continue
        q = clean_text(str(t.get("topic", "")))
        if len(q) < 2:
            rq = _as_str_list(t.get("real_scene_search_queries"), 1)
            q = rq[0] if rq else ""
        if len(q) < 2:
            out.append(t)
            continue
        try:
            mets = fetch_youtube_video_metrics(q, max_results=8)
        except Exception as exc:
            if is_night_render_test():
                log_external_source_failure("youtube_api", domain="googleapis.com", reason=str(exc))
            else:
                print(f"⚠️ YouTube 실측 점수 생략: {q[:40]}… / {exc}")
            out.append(t)
            continue
        if not mets:
            out.append(t)
            continue
        views = [int(x.get("view_count", 0) or 0) for x in mets]
        comments = [int(x.get("comment_count", 0) or 0) for x in mets]
        vphs = [float(x.get("views_per_hour_approx", 0) or 0) for x in mets]
        recent_ratio = sum(1 for x in mets if x.get("is_recent")) / max(1, len(mets))
        vm = max(views) if views else 0
        cm = max(comments) if comments else 0
        v_score = int(min(100, math.log10(max(vm, 10)) * 22))
        c_score = int(min(100, math.log10(max(cm, 1) + 1) * 18))
        r_score = int(round(recent_ratio * 100))
        vmax = max(vphs) if vphs else 0.0
        vel_score = int(min(100, math.log10(max(vmax, 1.0) + 1.0) * 18))
        ym = int(round((v_score + c_score + r_score + vel_score) / 4))
        t["youtube_view_score"] = v_score
        t["youtube_comment_score"] = c_score
        t["youtube_recency_score"] = r_score
        t["youtube_velocity_score"] = vel_score
        t["youtube_metric_score"] = ym
        old_tot = int(t.get("total_score", 0) or 0)
        if ym > 0:
            if old_tot > 0:
                t["total_score"] = int(min(100, round(old_tot * 0.78 + ym * 0.22)))
            else:
                base = int(
                    t["freshness_score"] * 0.25
                    + t["platform_score"] * 0.25
                    + t["viral_score"] * 0.25
                    + t["ctr_score"] * 0.15
                    + t["resource_score"] * 0.10
                )
                t["total_score"] = int(min(100, round(base * 0.78 + ym * 0.22)))
        out.append(t)
    return out


def _repeated_asset_warning(visual_assets: Dict[str, Any]) -> bool:
    summary = _summarize_asset_diversity(visual_assets)
    return int(summary.get("repeated_asset_count") or 0) > 0


def _summarize_asset_diversity(visual_assets: Dict[str, Any]) -> Dict[str, Any]:
    rows: List[Any] = []
    for key in ("scene_broll_plan_rendered", "line_level_placement_report", "scene_selection_report", "scene_broll_plan"):
        raw = visual_assets.get(key)
        if isinstance(raw, list):
            rows.extend(raw)
    if analyze_asset_sequence_diversity_from_index is not None and rows:
        return analyze_asset_sequence_diversity_from_index(rows)
    paths: List[str] = []
    for key in ["scene_clips", "youtube", "local_stock", "pexels_videos", "pexels_photos"]:
        block = visual_assets.get(key) or {}
        for item in block.get("downloaded", []) or []:
            p = str(item.get("local_path") or item.get("path") or "")
            if p:
                paths.append(p)
    repeated = sum(1 for i in range(1, len(paths)) if paths[i] == paths[i - 1])
    return {
        "repeated_asset_count": repeated,
        "repeated_asset_paths": [],
        "near_duplicate_asset_count": 0,
        "near_duplicate_asset_paths": [],
        "selected_path_count": len(paths),
    }


def _is_youtube_aroll_item(item: Dict[str, Any]) -> bool:
    if str(item.get("source_group") or "").lower() == "youtube":
        return True
    blob = " ".join(
        str(item.get(k) or "")
        for k in ("source", "source_type", "title", "url", "path", "local_path")
    ).lower()
    return "youtube" in blob or "youtu.be" in blob


def _youtube_aroll_safe(item: Dict[str, Any]) -> bool:
    if bool(item.get("pd_fatal")) or bool(item.get("license_blocked")) or bool(item.get("download_failed")):
        return False
    path = Path(str(item.get("path") or item.get("local_path") or ""))
    if not path.exists() or path.suffix.lower() not in {".mp4", ".mov", ".mkv", ".webm"}:
        return False
    try:
        if path.stat().st_size < 1024:
            return False
    except OSError:
        return False
    risk = str(item.get("risk_level") or item.get("copyright_risk") or "low").lower()
    if risk in {"high", "blocked", "fatal"}:
        return False
    return True


def _asset_source_type_label(item: Dict[str, Any]) -> str:
    if _is_youtube_aroll_item(item):
        return "youtube"
    if str(item.get("source", "")).startswith("scene_clip:"):
        return "scene_clip"
    blob = str(item.get("source") or item.get("title") or "").lower()
    if "pexels" in blob:
        return "pexels"
    if "local" in blob or "stock" in blob:
        return "local_broll"
    return str(item.get("asset_type") or "broll")


def _summarize_youtube_aroll_usage(
    pool: List[Dict[str, Any]],
    rendered_rows: List[Dict[str, Any]],
    *,
    download_meta: Optional[Dict[str, Any]] = None,
    aroll_first_mode: bool = False,
) -> Dict[str, Any]:
    candidates = [x for x in pool if _is_aroll_item(x)]
    safe_candidates = [x for x in candidates if _aroll_safe(x)]
    aroll_used = 0
    broll_used = 0
    broll_reasons: List[str] = []
    for row in rendered_rows:
        if not str(row.get("broll_path") or row.get("selected_path") or "").strip():
            if row.get("fallback_used"):
                broll_reasons.append(str(row.get("fallback_reason") or "card_fallback"))
            continue
        is_aroll_row = bool(
            row.get("is_aroll")
            or row.get("source_type") in {"youtube", "scene_clip"}
        )
        if not is_aroll_row:
            path = str(row.get("broll_path") or row.get("selected_path") or "")
            if _is_aroll_item({"path": path, "source": row.get("source", "")}):
                is_aroll_row = True
        if is_aroll_row:
            aroll_used += 1
        else:
            broll_used += 1
            reason = str(row.get("selected_reason") or row.get("fallback_reason") or "broll_fill")
            if reason and reason not in broll_reasons:
                broll_reasons.append(reason)
    total_clips = max(1, aroll_used + broll_used)
    missing_reason = ""
    if safe_candidates and aroll_used < 1:
        missing_reason = "youtube_aroll_not_selected_despite_safe_candidates"
    elif candidates and not safe_candidates:
        missing_reason = "youtube_candidates_blocked_by_risk_or_download"
    elif not candidates:
        meta = download_meta if isinstance(download_meta, dict) else {}
        missing_reason = str(meta.get("ytdlp_missing_reason") or "no_youtube_candidates_in_pool")
    broll_used_reason = "aroll_gap_fill" if broll_used > 0 and aroll_used > 0 else (
        "broll_primary" if broll_used > 0 and aroll_used == 0 else "none"
    )
    return {
        "youtube_aroll_candidate_count": len(candidates),
        "youtube_aroll_safe_candidate_count": len(safe_candidates),
        "youtube_aroll_used_count": aroll_used,
        "aroll_used_count": aroll_used,
        "broll_used_count": broll_used,
        "aroll_coverage_ratio": round(aroll_used / total_clips, 3),
        "broll_used_reason": broll_used_reason,
        "broll_used_reasons": broll_reasons[:8],
        "youtube_aroll_missing_reason": missing_reason,
        "aroll_candidate_count": len(candidates),
        "safe_aroll_candidate_count": len(safe_candidates),
        "aroll_first_mode": bool(aroll_first_mode),
    }


def _is_aroll_item(item: Dict[str, Any]) -> bool:
    """YouTube 원본·scene_clip(추출 컷) 등 A-roll 후보."""
    if _is_youtube_aroll_item(item):
        return True
    src = str(item.get("source") or "")
    if src.startswith("scene_clip:"):
        return True
    if str(item.get("broll_category") or "") == "scene_clip":
        return True
    return False


def _aroll_safe(item: Dict[str, Any]) -> bool:
    return _youtube_aroll_safe(item)


def _aroll_pool_from(pool: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [x for x in pool if _is_aroll_item(x) and _aroll_safe(x)]


def _aroll_blocks_consecutive(
    item: Dict[str, Any],
    *,
    prev_selected_path: Optional[str],
    prev_clip_identity: Optional[str] = None,
) -> bool:
    """동일 clip(path+start/end/id) 연속만 차단; 다른 scene_clip은 허용."""
    from visual_rhythm import asset_clip_identity, is_same_clip_repeat

    ident = asset_clip_identity(item)
    if prev_clip_identity and is_same_clip_repeat(prev_clip_identity, item):
        return True
    if prev_clip_identity and prev_clip_identity == ident:
        return True
    return False


def _apply_category_meta_to_row(
    row: Dict[str, Any],
    asset: Dict[str, Any],
    topic_meta: Dict[str, Any],
    *,
    is_aroll: bool = False,
) -> None:
    """A-roll은 topic category로 집계; B-roll generic fallback과 분리."""
    primary = str(topic_meta.get("topic_primary_category") or "generic")
    allowed = set(topic_meta.get("allowed_categories") or [])
    if is_aroll:
        cat = "generic"
        if classify_asset_category_from_index:
            try:
                cat = str(classify_asset_category_from_index(asset) or "generic")
            except Exception:
                cat = "generic"
        if cat == "generic" and primary != "generic":
            cat = primary
        row["asset_category"] = cat
        row["matched_topic_category"] = primary if cat == primary or cat in allowed else cat
        row["category_fallback_generic"] = False
        row["is_aroll"] = True
        return
    if annotate_selected_asset_category_from_index:
        try:
            enriched = annotate_selected_asset_category_from_index(
                asset,
                pool_meta={**topic_meta, "used_generic_fallback": False},
            )
            row["asset_category"] = enriched.get("asset_category")
            row["matched_topic_category"] = enriched.get("matched_topic_category")
            row["category_fallback_generic"] = bool(enriched.get("category_fallback_generic"))
            row["rejected_by_category"] = bool(enriched.get("rejected_by_category"))
        except Exception:
            pass


def _apply_rhythm_meta_to_row(
    row: Dict[str, Any],
    asset: Dict[str, Any],
    plan: Dict[str, Any],
    planned_duration: float,
    *,
    cursor: float = 0.0,
) -> None:
    from visual_rhythm import (
        asset_clip_identity,
        compute_visual_rhythm_score,
        is_high_motion_asset,
        is_static_asset,
        target_clip_duration_for_role,
    )

    clip_role = str(plan.get("clip_role") or "body")
    target_dur = float(plan.get("target_clip_duration") or target_clip_duration_for_role(clip_role))
    row["clip_role"] = clip_role
    row["target_clip_duration"] = round(target_dur, 3)
    row["actual_clip_duration"] = round(float(planned_duration), 3)
    row["trim_reason"] = str(asset.get("trim_reason") or plan.get("trim_reason") or f"{clip_role}_rhythm")
    row["clip_identity"] = asset_clip_identity(asset)
    row["is_static_clip"] = bool(is_static_asset(asset))
    row["hook_motion_score"] = 78 if is_high_motion_asset(asset) else (35 if row["is_static_clip"] else 65)
    row["hook_visual_score"] = float(asset.get("hook_visual_score") or 0.0)
    row["visual_rhythm_score"] = compute_visual_rhythm_score(row)
    row["start"] = float(plan.get("start") or cursor)
    sid = str(asset.get("video_id") or asset.get("source_id") or "")
    if sid:
        row["source_id"] = sid


def _try_pick_aroll(
    pool: List[Dict[str, Any]],
    *,
    scene_plan: Dict[str, Any],
    scene_duration: float,
    usage_counts: Dict[str, int],
    prev_selected_path: Optional[str],
    recent_paths: List[str],
    prev_clip_identity: Optional[str] = None,
    hook_history: Optional[Dict[str, List[str]]] = None,
) -> Optional[Dict[str, Any]]:
    """A-roll(YouTube·scene_clip) 우선 선택. B-roll보다 먼저 호출."""
    from hook_visual_history import hook_history_penalty
    from visual_rhythm import HOOK_VISUAL_MODE, is_dark_visual_asset, score_hook_visual_asset

    clip_role = str(scene_plan.get("clip_role") or "body")
    hist = hook_history or {}
    hook_source_ids = [str(x) for x in (scene_plan.get("hook_segment_source_ids") or []) if str(x).strip()]
    hook_stems = [str(x) for x in (scene_plan.get("hook_segment_stems") or []) if str(x).strip()]
    aroll_pool = _aroll_pool_from(pool)
    if not aroll_pool:
        return None
    if clip_role == "hook":
        enriched: List[Dict[str, Any]] = []
        for raw in aroll_pool:
            row = dict(raw)
            bp = _broll_brightness_profile(row)
            row["brightness_profile"] = bp
            enriched.append(row)
        non_dark = [x for x in enriched if not is_dark_visual_asset(x)]
        aroll_pool = non_dark if non_dark else enriched
    recent_stems = [broll_asset_stem_key_from_index(p) if broll_asset_stem_key_from_index else Path(p).stem for p in recent_paths]
    prev_sid = broll_asset_source_id_key_from_index({"path": prev_selected_path}) if prev_selected_path and broll_asset_source_id_key_from_index else None
    scored: List[Tuple[int, Dict[str, Any]]] = []
    for item in aroll_pool:
        if _aroll_blocks_consecutive(
            item,
            prev_selected_path=prev_selected_path,
            prev_clip_identity=prev_clip_identity,
        ):
            continue
        path = str(item.get("path") or item.get("local_path") or "")
        if int(usage_counts.get(path, 0) or 0) >= int(MAX_SAME_ASSET_USES) and len(aroll_pool) > 1:
            continue
        item = dict(item)
        if not item.get("brightness_profile"):
            item["brightness_profile"] = _broll_brightness_profile(item)
        base, _detail = score_asset_for_scene(item, scene_plan, scene_duration)
        base += SOURCE_SCORE_WEIGHT * (8 if _is_youtube_aroll_item(item) else 6)
        if clip_role == "hook":
            sem = item.get("scene_pick_semantic_relevance_level") or item.get("semantic_relevance_level")
            if str(sem).lower() in {"rejected", "low"}:
                continue
            if base < int(HOOK_MIN_SCENE_SCORE):
                continue
            sid = broll_asset_source_id_key_from_index(item) if broll_asset_source_id_key_from_index else ""
            stem = broll_asset_stem_key_from_index(item) if broll_asset_stem_key_from_index else ""
            if sid and sid in hook_source_ids:
                base -= 55
            if stem and stem in hook_stems:
                base -= 40
            elif stem and hook_stems and any(
                stem.startswith(s[:12]) or s.startswith(stem[:12]) for s in hook_stems if len(s) >= 4
            ):
                base -= 28
        if HOOK_VISUAL_MODE and clip_role == "hook":
            hook_row = score_hook_visual_asset(item, scene_context=scene_plan)
            base += int(float(hook_row.get("hook_visual_score") or 0) * 1.5)
            item["hook_visual_score"] = hook_row.get("hook_visual_score")
            if is_dark_visual_asset(item):
                continue
            if hist:
                base -= int(
                    hook_history_penalty(
                        item,
                        hook_asset_keys=hist.get("hook_asset_keys") or [],
                        hook_visual_tags=hist.get("hook_visual_tags") or [],
                        hook_source_ids=hist.get("hook_source_ids") or [],
                    )
                )
        if diversity_penalty_for_item_from_index:
            div_pen, _notes = diversity_penalty_for_item_from_index(
                item,
                prev_path=prev_selected_path,
                prev_source_id=prev_sid,
                recent_paths=recent_paths,
                recent_stems=recent_stems,
                is_aroll=True,
            )
            div_factor = (
                1.0
                if clip_role == "hook" and HOOK_AROLL_FULL_DIVERSITY
                else AROLL_DIVERSITY_PENALTY_FACTOR
            )
            base -= int(div_pen * div_factor)
        scored.append((base, item))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    picked = dict(scored[0][1])
    if _is_youtube_aroll_item(picked):
        picked["source_type"] = "youtube"
    elif str(picked.get("source", "")).startswith("scene_clip:"):
        picked["source_type"] = "scene_clip"
    else:
        picked["source_type"] = _asset_source_type_label(picked)
    picked["is_aroll"] = True
    picked["scene_match_score"] = scored[0][0]
    picked["scene_match_detail"] = {
        "score": scored[0][0],
        "reasons": ["aroll_priority"],
        "selected_reason": "aroll_priority",
    }
    path = str(picked.get("path") or picked.get("local_path") or "")
    usage_counts[path] = usage_counts.get(path, 0) + 1
    return picked


def _try_pick_youtube_aroll(
    pool: List[Dict[str, Any]],
    *,
    scene_plan: Dict[str, Any],
    scene_duration: float,
    usage_counts: Dict[str, int],
    prev_selected_path: Optional[str],
    recent_paths: List[str],
) -> Optional[Dict[str, Any]]:
    return _try_pick_aroll(
        pool,
        scene_plan=scene_plan,
        scene_duration=scene_duration,
        usage_counts=usage_counts,
        prev_selected_path=prev_selected_path,
        recent_paths=recent_paths,
    )


def _broll_brightness_profile(item: Dict[str, Any]) -> Dict[str, Any]:
    if broll_brightness_profile_from_index is not None:
        try:
            return dict(broll_brightness_profile_from_index(item))
        except Exception:
            pass
    return {"dark_tags": [], "bright_tags": [], "dark_penalty": 0.0, "brightness_bonus": 0.0, "black_screen_risk": False}


def _summarize_selected_broll_darkness(visual_assets: Dict[str, Any]) -> Dict[str, Any]:
    rows = []
    for key in ("line_level_placement_report", "scene_selection_report", "scene_broll_plan_rendered"):
        raw = visual_assets.get(key)
        if isinstance(raw, list):
            rows.extend(x for x in raw if isinstance(x, dict))
    seen: Set[str] = set()
    dark_count = 0
    black_count = 0
    bright_count = 0
    total = 0
    for row in rows:
        path = str(row.get("selected_path") or row.get("broll_path") or "").strip()
        if not path or path in seen:
            continue
        seen.add(path)
        total += 1
        profile = row.get("brightness_profile") if isinstance(row.get("brightness_profile"), dict) else {}
        dark_tags = [str(x) for x in profile.get("dark_tags", [])] if profile else []
        bright_tags = [str(x) for x in profile.get("bright_tags", [])] if profile else []
        if dark_tags:
            dark_count += 1
        if bool(profile.get("black_screen_risk")) or "black_screen_risk" in dark_tags:
            black_count += 1
        if bright_tags:
            bright_count += 1
    return {
        "selected_asset_count": total,
        "dark_asset_count": dark_count,
        "black_risk_asset_count": black_count,
        "bright_asset_count": bright_count,
        "dark_asset_ratio": round(dark_count / max(1, total), 3),
    }


def _semantic_fields_from_pick(source: Dict[str, Any], scene_plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """B-roll 선택 결과에서 semantic 리포트 필드 추출."""
    if evaluate_semantic_relevance_from_index is not None and scene_plan is not None:
        if not source.get("scene_pick_topic_visual_profile"):
            try:
                sem = evaluate_semantic_relevance_from_index(source, scene_plan)
                return {
                    "topic_visual_profile": sem.get("topic_visual_profile", ""),
                    "forbidden_tag_hits": list(sem.get("forbidden_tag_hits") or []),
                    "allowed_tag_hits": list(sem.get("allowed_tag_hits") or []),
                    "semantic_relevance_level": sem.get("semantic_relevance_level", ""),
                    "reject_reason": sem.get("reject_reason", ""),
                    "selected_reason": str(source.get("scene_pick_selected_reason") or source.get("selected_reason") or ""),
                }
            except Exception:
                pass
    return {
        "topic_visual_profile": str(source.get("scene_pick_topic_visual_profile") or source.get("topic_visual_profile") or ""),
        "forbidden_tag_hits": list(source.get("scene_pick_forbidden_tag_hits") or source.get("forbidden_tag_hits") or []),
        "allowed_tag_hits": list(source.get("scene_pick_allowed_tag_hits") or source.get("allowed_tag_hits") or []),
        "semantic_relevance_level": str(
            source.get("scene_pick_semantic_relevance_level") or source.get("semantic_relevance_level") or ""
        ),
        "reject_reason": str(source.get("scene_pick_reject_reason") or source.get("reject_reason") or ""),
        "selected_reason": str(source.get("scene_pick_selected_reason") or source.get("selected_reason") or ""),
    }


def _summarize_selected_broll_semantic(visual_assets: Dict[str, Any]) -> Dict[str, Any]:
    if summarize_broll_semantic_selection_from_index is None:
        return {
            "selected_asset_count": 0,
            "forbidden_broll_count": 0,
            "semantic_mismatch_count": 0,
            "forbidden_broll_ratio": 0.0,
            "semantic_relevance_warnings": [],
        }
    rows: List[Dict[str, Any]] = []
    for key in ("line_level_placement_report", "scene_selection_report", "scene_broll_plan_rendered", "scene_broll_plan"):
        raw = visual_assets.get(key)
        if isinstance(raw, list):
            rows.extend(x for x in raw if isinstance(x, dict))
    return summarize_broll_semantic_selection_from_index(rows)


def _summarize_selected_broll_category(visual_assets: Dict[str, Any]) -> Dict[str, Any]:
    if summarize_broll_category_selection_from_index is None:
        return {
            "topic_primary_category": "",
            "topic_secondary_categories": [],
            "selected_asset_category_counts": {},
            "category_mismatch_count": 0,
            "generic_fallback_ratio": 0.0,
            "selected_asset_count": 0,
        }
    rows: List[Dict[str, Any]] = []
    for key in ("line_level_placement_report", "scene_selection_report", "scene_broll_plan_rendered", "scene_broll_plan"):
        raw = visual_assets.get(key)
        if isinstance(raw, list):
            rows.extend(x for x in raw if isinstance(x, dict))
    topic_meta = visual_assets.get("broll_topic_category_meta")
    if not isinstance(topic_meta, dict):
        topic_meta = {}
    return summarize_broll_category_selection_from_index(rows, topic_meta)


def collect_broll_paths_from_visual_assets(visual_assets: Dict[str, Any]) -> List[str]:
    paths: List[str] = []
    seen: Set[str] = set()
    for key in ("line_level_placement_report", "scene_broll_plan_rendered", "scene_selection_report", "scene_broll_plan"):
        raw = visual_assets.get(key)
        if not isinstance(raw, list):
            continue
        for row in raw:
            if not isinstance(row, dict):
                continue
            p = str(row.get("broll_path") or row.get("selected_path") or row.get("path") or "").strip()
            if p and p not in seen:
                seen.add(p)
                paths.append(p)
    return paths


def load_cross_run_recent_broll_paths(*, limit: Optional[int] = None) -> List[str]:
    cap = int(limit if limit is not None else CROSS_RUN_BROLL_HISTORY_N)
    try:
        data = load_json(RECENT_BROLL_PATHS_JSON) or {}
        raw = data.get("paths") or []
        if not isinstance(raw, list):
            return []
        out: List[str] = []
        seen: Set[str] = set()
        for p in reversed(raw):
            s = str(p).strip()
            if not s or s in seen:
                continue
            seen.add(s)
            out.append(s)
            if len(out) >= cap:
                break
        out.reverse()
        return out
    except Exception:
        return []


def append_recent_broll_paths(paths: Sequence[str]) -> None:
    if not paths:
        return
    try:
        data = load_json(RECENT_BROLL_PATHS_JSON) or {}
        existing = [str(x).strip() for x in (data.get("paths") or []) if str(x).strip()]
        seen = set(existing)
        for p in paths:
            s = str(p).strip()
            if s and s not in seen:
                existing.append(s)
                seen.add(s)
        keep = max(CROSS_RUN_BROLL_HISTORY_N * 3, 200)
        existing = existing[-keep:]
        save_json(
            RECENT_BROLL_PATHS_JSON,
            {"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "paths": existing},
        )
    except Exception as exc:
        print(f"⚠️ recent_broll_paths 기록 실패: {exc}")


def append_recent_video_record(entry: Dict[str, Any]) -> None:
    """최근 제작 성공 영상 목록(최대 100)."""
    try:
        cur = load_json(RECENT_VIDEOS_JSON) or {}
        items = list(cur.get("items") or [])
        items.append(entry)
        items = items[-100:]
        save_json(RECENT_VIDEOS_JSON, {"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "items": items})
        print("📼 recent_videos 기록 완료")
        try:
            from db import try_record_video

            try_record_video(entry)
        except Exception as db_exc:
            print(f"⚠️ SQLite 영상 기록 실패(무시): {db_exc}")
    except Exception as exc:
        print(f"⚠️ recent_videos 기록 실패: {exc}")


def print_recent_videos_cli() -> None:
    data = load_json(RECENT_VIDEOS_JSON) or {}
    items = list(data.get("items") or [])
    print("\n" + "=" * 72)
    print(f"📼 최근 제작 영상 ({len(items)}건, 최대 100건 유지)")
    print("=" * 72)
    for it in reversed(items[-20:]):
        print(f"- #{it.get('original_index')} {it.get('topic', '')[:40]} | {it.get('quality_status')} | {it.get('created_at', '')}")
        print(f"  {it.get('video_path', '')}")
    print("=" * 72 + "\n")


def run_preflight_persist_candidate(index: int, candidates_path: Optional[Path] = None) -> Dict[str, Any]:
    """후보 JSON에서 index 항목을 deep preflight 후 저장."""
    p = candidates_path or LATEST_CANDIDATES_JSON
    payload = load_json(p)
    if not payload or not isinstance(payload.get("candidates"), list):
        raise RuntimeError(f"후보 파일 없음: {p}")
    cand_list = list(payload["candidates"])
    target: Optional[Dict[str, Any]] = None
    for c in cand_list:
        if int(c.get("original_index", -1)) == int(index):
            target = c
            break
    if target is None and 1 <= int(index) <= len(cand_list):
        target = cand_list[int(index) - 1]
    if not target:
        raise RuntimeError(f"후보 번호 {index} 없음")
    topic_core = {k: v for k, v in target.items() if k not in {"scores", "search_queries", "asset_preflight"}}
    print(f"🔎 소스검사 시작: {index}번 {topic_core.get('topic', '')[:50]}")
    pf = preflight_topic_assets(topic_core, deep=True)
    merged = dict(target)
    merged["asset_preflight"] = pf
    merged = attach_monetization_to_topic(merged)
    merged["scores"] = _candidate_scores_blob(merged)
    merged["success_prediction"] = predict_topic_success(
        merged,
        historical_data=snapshot_success_historical_data(),
    )
    replaced = False
    for i, c in enumerate(cand_list):
        oi = int(c.get("original_index") or 0)
        if oi == int(index) or (oi == 0 and i + 1 == int(index)):
            cand_list[i] = merged
            replaced = True
            break
    if not replaced and 1 <= int(index) <= len(cand_list):
        cand_list[int(index) - 1] = merged
    payload["candidates"] = cand_list
    payload["preflight_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_json(p, payload)
    if p == LATEST_CANDIDATES_JSON:
        try:
            state_path = Path(__file__).resolve().parent / "state" / "todayddm_candidates.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            save_json(state_path, payload)
        except Exception as exc:
            print(f"⚠️ state 후보 동기화 실패(무시): {exc}")
    print(f"✅ 소스검사 완료: asset_ready={pf.get('asset_ready_score')} {pf.get('asset_ready_level')}")
    pf = dict(pf)
    pf["topic"] = str(topic_core.get("topic", ""))
    return pf


def snapshot_success_historical_data() -> Dict[str, Any]:
    """승률 예측용: 최근 실패 주제·최근 제작 주제 스냅샷."""
    failed_topics: List[str] = []
    recent_video_topics: List[str] = []
    make = load_json(LATEST_MAKE_RESULT_JSON) or {}
    for row in make.get("failed_for_retry") or []:
        if isinstance(row, dict):
            t = str(row.get("topic", "") or "").strip()
            if t:
                failed_topics.append(t)
    for it in make.get("items") or []:
        if isinstance(it, dict) and it.get("status") == "failed":
            ft = str(it.get("topic", "") or "").strip()
            if ft and ft not in failed_topics:
                failed_topics.append(ft)
    recent = load_json(RECENT_VIDEOS_JSON) or {}
    for it in list(recent.get("items") or [])[-40:]:
        if isinstance(it, dict):
            t = str(it.get("topic", "") or "").strip()
            if t:
                recent_video_topics.append(t)
    return {"failed_topics": failed_topics, "recent_video_topics": recent_video_topics}


def _candidate_scores_blob(t: Dict[str, Any]) -> Dict[str, Any]:
    keys = [
        "freshness_score",
        "platform_score",
        "viral_score",
        "ctr_score",
        "resource_score",
        "youtube_view_score",
        "youtube_comment_score",
        "youtube_recency_score",
        "youtube_velocity_score",
        "youtube_metric_score",
        "monetization_score",
        "total_score",
    ]
    out = {k: int(t.get(k, 0) or 0) for k in keys}
    mon = t.get("monetization")
    if isinstance(mon, dict) and "monetization_score" in mon:
        out["monetization_score"] = int(mon.get("monetization_score", 0) or 0)
    out["total_score"] = resolve_canonical_total_score(t)
    if t.get("original_total_score") is not None:
        try:
            out["original_total_score"] = int(t.get("original_total_score") or 0)
        except (TypeError, ValueError):
            out["original_total_score"] = 0
    return out


def enrich_candidate_for_storage(
    topic: Dict[str, Any],
    original_index: int,
    *,
    historical_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    t = normalize_topic_candidate(dict(topic))
    t = attach_monetization_to_topic(t)
    pf = preflight_topic_assets(t, deep=False)
    t["original_index"] = int(original_index)
    t["scores"] = _candidate_scores_blob(t)
    t["search_queries"] = {
        "real_scene_search_queries": _as_str_list(t.get("real_scene_search_queries"), 20),
        "visual_search_queries": _as_str_list(t.get("visual_search_queries"), 20),
        "pexels_queries": _as_str_list(t.get("pexels_queries"), 20),
        "article_search_queries": _as_str_list(t.get("article_search_queries"), 20),
    }
    t["asset_preflight"] = pf
    hist = historical_data if historical_data is not None else snapshot_success_historical_data()
    t["success_prediction"] = predict_topic_success(t, historical_data=hist)
    return t


def build_latest_candidates_payload(
    trend_pack: Dict[str, Any],
    candidates: List[Dict[str, Any]],
    keyword: str = "",
    cluster_stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    trimmed = candidates[:TOTAL_RECOMMEND_TOPICS]
    hist = snapshot_success_historical_data()
    enriched = [enrich_candidate_for_storage(c, i + 1, historical_data=hist) for i, c in enumerate(trimmed)]
    out: Dict[str, Any] = {
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "keyword": keyword or "",
        "count": len(enriched),
        "trend_pack": trend_pack,
        "candidates": enriched,
    }
    if cluster_stats:
        out["cluster_stats"] = cluster_stats
    return out


def save_latest_candidates_file(
    trend_pack: Dict[str, Any],
    candidates: List[Dict[str, Any]],
    keyword: str = "",
    cluster_stats: Optional[Dict[str, Any]] = None,
) -> Path:
    payload = build_latest_candidates_payload(trend_pack, candidates, keyword=keyword, cluster_stats=cluster_stats)
    save_json(LATEST_CANDIDATES_JSON, payload)
    try:
        from db import try_record_candidates_payload

        try_record_candidates_payload(payload)
    except Exception as exc:
        print(f"⚠️ SQLite 후보 동기화 실패(무시): {exc}")
    return LATEST_CANDIDATES_JSON


def print_candidates_summary(candidates: List[Dict[str, Any]]) -> None:
    print("\n" + "=" * 72)
    print("📋 후보 요약 (번호 / 주제 / 종합 / 소스 / 수익 / 위험 / 제작)")
    print("=" * 72)
    for i, c in enumerate(candidates, 1):
        idx = int(c.get("original_index", 0) or 0) or i
        topic = str(c.get("topic", ""))[:56]
        scores = c.get("scores") if isinstance(c.get("scores"), dict) else {}
        ts = resolve_canonical_total_score(c)
        mon = c.get("monetization") if isinstance(c.get("monetization"), dict) else {}
        if not mon:
            mon = classify_monetization_potential(c)
        ms = int(mon.get("monetization_score", 0) or scores.get("monetization_score", 0) or 0)
        pf = c.get("asset_preflight") or {}
        if not pf:
            pf = preflight_topic_assets(c, deep=False)
        ar = int(pf.get("asset_ready_score", 0) or 0)
        lv = str(pf.get("asset_ready_level", ""))
        cm = pf.get("can_make", True)
        risk = str(c.get("risk_level", ""))
        sp = c.get("success_prediction") if isinstance(c.get("success_prediction"), dict) else None
        if not sp:
            pc = dict(c)
            if not pc.get("asset_preflight"):
                pc["asset_preflight"] = pf
            sp = predict_topic_success(pc, historical_data=snapshot_success_historical_data())
        prob_pct = int(round(float(sp.get("success_probability", 0)) * 100))
        pvr = str(sp.get("predicted_views_range", ""))
        pact = str(sp.get("recommended_action", ""))
        print(f"{idx:2d}. {topic}")
        print(f"    종합 {ts} / 소스 {ar} {lv} / 수익 {ms} / 위험 {risk} / 제작가능 {cm}")
        print(f"    승률 ~{prob_pct}% · 예상조회 {pvr} · 권장 {pact}")
    print("=" * 72 + "\n")


def print_monetization_for_candidate(index: int, path: Optional[Path] = None) -> None:
    """후보 N번 수익성 분석 (텔레그램용 짧은 포맷)."""
    p = path or LATEST_CANDIDATES_JSON
    payload = load_json(p)
    if not payload or not isinstance(payload.get("candidates"), list):
        print(f"❌ 후보 없음: {p}")
        return
    cand = None
    for c in payload["candidates"]:
        if int(c.get("original_index", -1)) == int(index):
            cand = c
            break
    if cand is None and 1 <= int(index) <= len(payload["candidates"]):
        cand = payload["candidates"][int(index) - 1]
    if not cand:
        print(f"❌ 후보 번호 {index} 없음")
        return
    core = {k: v for k, v in cand.items() if k not in {"scores", "search_queries", "asset_preflight"}}
    mon = cand.get("monetization") if isinstance(cand.get("monetization"), dict) else classify_monetization_potential(core)
    print(f"{index}번 수익성 분석")
    print(f"주제: {str(core.get('topic',''))[:60]}")
    print(f"점수 {mon.get('monetization_score')} / 유형 {mon.get('monetization_type')} / 브랜드 {mon.get('brand_safety')}")
    print(f"어필리에이트 가능: {mon.get('affiliate_possible')} / 구매의도 {mon.get('buyer_intent')} / 시리즈 {mon.get('series_score')}")
    if mon.get("recommended_cta"):
        print(f"CTA: {mon.get('recommended_cta')}")
    if mon.get("risk_notes"):
        print(f"주의: {'; '.join(mon['risk_notes'][:4])}")


def print_packaging_for_candidate(index: int, path: Optional[Path] = None) -> None:
    """후보·훅 기반 패키징 미리보기(실제 제작 시에는 대본+CTR로 재생성)."""
    p = path or LATEST_CANDIDATES_JSON
    payload = load_json(p)
    if not payload or not isinstance(payload.get("candidates"), list):
        print(f"❌ 후보 없음: {p}")
        return
    cand = None
    for c in payload["candidates"]:
        if int(c.get("original_index", -1)) == int(index):
            cand = c
            break
    if cand is None and 1 <= int(index) <= len(payload["candidates"]):
        cand = payload["candidates"][int(index) - 1]
    if not cand:
        print(f"❌ 후보 번호 {index} 없음")
        return
    full = dict(cand)
    hook = str(full.get("hook", "") or "")
    why = str(full.get("why_hot", "") or "")
    ctr_stub = {
        "selected_title": str(full.get("topic", ""))[:40],
        "thumbnail_text": str(full.get("topic", ""))[:12],
        "first_line_hook": hook,
        "pinned_comment": str(full.get("comment_trigger", "") or ""),
        "description": why or str(full.get("viewer_click_reason", "") or ""),
        "hashtags": ["#쇼츠", "#핫이슈"],
        "comment_question": str(full.get("comment_trigger", "") or ""),
        "highlight_keywords": list(full.get("highlight_keywords", [])[:5]) if isinstance(full.get("highlight_keywords"), list) else [],
    }
    script_stub = {
        "full_text": " ".join(x for x in [hook, why] if x).strip() or str(full.get("topic", "")),
        "script_lines": [hook] if hook else [str(full.get("topic", ""))[:80]],
    }
    out = generate_packaging_variants(full, script_stub, ctr_stub)
    print(f"{index}번 패키징 추천")
    print(f"주제: {str(full.get('topic', ''))[:60]}")
    print(f"권장 스타일: {out.get('recommended_variant')} — {out.get('reason', '')}")
    for v in out.get("variants") or []:
        if not isinstance(v, dict):
            continue
        print(f"\n[{v.get('style')}] 제목: {v.get('title')}")
        print(f"  첫자막: {v.get('first_caption')}")
        print(f"  썸네일: {v.get('thumbnail_text')} / 고정댓: {str(v.get('pinned_comment', ''))[:70]}")
        print(f"  설명각: {v.get('description_angle')} / 기대효과: {v.get('expected_effect')}")


def print_pd_review_for_candidate(index: int, path: Optional[Path] = None) -> None:
    """저장된 후보만으로 PD 검수 미리보기(대본은 훅·요약 기반 스텁)."""
    p = path or LATEST_CANDIDATES_JSON
    payload = load_json(p)
    if not payload or not isinstance(payload.get("candidates"), list):
        print(f"❌ 후보 없음: {p}")
        return
    cand = None
    for c in payload["candidates"]:
        if int(c.get("original_index", -1)) == int(index):
            cand = c
            break
    if cand is None and 1 <= int(index) <= len(payload["candidates"]):
        cand = payload["candidates"][int(index) - 1]
    if not cand:
        print(f"❌ 후보 번호 {index} 없음")
        return
    full = dict(cand)
    if not full.get("asset_preflight"):
        full["asset_preflight"] = preflight_topic_assets(full, deep=False)
    hook = str(full.get("hook", "") or "")
    why = str(full.get("why_hot", "") or "")
    vcr = str(full.get("viewer_click_reason", "") or "")
    script_stub: Dict[str, Any] = {
        "full_text": " ".join(x for x in [hook, why, vcr] if x).strip() or str(full.get("topic", "")),
        "script_lines": [hook] if hook else [str(full.get("topic", ""))[:90]],
    }
    ctr_stub = {
        "main_title": str(full.get("topic", ""))[:40],
        "first_line_hook": hook,
    }
    mon = full.get("monetization") if isinstance(full.get("monetization"), dict) else None
    sp = full.get("success_prediction") if isinstance(full.get("success_prediction"), dict) else None
    review = critique_video_plan(
        full,
        script_stub,
        ctr_stub,
        full.get("asset_preflight") or {},
        monetization=mon,
        success_prediction=sp,
    )
    print(f"{index}번 PD검수")
    print(f"주제: {str(full.get('topic', ''))[:60]}")
    print(f"PD 점수: {review.get('pd_score')} / 통과제작: {review.get('pass_to_make')} / 결정: {review.get('final_decision')}")
    if review.get("fatal_issues"):
        print("치명 이슈:")
        for x in review["fatal_issues"]:
            print(f"  · {x}")
    if review.get("warnings"):
        print("경고:")
        for x in review["warnings"][:8]:
            print(f"  · {x}")
    print("rewrite_suggestions:")
    print(json.dumps(review.get("rewrite_suggestions") or {}, ensure_ascii=False, indent=2))


def print_success_prediction_for_candidate(index: int, path: Optional[Path] = None) -> None:
    """텔레그램용 짧은 승률 분석."""
    p = path or LATEST_CANDIDATES_JSON
    payload = load_json(p)
    if not payload or not isinstance(payload.get("candidates"), list):
        print(f"❌ 후보 없음: {p}")
        return
    cand = None
    for c in payload["candidates"]:
        if int(c.get("original_index", -1)) == int(index):
            cand = c
            break
    if cand is None and 1 <= int(index) <= len(payload["candidates"]):
        cand = payload["candidates"][int(index) - 1]
    if not cand:
        print(f"❌ 후보 번호 {index} 없음")
        return
    work = dict(cand)
    if not work.get("asset_preflight"):
        work["asset_preflight"] = preflight_topic_assets(work, deep=False)
    sp = work.get("success_prediction") if isinstance(work.get("success_prediction"), dict) else None
    if not sp:
        sp = predict_topic_success(work, historical_data=snapshot_success_historical_data())
    prob_pct = int(round(float(sp.get("success_probability", 0)) * 100))
    print(f"{index}번 승률 분석")
    print(f"주제: {str(work.get('topic', ''))[:60]}")
    print(f"성공 확률: ~{prob_pct}% (모델 휴리스틱)")
    print(f"예상 조회수 구간: {sp.get('predicted_views_range')}")
    print(f"예상 댓글 반응도(상대): {sp.get('predicted_comment_rate')}")
    print(f"예상 리텐션 리스크: {sp.get('predicted_retention_risk')}")
    print(f"권장 액션: {sp.get('recommended_action')}")
    if sp.get("why_might_work"):
        print("잘될 수 있는 이유:")
        for line in sp["why_might_work"][:5]:
            print(f"  · {line}")
    if sp.get("why_might_fail"):
        print("망할 수 있는 이유:")
        for line in sp["why_might_fail"][:6]:
            print(f"  · {line}")


def print_channel_upload_plan_cli(limit: int = 5) -> None:
    """오늘 업로드 우선순위 (짧은 출력)."""
    print_channel_upload_plan(
        LATEST_CANDIDATES_JSON,
        RECENT_VIDEOS_JSON,
        limit=limit,
    )


def generate_followup_topics_from_comments(video_id: str) -> Dict[str, Any]:
    """댓글 기반 후속 소재 — YouTube Comments API 연동 전까지 껍데기(todayddm.comments_followup)."""
    from comments_followup import generate_followup_topics_from_comments as _impl

    return _impl(video_id)


def print_candidate_detail(index: int, path: Optional[Path] = None) -> None:
    p = path or LATEST_CANDIDATES_JSON
    payload = load_json(p)
    if not payload or not isinstance(payload.get("candidates"), list):
        print(f"❌ 후보 파일 없음 또는 형식 오류: {p}")
        return
    cand = None
    for c in payload["candidates"]:
        if int(c.get("original_index", -1)) == int(index):
            cand = c
            break
    if cand is None and 1 <= int(index) <= len(payload["candidates"]):
        cand = payload["candidates"][int(index) - 1]
    if not cand:
        print(f"❌ 번호 {index} 후보를 찾지 못했습니다.")
        return
    if not cand.get("asset_preflight"):
        cand = dict(cand)
        cand["asset_preflight"] = preflight_topic_assets(cand, deep=False)
    canon_ts = resolve_canonical_total_score(cand)
    mon_row = cand.get("monetization") if isinstance(cand.get("monetization"), dict) else {}
    ms = int(mon_row.get("monetization_score", 0) or 0)
    orig_ts = cand.get("original_total_score")
    print("\n" + "=" * 72)
    print(f"🔎 후보 상세 #{int(cand.get('original_index', index))}")
    print("=" * 72)
    print(f"total_score (캐논): {canon_ts} / 수익화 점수: {ms}")
    if orig_ts is not None:
        print(f"original_total_score (수익 블렌드 전): {orig_ts}")
    print(f"topic: {cand.get('topic', '')}")
    print(f"hook: {cand.get('hook', '')}")
    print(f"why_hot: {cand.get('why_hot', '')}")
    print(f"freshness_reason: {cand.get('freshness_reason', '')}")
    print(f"platform_signal: {cand.get('platform_signal', '')}")
    sq = cand.get("search_queries") or {}
    print(f"real_scene_search_queries: {sq.get('real_scene_search_queries', cand.get('real_scene_search_queries', []))}")
    print(f"visual_search_queries: {sq.get('visual_search_queries', cand.get('visual_search_queries', []))}")
    print(f"pexels_queries: {sq.get('pexels_queries', cand.get('pexels_queries', []))}")
    print(f"must_avoid: {cand.get('must_avoid', [])}")
    print("asset_preflight:")
    print(json.dumps(cand.get("asset_preflight", {}), ensure_ascii=False, indent=2))
    sp = cand.get("success_prediction") if isinstance(cand.get("success_prediction"), dict) else None
    if not sp:
        tmp = dict(cand)
        tmp["asset_preflight"] = cand.get("asset_preflight") or preflight_topic_assets(tmp, deep=False)
        sp = predict_topic_success(tmp, historical_data=snapshot_success_historical_data())
    print("success_prediction (승률·구간 예측):")
    print(json.dumps(sp, ensure_ascii=False, indent=2))
    print("=" * 72 + "\n")


def get_preflight_for_topic(topic: Dict[str, Any]) -> Dict[str, Any]:
    existing = topic.get("asset_preflight")
    if isinstance(existing, dict) and existing.get("asset_ready_score") is not None:
        return existing
    return preflight_topic_assets(topic, deep=False)


def should_skip_for_preflight(topic: Dict[str, Any], *, force: bool = False) -> Tuple[bool, str, Dict[str, Any]]:
    """제작 전 차단 여부. force=True면 항상 진행."""
    pf = get_preflight_for_topic(topic)
    if force:
        return False, "", pf
    if not bool(pf.get("can_make", True)):
        return True, "can_make=false", pf
    if int(pf.get("asset_ready_score", 0) or 0) < 40:
        return True, f"asset_ready_score={pf.get('asset_ready_score')}", pf
    return False, "", pf


def save_latest_make_result(payload: Dict[str, Any]) -> Path:
    save_json(LATEST_MAKE_RESULT_JSON, payload)
    return LATEST_MAKE_RESULT_JSON


def retry_failed() -> Dict[str, Any]:
    """latest_make_result.json의 실패 항목만 다시 제작합니다."""
    hist = load_json(LATEST_MAKE_RESULT_JSON) or {}
    cand_payload = load_json(LATEST_CANDIDATES_JSON) or {}
    failed = list(hist.get("failed_for_retry") or [])
    if not failed:
        for it in hist.get("items") or []:
            if it.get("status") == "failed":
                failed.append({
                    "original_index": it.get("original_index"),
                    "topic": it.get("topic", ""),
                    "error": it.get("error", ""),
                    "failed_at": it.get("failed_at", ""),
                })
    if not failed:
        print("✅ 재시도할 실패 항목이 없습니다.")
        return {"retried": [], "ok": True}

    trend_pack = cand_payload.get("trend_pack") or {}
    by_index: Dict[int, Dict[str, Any]] = {}
    for c in cand_payload.get("candidates") or []:
        oi = int(c.get("original_index", 0) or 0)
        if oi:
            by_index[oi] = c

    items: List[Dict[str, Any]] = []
    for row in failed:
        oi = int(row.get("original_index") or 0)
        topic_row = by_index.get(oi)
        if not topic_row:
            print(f"⚠️ 후보 #{oi} 없음 — latest_candidates.json 갱신 후 재시도하세요.")
            items.append({
                "original_index": oi,
                "status": "retry_skipped",
                "error": "candidate_not_found",
            })
            continue
        topic_name = str(topic_row.get("topic", ""))
        print("\n" + "=" * 70)
        print(f"🔁 재시도 #{oi} / {topic_name}")
        print("=" * 70)
        try:
            pipeline_topic = {k: v for k, v in topic_row.items() if k not in {"scores", "search_queries", "asset_preflight"}}
            result = run_one_video(oi, pipeline_topic, trend_pack, force_pd_review=False)
            items.append({
                "original_index": oi,
                "topic": topic_name,
                "status": "success",
                "video_path": result.get("video_path"),
                "quality_report_path": result.get("quality_report_path"),
                "quality_status": result.get("quality_status"),
                "made_at": result.get("made_at"),
                "pd_score": result.get("pd_score"),
                "pd_decision": result.get("pd_decision"),
                "result": result,
            })
        except PDReviewBlock as e:
            rev = e.review
            items.append({
                "original_index": oi,
                "topic": topic_name,
                "status": "skipped_pd_review",
                "pd_score": rev.get("pd_score"),
                "pd_decision": rev.get("final_decision"),
                "pd_review": rev,
                "skip_reason": rev.get("block_reason"),
            })
            print(f"⏭️ PD 검수 스킵(재시도): #{oi} 점수={rev.get('pd_score')}")
        except Exception as exc:
            items.append({
                "original_index": oi,
                "topic": topic_name,
                "status": "failed",
                "error": str(exc),
                "failed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
            print(f"❌ 재시도 실패 #{oi}: {exc}")

    out = {
        "batch_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "retry_failed",
        "items": items,
        "failed_for_retry": [
            x for x in items
            if x.get("status") == "failed"
        ],
    }
    save_latest_make_result(out)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return out


def generate_ctr_metadata(selected_topic: Dict[str, Any], trend_pack: Dict[str, Any]) -> Dict[str, Any]:
    prompt = f"""
너는 한국 쇼츠 CTR 제목 전문가다.

[토픽]
{json.dumps(selected_topic, ensure_ascii=False, indent=2)}

[목표]
- 과장/허위 없이 클릭률 높은 제목, 썸네일 문구, 고정댓글을 만든다.
- 제목은 35자 이내, 쇼츠용으로 강해야 한다.
- 단정/비난/허위는 피한다.
- 궁금증, 대비, 숫자, 반전, 댓글 유도 중 하나 이상을 활용한다.

[출력 JSON]
{{
  "title_candidates": ["제목1", "제목2", "제목3", "제목4", "제목5"],
  "selected_title": "최종 제목",
  "thumbnail_text": "썸네일 8자~14자",
  "first_line_hook": "첫 자막 훅",
  "description": "설명란",
  "hashtags": ["#지금뭐뜸", "#쇼츠", "#핫이슈"],
  "pinned_comment": "고정댓글 질문",
  "comment_question": "영상 마지막 질문",
  "highlight_keywords": ["강조키워드1", "강조키워드2", "강조키워드3"]
}}
"""
    fallback = {
        "title_candidates": [str(selected_topic.get("topic", "오늘 핫토픽"))[:35]],
        "selected_title": str(selected_topic.get("topic", "오늘 핫토픽"))[:35],
        "thumbnail_text": str(selected_topic.get("topic", "지금 뜨는 이유"))[:14],
        "first_line_hook": str(selected_topic.get("hook", "지금 이게 왜 뜨는지 아세요?")),
        "description": "오늘 뜨는 이슈를 빠르게 정리했습니다.",
        "hashtags": ["#지금뭐뜸", "#쇼츠", "#핫이슈"],
        "pinned_comment": "여러분은 어떻게 보시나요?",
        "comment_question": "여러분 생각은 어떤가요?",
        "highlight_keywords": ["핫이슈", "반응", "논란"],
    }
    return ask_gpt_json("CTR 제목 생성", prompt, model="gpt-5-mini", fallback=fallback)  # Patch #62: 단순 작업 다운그레이드


def print_topics(candidates: List[Dict[str, Any]]) -> None:
    print("\n" + "=" * 70)
    print(f"🧠 오늘 추천 핫토픽 {len(candidates)}개")
    print("   원하는 번호를 여러 개 입력하세요. 예: 1,3,6,7,10,20")
    print("=" * 70)
    for i, t in enumerate(candidates, 1):
        print(f"{i:2d}. {t.get('topic', '')}")
        print(f"    Hook: {t.get('hook', '')}")
        print(f"    Why : {t.get('why_hot', '')}")
        print(f"    Type: {t.get('content_type', '')} / Score: {t.get('total_score', 0)} / Risk: {t.get('risk_level', '')} / Stock: {t.get('stock_friendly', True)}")


def select_topics_interactive(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    print_topics(candidates)
    if AUTO_SELECT_TOPICS:
        selected = candidates[:AUTO_SELECT_COUNT]
        print(f"\n🤖 자동 선택: 상위 {len(selected)}개")
        return selected
    raw = input("\n👉 제작할 번호 입력: ").strip()
    if not raw:
        print(f"\n✅ 번호 미입력: 추천 후보 전체 {len(candidates)}개 제작을 시작합니다.")
        return candidates
    indexes: List[int] = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            idx = int(part) - 1
            if 0 <= idx < len(candidates) and idx not in indexes:
                indexes.append(idx)
    return [candidates[i] for i in indexes]


# =========================================================
# 5. ARTICLE / SCRIPT / METADATA
# =========================================================

def is_probably_article_url(url: str) -> bool:
    blocked = ["youtube.com", "youtu.be", "instagram.com", "tiktok.com", "facebook.com", "x.com", "twitter.com", "pinterest."]
    return bool(url) and not any(d in url for d in blocked)


_SOURCE_LEAK_PATTERNS = [
    re.compile(r"```"),
    re.compile(r"</?[a-z][^>]{0,80}>", re.I),
    re.compile(r"\b(?:function|console\.log|document\.|window\.|return|import|export|className|const|let|var)\b", re.I),
    re.compile(r"\bdef\s+[A-Za-z_][A-Za-z0-9_]*\s*\("),
    re.compile(r"\bclass\s+[A-Za-z_][A-Za-z0-9_]*\s*[:({]"),
    re.compile(r"\b(?:python|javascript|typescript|html|css)\s*(?:코드|소스|예제)", re.I),
    re.compile(r"(?:소스코드|source\s+code|코드\s*블록)", re.I),
    re.compile(r"(?:Toggle|Read more|Terms apply|Verification required|목차\s*Toggle)", re.I),
    re.compile(r"(?:api_key|access_token|client_secret|Bearer\s+[A-Za-z0-9._-]+)", re.I),
]

_SCRIPT_META_LEAK_PATTERNS = [
    re.compile(r"(?:입력된|제공된|주어진)\s*(?:토픽|자료|근거|본문|기사|소스|정보)", re.I),
    re.compile(r"(?:제공\s*자료|근거\s*본문|기사\s*본문|본문\s*내용|참고\s*자료)", re.I),
    re.compile(r"(?:보도자료|기사\s*기반|자료\s*기반|검색\s*결과|크롤링|수집된\s*본문)", re.I),
    re.compile(r"(?:확인되지\s*않습니다|알\s*수\s*없습니다|자료만으로\s*확인)", re.I),
    re.compile(r"(?:나무위키|위키백과|wikipedia|namuwiki|CC\s*BY|reCAPTCHA|captcha)", re.I),
    re.compile(r"(?:duration\s*=|views\s*=|댓글\s*쓰기|로그인|공유하기|관련기사)", re.I),
    re.compile(r"([가-힣]{2,})입니다\1?입니다"),
]


def _has_source_leak_text(text: str) -> bool:
    s = str(text or "")
    if not s:
        return False
    return any(p.search(s) for p in _SOURCE_LEAK_PATTERNS + _SCRIPT_META_LEAK_PATTERNS)


def _has_script_meta_leak_text(text: str) -> bool:
    s = str(text or "")
    if not s:
        return False
    return any(p.search(s) for p in _SCRIPT_META_LEAK_PATTERNS)


def _sanitize_article_text_for_script(text: str) -> str:
    """대본 재료로 쓰면 안 되는 코드·UI·광고성 줄을 기사 본문에서 제거."""
    cleaned: List[str] = []
    for raw in re.split(r"(?<=[.!?。！？])\s+|\n+", str(text or "")):
        line = clean_text(raw)
        if not line:
            continue
        if _has_source_leak_text(line):
            continue
        if len(re.findall(r"[{}<>/=;]", line)) >= 6:
            continue
        if len(line) < 18 and re.search(r"(?:로그인|공유|댓글|구독|광고|목차|닫기)$", line):
            continue
        cleaned.append(line)
    return clean_text(" ".join(cleaned))


def extract_article_text(url: str) -> Dict[str, Any]:
    response = request_get(url, timeout=12)
    if response is None:
        return {"url": url, "ok": False, "title": "", "text": "", "error": "request_failed"}
    html = response.text
    article_title = ""
    article_text = ""
    if BS4_AVAILABLE and BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup([
            "script", "style", "noscript", "iframe",
            "pre", "code", "textarea", "form", "nav", "footer", "header",
        ]):
            tag.decompose()
        og_title = soup.find("meta", property="og:title")
        if og_title:
            article_title = clean_text(cast(Optional[str], og_title.get("content", "")))
        elif soup.title:
            article_title = clean_text(soup.title.get_text(" "))
        selectors = ["article", "div#articleBody", "div.article_body", "div.newsct_article", "div#newsct_article", "div.view_text", "section.article_view", "div.news_view"]
        candidates = []
        for sel in selectors:
            for node in soup.select(sel):
                txt = clean_text(node.get_text(" "))
                if len(txt) > 300:
                    candidates.append(txt)
        if candidates:
            article_text = max(candidates, key=len)
        else:
            ps = [clean_text(p.get_text(" ")) for p in soup.find_all("p")]
            ps = [p for p in ps if len(p) > 30]
            article_text = clean_text(" ".join(ps))
    else:
        raw = re.sub(r"<(script|style|noscript|iframe|pre|code|textarea|form).*?</\1>", " ", html, flags=re.I | re.S)
        raw = re.sub(r"<.*?>", " ", raw)
        article_text = clean_text(raw)
    article_text = _sanitize_article_text_for_script(article_text)
    return {"url": url, "ok": bool(article_text), "title": article_title, "text": article_text[:12000], "error": "" if article_text else "empty_text"}


def analyze_topic_keywords(topic: str, hook: str = "", why_hot: str = "") -> Dict[str, Any]:
    """Patch #78-B: 대본 작성 전 토픽 분해 — 핵심 키워드·의도·검색 카테고리 추출.

    GPT-5.5로 토픽을 미리 분해해서:
    - core_subject : 토픽의 주제 단어 (예: 마우스)
    - intent       : 핵심 의도 (예: 가성비 vs 애플 비교)
    - must_keywords: 반드시 본문에 나와야 할 키워드 (예: [추천 모델, 가격대, 단점, 비교 포인트])
    - search_categories: 어떤 종류의 정보 찾아야 할지 (예: [제품 리뷰, 비교표, 사용 후기])
    - search_queries_extra: 토픽별 5~7개 다각도 검색 쿼리

    이 결과를 article_search_queries 강화 + prompt 핵심 키워드 명시에 사용.
    """
    topic = clean_text(str(topic or ""))
    if not topic:
        return {}
    fallback = {
        "core_subject": topic[:30],
        "intent": str(hook or why_hot or topic)[:60],
        "must_keywords": [topic[:20]],
        "search_categories": ["관련 기사", "반응"],
        "search_queries_extra": [f"{topic} 이유", f"{topic} 반응", f"{topic} 기사"],
    }
    prompt = f"""
한국 쇼츠 영상의 토픽을 분해하세요. 이 결과로 기사 검색·대본 작성이 일관되게 진행됩니다.

[토픽]    {topic}
[훅]      {hook or "(없음)"}
[왜 핫]   {why_hot or "(없음)"}

JSON 출력:
{{
  "core_subject": "이 토픽의 주제 단어 (1~2단어, 예: 마우스 / 페라리 / 백플립)",
  "intent": "쇼츠로 보여줄 핵심 의도 한 문장 (예: 가성비 마우스 추천 비교)",
  "must_keywords": [
    "본문에 반드시 자연스럽게 녹여야 할 핵심 키워드 4~6개",
    "토픽의 정체성을 결정하는 단어들 (제품명·인물·사건명·숫자·핵심 비교포인트)",
    "예: 토픽이 '가성비 마우스 vs 애플'이면 → [가성비, 추천 모델, 가격, 애플 매직마우스, 단점]"
  ],
  "search_categories": [
    "이 토픽을 다룰 때 찾아야 할 정보 카테고리 4~5개",
    "예: [제품 리뷰, 가격 비교, 사용자 후기, 단점 분석, 대안 추천]"
  ],
  "search_queries_extra": [
    "토픽별로 정보를 찾는 5~7개의 검색 쿼리",
    "예: '가성비 마우스 추천 2026', '애플 매직마우스 단점', '로지텍 vs 애플 마우스 비교'"
  ]
}}
"""
    return ask_gpt_json(
        "토픽 분해 (대본 사전 분석)",
        prompt,
        model="gpt-5.5",  # Patch #78-B: 토픽 분해는 영상 정확도 좌우 — gpt-5.5
        fallback=fallback,
        required_keys=["core_subject", "must_keywords"],
    )


def _patch78_article_keyword_density(article: Dict[str, Any], must_keywords: List[str]) -> float:
    """기사 본문의 토픽 must_keywords 등장 빈도 (0.0~1.0).

    한 article의 text + title 안에 must_keywords가 얼마나 자주 등장하는지 측정.
    0.05 미만이면 토픽과 무관 → 제외.
    """
    if not must_keywords:
        return 1.0  # keyword 없으면 검증 안 함
    blob = (str(article.get("text", "")) + " " + str(article.get("title", ""))).lower()
    if len(blob) < 50:
        return 0.0
    word_count = max(1, len(blob.split()))
    hits = 0
    for kw in must_keywords:
        if not kw:
            continue
        kw_low = str(kw).lower()
        hits += blob.count(kw_low)
    return hits / word_count


def collect_article_pack(
    selected_topic: Dict[str, Any],
    trend_pack: Dict[str, Any],
    topic_analysis: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    print("\n📰 [근거 수집] 기사/웹 근거 수집 중...")
    queries = [str(q) for q in selected_topic.get("article_search_queries", [])[:5]]
    # Patch #78-C: 토픽 분해 결과의 search_queries_extra를 검색에 추가 (다각도)
    if topic_analysis:
        extra = topic_analysis.get("search_queries_extra") or []
        for q in extra[:7]:
            if q and str(q) not in queries:
                queries.append(str(q))
    if not queries:
        topic = str(selected_topic.get("topic", ""))
        queries = [f"{topic} 오늘 이유", f"{topic} 반응", f"{topic} 기사"]
    search_results: List[Dict[str, str]] = []
    for q in queries:
        for item in ddg_text_search(q, max_results=8, timelimit="m"):
            search_results.append(asdict(item))
    search_results.extend(cast(List[Dict[str, str]], trend_pack.get("sources", [])[:20]))
    urls: List[str] = []
    seen = set()
    for item in search_results:
        url = str(item.get("url", ""))
        if is_probably_article_url(url) and url not in seen:
            seen.add(url)
            urls.append(url)
        if len(urls) >= MAX_ARTICLE_URLS:
            break
    articles = []
    for url in urls:
        article = extract_article_text(url)
        if article.get("ok") and len(str(article.get("text", ""))) > 200:
            articles.append(article)

    # Patch #78-D: 토픽 분해의 must_keywords 기반 키워드 밀도 검증
    # — 밀도 0.05 미만 article은 토픽과 무관 → 제외
    must_kw = (topic_analysis.get("must_keywords") if topic_analysis else None) or []
    if must_kw:
        before = len(articles)
        articles = [a for a in articles if _patch78_article_keyword_density(a, must_kw) >= 0.005]
        dropped = before - len(articles)
        if dropped > 0:
            print(f"📰 [Patch #78] must_keywords 밀도 검증: {dropped}개 article 제외 (토픽과 무관)", flush=True)

    # Patch #31-1B: 토픽 단어 매칭된 article이 부족하면 RAW source(trend_pack.sources)에서 보충
    # — 토픽이 "6호 태풍 장미"같이 GPT가 기사 검색에서 잘 못 찾는 경우, raw source의 title+summary가
    # 그 토픽의 실제 신호. GPT 디테일 추출에 article로 동등하게 주입한다.
    topic = str(selected_topic.get("topic", "")).strip()
    topic_tokens = {tk for tk in re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}", topic) if len(tk) >= 2}
    # Patch #78-D: must_keywords도 토픽 토큰에 추가 (더 정확한 매칭)
    if must_kw:
        for kw in must_kw:
            for tk in re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}", str(kw)):
                if len(tk) >= 2:
                    topic_tokens.add(tk)
    if topic_tokens:
        def _has_topic_match(a: Dict[str, Any]) -> bool:
            blob = str(a.get("text", "")) + " " + str(a.get("title", ""))
            return any(tk in blob for tk in topic_tokens)
        topic_matched = [a for a in articles if _has_topic_match(a)]
        if len(topic_matched) < 3:
            raw_sources = trend_pack.get("sources", []) or []
            fallback_added = 0
            for src in raw_sources:
                if not isinstance(src, dict):
                    continue
                title = str(src.get("title", "") or "").strip()
                summary = str(src.get("summary", "") or "").strip()
                blob = title + " " + summary
                if not any(tk in blob for tk in topic_tokens):
                    continue
                if not (title or summary):
                    continue
                articles.append({
                    "ok": True,
                    "url": str(src.get("url", "") or ""),
                    "title": title[:200],
                    "text": (summary or title)[:2000],
                    "source_type": "trend_raw_fallback",
                })
                fallback_added += 1
                if fallback_added >= 5 or len(articles) >= MAX_ARTICLE_URLS:
                    break
            if fallback_added > 0:
                print(f"📰 [근거] topic_match article {len(topic_matched)}개 부족 → RAW source에서 {fallback_added}개 보충", flush=True)
            else:
                print(f"⚠️ [근거] topic_match article {len(topic_matched)}개 — RAW source에도 topic 매칭 없음 (대본 토픽 이탈 위험)", flush=True)

    return {"selected_urls": urls, "articles": articles, "search_results": search_results[:30]}


def extract_issue_details(selected_topic: Dict[str, Any], article_pack: Dict[str, Any]) -> Dict[str, Any]:
    print("\n🧠 [디테일 추출] 핵심 사실/반응/장면 키워드 추출 중...")
    article_texts = [{"url": a.get("url", ""), "title": a.get("title", ""), "text": str(a.get("text", ""))[:5000]} for a in article_pack.get("articles", [])]
    prompt = f"""
[토픽]
{json.dumps(selected_topic, ensure_ascii=False, indent=2)}

[근거 본문]
{json.dumps(article_texts, ensure_ascii=False, indent=2)}

[임무]
쇼츠 대본에 쓸 수 있는 핵심 디테일과, 문장/장면별로 필요한 시각 자료 키워드를 추출한다.
없는 사실은 만들지 않는다.
영상 리소스 검색에 바로 쓸 수 있도록 scene_visual_keywords는 **극도로 구체적이고 다양하게** 작성한다.
검색어는 다음 원칙을 지킨다.
- 주제의 핵심 명사, 동사, 형용사를 포함한다.
- 관련된 구체적인 장소, 동작, 분위기를 포함한다.
- 최소 3개 이상의 키워드 조합으로 작성한다.
- 각 대본 문장/장면별로 최대 5개 이상의 구체 키워드 조합을 작성한다.
- 행동, 인물, 사물, 장소, 감정, 음식/상품명처럼 영상 내부 자막과 매칭될 단어를 반드시 포함한다.
- 한국어와 영어 키워드를 혼합해 Pexels/YouTube 검색에 모두 대비한다.
예: "huge crowd protest Seoul vertical", "angry people holding signs phone", "close up shocked face reaction", "online comments reaction vertical"

[출력 JSON]
{{
  "core_summary": "핵심 2문장",
  "takeaway_message": "시청자가 영상 끝에서 얻어야 할 명쾌한 핵심 한 줄",
  "unexpected_fact_or_twist": "반전/의외 포인트. 없으면 빈 문자열",
  "facts": ["확인된 사실1", "확인된 사실2"],
  "scene_details": [{{"scene":"장면 설명", "source_url":"근거 URL"}}],
  "public_reactions": ["반응 요약1", "반응 요약2"],
  "safe_phrasing": ["안전 표현"],
  "avoid_phrasing": ["피할 표현"],
  "visual_entities": {{"people":[], "places":[], "objects":[], "actions":[]}},
  "visual_keywords": ["전체 영상 검색어"],
  "scene_visual_keywords": [
    {{"line_index": 0, "keywords": ["first scene keyword vertical close up", "한국어 핵심 장면 검색어", "reaction face phone scrolling"]}},
    {{"line_index": 1, "keywords": ["second scene keyword crowd vertical", "구체 장소 행동 분위기", "slow motion people reaction"]}}
  ],
  "fact_confidence": "high/medium/low",
  "missing_info": []
}}
"""
    fallback = {
        "core_summary": selected_topic.get("why_hot", selected_topic.get("topic", "")),
        "takeaway_message": "핵심은 사람들이 왜 반응하는지입니다.",
        "unexpected_fact_or_twist": "",
        "facts": [],
        "scene_details": [],
        "public_reactions": ["온라인 반응이 갈리고 있습니다."],
        "safe_phrasing": ["확인된 내용 기준으로 정리하면"],
        "avoid_phrasing": ["확인 안 된 단정"],
        "visual_entities": {"people": [], "places": [], "objects": ["phone", "comments"], "actions": ["scrolling"]},
        "visual_keywords": selected_topic.get("visual_search_queries", []),
        "scene_visual_keywords": [
            {"line_index": 0, "keywords": selected_topic.get("pexels_queries", ["people watching phone vertical"])[:3]},
            {"line_index": 1, "keywords": ["online comments reaction", "social media scrolling vertical"]},
        ],
        "fact_confidence": "low",
        "missing_info": [],
    }
    return ask_gpt_json("이슈 디테일/장면 키워드 추출", prompt, model="gpt-5.5", fallback=fallback)  # Patch #78-A: fact 추출 약함 → gpt-5.5로 롤백

def _strip_script_line_prefix(value: str) -> str:
    """쇼츠 자막으로 바로 쓸 수 있게 번호/기호/따옴표/불필요한 꼬리를 제거합니다."""
    line = clean_text(value)
    line = re.sub(r"^\s*[-*•·]+\s*", "", line)
    line = re.sub(r"^\s*\d+[\).:-]\s*", "", line)
    line = line.strip().strip('"').strip("'").strip()
    line = re.sub(r"[😀-🙏🌀-🗿🚀-🛿☀-⛿✀-➿]+", "", line)
    line = clean_text(line)
    return line


def _lines_from_sentence_units(raw: str) -> List[str]:
    """완결 문장 단위만 유지 (글자 수로 쪼개지 않음)."""
    line = _strip_script_line_prefix(clean_text(raw))
    if not line:
        return []
    parts = re.split(r"(?<=[.!?。！？])\s+", line)
    out = [_strip_script_line_prefix(clean_text(p)) for p in parts if clean_text(p)]
    return out if out else [line]


def _split_long_korean_caption(line: str, max_chars: int = 18) -> List[str]:
    """긴 문장을 쇼츠 자막 리듬에 맞게 짧은 줄로 쪼갭니다."""
    line = _strip_script_line_prefix(line)
    if len(line) <= max_chars:
        return [line] if line else []

    # TTS가 끊기면 안 되는 연결 어미 (동참해 + 보세요 등)
    protected_compounds = (
        "해보세요",
        "해주세요",
        "참여해보세요",
        "동참해보세요",
        "참여해보셨",
        "나눠주세요",
    )
    for compound in protected_compounds:
        if compound in line and len(line) <= max_chars + 10:
            return [line]

    break_words = [
        "근데", "하지만", "그런데", "그리고", "결국", "이제", "지금", "여기서",
        "때문에", "이유는", "문제는", "진짜", "더 충격인 건", "소름 돋는 건",
    ]

    chunks: List[str] = []
    current = line

    # 쉼표/마침표 계열 우선 분리
    rough_parts = [x.strip() for x in re.split(r"[,，.。!！?？]\s*", current) if x.strip()]
    if len(rough_parts) > 1:
        for part in rough_parts:
            chunks.extend(_split_long_korean_caption(part, max_chars=max_chars))
        return [x for x in chunks if x]

    # 접속/긴장 단어 앞에서 분리
    for word in break_words:
        idx = current.find(word)
        if 3 <= idx <= len(current) - 3:
            left = current[:idx].strip()
            right = current[idx:].strip()
            if left:
                chunks.extend(_split_long_korean_caption(left, max_chars=max_chars))
            if right and right != current:
                chunks.extend(_split_long_korean_caption(right, max_chars=max_chars))
            return [x for x in chunks if x]

    # 그래도 길면 문자 수 기준으로 안전 분리 (동사 연결부는 분리 금지)
    speech_continuations = ("보세요", "주세요", "하세요", "나요", "까요", "드세요", "세요", "보셨")
    while len(current) > max_chars:
        cut = max_chars
        for i in range(max_chars, max(6, max_chars - 7), -1):
            if i < len(current) and current[i] in " 은는이가을를에의로과와도만부터까지 ":
                cut = i + 1
                break
        remainder = current[cut:].strip()
        if remainder and any(remainder.startswith(p) for p in speech_continuations):
            if len(line) <= max_chars + 12:
                return [line]
            cut = max(6, cut - 4)
            remainder = current[cut:].strip()
            if remainder and any(remainder.startswith(p) for p in speech_continuations):
                return [line]
        chunks.append(current[:cut].strip())
        current = current[cut:].strip()
    if current:
        chunks.append(current)
    return [x for x in chunks if x]


GENERIC_SCRIPT_TEMPLATE_PHRASES: Tuple[str, ...] = (
    "핵심은 그 시점이었습니다",
    "이 지점이 논란입니다",
    "그래서 반응이 갈렸습니다",
    "왜 이렇게 난리일까요",
    "근데 진짜 반전은",
    "여기서 갈렸습니다",
    "문제는 여기서부터",
    "반응이 갈렸습니다",
    "결국 핵심은 이겁니다",
    "댓글로 판단해보세요",
)


def _build_article_script_context(
    selected_topic: Dict[str, Any],
    issue_details: Dict[str, Any],
    article_pack: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """대본 GPT에 넘길 기사·근거 본문 컨텍스트."""
    articles = []
    for article in (article_pack or {}).get("articles", [])[:5]:
        text = clean_text(str(article.get("text", "")))
        if len(text) < 80:
            continue
        articles.append(
            {
                "url": str(article.get("url", "")),
                "title": clean_text(str(article.get("title", ""))),
                "text": text[:6000],
            }
        )
    facts = [clean_text(str(x)) for x in (issue_details.get("facts") or []) if clean_text(str(x))]
    return {
        "topic": clean_text(str(selected_topic.get("topic", ""))),
        "why_hot": clean_text(str(selected_topic.get("why_hot", ""))),
        "articles": articles,
        "core_summary": clean_text(str(issue_details.get("core_summary", ""))),
        "facts": facts[:12],
        "public_reactions": [
            clean_text(str(x)) for x in (issue_details.get("public_reactions") or []) if clean_text(str(x))
        ][:6],
        "unexpected_fact_or_twist": clean_text(str(issue_details.get("unexpected_fact_or_twist", ""))),
        "takeaway_message": clean_text(str(issue_details.get("takeaway_message", ""))),
        "fact_confidence": str(issue_details.get("fact_confidence", "")),
        "missing_info": issue_details.get("missing_info") or [],
    }


def _build_fallback_lines_from_source(
    selected_topic: Dict[str, Any],
    issue_details: Dict[str, Any],
    ctr_pack: Dict[str, Any],
) -> List[str]:
    """기사·토픽에서만 fallback 줄을 구성 (범용 템플릿 문장 없음)."""
    lines: List[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        for piece in _lines_from_sentence_units(raw):
            if piece and piece not in seen and piece not in GENERIC_SCRIPT_TEMPLATE_PHRASES:
                seen.add(piece)
                lines.append(piece)

    hook = clean_text(str(ctr_pack.get("first_line_hook") or selected_topic.get("hook") or ""))
    topic = clean_text(str(selected_topic.get("topic", "")))
    if hook:
        _add(hook)
    elif topic:
        _add(topic)
    for fact in (issue_details.get("facts") or [])[:6]:
        _add(str(fact))
    twist = clean_text(str(issue_details.get("unexpected_fact_or_twist", "")))
    if twist:
        _add(twist)
    for reaction in (issue_details.get("public_reactions") or [])[:3]:
        _add(str(reaction))
    takeaway = clean_text(str(issue_details.get("takeaway_message", "")))
    if takeaway:
        _add(takeaway)
    summary = clean_text(str(issue_details.get("core_summary", "")))
    if summary:
        for part in re.split(r"[.。!！?？]\s*", summary):
            _add(part)
            if len(lines) >= 14:
                break
    return lines[:18]


def _expand_script_from_articles(
    data: Dict[str, Any],
    article_context: Dict[str, Any],
    *,
    reject_hint: str = "",
) -> Dict[str, Any]:
    """MIN_SCRIPT_CHARS 미달 시 기사 본문 근거로 GPT에 대본 보강을 요청."""
    current_lines = [clean_text(str(x)) for x in (data.get("script_lines") or []) if clean_text(str(x))]
    prompt = f"""
너는 쇼츠 대본 작가다. 현재 대본이 너무 짧다.
아래 [기사/근거 본문]의 확인된 사실·숫자·고유명사만 사용해 script_lines를 보강하라.

[현재 대본]
{json.dumps(current_lines, ensure_ascii=False, indent=2)}

[기사/근거 본문]
{json.dumps(article_context, ensure_ascii=False, indent=2)[:14000]}

[보강 규칙]
- 목표: {MIN_SCRIPT_CHARS}~{MAX_SCRIPT_CHARS}자, 8~14줄, **한 줄=완결 문장 한 개** (글자 수로 쪼개지 않음)
- 기사에 없는 사실·숫자·인물은 만들지 않는다
- 범용 상투구·템플릿 문장 금지
- **격식체(~합니다) 또는 해요체(~요/~어요/~예요) OK. 자연스럽게 흘러가면 둘 다 가능**
- **반말·책 문체 "~다" 종결 절대 금지** (~이다/~한다/~된다/~했다/~였다/~봤다 등 책·뉴스 문체 금지)
- **반말·친구체 절대 금지** (~야/~지/~냐/~니/~해봐 등)
- 완결 문장, 조사/접속사로 끝나는 줄 금지
- 마지막 4줄: 결론 → 강조 → 의미 → 자연스러운 마무리 (정형 CTA 강제 X)

[QC 반려 사유]
{reject_hint}

JSON만 출력:
{{
  "script_lines": ["자막 줄"],
  "included_facts": ["반영한 확인 사실"],
  "full_text": "script_lines 연결",
  "hook": "첫 줄",
  "ending": "결말 줄",
  "cta": "마지막 CTA"
}}
"""
    fallback = dict(data)
    fallback["script_lines"] = current_lines or _build_fallback_lines_from_source(
        {"topic": article_context.get("topic", ""), "hook": article_context.get("why_hot", "")},
        {
            "facts": article_context.get("facts", []),
            "takeaway_message": article_context.get("takeaway_message", ""),
            "unexpected_fact_or_twist": article_context.get("unexpected_fact_or_twist", ""),
            "core_summary": article_context.get("core_summary", ""),
            "public_reactions": article_context.get("public_reactions", []),
        },
        {},
    )
    # Patch #48: gpt-5.5 필수 유지 (temperature는 #46-B kwargs 분기로 자동 제거)
    expanded = ask_gpt_json("기사 근거 대본 보강", prompt, model="gpt-5.5", fallback=fallback)  # Patch #42 + #48
    # Patch #48-B: gpt-5.5 alias key 매핑
    if not expanded.get("script_lines"):
        for _alt_key in ("lines", "script", "paragraphs", "content", "items"):
            _alt_val = expanded.get(_alt_key)
            if not _alt_val:
                continue
            if isinstance(_alt_val, list):
                _list = [str(x).strip() for x in _alt_val if str(x).strip()]
                if _list:
                    expanded["script_lines"] = _list
                    break
            elif isinstance(_alt_val, str):
                import re as _re
                _parts = [s.strip() for s in _re.split(r"[.!?\n。]+", _alt_val) if s.strip()]
                if _parts:
                    expanded["script_lines"] = _parts
                    break
    new_lines = expanded.get("script_lines") or current_lines
    if isinstance(new_lines, list) and new_lines:
        data["script_lines"] = [_strip_script_line_prefix(str(x)) for x in new_lines if _strip_script_line_prefix(str(x))]
    if expanded.get("included_facts"):
        data["included_facts"] = expanded.get("included_facts")
    if expanded.get("full_text"):
        data["full_text"] = clean_text(str(expanded.get("full_text")))
    for key in ("hook", "ending", "cta"):
        if expanded.get(key):
            data[key] = _strip_script_line_prefix(str(expanded.get(key)))
    data["script_expanded_from_articles"] = True
    return data


# ─────────────────────────────────────────────────────
# Patch #53: 대본 후처리 정제 (어미 중복·잘림·반말·의미 반복)
# 2026-06-04 오사카 도톤보리 영상에서 발견된 4가지 문제 대응
# ─────────────────────────────────────────────────────

def _patch53_normalize_ending_duplicates(text: str) -> str:
    """반복된 종결어미 정리: 입니다입니다 → 입니다, 요요 → 요, 다다 → 다."""
    if not text:
        return text
    patterns = [
        (r'입니다\s*입니다', '입니다'),
        (r'입니다\s*다\b', '입니다'),
        (r'(다|요|죠)\s*\1\b', r'\1'),
        (r'어요\s*요\b', '어요'),
        (r'예요\s*요\b', '예요'),
        (r'합니다\s*다\b', '합니다'),
        (r'(하|되|있|없|보)면서\s*요', r'\1면서요'),
    ]
    for pat, rep in patterns:
        text = re.sub(pat, rep, text)
    return text


def _patch53_is_truncated(text: str) -> bool:
    """문장이 잘렸나 — '…' '...' 으로 끝나거나 단일 음절+조사로 끝남."""
    if not text:
        return False
    s = text.rstrip()
    if s.endswith('…') or s.endswith('...') or s.endswith('..'):
        return True
    # 마지막 어절이 1글자 한글이고 종결어미 없으면 잘림
    last_word = s.split()[-1] if s.split() else ''
    if len(last_word) == 1 and re.match(r'[가-힣]$', last_word):
        return True
    # 마지막이 조사·접속사로 끝남 (잘림 가능성)
    TRUNCATE_TAILS = ('에서 신', '에서 새', '에서 한', '에 따', '따라', '으로 인', '에 의')
    for tail in TRUNCATE_TAILS:
        if s.endswith(tail):
            return True
    return False


def _patch53_convert_banmal_to_haeyo(text: str) -> str:
    """문장 끝 반말(~다)을 해요체로 변환. 마지막 종결어미만 처리.

    예: "전해졌다" → "전해졌어요", "발견됐다" → "발견됐어요"
    문장 중간의 연결어미(~며, ~고, ~며서)는 유지.
    """
    if not text:
        return text
    # 마지막 종결만 변환 (긴 패턴 우선)
    REPLACE_END = [
        (r'전해졌다(?=[.!?]?$)', '전해졌어요'),
        (r'알려졌다(?=[.!?]?$)', '알려졌어요'),
        (r'밝혀졌다(?=[.!?]?$)', '밝혀졌어요'),
        (r'발표했다(?=[.!?]?$)', '발표했어요'),
        (r'언급했다(?=[.!?]?$)', '언급했어요'),
        (r'시작했다(?=[.!?]?$)', '시작했어요'),
        (r'된\s*것으로\s*보인다(?=[.!?]?$)', '된 것으로 보여요'),
        (r'된\s*것으로\s*전해졌다(?=[.!?]?$)', '된 것으로 전해졌어요'),
        (r'는\s*것으로\s*전해졌다(?=[.!?]?$)', '는 것으로 전해졌어요'),
        (r'입은\s*것으로\s*전해졌다(?=[.!?]?$)', '입은 것으로 전해졌어요'),
        # 일반 종결어미 (어절 마지막에 붙은 경우)
        (r'됐다(?=[.!?]?$)', '됐어요'),
        (r'했다(?=[.!?]?$)', '했어요'),
        (r'였다(?=[.!?]?$)', '였어요'),
        (r'봤다(?=[.!?]?$)', '봤어요'),
        (r'갔다(?=[.!?]?$)', '갔어요'),
        (r'왔다(?=[.!?]?$)', '왔어요'),
        (r'있다(?=[.!?]?$)', '있어요'),
        (r'없다(?=[.!?]?$)', '없어요'),
        (r'이다(?=[.!?]?$)', '이에요'),
        (r'아니다(?=[.!?]?$)', '아니에요'),
        (r'된다(?=[.!?]?$)', '돼요'),
        (r'한다(?=[.!?]?$)', '해요'),
        (r'간다(?=[.!?]?$)', '가요'),
        (r'온다(?=[.!?]?$)', '와요'),
        (r'준다(?=[.!?]?$)', '줘요'),
        (r'만든다(?=[.!?]?$)', '만들어요'),
        (r'받는다(?=[.!?]?$)', '받아요'),
    ]
    for pat, rep in REPLACE_END:
        text = re.sub(pat, rep, text)
    return text


_PATCH53_JOSA = frozenset({
    '에서', '에게', '에서는', '하면', '이지만', '이라는', '으로', '에는', '에서도',
    '이다', '이며', '이고', '하지만', '그리고', '또한', '이번', '결국', '핵심',
})


def _patch53_semantic_keywords(s: str) -> frozenset:
    """한국어 의미 키워드 추출 (2글자+ 한글 어절, 흔한 조사·접속사 제외)."""
    tokens = re.findall(r'[가-힣]{2,}', s or '')
    return frozenset(t for t in tokens if t not in _PATCH53_JOSA)


def _patch53_dedup_semantic_similar(lines: List[str], threshold: float = 0.55) -> List[str]:
    """공통 키워드 비율이 threshold 이상이면 후행 라인 제거 (의미 반복 차단)."""
    result: List[str] = []
    for ln in lines:
        kw = _patch53_semantic_keywords(ln)
        if not kw:
            result.append(ln)
            continue
        is_dup = False
        for prev in result:
            prev_kw = _patch53_semantic_keywords(prev)
            if not prev_kw:
                continue
            common = kw & prev_kw
            ratio = len(common) / min(len(kw), len(prev_kw))
            if ratio >= threshold:
                is_dup = True
                break
        if not is_dup:
            result.append(ln)
    return result


_PATCH55_RAW_META_PATTERNS = [
    # GPT가 내부 raw 데이터를 그대로 토해내는 경우
    re.compile(r"\b[a-z_]+\s*=\s*[0-9.]+"),   # duration=244.0, views=721 류
    re.compile(r"\b(?:duration|views|fps|dim|resolution|width|height|score|index)\b\s*[:=]"),
    re.compile(r"\b\d{4}\.\d{2}\.\d{2}\s+(?:방송분|풀버전)"),  # KBS 사랑과전쟁 류 메타
    re.compile(r"토픽\s*메타데이터\s*상"),
    re.compile(r"메타데이터\s*상\s*(?:해당|이|그)"),

    # Patch #57: 한글 번역된 메타데이터 + 무관 토픽 단서
    re.compile(r"\d{2,4}\.\d+\s*초\s*분량"),   # "244.0초 분량"
    re.compile(r"\d{2,4}\.\d+\s*초[,，]\s*views"),  # "552.0초, views 275922"
    re.compile(r"조회\s*수?\s*\d{3,}"),  # "조회 수 721"
    re.compile(r"views\s+\d{3,}"),  # "views 275922"
    re.compile(r"\d{3,}\s*에서\s*\d{4,}\s*까지"),  # "721에서 275922까지"
    re.compile(r"BBC\s*(?:코리아|뉴스)\s*지방선거"),  # 무관한 BBC 지방선거 자료
    re.compile(r"민주당\s*\d+\s*곳[·,]\s*국민의힘\s*\d+\s*곳"),  # 무관 정치 자료
    re.compile(r"마곡(?:사이언스파크)?|마곡 W\d+동"),  # 무관 서울 LG 사건
    re.compile(r"강서경찰서|강서구\s*LG"),  # 무관 서울 사건
    re.compile(r"인벤의?\s*['\"']?MASAKRE"),  # 무관 다른 게임
    re.compile(r"60대\s*협력업체\s*직원"),  # 무관 사건 단서
    re.compile(r"오전\s*\d{1,2}시\d{1,2}분쯤"),  # "오전 11시18분쯤" — 시간 자료 raw
]


def _patch55_has_raw_metadata(line: str) -> bool:
    """raw 메타데이터 노출(=, 토픽 메타데이터상, 2004.04.09 방송분 등) 감지."""
    if not line:
        return False
    for pat in _PATCH55_RAW_META_PATTERNS:
        if pat.search(line):
            return True
    return False


def _patch53_clean_all(lines: List[str]) -> List[str]:
    """Patch #53 + #55 통합 정제:
    어미 중복 → 잘림 drop → raw 메타 drop → 반말 변환 → 의미 dedup."""
    out: List[str] = []
    for ln in lines:
        if not ln:
            continue
        ln = _patch53_normalize_ending_duplicates(ln)
        if _patch53_is_truncated(ln):
            continue  # 잘린 문장 drop
        if _patch55_has_raw_metadata(ln):
            continue  # Patch #55: GPT가 토해낸 raw 메타데이터 drop
        ln = _patch53_convert_banmal_to_haeyo(ln)
        out.append(ln)
    return _patch53_dedup_semantic_similar(out)


def _postprocess_shorts_script_data(
    data: Dict[str, Any],
    fallback_lines: List[str],
    *,
    script_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """GPT 출력을 자막 형식으로 정리. 템플릿 문장 주입은 하지 않음."""
    hook = _strip_script_line_prefix(str(data.get("hook") or data.get("selected_hook") or ""))
    beats = data.get("beats", [])
    if not isinstance(beats, list):
        beats = []
    script_lines_input = data.get("script_lines", [])
    if not isinstance(script_lines_input, list):
        script_lines_input = []
    ending = _strip_script_line_prefix(str(data.get("ending") or data.get("satisfying_takeaway") or ""))
    cta = _strip_script_line_prefix(str(data.get("cta") or data.get("comment_question") or ""))
    raw_lines = []
    if hook:
        raw_lines.append(hook)
    raw_lines.extend([_strip_script_line_prefix(str(x)) for x in script_lines_input if _strip_script_line_prefix(str(x))])
    if len(raw_lines) < 8:
        raw_lines.extend([_strip_script_line_prefix(str(x)) for x in beats if _strip_script_line_prefix(str(x))])
    if ending:
        raw_lines.append(ending)
    if cta:
        raw_lines.append(cta)
    if not isinstance(raw_lines, list):
        raw_lines = []

    lines: List[str] = []
    forbidden = [
        "했습니다", "라고 합니다", "관계자에 따르면", "현재 상황을 설명", "이번 사건의 원인은",
        "알아보겠습니다", "분석해보면", "첫째", "둘째", "뉴스", "보도에 따르면",
        "출력", "설명", "번호", "제목", "hook", "Hook", "큰 결정을", "내렸습니다",
        "논란이 발생", "한계가 존재", "하고 있습니다", "되고 있습니다", "것으로 보입니다",
        "것으로 알려", "존재합니다", "발생하고",
        # Patch #55: GPT가 prompt 메타·내부 식별자를 그대로 노출하는 케이스 차단
        # (2026-06-05 해먹 영상에서 발견: "토픽 메타데이터상", "참고 기사에는", duration=, views=)
        "메타데이터상", "메타데이터", "토픽 메타데이터", "토픽으로 정리",
        "참고 기사에는", "참고 기사에서", "별도 자료의", "별도 자료에",
        "원본 URL", "업로드일이", "asset_metadata", "프롬프트 출력",
        "duration=", "views=", "fps=", "dim=", "resolution=", "score=",
        "is_raw_source", "platform_signal", "viral_score", "total_score",
        "사실처럼 굳어질",  # "확인 없이 퍼지면 사실처럼 굳어질" 형태의 메타 잔소리
        "출처를 가르는", "출처와 맥락 검증",  # GPT가 영상 부족 시 빠지는 메타 잔소리 패턴

        # ─── Patch #57 (2026-06-05 GOALS/해먹/도톤보리 영상에서 발견) ───
        # 토픽 부정 패턴 — GPT가 자료 부족하면 토픽을 부정함
        "확인되지 않습니다", "확인되지 않아요", "확인 안 됩니다",
        "확인되지 않은", "확인할 수 없습니다", "제공 근거만으로",
        # prompt context 노출
        "제공된 참고 기사", "제공된 토픽 요약", "제공된 자료", "제공된 토픽",
        "토픽의 안전 각도", "안전 각도는", "콘텐츠 타입", "토픽 메타",
        # GPT 검증 잔소리
        "확인 가능한 자료", "확인된 자료를", "확인된 근거를", "확인된 사실 구분",
        "잘못된 정보 리스크", "정보 리스크", "공식 스토어 정보",
        "직접 플레이 기준", "추측이 됩니다", "추측이 됩니다.",
        "검증 습관", "맥락 검증", "출처 확인입니다",
        # 무관 토픽 혼입 단서
        "또 다른 자료는", "또 미국·일본", "별도 자료의 중국",
        # 한글 번역된 메타데이터 (Patch #55 정규식이 못 잡는 한글 번역 형태)
        "조회 수 721", "조회 수 275922", "조회수 차이가 매우",  # 특정 값들 + 비교 패턴

        # ─── Patch #72 (2026-06-06 오동지 영상에서 발견) ───
        # 위키·라이선스 메타 노출
        "나무위키", "위키백과", "위키피디아", "CC BY-NC-SA", "CC BY", "CC0",
        "라이선스 정보", "라이센스 정보", "저작권 표시",
        # 웹페이지 UI 텍스트 (크롤링 결과 섞임)
        "reCAPTCHA", "hCaptcha", "captcha", "캡차",
        "로봇이 아닙니다", "자동 가입 방지", "본인 인증 절차",
        # 크롤링 메타 인용
        "공개 문서에는", "공개 문서에서는", "공개 문서를 보면",
        "안내가 붙어 있어", "안내가 함께 표시", "안내가 노출",
        "온라인 자료 기반", "온라인 자료를 보면", "온라인 자료에서는",
        "표기가 함께 보입니다", "표시가 함께 보입니다",
    ]

    for raw in raw_lines:
        line = _strip_script_line_prefix(str(raw))
        if not line:
            continue
        if any(bad in line for bad in forbidden):
            continue
        for piece in _lines_from_sentence_units(line):
            if piece and piece not in lines:
                lines.append(piece)

    if len(lines) < 8:
        for raw in fallback_lines:
            for piece in _lines_from_sentence_units(str(raw)):
                if piece and piece not in lines:
                    lines.append(piece)
                if len(lines) >= 12:
                    break
            if len(lines) >= 12:
                break

    # M1 정보성 쇼츠: 한 문장=한 TTS/자막 줄
    target_max_lines = 14
    lines = lines[:target_max_lines]
    if len(lines) < 8:
        for raw in fallback_lines:
            for piece in _lines_from_sentence_units(str(raw)):
                if piece and piece not in lines:
                    lines.append(piece)
                if len(lines) >= 8:
                    break
            if len(lines) >= 8:
                break

    lines = [ln for ln in lines if ln not in GENERIC_SCRIPT_TEMPLATE_PHRASES]

    # Patch #53: 어미 중복 정규화 + 잘림 drop + 반말 → 해요체 + 의미 반복 dedup
    lines = _patch53_clean_all(lines)

    cta_words = ["어떻게 생각", "어떻게 보", "여러분", "당신", "댓글", "저장", "판단해"]
    # cta_source가 반말/책 문체 종결(~다/~지/~냐)이면 강제 추가 금지 (해요체·격식체는 OK)
    _CTA_REJECT_RE = re.compile(
        r"(?:이다|아니다|한다|된다|있다|없다|보인다|간다|온다|준다|받는다|만든다"
        r"|했다|였다|됐다|봤다|왔다|갔다|줬다|받았다|만들었다|시작했다"
        r"|이었다|였었다|되었다|있었다|없었다"
        r"|는다|던다|냐|니|지)"
        r"[\.\?\!\s]*$"
    )
    cta_source = cta if cta and not _CTA_REJECT_RE.search(clean_text(cta)) else ""
    if cta_source:
        for piece in _lines_from_sentence_units(cta_source):
            while piece in lines:
                lines.remove(piece)

    lines = lines[:target_max_lines]
    full_text = " ".join(lines)
    if cta_source:
        for piece in _lines_from_sentence_units(cta_source):
            if piece and piece not in lines:
                # 마지막 줄과 토큰 50% 이상 겹치면 중복으로 보고 추가 안 함
                if lines:
                    last_tokens = set(re.findall(r"[가-힣]{2,}", lines[-1]))
                    piece_tokens = set(re.findall(r"[가-힣]{2,}", piece))
                    if last_tokens and piece_tokens:
                        overlap = len(last_tokens & piece_tokens) / max(1, len(piece_tokens))
                        if overlap >= 0.5:
                            continue
                lines.append(piece)
    lines = lines[:target_max_lines]
    # 정형 CTA 강제 append 제거 — 자연스러운 마무리도 OK이므로 강제 끝줄 교체 안 함
    full_text = " ".join(lines)
    if len(full_text) > MAX_SCRIPT_CHARS:
        full_text = full_text[:MAX_SCRIPT_CHARS].rstrip()

    data["script_lines"] = lines
    data["hook"] = hook or (lines[0] if lines else "")
    generic_beats = {"궁금증", "문제", "반전", "해결", "예시", "CTA", "상황", "갈등", "긴장"}
    beat_lines = [_strip_script_line_prefix(str(x)) for x in beats if _strip_script_line_prefix(str(x))]
    if not beat_lines or all(x in generic_beats for x in beat_lines):
        beat_lines = lines[1:-2]
    data["beats"] = beat_lines[:8]
    data["ending"] = ending or (lines[-2] if len(lines) >= 2 else "")
    data["cta"] = cta or (lines[-1] if lines else "")
    data["retention_hooks"] = data.get("retention_hooks") or []
    data["full_text"] = full_text
    data.setdefault("tone", "정보성/궁금증/반전형")
    data.setdefault("risk_notes", "확인된 사실 기반으로 과장 단정은 피함")
    ctx = dict(script_context or {})
    ctx.setdefault("satisfying_takeaway", data.get("satisfying_takeaway") or data.get("ending"))
    ctx.setdefault("takeaway", data.get("satisfying_takeaway") or data.get("ending"))
    return finalize_shorts_script(data, context=ctx, ask_json_fn=ask_gpt_json)


def write_script_simple(
    selected_topic: Dict[str, Any],
    article_pack: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Patch #80: 사람처럼 단순 — 토픽 + 기사 통째로 → GPT가 알아서.

    ChatGPT에 사람이 "이 기사로 쇼츠 대본 작성해줘" 하는 흐름을 그대로.
    - issue_details·topic_analysis·CTR·forbidden 다 우회
    - 기사 본문 15000자까지 그대로 박음
    - 단순 prompt 600자
    """
    topic = clean_text(str(selected_topic.get("topic", "")))
    hook = clean_text(str(selected_topic.get("hook", "")))

    # 기사 본문 통째로 (각 기사 3500자, 총 4개, 최대 14000자)
    articles = (article_pack.get("articles") if isinstance(article_pack, dict) else []) or []
    article_blob_parts = []
    for a in articles[:5]:
        if not isinstance(a, dict): continue
        title = str(a.get("title", "")).strip()
        text = str(a.get("text", "")).strip()
        if not (title or text): continue
        article_blob_parts.append(f"[제목] {title}\n[본문]\n{text[:3500]}")
    article_blob = "\n\n---\n\n".join(article_blob_parts)[:14000]
    if not article_blob:
        article_blob = "(기사 자료 부족 — 토픽과 일반 상식으로만 작성)"

    # ─── Patch #81-B (2026-06-07) ──────────────────────────────────
    # deep-research 검증 기반 prompt:
    #   - hook-early + climax-last (Esquire Korea, Brunch 검증)
    #   - 첫 2~3초 swipe 차단 (YT Korea 공식, Opus.pro 3.3B 분석)
    #   - 70%+ APV retention 목표 (humbleandbrag, Socialinsider 2025)
    # 메타 노출 방지: 나무위키/CC BY-NC-SA/reCAPTCHA 등 명시 금지 (Patch #72 확장)
    # ────────────────────────────────────────────────────────────────
    prompt = f"""다음 기사를 읽고 한국 시청자용 정보 쇼츠 대본을 한 단락(350~500자, 6~9문장)으로 작성하세요.

토픽: {topic}
훅 힌트: {hook or "(자유)"}

[기사 본문]
{article_blob}

[검증된 원칙 — 한국 쇼츠 retention 70%+ 목표]
1) 첫 문장(3초 안에 읽힘, 50자 이내)에 swipe 차단 신호 필수:
   질문(?), 숫자(연도/금액/순위/%), 놀라움 어휘(사실은/의외로/알고 계셨나요),
   단정 종결(입니다/됐어요) 중 하나 이상.
2) 본문 4~6문장에는 기사에 실제로 있는 구체 fact 2개 이상
   (숫자·날짜·이름·금액·장소). 일반론·추상어 금지.
3) 마지막 1~2문장은 climax-last — reveal/관전 포인트/시사점 명시.
   ("핵심은…", "앞으로는…", "주의해야 할 건…", "결국…" 등)
4) 톤: 친구에게 설명하듯 (합니다체 또는 해요체).
   강한 뉴스체("기자입니다", "보도에 따르면", "관계자는") 회피.

[절대 금지 — 1줄만 있어도 영상 폐기]
- "기사 본문을 보내주세요", "제공된 자료", "위에서 언급" 같은 메타 발화
- "확인되지 않습니다", "근거가 부족", "자료가 부족" 같은 토픽 부정
- "나무위키", "위키백과", "CC BY-NC-SA", "reCAPTCHA", "hCaptcha",
  "라이선스", "공개 문서에는", "온라인 자료 기반" 같은 크롤링 메타
- 기사에 없는 사실 창작·추측

JSON 출력:
{{"script_paragraph": "한 단락 전체 대본"}}"""
    fallback = {"script_paragraph": "", "script_lines": [topic[:30] or "정보 쇼츠"]}
    data = ask_gpt_json(
        "수백만 조회수형 쇼츠 대본 작성",  # 같은 role — 기존 로그/모니터링 호환
        prompt,
        model="gpt-5.5",
        fallback=fallback,
    )
    # paragraph 우선 — 한 단락 통째로 받으면 .!? 기준 자동 분할
    paragraph = str(data.get("script_paragraph") or "").strip()
    if not paragraph and isinstance(data.get("script_lines"), list):
        paragraph = " ".join(str(x).strip() for x in data["script_lines"] if x)
    if not paragraph:
        paragraph = data.get("text") or data.get("content") or ""
    # 문장 분할
    lines = _lines_from_sentence_units(paragraph) if paragraph else []
    if not lines:
        lines = [paragraph[:80]] if paragraph else [topic[:30] or "정보 쇼츠"]

    # Patch #53 최소 정제만 — 어미 중복·잘림·반말만. forbidden 80개 안 적용
    lines = [_patch53_normalize_ending_duplicates(ln) for ln in lines if ln]
    lines = [ln for ln in lines if not _patch53_is_truncated(ln)]
    lines = [ln for ln in lines if not _has_source_leak_text(ln)]
    lines = [_patch53_convert_banmal_to_haeyo(ln) for ln in lines]
    lines = _patch53_dedup_semantic_similar(lines)
    if not lines:
        lines = [topic[:30] or "정보 쇼츠"]

    return {
        "script_lines": lines,
        "script_paragraph": paragraph,
        "full_text": " ".join(lines),
        "hook": lines[0] if lines else "",
        "ending": lines[-1] if lines else "",
        "cta": "",
        "included_facts": [],
        "tone": "정보성/심플",
        "risk_notes": "simple_mode",
    }


def write_viral_shorts_script(
    selected_topic: Dict[str, Any],
    issue_details: Dict[str, Any],
    ctr_pack: Dict[str, Any],
    reject_reason: str = "",
    *,
    article_pack: Optional[Dict[str, Any]] = None,
    topic_analysis: Optional[Dict[str, Any]] = None,  # Patch #78-E
) -> Dict[str, Any]:
    # Patch #80: SIMPLE_SCRIPT_MODE=true면 사람처럼 단순 흐름 (기본 ON)
    import os as _os
    if _os.getenv("SIMPLE_SCRIPT_MODE", "true").strip().lower() in ("1", "true", "yes", "y"):
        return write_script_simple(selected_topic, article_pack=article_pack)
    article_context = _build_article_script_context(selected_topic, issue_details, article_pack)
    article_like_context = {
        "article_source": article_context,
        "selected_topic": selected_topic,
        "issue_details": issue_details,
        "ctr_pack": ctr_pack,
        "topic_analysis": topic_analysis,  # Patch #78-E: prompt 빌더에서 사용
    }

    # Patch #37: prompt 8.8KB(28 섹션) → 0.4KB(1 prompt)로 단순화
    # — GPT에게 너무 많은 제약은 오히려 무시 유발. "자연스러운 단락"만 부탁.
    topic_str = str(selected_topic.get("topic", "")).strip() or "주제"
    _articles = (article_pack.get("articles") if isinstance(article_pack, dict) else []) or []
    article_texts_short = "\n\n".join([
        f"제목: {a.get('title','')}\n본문: {str(a.get('text',''))[:1500]}"
        for a in _articles[:4]
        if isinstance(a, dict) and (a.get('text') or a.get('title'))
    ])[:5000]

    # Patch #64: prompt 슬림화 + Patch #78-E: 토픽 분해 결과 주입
    # 토픽 분석 결과(must_keywords·intent)를 prompt에 직접 명시하여 토픽 핵심 키워드 잡기 강화.
    # topic_analysis는 write_viral_shorts_script의 함수 인자로 받음 (None 가능)
    must_kw_text = ""
    intent_text = ""
    if topic_analysis:
        mk = topic_analysis.get("must_keywords") or []
        if mk:
            must_kw_text = "\n⭐ 본문에 반드시 자연스럽게 녹일 핵심 키워드:\n" + "\n".join(f"  - {k}" for k in mk[:6])
        it = topic_analysis.get("intent") or ""
        if it:
            intent_text = f"\n⭐ 쇼츠로 보여줄 핵심 의도: {it}\n"
    prompt = f"""
토픽: "{topic_str}"
{intent_text}{must_kw_text}

이 토픽으로 한국 정보 쇼츠 대본을 한 단락(350~500자, 6~9문장)으로 작성하세요.

[톤]
사람이 자연스럽게 친구에게 설명하듯. 합니다체 (~합니다, ~입니다).
첫 문장은 강한 훅 ("왜?", "의외로", "사실은", "알고 계셨나요?" 등 중 하나).
마지막 문장은 의미·전망·관전 포인트.

[규칙]
- 토픽과 직접 관련된 사실·숫자만 사용. 토픽 외 다른 사건·통계는 절대 인용 금지.
- 기사에 있는 구체 fact (날짜·금액·인원·기관·지역) 2개 이상 자연스럽게 포함.
- 같은 단어 3회 이상 반복 금지.
- 한 문장 40~70자.

[Patch #78-E: fact 우선순위] ★★★
- 위 ⭐ 핵심 키워드와 직접 관련된 fact를 우선 사용.
- 부수 메타데이터(스펙·트림·길이·USB 위치 등)는 본문에 박지 말 것.
- 좋은 fact 예: 가격·인기 모델명·실제 효과·반응 수치
- 나쁜 fact 예: USB 위치·트림 옵션·재생 시간 메타·라이선스 표기
- fact가 토픽 핵심 의도와 연결 안 되면 사용 금지.

[절대 금지]
"~다" 종결 / 명사·감탄사 단독 종결 / 책 문체 / "보세요" "마세요" 명령.
"확인되지 않습니다" "추측이 됩니다" 같은 토픽 부정 금지 — 자료가 부족해도 가능한 범위에서 자연스럽게 작성.
"참고 기사" "제공된 토픽" "메타데이터" "토픽 요약" 같은 내부 단어 노출 금지.
"duration=" "views=" "조회 수 721" "244.0초" 같은 raw 변수·수치 그대로 노출 금지.
"기사 본문을 보내주시면" "작성하겠습니다" 같은 사용자 응대 발화 금지.
"출처 확인이 중요합니다" "맥락 검증" 같은 메타 잔소리 금지.

[기사 발췌]
{article_texts_short or "(기사 자료 없음 — 토픽 자체와 일반 상식으로 자연스럽게 작성)"}

[이전 반려 사유]
{reject_reason or "(없음)"}

JSON 출력:
{{
  "script_paragraph": "한 단락 전체 대본"
}}
"""

    fallback_lines = _build_fallback_lines_from_source(selected_topic, issue_details, ctr_pack)
    if len(fallback_lines) < 4:
        topic = clean_text(str(selected_topic.get("topic", "")))
        if topic:
            fallback_lines = _lines_from_sentence_units(topic)

    fallback = {
        "hook": fallback_lines[0] if fallback_lines else clean_text(str(selected_topic.get("topic", "")))[:18],
        "beats": fallback_lines[1:6],
        "ending": fallback_lines[-2] if len(fallback_lines) >= 2 else "",
        "cta": fallback_lines[-1] if fallback_lines else "",
        "retention_hooks": [],
        "stimulating_point": selected_topic.get("why_hot", selected_topic.get("topic", "")),
        "hook_candidates": fallback_lines[:5],
        "selected_hook": fallback_lines[0] if fallback_lines else "",
        "script_lines": fallback_lines,
        "full_text": " ".join(fallback_lines),
        "included_facts": issue_details.get("facts", []),
        "satisfying_takeaway": issue_details.get("takeaway_message", ""),
        "tone": "정보성/대화체",
        "risk_notes": "fallback",
    }

    script_ctx = {
        "selected_topic": selected_topic,
        "issue_details": issue_details,
        "ctr_pack": ctr_pack,
        "topic": selected_topic.get("topic"),
        "article_source": article_context,
    }
    # Patch #48: gpt-5.5 필수 유지 — temperature 인자 자동 제거 (Patch #46-B kwargs 분기),
    # required_keys 검증을 호출자 측 alias 처리로 이동 (gpt-5.5가 lines/script/paragraphs로 응답 가능).
    data = ask_gpt_json(
        "수백만 조회수형 쇼츠 대본 작성",
        prompt,
        model="gpt-5.5",  # Patch #42 + #48: gpt-5.5 무조건
        fallback=fallback,
        # required_keys 제거 — 아래서 alias 매핑 후 검증
    )
    # Patch #48-B: gpt-5.5 alias key 매핑 (script_lines 누락 시 다른 key에서 추출)
    if not data.get("script_lines"):
        for _alt_key in ("lines", "script", "paragraphs", "content", "items", "script_paragraph"):
            _alt_val = data.get(_alt_key)
            if not _alt_val:
                continue
            if isinstance(_alt_val, list):
                _list = [str(x).strip() for x in _alt_val if str(x).strip()]
                if _list:
                    data["script_lines"] = _list
                    break
            elif isinstance(_alt_val, str):
                import re as _re
                _parts = [s.strip() for s in _re.split(r"[.!?\n。]+", _alt_val) if s.strip()]
                if _parts:
                    data["script_lines"] = _parts
                    break
    # alias 매핑 후에도 비어있으면 명시적 fallback dict 사용
    if not data.get("script_lines"):
        if fallback and fallback.get("script_lines"):
            data = dict(fallback)

    # Patch #33: paragraph 우선 — GPT가 한 단락으로 출력하면 .!? 기준 자동 분할
    # Patch #34: hook/beats/ending/cta도 같이 빔 — _postprocess가 합쳐서 줄 수 증폭하는 것 차단
    paragraph = str(data.get("script_paragraph") or "").strip()
    if paragraph and len(paragraph) >= 100:
        try:
            split_lines = _lines_from_sentence_units(paragraph)
            # 4줄 이상 분할되면 paragraph를 우선시 (script_lines 덮어씀)
            if len(split_lines) >= 4:
                _orig_lines_n = len(data.get("script_lines") or [])
                data["script_lines"] = split_lines
                data["full_text"] = paragraph
                # Patch #34: 첫 줄을 hook으로, 마지막 줄을 ending으로 매핑
                # 나머지 beats/cta는 비워서 _postprocess가 중복 합치기 못 하게
                data["hook"] = split_lines[0] if split_lines else ""
                data["selected_hook"] = data["hook"]
                data["beats"] = []
                data["ending"] = split_lines[-1] if split_lines else ""
                data["cta"] = ""
                data["satisfying_takeaway"] = data["ending"]
                _avg = sum(len(l) for l in split_lines) / max(1, len(split_lines))
                print(
                    f"[script] paragraph-first: {len(paragraph)}자 단락 → "
                    f"{len(split_lines)}줄(평균 {_avg:.1f}자) | "
                    f"hook/beats/ending 자동 매핑 (옛 script_lines {_orig_lines_n}개 무시)",
                    flush=True,
                )
        except Exception as exc:
            print(f"[script] paragraph 분할 실패 — script_lines 사용: {exc}", flush=True)

    data = _postprocess_shorts_script_data(data, fallback_lines, script_context=script_ctx)
    joined = " ".join(data.get("script_lines") or [])
    if len(joined) < MIN_SCRIPT_CHARS:
        data = _expand_script_from_articles(data, article_context, reject_hint=reject_reason)
        data = _postprocess_shorts_script_data(data, fallback_lines, script_context=script_ctx)
    return data


def script_qc(script_data: Dict[str, Any]) -> Tuple[bool, str]:
    lines = normalize_script_lines(script_data)
    if len(lines) < 8:
        return False, f"자막 줄 수 부족: {len(lines)}줄"
    if len(lines) > 18:
        return False, f"자막 줄 수 과다: {len(lines)}줄"

    # Patch #31-2B: 평균 줄 길이 검증 — 짧고 끊긴 문장 거부, 자연 문어체 강제
    # 사용자 모범 예시 평균 50~80자. 18자 미만 평균은 "뚝뚝 끊긴 사실 나열"이라 거부.
    _AVG_LEN_MIN = float(os.getenv("SCRIPT_AVG_LINE_LEN_MIN", "25"))
    _avg_line_len = sum(len(ln) for ln in lines) / max(1, len(lines))
    if _avg_line_len < _AVG_LEN_MIN:
        return False, (
            f"문장 평균 길이 {_avg_line_len:.1f}자 < {_AVG_LEN_MIN}자 "
            f"(뚝뚝 끊긴 단편 나열형 — 연결어미 '~데요/~며/~으면서' 적극 사용 필요)"
        )

    # Patch #35-A: 연결어미 사용 비율 검증 — 자연 문어체 흐름 보장
    # 사용자 예시 4: 7문장 중 5문장에 연결어미 = 71% 비율
    _CONJUNCTIVE_PATTERNS = (
        "데요", "인데요", "있는데요", "면서", "으면서", "이며", "으며", "하며", "되며",
        "정도로", "만큼", "기 때문", "한 뒤", "된 뒤", "따라서",
    )
    _em_lines = sum(
        1 for ln in lines
        if any(em in ln for em in _CONJUNCTIVE_PATTERNS)
    )
    _em_ratio = _em_lines / max(1, len(lines))
    _EM_RATIO_MIN = float(os.getenv("SCRIPT_CONJ_LINE_RATIO_MIN", "0.25"))
    if _em_ratio < _EM_RATIO_MIN:
        return False, (
            f"연결어미 사용 비율 {_em_ratio:.2f} < {_EM_RATIO_MIN} "
            f"({_em_lines}/{len(lines)}줄만 연결어미 — '~한데요/~며/~으면서/~기 때문에' "
            f"단락 안에서 최소 {int(len(lines)*_EM_RATIO_MIN)+1}줄 사용 필요)"
        )

    # Patch #35-B: 결론 반복 차단 — 마지막 3줄에 같은 종결어 2회+ 반복 거부
    # 예: L7 "~중요합니다" + L8 "~중요합니다" 패턴은 의미 반복이지만 Jaccard로 안 잡힘
    _CONCLUSION_REPEAT_WORDS = (
        "중요합니다", "필요합니다", "필수입니다", "필요해요", "중요해요",
        "도움이 됩니다", "효과적입니다",
    )
    _last3_joined = " ".join(lines[-3:]) if len(lines) >= 3 else " ".join(lines)
    for _phrase in _CONCLUSION_REPEAT_WORDS:
        if _last3_joined.count(_phrase) >= 2:
            return False, (
                f"마지막 3줄에 '{_phrase}' 종결 반복 — 다른 동사로 마무리 필요 "
                f"(예: '확인하면 좋습니다', '눈여겨볼 만합니다', '챙겨야 합니다')"
            )

    forbidden = [
        "이번 시간에는", "알아보겠습니다", "첫째", "둘째", "무조건", "100%",
        "라고 합니다", "관계자에 따르면", "현재 상황을 설명", "이번 사건의 원인은",
        "분석해보면", "보도에 따르면",
    ]

    joined = " ".join(lines)
    leaked = [ln for ln in lines if _has_source_leak_text(ln)]
    if leaked:
        return False, f"소스코드/크롤링 메타 텍스트 포함: {leaked[0][:60]}"
    meta_leaked = [ln for ln in lines if _has_script_meta_leak_text(ln)]
    if meta_leaked:
        return False, f"기사/자료 설명 메타 문장 포함: {meta_leaked[0][:60]}"
    if re.search(r"([가-힣]{2,})입니다\1?입니다", joined):
        return False, "반복 어미 오염 감지: '입니다입니다' 형태"
    if script_uses_informal_speech(lines):
        return False, "반말/비격식체 포함 (격식체 ~합니다/~습니다 필수)"

    # 톤 정책: 격식체(~합니다) + 해요체(~요/~어요/~예요) 둘 다 OK. 자연스러우면 OK.
    # 단 책 문체/반말 "~다" 종결은 차단 (이다/한다/된다/있다/없다/했다/였다/봤다/왔다/갔다 등)
    # 의문문 단음절 반말(~지?, ~냐?, ~니?)도 차단
    _INFORMAL_DA_TAIL_RE = re.compile(
        r"(?:이다|아니다|한다|된다|있다|없다|보인다|간다|온다|준다|받는다|만든다"
        r"|했다|였다|됐다|봤다|왔다|갔다|줬다|받았다|만들었다|시작했다"
        r"|이었다|였었다|되었다|있었다|없었다"
        r"|는다|던다|던가|드냐|냐|니|지)"
        r"[\.\?\!\s]*$"
    )
    informal_violations = [
        ln for ln in lines if _INFORMAL_DA_TAIL_RE.search(clean_text(ln))
    ]
    if informal_violations:
        return False, (
            "반말/책 문체 종결 감지 (~다/~지/~냐) — 격식체(~합니다) 또는 해요체(~요)로: "
            f"{informal_violations[0][:48]}"
        )

    # 명사·감탄사 단편 종결 금지 — Patch #34: "필수/상황/여부" 등 추가 차단
    # ("선언했습니다"/"논란이 됩니다"/"함께"/"중심" 같은 정상형은 제외 — 정확히 그 단어로 끝나는 것만)
    _NOMINAL_FRAGMENT_TAIL_RE = re.compile(
        r"(?:^|[\s가-힣]+)(?:선언|논란|발표|폭로|충격|분노|논쟁|화제|이슈|사건|사퇴|취소|해명|중단|중지"
        r"|필수|상황|여부|모습|이유|방법|조건|결과|우려|가이드|의미|시기|필요성|중요성|가능성)"
        r"[\.\!\?]*$"
    )
    nominal_violations = [
        ln for ln in lines
        if _NOMINAL_FRAGMENT_TAIL_RE.search(clean_text(ln))
    ]
    if nominal_violations:
        return False, (
            "명사·감탄사 단편 종결 감지 — 동사로 마무리 필수: "
            f"{nominal_violations[0][:48]}"
        )

    # "~함", "~중" 등 명사화 어미 종결 (예: "준비 중", "검토 함") — 공백·붙임 모두
    _NOUN_SUFFIX_TAIL_RE = re.compile(r"(?:[가-힣]\s*함|[가-힣]\s*중|[가-힣]\s*임)[\.\!\?]*$")
    noun_suffix_violations = [
        ln for ln in lines
        if _NOUN_SUFFIX_TAIL_RE.search(clean_text(ln))
    ]
    if noun_suffix_violations:
        return False, (
            "명사화 종결 감지(~함/~중/~임) — 완결 동사로 마무리: "
            f"{noun_suffix_violations[0][:48]}"
        )

    if any(phrase in joined for phrase in GENERIC_SCRIPT_TEMPLATE_PHRASES):
        return False, "범용 템플릿 문장 포함 (기사 근거 없는 상투구)"

    if any(w in joined for w in forbidden):
        return False, "뉴스/설명문/AI 말투 표현 포함"

    too_long = [line for line in lines if len(line) > SCRIPT_LINE_MAX_CHARS]
    if too_long:
        return False, f"한 문장이 너무 김({SCRIPT_LINE_MAX_CHARS}자 초과): {too_long[0][:40]}..."

    text_len = len(joined)
    if text_len < MIN_SCRIPT_CHARS:
        return False, f"대본이 너무 짧음: {text_len}자"
    if text_len > max(MAX_SCRIPT_CHARS + 120, 460):
        return False, f"대본이 너무 김: {text_len}자"

    # CTA 또는 자연스러운 마무리(미래/관전/통찰/전망) 둘 다 허용. 정형 CTA 강제 X.
    cta_words = [
        # 기존 명시 CTA
        "어떻게 생각", "어떻게 보", "여러분", "당신", "선 넘", "이해된다", "댓글", "어떨 것", "저장", "판단해",
        # 자연스러운 미래·관전·통찰 마무리도 OK
        "지켜볼", "주목", "기대", "앞으로", "다음", "전망", "주목할", "주목됩니다", "주목받",
        "만합니다", "될 듯", "될 것", "이어집니다", "이어질", "남아있", "지속될", "결정될",
        "변할", "바뀔", "방향", "행보", "후속", "이번엔", "이젠", "이제는",
    ]
    tail = " ".join(lines[-3:])
    if not any(k in tail for k in cta_words):
        return False, "마지막 3줄에 마무리(CTA·미래·전망) 표현이 부족함"

    # 인접 줄(또는 모든 줄 쌍) 유사 문장 검사
    # Patch #31-2C 0.6 → 0.75 완화했지만, Patch #34에서 0.6으로 복귀
    # 사용자 예시 4 분석: 같은 내용 반복 0회 — 0.6이 사용자 의도에 더 맞음
    # 한국어 활용형 정규화: 끝의 조사·어미 제거해 어간만 비교 ("무료로"→"무료", "시청할"→"시청")
    _KOREAN_POSTFIX = re.compile(
        r"(?:으로|로서|으로서|로써|으로써"
        r"|에서는|에서도|에서|에는|에도|에게|이라고|라고"
        r"|입니다|합니다|됩니다|있습니다|없습니다|했습니다|였습니다|됐습니다"
        r"|하는|되는|있는|없는|되어|하여|되는데|하는데"
        r"|할|될|올|볼|줄|받을"
        r"|은|는|이|가|을|를|의|에|도|만|와|과|랑|이나|나|보다|처럼|마저)$"
    )

    def _normalize_token(tok: str) -> str:
        t = tok
        # 같은 어간을 가진 토큰으로 정규화 (반복 적용으로 다중 조사 제거)
        for _ in range(2):
            t2 = _KOREAN_POSTFIX.sub("", t)
            if t2 == t or len(t2) < 2:
                break
            t = t2
        return t

    def _tokenize_for_similarity(text: str) -> set:
        raw = re.findall(r"[가-힣]{2,}|[A-Za-z]{2,}|\d+", clean_text(text))
        return {_normalize_token(t) for t in raw if len(_normalize_token(t)) >= 2}

    token_sets = [_tokenize_for_similarity(ln) for ln in lines]
    for i in range(len(lines)):
        for j in range(i + 1, len(lines)):
            a, b = token_sets[i], token_sets[j]
            if not a or not b:
                continue
            inter = len(a & b)
            union = len(a | b)
            if union == 0:
                continue
            jaccard = inter / union
            if jaccard >= 0.6 and min(len(a), len(b)) >= 3:
                return False, (
                    f"중복 문장 감지 (line {i+1}↔{j+1} 유사도={jaccard:.2f}): "
                    f"{lines[i][:30]} ↔ {lines[j][:30]}"
                )

    # 같은 명사 단어가 4회 이상 반복되면 거부 (3회까지는 자연스러운 정도)
    from collections import Counter
    noun_tokens: List[str] = []
    for ln in lines:
        noun_tokens.extend(re.findall(r"[가-힣]{2,}", clean_text(ln)))
    # 의미 약한 일반어는 카운트에서 제외 (조사·접속사·관용어)
    _REPETITION_STOPWORDS = {
        "이번", "지금", "오늘", "어제", "내일", "그것", "이것", "저것",
        "여러분", "당신", "사람", "사람들", "우리",
        "관련", "해당", "이번에", "그리고", "그래서", "하지만", "그러나", "그런데",
        "있는", "없는", "되는", "하는", "있음", "있다", "이다", "이라고", "이라는",
        "정도", "수준", "내용", "부분", "경우", "때문", "이유", "결과",
    }
    word_counts = Counter(w for w in noun_tokens if w not in _REPETITION_STOPWORDS)
    # 임계 5회 — 4회까지는 자연스러운 정도 (예: 사용자 모범 대본의 "교통" 4회)
    excessive = [(w, c) for w, c in word_counts.items() if c >= 5]
    if excessive:
        w, c = excessive[0]
        return False, (
            f"같은 단어 반복 과다 ({w!r} {c}회 ≥ 5) — 동의어/대명사/생략으로 변주 필수"
        )

    return True, ""


def make_metadata(
    selected_topic: Dict[str, Any],
    script_data: Dict[str, Any],
    issue_details: Dict[str, Any],
    ctr_pack: Dict[str, Any],
    *,
    packaging: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    meta: Dict[str, Any] = {
        "main_title": clean_text(str(ctr_pack.get("selected_title") or selected_topic.get("topic", "오늘 핫토픽")))[:95],
        "thumbnail_text": clean_text(str(ctr_pack.get("thumbnail_text") or selected_topic.get("topic", "지금 뜨는 이유")))[:18],
        "first_line_hook": clean_text(str(ctr_pack.get("first_line_hook") or selected_topic.get("hook", "")))[:40],
        "highlight_keywords": ctr_pack.get("highlight_keywords", [])[:5] or ["핫이슈", "반응", "논란"],
        "description": ctr_pack.get("description", "오늘 뜨는 이슈를 빠르게 정리했습니다."),
        "hashtags": ctr_pack.get("hashtags", ["#지금뭐뜸", "#쇼츠", "#핫이슈"]),
        "comment_question": ctr_pack.get("comment_question", selected_topic.get("comment_trigger", "여러분은 어떻게 보시나요?")),
        "pinned_comment": ctr_pack.get("pinned_comment", selected_topic.get("comment_trigger", "여러분은 어떻게 보시나요?")),
        "video_keywords": selected_topic.get("pexels_queries", []) + selected_topic.get("visual_search_queries", []),
        "visual_search_queries": selected_topic.get("visual_search_queries", []) + issue_details.get("visual_keywords", []),
        "real_scene_search_queries": selected_topic.get("real_scene_search_queries", []),
    }
    if isinstance(packaging, dict):
        row = pick_recommended_packaging_row(packaging)
        if row:
            if row.get("title"):
                meta["main_title"] = clean_text(str(row["title"]))[:95]
            if row.get("thumbnail_text"):
                meta["thumbnail_text"] = clean_text(str(row["thumbnail_text"]))[:18]
            if row.get("first_caption"):
                meta["first_line_hook"] = clean_text(str(row["first_caption"]))[:40]
            if row.get("pinned_comment"):
                meta["pinned_comment"] = clean_text(str(row["pinned_comment"]))[:500]
            ang = row.get("description_angle")
            if ang:
                base = clean_text(str(meta.get("description", "")))
                meta["description"] = clean_text(f"{base} ({ang})")[:450]
        meta["packaging_recommended_style"] = str(packaging.get("recommended_variant") or "")
        meta["packaging_reason"] = str(packaging.get("reason") or "")
    return meta


# =========================================================
# 6. ASSETS: REAL SCENE / YOUTUBE / PEXELS / LOCAL
# =========================================================

def _topic_core_terms_for_youtube(topic: str) -> List[str]:
    stop = {
        "오늘", "이번", "최근", "논란", "이슈", "화제", "반응", "영상", "장면",
        "공개", "확산", "추정", "관련", "이유", "정리", "한국", "쇼츠",
        "게임",
    }
    terms: List[str] = []
    seen = set()
    for tok in re.findall(r"[가-힣]{2,}|[A-Za-z0-9]{3,}", str(topic or "")):
        if tok.endswith("의") and len(tok) > 2:
            tok = tok[:-1]
        key = tok.lower()
        if tok in stop or key in seen:
            continue
        seen.add(key)
        terms.append(tok)
        if len(terms) >= 4:
            break
    return terms


def _youtube_exact_query_variants(topic: str, selected_topic: Dict[str, Any]) -> List[str]:
    terms = _topic_core_terms_for_youtube(topic)
    if not terms:
        return []
    core = " ".join(terms[:3])
    variants = [
        f"{core} 영상",
        f"{core} 쇼츠",
        f"{core} 현장",
    ]
    if selected_topic.get("needs_exact_person_footage") or selected_topic.get("needs_exact_event_footage"):
        variants.insert(0, f"{core} 실제 영상")
    if any(w in topic for w in ["게임", "신곡", "뮤직비디오", "콜라보", "컬래버"]):
        variants.append(f"{core} 공식 영상")
    return variants


def _pd_rewrite_hint(review: Dict[str, Any]) -> str:
    suggestions = review.get("rewrite_suggestions") if isinstance(review.get("rewrite_suggestions"), dict) else {}
    parts: List[str] = []
    for key in ("hook", "title", "first_line", "ending"):
        val = clean_text(str(suggestions.get(key) or ""))
        if val:
            parts.append(f"{key}: {val}")
    return " / ".join(parts)[:900]


def build_visual_queries(selected_topic: Dict[str, Any], issue_details: Dict[str, Any], metadata: Dict[str, Any]) -> List[str]:
    """스크립트/토픽 맥락 기반으로 검색어 우선순위를 재정렬합니다."""
    parts: List[str] = []
    topic = clean_text(str(selected_topic.get("topic", "")))
    parts += _youtube_exact_query_variants(topic, selected_topic)

    # 1) GPT가 토픽 단계에서 지정한 Pexels/실제 장면 검색어 최우선
    parts += [str(x) for x in selected_topic.get("pexels_queries", [])[:8]]
    parts += [str(x) for x in selected_topic.get("real_scene_search_queries", [])[:8]]
    parts += [str(x) for x in metadata.get("real_scene_search_queries", [])[:8]]

    # 2) 디테일 추출 단계의 장면별 키워드 최우선 반영
    scene_visual_keywords = issue_details.get("scene_visual_keywords", [])
    if isinstance(scene_visual_keywords, list):
        for scene_kws in scene_visual_keywords:
            if isinstance(scene_kws, dict):
                parts += [str(x) for x in scene_kws.get("keywords", [])[:4]]

    # 3) 일반 시각 키워드
    parts += [str(x) for x in metadata.get("visual_search_queries", [])[:8]]
    parts += [str(x) for x in selected_topic.get("visual_search_queries", [])[:8]]
    parts += [str(x) for x in issue_details.get("visual_keywords", [])[:8]]

    # 4) 토픽 성격별 대체 배경. 범용 배경을 무작정 넣지 않고 주제별로 제한.
    topic_lower = topic.lower()
    if topic:
        parts += [
            f"{topic} 오늘 영상",
            f"{topic} 현장 영상",
            f"{topic} shorts",
            f"{topic} 유튜브",
            f"{topic} 반응",
        ]

    # 토픽 키워드를 검색어에 강제 결합. 일반 영어/한국어 단어 단독 쿼리는 무관한 외국 영상을
    # 끌어오는 원인이라(예: "online comments reaction" → 인도 reaction 영상). 토픽 prefix를
    # 붙여 yt-dlp가 토픽 매칭 결과 우선 노출하도록 합니다.
    topic_prefix = topic.strip() if topic else ""
    _prefix = lambda q_list: ([f"{topic_prefix} {q}" for q in q_list] if topic_prefix else list(q_list))
    if any(word in topic_lower for word in ["아이폰", "갤럭시", "신제품", "언박싱", "럭키박스", "할인", "구매"]):
        parts += _prefix(["unboxing review vertical", "people opening box reaction", "shopping mall crowd vertical"])
    elif any(word in topic_lower for word in ["아이돌", "가수", "배우", "콘서트", "팬덤", "bts", "뉴진스", "세븐틴"]):
        parts += _prefix(["concert crowd vertical", "fans cheering reaction crowd", "music stage lights vertical"])
    elif any(word in topic_lower for word in ["서울숲", "인파", "축제", "행사", "팝업", "웨이팅"]):
        parts += _prefix(["city park crowd vertical", "festival crowd vertical", "people waiting line vertical"])
    elif any(word in topic_lower for word in ["논란", "이슈", "반응", "커뮤니티"]):
        parts += _prefix(["discussion debate conflict vertical", "online comments reaction", "social media scrolling vertical"])
    elif any(word in topic_lower for word in ["가격", "물가", "요금", "환불", "소비자"]):
        parts += _prefix(["shopping receipt close up vertical", "customer reaction phone vertical", "store cashier vertical"])
    elif ALLOW_GENERIC_STOCK and topic_prefix:
        parts += _prefix(["people watching phone vertical", "social media reaction vertical", "city street crowd vertical"])

    # 토픽 핵심 키워드 토큰 추출 — 일반어 쿼리에 토픽이 안 들어 있으면 prefix 강제
    # (GPT가 issue_details에서 영어 일반 쿼리만 주는 경우 — 예: 'excited sports fans cheering' —
    #  이게 인도/외국 generic 영상을 끌어오는 원인. 토픽 단어 결합으로 yt-dlp가 토픽 매칭 결과 우선 노출)
    topic_tokens = set()
    if topic_prefix:
        # 한글 2자+, 영문 단어 2자+, 숫자 — 토픽에서 핵심 단어 추출
        for tok in re.findall(r"[가-힣]{2,}|[A-Za-z]{2,}|\d+", topic_prefix.lower()):
            if len(tok) >= 2:
                topic_tokens.add(tok)

    def _query_has_topic_token(query: str) -> bool:
        if not topic_tokens:
            return True  # 토픽이 비면 강제 안 함
        ql = query.lower()
        return any(tok in ql for tok in topic_tokens)

    cleaned: List[str] = []
    seen = set()
    for q in parts:
        q = clean_text(q)
        if not q:
            continue
        # 토픽 키워드가 포함 안 된 쿼리에 토픽 prefix 강제 결합
        if topic_prefix and not _query_has_topic_token(q):
            q = f"{topic_prefix} {q}"
        if q.lower() not in seen:
            seen.add(q.lower())
            cleaned.append(q)
    return cleaned[:28]


def _ffprobe_json_strict(path: Path) -> Tuple[Dict[str, Any], str]:
    proc = run_subprocess(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    stderr = (proc.stderr or "").strip()
    if proc.returncode != 0:
        raise RuntimeError(stderr[:4000] or "ffprobe 실패(returncode!=0)")
    try:
        return cast(Dict[str, Any], json.loads(proc.stdout or "{}")), stderr
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ffprobe JSON 파싱 실패: {path} / {exc}") from exc


def _ffmpeg_render_smoke_decode(path: Path) -> Tuple[int, str]:
    proc = run_subprocess(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-t",
            "0.2",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    return int(proc.returncode), (proc.stderr or "").strip()


def validate_rendered_mp4(path: Path, min_duration: float = 3.0, min_size_bytes: int = 0) -> float:
    """
    렌더링 결과 mp4가 재생 가능한지 검증합니다.
    용량만으로 판단하지 않고 ffprobe·짧은 ffmpeg 디코드로 실제 재생 가능성을 확인합니다.
    """
    min_sz = int(min_size_bytes) if int(min_size_bytes) > 0 else int(RENDER_VALIDATE_MIN_BYTES)
    required_duration = max(float(RENDER_VALIDATE_ABS_MIN_SECONDS), float(min_duration))

    if not path.exists():
        raise RuntimeError(f"렌더링 결과 파일 없음: {path}")

    size = path.stat().st_size
    if size <= 0:
        raise RuntimeError(f"렌더링 결과 파일 크기 0: {path}")

    if size < min_sz:
        print(
            f"❌ validate_rendered_mp4 실패: 파일 크기 부족\n"
            f"  path={path}\n"
            f"  file_size_bytes={size}\n"
            f"  min_size_bytes={min_sz}\n"
            f"  required_duration_sec>={required_duration:.2f}\n"
        )
        raise RuntimeError(f"렌더링 결과 파일이 너무 작음(손상·미완료 가능): {size} bytes < {min_sz} / {path}")

    try:
        probe, ffprobe_stderr = _ffprobe_json_strict(path)
    except Exception as exc:
        print(
            f"❌ validate_rendered_mp4 실패: ffprobe\n"
            f"  path={path}\n"
            f"  file_size_bytes={size}\n"
            f"  error={exc}\n"
        )
        raise

    fmt = probe.get("format") if isinstance(probe.get("format"), dict) else {}
    streams_raw = probe.get("streams")
    streams: List[Dict[str, Any]] = [s for s in streams_raw if isinstance(s, dict)] if isinstance(streams_raw, list) else []

    video_s: Optional[Dict[str, Any]] = None
    audio_s: Optional[Dict[str, Any]] = None
    for s in streams:
        if s.get("codec_type") == "video" and video_s is None:
            video_s = s
        elif s.get("codec_type") == "audio" and audio_s is None:
            audio_s = s

    duration = float(fmt.get("duration") or 0.0)
    if duration <= 0.0 and video_s is not None:
        duration = float(video_s.get("duration") or 0.0)
    if duration <= 0.0 and audio_s is not None:
        duration = float(audio_s.get("duration") or 0.0)

    vw = int(float(video_s.get("width") or 0)) if video_s else 0
    vh = int(float(video_s.get("height") or 0)) if video_s else 0
    br = str(fmt.get("bit_rate") or "").strip()
    if not br and duration > 0.05:
        br = str(int((size * 8) / duration))

    combined_err = "\n".join(x for x in [ffprobe_stderr] if x).lower()
    if "moov atom not found" in combined_err or "invalid data found" in combined_err:
        print(
            f"❌ validate_rendered_mp4 실패: 컨테이너/인덱스(moov 등)\n"
            f"  path={path}\n"
            f"  file_size_bytes={size}\n"
            f"  duration_sec={duration:.3f}\n"
            f"  resolution={vw}x{vh}\n"
            f"  bitrate={br or '-'}\n"
            f"  ffprobe_stderr={ffprobe_stderr[:1200]!r}\n"
        )
        raise RuntimeError(f"렌더링 결과 mp4 인덱스 비정상(moov/손상 의심): {path}")

    if video_s is None:
        print(
            f"❌ validate_rendered_mp4 실패: 비디오 스트림 없음\n"
            f"  path={path}\n"
            f"  file_size_bytes={size}\n"
            f"  duration_sec={duration:.3f}\n"
            f"  ffprobe_streams={len(streams)}\n"
        )
        raise RuntimeError(f"렌더링 결과에 비디오 스트림이 없습니다: {path}")

    if audio_s is None:
        print(
            f"❌ validate_rendered_mp4 실패: 오디오 스트림 없음\n"
            f"  path={path}\n"
            f"  file_size_bytes={size}\n"
            f"  duration_sec={duration:.3f}\n"
            f"  resolution={vw}x{vh}\n"
        )
        raise RuntimeError(f"렌더링 결과에 오디오 스트림이 없습니다: {path}")

    if vw <= 0 or vh <= 0:
        print(
            f"❌ validate_rendered_mp4 실패: 해상도 없음\n"
            f"  path={path}\n"
            f"  file_size_bytes={size}\n"
            f"  duration_sec={duration:.3f}\n"
            f"  resolution={vw}x{vh}\n"
        )
        raise RuntimeError(f"렌더링 결과 비디오 해상도 비정상: {path}")

    if duration <= 0.0:
        print(
            f"❌ validate_rendered_mp4 실패: duration<=0\n"
            f"  path={path}\n"
            f"  file_size_bytes={size}\n"
            f"  resolution={vw}x{vh}\n"
            f"  format_keys={list(fmt.keys())[:20]}\n"
        )
        raise RuntimeError(f"렌더링 결과 영상 길이를 읽을 수 없음(duration<=0): {path}")

    if duration < required_duration:
        print(
            f"❌ validate_rendered_mp4 실패: 길이 부족\n"
            f"  path={path}\n"
            f"  file_size_bytes={size}\n"
            f"  duration_sec={duration:.3f}\n"
            f"  required_duration_sec={required_duration:.3f}\n"
            f"  resolution={vw}x{vh}\n"
            f"  bitrate={br or '-'}\n"
        )
        raise RuntimeError(
            f"렌더링 결과 영상 길이 비정상: {duration:.2f}s < required {required_duration:.2f}s / {path}"
        )

    dec_rc, dec_err = _ffmpeg_render_smoke_decode(path)
    if dec_rc != 0:
        print(
            f"❌ validate_rendered_mp4 실패: ffmpeg 디코드 스모크 실패\n"
            f"  path={path}\n"
            f"  file_size_bytes={size}\n"
            f"  duration_sec={duration:.3f}\n"
            f"  resolution={vw}x{vh}\n"
            f"  bitrate={br or '-'}\n"
            f"  ffmpeg_stderr={dec_err[:2000]!r}\n"
        )
        raise RuntimeError(f"렌더링 결과 파일 손상(디코드 실패): {path} / {dec_err[:500]}")

    if dec_err:
        low = dec_err.lower()
        if "av1" in low or "av01" in low or "libdav1d" in low or "hardware decode" in low:
            print(f"⚠️ ffmpeg 경고(AV1/하드웨어 디코드 등, 무시): {path.name} — {dec_err[:400]}")
        else:
            print(f"⚠️ ffmpeg decode 경고(재생은 가능): {path.name} — {dec_err[:400]}")

    print(
        f"✅ validate_rendered_mp4 통과: {path.name} | {duration:.2f}s | {vw}x{vh} | "
        f"{size / 1024 / 1024:.2f}MB | bitrate={br or '-'}"
    )
    return duration


def atomic_write_videofile(final_clip: Any, output_path: Path, expected_duration: float) -> Path:
    """
    MoviePy가 최종 파일명에 직접 쓰다가 실패하면 깨진 mp4가 남습니다.
    그래서 .tmp.mp4에 먼저 렌더링하고 ffprobe 검증 후 최종 파일명으로 교체합니다.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    tmp_output_path = output_path.with_name(output_path.stem + ".tmp.mp4")
    temp_audio_path = output_path.with_name(output_path.stem + ".temp-audio.m4a")

    for p in [tmp_output_path, temp_audio_path]:
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass

    try:
        set_pipeline_stage("moviepy_encode", tmp_output_path.name)
        rough_eta = max(45.0, float(expected_duration) * 2.8)
        pline(
            "render",
            f"moviepy write_videofile tmp={tmp_output_path.name} expected={expected_duration:.1f}s rough_eta~={rough_eta:.0f}s",
        )
        with heartbeat_while(8.0):
            final_clip.write_videofile(
                str(tmp_output_path),
                fps=FPS,
                codec="libx264",
                audio_codec="aac",
                preset="medium",
                threads=4,
                logger="bar",
                temp_audiofile=str(temp_audio_path),
                remove_temp=True,
                ffmpeg_params=[
                    "-movflags", "+faststart",
                    "-pix_fmt", "yuv420p",
                    "-crf", "20",
                ],
            )

        set_pipeline_stage("validate_mp4", tmp_output_path.name)
        min_duration = max(3.0, min(float(expected_duration) * 0.70, float(expected_duration) - 1.0))
        verified_duration = validate_rendered_mp4(tmp_output_path, min_duration=min_duration)

        if output_path.exists():
            output_path.unlink()

        tmp_output_path.replace(output_path)
        print(f"✅ mp4 검증 완료: {output_path} / {verified_duration:.2f}s / {output_path.stat().st_size} bytes")
        return output_path

    except Exception:
        for p in [tmp_output_path, temp_audio_path]:
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass
        raise


def clip_resize(clip: Any, *args: Any, **kwargs: Any) -> Any:
    """MoviePy 타입 스텁에서 resize 누락 경고가 나는 경우를 우회합니다."""
    return clip.resize(*args, **kwargs)


def clip_volumex(clip: Any, volume: float) -> Any:
    """MoviePy 타입 스텁에서 volumex 누락 경고가 나는 경우를 우회합니다."""
    return clip.volumex(volume)


_YOUTUBE_GATES_ANNOUNCED = False


def _announce_youtube_gates_once() -> None:
    global _YOUTUBE_GATES_ANNOUNCED
    if _YOUTUBE_GATES_ANNOUNCED:
        return
    _YOUTUBE_GATES_ANNOUNCED = True
    pline(
        "config",
        f"youtube_gates active: ENABLE_YTDLP_SEARCH_DOWNLOAD={ENABLE_YTDLP_SEARCH_DOWNLOAD} "
        f"ALLOW_NON_CC_PLATFORM_AUTO_USE={ALLOW_NON_CC_PLATFORM_AUTO_USE} "
        f"UPLOAD_TO_YOUTUBE={UPLOAD_TO_YOUTUBE}",
    )
    deprecated_seen = [
        name for name in (
            "ENABLE_YOUTUBE_CC_SEARCH",
            "ALLOW_YOUTUBE_CC_DOWNLOAD",
            "ALLOW_YOUTUBE_PUBLIC_DOWNLOAD",
        )
        if os.getenv(name) is not None
    ]
    if deprecated_seen:
        pline(
            "config",
            f"youtube_gates deprecated env vars set but have no effect: {', '.join(deprecated_seen)} "
            f"(use ENABLE_YTDLP_SEARCH_DOWNLOAD + ALLOW_NON_CC_PLATFORM_AUTO_USE instead)",
        )


def _yt_dlp_search_candidates(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """YouTube API 쿼터를 쓰지 않고 yt-dlp 검색 후보의 제목/URL/길이를 가져옵니다."""
    from source_safety import ensure_ytdlp_youtube_extraction_gate

    _announce_youtube_gates_once()
    if should_skip_ytdlp_youtube_extraction():
        return []
    if not ensure_ytdlp_youtube_extraction_gate():
        return []
    base = _ytdlp_base_cmd()
    if not base:
        return []
    search_query = f"{query} shorts" if PREFER_YOUTUBE_SHORTS_ONLY and "shorts" not in query.lower() else query
    cmd = base + _ytdlp_extraction_args(include_format=False) + [
        f"ytsearch{max(1, limit)}:{search_query}",
        "--dump-json",
        "--flat-playlist",
        "--no-playlist",
    ]
    try:
        proc = run_subprocess(
            cmd,
            check=True,
            capture_output=True,
            text=True,
            timeout=90,
            encoding="utf-8",
            errors="ignore",
            subprocess_log_tag="yt-dlp-search",
        )
        items: List[Dict[str, Any]] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            video_id = str(data.get("id", "")).strip()
            url = str(data.get("url") or data.get("webpage_url") or "").strip()
            if video_id and not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={video_id}"
            title = clean_text(str(data.get("title", "")))
            duration = int(float(data.get("duration") or 0)) if str(data.get("duration") or "").replace(".", "", 1).isdigit() else 0
            if duration and duration < MIN_YOUTUBE_DURATION_SECONDS:
                continue
            if duration and duration > MAX_YOUTUBE_DURATION_SECONDS:
                print(f"⏭️ 너무 긴 YouTube 후보 제외: {duration}s / {title}")
                continue
            if url:
                items.append({"video_id": video_id, "url": url, "title": title, "query": query, "duration": duration})
        return items
    except FileNotFoundError:
        return []
    except Exception as exc:
        if is_night_render_test():
            log_external_source_failure("yt-dlp-search", domain="youtube.com", reason=str(exc))
        else:
            print(f"⚠️ yt-dlp 후보 검색 실패: {query} / {exc}")
        return []


def _meaningful_tokens(text: str) -> List[str]:
    raw = clean_text(text).lower()
    tokens = re.findall(r"[가-힣A-Za-z0-9]{2,}", raw)
    blocked = {
        "오늘", "영상", "현장", "유튜브", "반응", "쇼츠", "뉴스", "사진", "사건", "논란", "이슈",
        "today", "video", "scene", "shorts", "youtube", "reaction", "news", "incident", "school",
        "vertical", "people", "phone", "social", "media", "crowd", "street", "city", "official"
    }
    result: List[str] = []
    for token in tokens:
        if token in blocked:
            continue
        if token not in result:
            result.append(token)
    return result[:12]


def _is_generic_youtube_query(query: str) -> bool:
    q = clean_text(query).lower()
    generic_phrases = [
        "people watching phone", "social media reaction", "city street crowd", "news phone scroll",
        "online comments reaction", "discussion debate conflict", "school incident", "police investigation scene",
        "news reporters at the school", "flowers and letters left by citizens"
    ]
    return any(g in q for g in generic_phrases)


_YOUTUBE_STRONG_CONTEXT_TERMS = (
    "공식", "official", "뉴스", "news", "현장", "실제", "라이브", "live", "인터뷰",
    "발표", "공개", "신곡", "뮤직비디오", "mv", "콜라보", "컬래버", "collab",
    "업데이트", "논란", "반발", "해명", "속보", "기자", "보도",
)

_YOUTUBE_WEAK_CONTEXT_TERMS = (
    "edit", "fanmade", "팬메이드", "fancam", "직캠", "reaction", "reacts", "cover",
    "lyrics", "playlist", "브이로그", "vlog", "shopping", "쇼핑리스트", "장보기",
    "공략", "육성", "리세", "방치사냥", "무과금", "다계정", "tutorial", "guide",
)


def _youtube_title_context_adjustment(query: str, title: str) -> Tuple[int, List[str]]:
    q = clean_text(query).lower()
    t = clean_text(title).lower()
    adjustment = 0
    notes: List[str] = []

    strong_hits = [term for term in _YOUTUBE_STRONG_CONTEXT_TERMS if term in t]
    if strong_hits:
        adjustment += min(4, len(strong_hits) * 2)
        notes.append("strong_context:" + ",".join(strong_hits[:3]))

    weak_hits = [term for term in _YOUTUBE_WEAK_CONTEXT_TERMS if term in t]
    if weak_hits:
        penalty = min(6, len(weak_hits) * 2)
        adjustment -= penalty
        notes.append("weak_context:" + ",".join(weak_hits[:3]))

    event_terms = [
        "신곡", "콜라보", "컬래버", "논란", "반발", "거리뷰", "발표", "공개",
        "미사일", "창고형", "약국", "업데이트",
    ]
    query_event_terms = [term for term in event_terms if term in q]
    if query_event_terms:
        missing = [term for term in query_event_terms if term not in t]
        if len(missing) == len(query_event_terms):
            adjustment -= 3
            notes.append("missing_event_context:" + ",".join(query_event_terms[:3]))

    if "뉴스" in q or "논란" in q or "반발" in q:
        if any(term in t for term in ("브이로그", "vlog", "쇼핑", "장보기", "playlist", "lyrics")):
            adjustment -= 4
            notes.append("news_query_lifestyle_penalty")

    if ("콜라보" in q or "컬래버" in q) and any(term in t for term in ("공략", "육성", "방치사냥", "무과금", "다계정")):
        adjustment -= 5
        notes.append("collab_query_game_guide_penalty")

    return adjustment, notes


def _title_match_score(query: str, title: str) -> int:
    q_tokens = _meaningful_tokens(query)
    t = clean_text(title).lower()
    score = 0
    matched_korean = 0
    for token in q_tokens:
        if token.lower() in t:
            is_korean = bool(re.search(r"[가-힣]", token))
            score += 2 if is_korean else 1
            if is_korean:
                matched_korean += 1
    compact_q = re.sub(r"\s+", "", clean_text(query).lower())
    compact_t = re.sub(r"\s+", "", t)
    if len(compact_q) >= 6 and compact_q[:6] in compact_t:
        score += 2
    # 한국어 토픽인데 제목에 한국어 매칭 0이면 외국 영상 가능성 큼 → 페널티
    # (예: "한국인 공중부양 틱톡 영상 levitation" 쿼리에 매칭된 "공중부양녀 하야시 나츠미" 같은 일본 영상)
    query_has_korean = bool(re.search(r"[가-힣]", query))
    title_has_korean = bool(re.search(r"[가-힣]", title))
    if query_has_korean and matched_korean == 0:
        score = max(0, score - 5)  # 한국어 매칭 0이면 점수 박탈
    if REQUIRE_KOREAN_TITLE_FOR_KOREAN_TOPIC and query_has_korean and not title_has_korean:
        score = 0  # 한국어 토픽 + 한국어 제목 0 = 외국 영상 → 강제 reject
    adjustment, _notes = _youtube_title_context_adjustment(query, title)
    return max(0, score + adjustment)



def _transcript_cache_path(video_path: Path) -> Path:
    return video_path.with_suffix(video_path.suffix + ".transcript.json")


def transcribe_video_segments(video_path: Path, model_size: str = WHISPER_MODEL_SIZE) -> List[Dict[str, Any]]:
    """Whisper 로컬 모델로 영상/오디오를 전사합니다. 실패하면 빈 리스트를 반환합니다."""
    if not ENABLE_VIDEO_TRANSCRIPTION or not ENABLE_ASR_SEGMENTATION:
        return []
    cache = _transcript_cache_path(video_path)
    cached = load_json(cache)
    if cached and isinstance(cached.get("segments"), list):
        return cast(List[Dict[str, Any]], cached.get("segments", []))
    try:
        import whisper  # type: ignore
    except Exception:
        if not is_night_render_test():
            log_whisper_missing_once()
        return []
    try:
        print(f"🧠 [ASR] 영상 내부 전사 중: {video_path.name} / model={model_size}")
        model = whisper.load_model(model_size)
        result = model.transcribe(str(video_path), fp16=False)
        segments: List[Dict[str, Any]] = []
        for seg in result.get("segments", []):
            segments.append({
                "start": float(seg.get("start", 0.0)),
                "end": float(seg.get("end", 0.0)),
                "text": clean_text(str(seg.get("text", ""))),
            })
        save_json(cache, {"segments": segments, "model": model_size})
        print(f"✅ [ASR] 전사 구간 {len(segments)}개 저장: {cache.name}")
        return segments
    except Exception as exc:
        print(f"⚠️ Whisper 전사 실패: {video_path} / {exc}")
        return []


def _keyword_tokens(keywords: List[str]) -> List[str]:
    tokens: List[str] = []
    for kw in keywords:
        for token in re.findall(r"[가-힣A-Za-z0-9]{2,}", str(kw).lower()):
            if token not in {"vertical", "shorts", "video", "reaction", "scene", "close", "slow", "motion"} and token not in tokens:
                tokens.append(token)
    return tokens[:32]


def find_best_video_segment(video_transcript: List[Dict[str, Any]], script_keywords: List[str], target_duration: float) -> Optional[Tuple[float, float, int]]:
    """전사 텍스트와 장면 키워드를 비교해 가장 관련 높은 연속 구간을 찾습니다."""
    if not video_transcript or not script_keywords:
        return None
    tokens = _keyword_tokens(script_keywords)
    if not tokens:
        return None

    min_window = max(MIN_SCENE_SEC_FOR_EDIT, float(target_duration))
    best: Optional[Tuple[float, float, int]] = None
    for start_idx in range(len(video_transcript)):
        start = float(video_transcript[start_idx].get("start", 0.0))
        end = start
        score = 0
        joined = ""
        for j in range(start_idx, len(video_transcript)):
            seg = video_transcript[j]
            end = max(end, float(seg.get("end", start)))
            joined += " " + clean_text(str(seg.get("text", ""))).lower()
            if end - start >= min_window:
                break
        for token in tokens:
            if token.lower() in joined:
                score += 2 if re.search(r"[가-힣]", token) else 1
        # 제목/키워드가 영어, 전사가 한국어일 수 있으므로 너무 엄격하게 하지 않음
        if score >= MIN_SEGMENT_RELEVANCE_SCORE:
            candidate = (start, min(end, start + min_window), score)
            if best is None or candidate[2] > best[2] or (candidate[2] == best[2] and abs((candidate[1] - candidate[0]) - min_window) < abs((best[1] - best[0]) - min_window)):
                best = candidate
    return best

def download_youtube_by_search(
    query: str,
    output_dir: Path,
    limit: int = 1,
    diagnostics: Optional[List[Dict[str, Any]]] = None,
):
    """검색어와 제목이 맞는 후보만 다운로드합니다. 무관한 첫 결과를 받는 문제를 방지합니다."""
    results = []
    diag: Dict[str, Any] = {
        "query": query,
        "status": "started",
        "candidate_count": 0,
        "selected_count": 0,
        "downloaded_count": 0,
        "min_title_match_score": MIN_YOUTUBE_TITLE_MATCH_SCORE,
    }
    if diagnostics is not None:
        diagnostics.append(diag)
    if not ENABLE_YTDLP_SEARCH_DOWNLOAD or not ALLOW_NON_CC_PLATFORM_AUTO_USE:
        diag["status"] = "disabled"
        diag["reason"] = "ENABLE_YTDLP_SEARCH_DOWNLOAD 또는 ALLOW_NON_CC_PLATFORM_AUTO_USE 비활성"
        print(f"⏭️ YouTube 검색 다운로드 비활성: {query}")
        return results
    if SKIP_GENERIC_YOUTUBE_QUERIES and _is_generic_youtube_query(query):
        diag["status"] = "skipped_generic_query"
        diag["reason"] = "일반/무관 가능성이 높은 검색어"
        print(f"⏭️ 일반/무관 가능성 높은 YouTube 검색어 건너뜀: {query}")
        return results

    base = _ytdlp_base_cmd()
    if not base:
        diag["status"] = "yt_dlp_unavailable"
        diag["reason"] = "yt-dlp 실행 경로 없음"
        return results

    candidates = _yt_dlp_search_candidates(query, limit=YTDLP_SEARCH_CANDIDATES)
    diag["candidate_count"] = len(candidates)
    if not candidates:
        diag["status"] = "no_candidates"
        diag["reason"] = "yt-dlp 검색 후보 0개"
        return results

    scored = []
    for item in candidates:
        score = _title_match_score(query, str(item.get("title", "")))
        adjustment, notes = _youtube_title_context_adjustment(query, str(item.get("title", "")))
        item["context_adjustment"] = adjustment
        item["context_notes"] = notes
        scored.append((score, item))
    scored.sort(key=lambda x: x[0], reverse=True)
    diag["top_candidates"] = [
        {
            "score": int(score),
            "title": str(item.get("title", ""))[:160],
            "url": str(item.get("url", ""))[:240],
            "duration": item.get("duration", 0),
            "context_adjustment": int(item.get("context_adjustment") or 0),
            "context_notes": list(item.get("context_notes") or [])[:4],
        }
        for score, item in scored[:5]
    ]

    selected = []
    for score, item in scored:
        if score >= MIN_YOUTUBE_TITLE_MATCH_SCORE:
            selected.append((score, item))
        if len(selected) >= limit:
            break
    diag["selected_count"] = len(selected)

    if not selected:
        best_score, best = scored[0]
        diag["status"] = "relevance_rejected"
        diag["reason"] = "제목 관련성 점수 부족"
        diag["best_score"] = int(best_score)
        diag["best_title"] = str(best.get("title", ""))[:160]
        print(f"⚠️ 관련성 부족으로 YouTube 다운로드 보류: {query} / best={best_score} / {best.get('title','')}")
        return results

    for idx, (score, item) in enumerate(selected):
        output_path = output_dir / f"yt_{slugify(query)}_{idx}.mp4"
        cmd = base + _ytdlp_extraction_args(include_format=True) + [
            "--no-playlist",
            "--merge-output-format", "mp4",
            "-o", str(output_path),
        ]
        if YTDLP_COOKIES_FILE and Path(YTDLP_COOKIES_FILE).exists():
            cmd.extend(["--cookies", YTDLP_COOKIES_FILE])
        cmd.append(str(item["url"]))
        try:
            pline("broll", f"yt-dlp downloading idx={idx} query={str(query)[:80]!r} -> {output_path.name}")
            run_subprocess(cmd, check=True, timeout=240, subprocess_log_tag="yt-dlp-download")
            if output_path.exists() and output_path.stat().st_size > 0:
                transcript = transcribe_video_segments(output_path) if ENABLE_VIDEO_TRANSCRIPTION else []
                if YTDLP_SKIP_VIDEO_DOWNLOAD_IF_TRANSCRIPT_FAIL and ENABLE_VIDEO_TRANSCRIPTION and not transcript:
                    print(f"⏭️ 전사 실패로 YouTube 영상 사용 보류: {item.get('title','')}")
                    try:
                        output_path.unlink()
                    except OSError:
                        pass
                    continue
                results.append({
                    "local_path": str(output_path),
                    "path": str(output_path),
                    "asset_type": "video",
                    "source": "yt_search_relevance_checked",
                    "source_type": "youtube",
                    "source_group": "youtube",
                    "is_aroll": True,
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "query": query,
                    "duration": item.get("duration", 0),
                    "match_score": score,
                    "transcript": transcript,
                })
                diag["downloaded_count"] = len(results)
                diag["status"] = "downloaded"
                print(f"✅ 관련성 검증 YouTube 영상 확보: {item.get('title','')} / score={score} / transcript={len(transcript)}")
        except Exception as exc:
            diag.setdefault("download_errors", []).append(str(exc)[:500])
            if not results:
                diag["status"] = "download_failed"
                diag["reason"] = str(exc)[:500]
            print(f"⚠️ yt-dlp 다운로드 실패: {query} / {exc}")
    if selected and not results and diag.get("status") == "started":
        diag["status"] = "download_failed"
        diag["reason"] = "선택 후보는 있었지만 파일 다운로드 결과 없음"
    return results


def download_youtube_video(url: str, output_path: Path) -> bool:
    try:
        base = _ytdlp_base_cmd()
        if not base:
            return False
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = base + _ytdlp_extraction_args(include_format=True) + [
            "--no-playlist",
            "--merge-output-format", "mp4",
            "-o", str(output_path),
        ]
        if YTDLP_COOKIES_FILE and Path(YTDLP_COOKIES_FILE).exists():
            cmd.extend(["--cookies", YTDLP_COOKIES_FILE])
        cmd.append(url)
        pline("broll", f"yt-dlp direct url -> {output_path.name}")
        run_subprocess(cmd, check=True, timeout=240, subprocess_log_tag="yt-dlp-download")
        return output_path.exists() and output_path.stat().st_size > 0
    except FileNotFoundError:
        return False
    except Exception as exc:
        print(f"⚠️ YouTube 다운로드 실패: {url} / {exc}")
        return False


def collect_youtube_assets(queries: List[str], asset_dir: Path):
    ytdlp_missing_reason = ""
    if _ytdlp_base_cmd() is None:
        ytdlp_missing_reason = "yt_dlp_module_unavailable"
    elif should_skip_ytdlp_youtube_extraction():
        ytdlp_missing_reason = "youtube_extraction_skipped_no_js_runtime"
    elif not ensure_ytdlp_youtube_extraction_gate():
        ytdlp_missing_reason = "youtube_extraction_gate_closed"
    if ytdlp_missing_reason:
        return {
            "downloaded": [],
            "candidates": [],
            "diagnostics": [
                {
                    "status": ytdlp_missing_reason,
                    "reason": ytdlp_missing_reason,
                    "query_count": len(queries),
                }
            ],
            "note": ytdlp_missing_reason,
            "ytdlp_missing_reason": ytdlp_missing_reason,
        }
    downloaded = []
    diagnostics: List[Dict[str, Any]] = []
    qlist = queries[:YTDLP_SEARCH_QUERY_LIMIT]
    total = len(qlist)
    for qi, q in enumerate(qlist, 1):
        pline("broll", f"youtube query {qi}/{total} q={str(q)[:100]!r}")
        vids = download_youtube_by_search(q, asset_dir, limit=1, diagnostics=diagnostics)
        downloaded.extend(vids)

    missing_reason = ytdlp_missing_reason
    if not downloaded and not missing_reason:
        missing_reason = "youtube_download_failed_or_no_match"
    return {
        "downloaded": downloaded,
        "candidates": [],
        "diagnostics": diagnostics,
        "note": "yt-dlp search mode",
        "ytdlp_missing_reason": missing_reason,
    }

def collect_platform_candidates(queries: List[str], asset_dir: Path) -> Dict[str, Any]:
    print("\n🔎 [플랫폼 후보] Naver/TikTok/Instagram 후보 URL 저장 중...")
    if os.getenv("TODAYDDM_NIGHT_RENDER_TEST", "").strip():
        return {"candidates": [], "note": "night-render-test skips platform manual-review search"}
    if not ENABLE_PLATFORM_CANDIDATE_SEARCH:
        return {"candidates": [], "note": "disabled"}
    search_queries = []
    for q in queries[:6]:
        search_queries += [f"site:naver.com {q}", f"site:youtube.com/shorts {q}", f"site:tiktok.com {q}", f"site:instagram.com/reel {q}"]
    candidates = []
    for q in search_queries[:24]:
        for item in ddg_text_search(q, max_results=5, timelimit="m"):
            candidates.append({**asdict(item), "downloaded": False, "reason": "권리 확인 전 자동 사용 금지"})
    save_json(asset_dir / "platform_manual_review_candidates.json", {"candidates": candidates[:120], "note": "수동 권리 확인 후 LOCAL_STOCK_DIR에 넣으세요."})
    return {"candidates": candidates[:120], "note": "수동 검토 후보"}


def collect_local_stock_assets(asset_dir: Path) -> Dict[str, Any]:
    if ENABLE_LOCAL_BROLL_AUTO_TAGGING:
        if os.getenv("TODAYDDM_NIGHT_RENDER_TEST", "").strip() and LOCAL_BROLL_INDEX_PATH.exists() and not env_bool("LOCAL_BROLL_FORCE_REINDEX", "false"):
            cached = load_json(LOCAL_BROLL_INDEX_PATH) or {}
            cached_items = cached.get("items") if isinstance(cached, dict) else []
            downloaded: List[Dict[str, Any]] = []
            if isinstance(cached_items, list):
                for item in cached_items[:max(1, int(LOCAL_BROLL_MAX_FILES))]:
                    if not isinstance(item, dict):
                        continue
                    raw_path = str(item.get("local_path") or item.get("path") or "").strip()
                    if not raw_path:
                        continue
                    p = Path(raw_path)
                    if not p.exists() and not p.is_absolute():
                        p2 = LOCAL_STOCK_DIR / raw_path
                        if p2.exists():
                            p = p2
                    if not p.exists():
                        continue
                    row = dict(item)
                    row["local_path"] = str(p)
                    row["path"] = str(p)
                    row["asset_type"] = str(
                        row.get("asset_type")
                        or ("video" if p.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"} else "image")
                    )
                    row["source"] = str(row.get("source") or "local_broll_tagged")
                    downloaded.append(row)
            print(f"✅ 로컬 B-roll 태그 인덱스 캐시 사용(night-render-test): {len(downloaded)}개")
            return {
                "downloaded": downloaded,
                "note": f"cached tagged LOCAL_STOCK_DIR={LOCAL_STOCK_DIR}",
                "index_path": str(LOCAL_BROLL_INDEX_PATH),
                "tagged": True,
                "cached": True,
            }
        print("\n🏷️ [Local B-roll] 로컬 스톡 자동 태깅/인덱싱 중...")
        index = build_local_broll_index(asset_dir)
        downloaded = [dict(item) for item in index.get("items", []) if Path(str(item.get("local_path", ""))).exists()]
        print(f"✅ 로컬 B-roll 태그 인덱스: {len(downloaded)}개")
        return {
            "downloaded": downloaded,
            "note": f"tagged LOCAL_STOCK_DIR={LOCAL_STOCK_DIR}",
            "index_path": str(LOCAL_BROLL_INDEX_PATH),
            "tagged": True,
        }

    downloaded: List[Dict[str, Any]] = []
    video_exts = {".mp4", ".mov", ".mkv", ".webm"}
    image_exts = {".jpg", ".jpeg", ".png", ".webp"}
    for p in sorted(LOCAL_STOCK_DIR.glob("**/*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in video_exts:
            downloaded.append({"local_path": str(p), "source": "local_stock", "asset_type": "video", "title": p.stem})
        elif ext in image_exts:
            downloaded.append({"local_path": str(p), "source": "local_stock", "asset_type": "image", "title": p.stem})
    return {"downloaded": downloaded, "note": f"LOCAL_STOCK_DIR={LOCAL_STOCK_DIR}"}


def download_pexels_videos(queries: List[str], asset_dir: Path, limit: int = MAX_PEXELS_VIDEOS) -> Dict[str, Any]:
    if not PEXELS_API_KEY or not ENABLE_PEXELS_FALLBACK:
        return {"downloaded": [], "candidates": [], "note": "PEXELS_API_KEY 없음 또는 비활성"}
    # 한국어 토픽의 경우 Pexels(글로벌 stock)에서 매칭이 불가능하고 멕시코·인도·외국 generic
    # 영상이 끌려오므로 skip. 영어 토픽만 Pexels 활성. (사용자 정책: 토픽 명시적 매칭만 사용)
    topic_has_korean = any(re.search(r"[가-힣]", q) for q in queries[:3])
    if topic_has_korean and PEXELS_REQUIRE_TOPIC_MATCH:
        print("⏭️ Pexels skip: 한국어 토픽은 글로벌 stock에서 매칭 어려움 (외국 generic 위험)")
        return {
            "downloaded": [],
            "candidates": [],
            "note": "한국어 토픽 Pexels skip (PEXELS_REQUIRE_TOPIC_MATCH)",
        }
    print("\n🎬 [Pexels 영상] 보완 영상 검색 중...")
    headers = {"Authorization": PEXELS_API_KEY}
    downloaded: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    seen = set()
    for q in queries[:12]:
        if len(downloaded) >= limit:
            break
        try:
            r = requests.get("https://api.pexels.com/videos/search", headers=headers, params={"query": q, "orientation": "portrait", "per_page": 10}, timeout=18)
            r.raise_for_status()
            videos = r.json().get("videos", [])
            random.shuffle(videos)
            for v in videos:
                if len(downloaded) >= limit:
                    break
                vid = str(v.get("id", ""))
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                files = [f for f in v.get("video_files", []) if f.get("link") and int(f.get("height", 0) or 0) >= 900]
                if not files:
                    continue
                files.sort(key=lambda f: (int(f.get("height", 0) or 0) > int(f.get("width", 0) or 0), int(f.get("width", 0) or 0) * int(f.get("height", 0) or 0)), reverse=True)
                best = files[0]
                path = asset_dir / f"pexels_video_{len(downloaded)+1}_{vid}.mp4"
                item = {"id": vid, "query": q, "url": v.get("url", ""), "source": "pexels_video", "asset_type": "video"}
                candidates.append(item)
                if download_file(str(best["link"]), path, timeout=75):
                    item["local_path"] = str(path)
                    downloaded.append(item)
                    print(f"✅ Pexels 영상 확보: {q}")
        except Exception as exc:
            print(f"⚠️ Pexels 영상 검색 실패: {q} / {exc}")
    return {"downloaded": downloaded, "candidates": candidates, "note": "Pexels 보완 영상"}


def download_pexels_photos(queries: List[str], asset_dir: Path, limit: int = MAX_PEXELS_PHOTOS) -> Dict[str, Any]:
    if not PEXELS_API_KEY or not ENABLE_PEXELS_PHOTO_FALLBACK:
        return {"downloaded": [], "candidates": [], "note": "PEXELS_API_KEY 없음 또는 비활성"}
    # 한국어 토픽은 Pexels 글로벌 stock에서 매칭 어려움 → skip (사용자 정책)
    topic_has_korean = any(re.search(r"[가-힣]", q) for q in queries[:3])
    if topic_has_korean and PEXELS_REQUIRE_TOPIC_MATCH:
        print("⏭️ Pexels 사진 skip: 한국어 토픽 (외국 generic 위험)")
        return {
            "downloaded": [],
            "candidates": [],
            "note": "한국어 토픽 Pexels 사진 skip",
        }
    print("\n🖼️ [Pexels 사진] 보완 사진 검색 중...")
    headers = {"Authorization": PEXELS_API_KEY}
    downloaded: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    seen = set()
    for q in queries[:12]:
        if len(downloaded) >= limit:
            break
        try:
            r = requests.get("https://api.pexels.com/v1/search", headers=headers, params={"query": q, "orientation": "portrait", "per_page": 10}, timeout=18)
            r.raise_for_status()
            photos = r.json().get("photos", [])
            random.shuffle(photos)
            for p in photos:
                if len(downloaded) >= limit:
                    break
                pid = str(p.get("id", ""))
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                src = p.get("src", {})
                link = src.get("large2x") or src.get("large") or src.get("portrait") or src.get("original")
                if not link:
                    continue
                path = asset_dir / f"pexels_photo_{len(downloaded)+1}_{pid}.jpg"
                item = {"id": pid, "query": q, "url": p.get("url", ""), "photographer": p.get("photographer", ""), "source": "pexels_photo", "asset_type": "image"}
                candidates.append(item)
                if download_file(str(link), path, timeout=60):
                    item["local_path"] = str(path)
                    downloaded.append(item)
                    print(f"✅ Pexels 사진 확보: {q}")
        except Exception as exc:
            print(f"⚠️ Pexels 사진 검색 실패: {q} / {exc}")
    return {"downloaded": downloaded, "candidates": candidates, "note": "Pexels 보완 사진"}


def count_downloaded_assets(visual_assets: Dict[str, Any]) -> int:
    return sum(len(visual_assets.get(k, {}).get("downloaded", [])) for k in ["scene_clips", "youtube", "pexels_videos", "pexels_photos", "local_stock"])


def collect_visual_assets(selected_topic: Dict[str, Any], issue_details: Dict[str, Any], metadata: Dict[str, Any], stamp: str) -> Dict[str, Any]:
    asset_dir = RESOURCE_DIR / f"assets_{stamp}"
    asset_dir.mkdir(parents=True, exist_ok=True)
    set_pipeline_stage("assets", "collect_visual_assets")
    pline("assets", f"dir={asset_dir.name} stamp={stamp}")
    ensure_ytdlp_available()
    visual_queries = build_visual_queries(selected_topic, issue_details, metadata)
    pline("assets", f"youtube_queries n={len(visual_queries)} first={str(visual_queries[0])[:80]!r}" if visual_queries else "youtube_queries n=0")
    youtube_assets = collect_youtube_assets(visual_queries, asset_dir)
    pline("assets", f"youtube_downloaded n={len(youtube_assets.get('downloaded', []))}")
    pline("assets", "platform_candidates")
    platform_candidates = collect_platform_candidates(visual_queries, asset_dir)
    if DISABLE_PEXELS_WHEN_YOUTUBE_FOUND and youtube_assets.get("downloaded"):
        pexels_videos = {"downloaded": [], "candidates": [], "note": "YouTube 실제 장면 확보로 Pexels 보완 사용 안 함"}
        pexels_photos = {"downloaded": [], "candidates": [], "note": "YouTube 실제 장면 확보로 Pexels 보완 사용 안 함"}
    else:
        pline("assets", "pexels_videos")
        pexels_videos = download_pexels_videos(visual_queries, asset_dir)
        pline("assets", "pexels_photos")
        pexels_photos = download_pexels_photos(visual_queries, asset_dir)
    pline("assets", "local_stock")
    local_stock = collect_local_stock_assets(asset_dir)
    # local_stock에 토픽 매칭 필터 — 파일명/태그에 토픽 한글 단어 없는 자산 제외
    # (사용자 정책: "pexels_*_멕시코.mp4" 같은 무관 영상이 첫 컷에 끼어드는 문제 차단)
    if LOCAL_STOCK_REQUIRE_TOPIC_MATCH and isinstance(local_stock.get("downloaded"), list):
        _topic_stopwords = {
            "이번", "지금", "오늘", "어제", "내일", "현재", "최근",
            "사건", "사고", "소식", "뉴스", "이슈", "화제",
            "영상", "사진", "장면", "현장", "모습", "관련",
            "사람", "사람들", "여러분", "우리", "우리나라",
        }
        _topic_text = " ".join([
            str(selected_topic.get("topic", "")),
            str(selected_topic.get("title", "")),
            str(selected_topic.get("why_hot", "")),
            " ".join(str(k) for k in (selected_topic.get("keywords") or [])),
        ])
        _topic_korean = {
            tok for tok in re.findall(r"[가-힣]{2,}", _topic_text)
            if tok not in _topic_stopwords
        }
        # pexels_* 자산은 모두 글로벌 stock 검색 결과 — 한국어 파일명이든 영문 파일명이든
        # 실제 영상 컨텐츠는 인도 시장·동남아 거리·축구 경기장 같은 외국 generic. 한국 토픽엔
        # 의미 없으므로 토픽 매칭 단계에서부터 무조건 제외 (사용자 정책: pexels_* 전체 차단).
        # 사용자가 직접 추가한 raw/ 자산은 통과.
        def _is_old_topic_pexels_strict(item: Dict[str, Any]) -> bool:
            raw_path = str(item.get("local_path", "") or item.get("path", ""))
            path_str = unicodedata.normalize("NFC", raw_path).lower()
            name = path_str.split("/")[-1]
            # pexels_ 로 시작하는 모든 파일을 외국 generic으로 간주
            return name.startswith("pexels_")

        if _topic_korean:
            _before_n = len(local_stock["downloaded"])
            _filtered = []
            _old_topic_blocked = 0
            for _item in local_stock["downloaded"]:
                # 옛 토픽 한국어 pexels는 매칭되어도 제외 (파일명만 한국어, 컨텐츠는 generic)
                if _is_old_topic_pexels_strict(_item):
                    _old_topic_blocked += 1
                    continue
                _raw_blob = " ".join(str(v) for v in [
                    _item.get("local_path", ""),
                    _item.get("path", ""),
                    _item.get("title", ""),
                    _item.get("query", ""),
                    " ".join(str(t) for t in (_item.get("broll_visual_tags") or []) if t),
                    " ".join(str(t) for t in (_item.get("broll_words") or []) if t),
                    " ".join(str(t) for t in (_item.get("filename_keywords") or []) if t),
                ])
                # macOS HFS+/APFS는 한국어를 NFD(자모 분리)로 저장 — NFC 정규화 필수
                _blob = unicodedata.normalize("NFC", _raw_blob)
                if any(tk in _blob for tk in _topic_korean):
                    _filtered.append(_item)
            if _old_topic_blocked > 0:
                pline(
                    "assets",
                    f"local_stock pexels_korean blocked: {_old_topic_blocked}개 "
                    "(파일명만 한국어, 컨텐츠 generic — 옛 토픽 검색 결과)",
                )
            # Fallback: 토픽 매칭 자산 0개면 자산 부족 위험 — 단순 OFF가 아니라
            # 옛 토픽 한국어 pexels 자산(pexels_*_한국어단어.mp4)은 fallback에서도 차단.
            # 일반 영문 pexels (pexels_*_crowd/city.mp4)나 영문 stock은 통과.
            if len(_filtered) == 0:
                def _is_old_topic_pexels(item: Dict[str, Any]) -> bool:
                    # Patch 14: pexels_* 전체를 외국 generic으로 간주. fallback에서도 모두 차단.
                    raw_path = str(
                        item.get("local_path", "") or item.get("path", "")
                    )
                    path_str = unicodedata.normalize("NFC", raw_path).lower()
                    name = path_str.split("/")[-1]
                    return name.startswith("pexels_")

                _safer = [
                    _item for _item in local_stock["downloaded"]
                    if not _is_old_topic_pexels(_item)
                ]
                local_stock["downloaded"] = _safer
                local_stock["topic_filter_applied"] = False
                local_stock["topic_filter_skipped_reason"] = "no_match_safer_fallback"
                local_stock["topic_keywords_attempted"] = sorted(_topic_korean)
                local_stock["safer_fallback_removed"] = _before_n - len(_safer)
                pline(
                    "assets",
                    f"⚠️ local_stock topic_filter SKIP (safer fallback): 매칭 0개 → "
                    f"옛 토픽 pexels 제외 {_before_n} → {len(_safer)} "
                    f"(keywords: {sorted(_topic_korean)[:5]})",
                )
            else:
                local_stock["downloaded"] = _filtered
                local_stock["topic_filter_applied"] = True
                local_stock["topic_keywords_used"] = sorted(_topic_korean)
                pline(
                    "assets",
                    f"local_stock topic_filter: {_before_n} → {len(_filtered)} "
                    f"(keywords: {sorted(_topic_korean)[:5]})",
                )

    # 웹 이미지 후보 저장만
    web_candidates = {"candidates": [], "note": "disabled"}
    if ENABLE_WEB_IMAGE_CANDIDATES:
        candidates = []
        for q in visual_queries[:8]:
            for item in ddg_image_candidates(q, max_results=6):
                candidates.append({"query": q, "title": item.get("title", ""), "image": item.get("image", ""), "thumbnail": item.get("thumbnail", ""), "url": item.get("url", ""), "downloaded": False, "reason": "권리 확인 전 자동 사용 금지"})
        web_candidates = {"candidates": candidates[:MAX_WEB_IMAGE_CANDIDATES], "note": "수동 검토 후보"}

    visual_assets = {
        "asset_dir": str(asset_dir),
        "topic": str(selected_topic.get("topic") or ""),
        "visual_queries": visual_queries,
        "scene_visual_keywords": issue_details.get("scene_visual_keywords", []),
        "youtube": youtube_assets,
        "platform_candidates": platform_candidates,
        "pexels_videos": pexels_videos,
        "pexels_photos": pexels_photos,
        "local_stock": local_stock,
        "web_image_candidates": web_candidates,
    }
    visual_assets["youtube_search_diagnostics"] = list(youtube_assets.get("diagnostics") or [])
    visual_assets["scene_clips"] = build_scene_clip_assets(visual_assets)
    asset_count = count_downloaded_assets(visual_assets)
    visual_assets["resource_status"] = {"downloaded_asset_count": asset_count, "min_required": MIN_REAL_ASSETS, "strict_mode": STRICT_RESOURCE_MODE, "ok": asset_count >= MIN_REAL_ASSETS}
    save_json(asset_dir / "asset_report.json", visual_assets)
    pline("assets", f"summary downloaded_total={asset_count} min={MIN_REAL_ASSETS}")
    if asset_count < MIN_REAL_ASSETS:
        print(f"⚠️ 실제 리소스 부족: {asset_count}/{MIN_REAL_ASSETS}")
        print(f"   검색어: {', '.join(visual_queries[:8])}")
    return visual_assets


# =========================================================
# 7. TTS / VIDEO RENDER
# =========================================================

async def _edge_tts_save(text: str, audio_path: Path) -> None:
    # Edge TTS는 가끔 wss 503 / WebSocket handshake 실패 — 최대 3회 재시도 + 백오프
    last_exc = None
    for attempt in range(1, 4):
        try:
            communicate = edge_tts.Communicate(text, EDGE_TTS_VOICE, rate=EDGE_TTS_RATE)
            await communicate.save(str(audio_path))
            return
        except Exception as exc:
            last_exc = exc
            if attempt < 3:
                wait = 1.5 * attempt
                print(
                    f"⚠️ Edge TTS 시도 {attempt}/3 실패 "
                    f"({type(exc).__name__}): {str(exc)[:120]}. {wait:.1f}s 후 재시도",
                    flush=True,
                )
                await asyncio.sleep(wait)
                continue
    raise last_exc  # 3회 모두 실패


async def _edge_tts_save_with_boundaries(text: str, audio_path: Path, subtitle_chunks_path: Path) -> Dict[str, Any]:
    """edge-tts WordBoundary를 함께 저장해 자막 싱크 보정에 사용합니다."""
    audio_path.parent.mkdir(parents=True, exist_ok=True)

    # Edge TTS WebSocket 503/handshake 에러 시 최대 3회 재시도
    last_exc = None
    word_timestamps: List[Dict[str, Any]] = []
    succeeded = False
    for attempt in range(1, 4):
        try:
            communicate = edge_tts.Communicate(text, EDGE_TTS_VOICE, rate=EDGE_TTS_RATE)
            word_timestamps = []
            with audio_path.open("wb") as audio_file:
                async for chunk in communicate.stream():
                    chunk_type = chunk.get("type")
                    if chunk_type == "audio" and chunk.get("data"):
                        audio_file.write(chunk["data"])
                    elif chunk_type == "WordBoundary":
                        word_timestamps.append({
                            "text": str(chunk.get("text", "")).strip(),
                            "offset": float(chunk.get("offset", 0)) / 10_000_000,
                            "duration": float(chunk.get("duration", 0)) / 10_000_000,
                        })
            succeeded = True
            break
        except Exception as exc:
            last_exc = exc
            if attempt < 3:
                wait = 1.5 * attempt
                print(
                    f"⚠️ Edge TTS (boundaries) 시도 {attempt}/3 실패 "
                    f"({type(exc).__name__}): {str(exc)[:120]}. {wait:.1f}s 후 재시도",
                    flush=True,
                )
                await asyncio.sleep(wait)
                continue
    if not succeeded:
        raise last_exc

    total_duration = get_duration_from_tts(audio_path)
    save_json(subtitle_chunks_path, {
        "word_timestamps": word_timestamps,
        "total_duration": total_duration,
        "voice": EDGE_TTS_VOICE,
        "rate": EDGE_TTS_RATE,
    })
    return {"path": str(audio_path), "word_timestamps": word_timestamps, "total_duration": total_duration}


def get_duration_from_tts(audio_path: Path) -> float:
    with AudioFileClip(str(audio_path)) as clip:
        return float(clip.duration)


def generate_tts(text: str, audio_path: Path) -> Path:
    print("\n🎙️ [TTS] 음성 생성 중...")
    asyncio.run(_edge_tts_save(text, audio_path))
    return audio_path


def generate_tts_with_boundaries(text: str, audio_path: Path, subtitle_chunks_path: Path) -> Dict[str, Any]:
    print("\n🎙️ [TTS] 음성 생성 + Word Boundary 수집 중...", flush=True)
    set_pipeline_stage("tts", "edge_tts_boundaries")
    with heartbeat_while(8.0):
        return asyncio.run(_edge_tts_save_with_boundaries(text, audio_path, subtitle_chunks_path))


def build_tts_emotion_map(script_data: Dict[str, Any], subtitles: List[SubtitleChunk]) -> Dict[str, Any]:
    tags: List[Dict[str, Any]] = []
    lines = normalize_script_lines(script_data)
    emotion_words = {
        "놀람": ["충격", "반전", "놀라", "헉", "소름"],
        "긴장": ["긴장", "위기", "논란", "문제", "불안"],
        "당황": ["당황", "어이", "멘붕", "황당"],
        "결론": ["결국", "마지막", "정리", "결론"],
        "cta": ["여러분", "어떻게 생각", "댓글", "선 넘", "이해된다"],
    }
    for i, sub in enumerate(subtitles):
        line = lines[i] if i < len(lines) else str(sub.text)
        low = line.lower()
        emo = "neutral"
        for name, words in emotion_words.items():
            if any(w.lower() in low for w in words):
                emo = name
                break
        tags.append(
            {
                "index": i,
                "text": line,
                "emotion": emo,
                "start": float(sub.start),
                "end": float(sub.end),
                "duration": max(0.0, float(sub.end) - float(sub.start)),
            }
        )
    return {"items": tags, "count": len(tags)}


def normalize_script_lines(script_data: Dict[str, Any]) -> List[str]:
    lines = script_data.get("script_lines", [])
    if not isinstance(lines, list):
        lines = []
    result = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if not result:
        text = clean_text(str(script_data.get("full_text", "")))
        result = [x.strip() for x in re.split(r"(?<=[.!?。！？요다까죠])\s+", text) if x.strip()]
    if USE_PER_UNIT_TTS:
        result = merge_hanging_line_pairs(result)
        result = merge_tts_speech_fragments(result)
        return result
    return result[:12]


def wrap_korean(text: str, line_chars: int = SUBTITLE_LINE_CHARS) -> str:
    """기존 문자 수 기반 줄바꿈. 픽셀 기반 옵션이 꺼졌을 때만 사용됩니다."""
    value = clean_text(text)
    if len(value) <= line_chars:
        return value
    words = value.split(" ")
    lines: List[str] = []
    current = ""
    for word in words:
        test = (current + " " + word).strip()
        if len(test) <= line_chars:
            current = test
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    fixed: List[str] = []
    for line in lines:
        if len(line) <= line_chars + 4:
            fixed.append(line)
        else:
            fixed.extend([line[i:i + line_chars] for i in range(0, len(line), line_chars)])
    return "\n".join(fixed[:SUBTITLE_MAX_LINES])


def text_pixel_width(text: str, font: ImageFont.FreeTypeFont, stroke_width: int = 0) -> int:
    dummy = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    draw = ImageDraw.Draw(dummy)
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    return max(1, bbox[2] - bbox[0])


def wrap_korean_pixel_aware(text: str, font: ImageFont.FreeTypeFont, max_pixel_width: int, stroke_width: int, max_lines: int = SUBTITLE_MAX_LINES) -> str:
    """한글 가변폭을 고려한 픽셀 기반 줄바꿈."""
    value = clean_subtitle_text(text)
    if not value:
        return ""
    if "\n" in value:
        segments = [clean_text(x) for x in value.split("\n") if clean_text(x)]
        out_lines: List[str] = []
        for seg in segments:
            if len(out_lines) >= max_lines:
                break
            remaining = max(1, max_lines - len(out_lines))
            sub = wrap_korean_pixel_aware(seg, font, max_pixel_width, stroke_width, remaining)
            for ln in sub.split("\n"):
                if ln.strip():
                    out_lines.append(ln.strip())
                if len(out_lines) >= max_lines:
                    break
        return "\n".join(out_lines[:max_lines])

    lines: List[str] = []
    current_words: List[str] = []

    def flush_current() -> None:
        nonlocal current_words
        if current_words:
            lines.append(" ".join(current_words))
            current_words = []

    for word in value.split(" "):
        test_line = " ".join(current_words + [word]).strip()
        if text_pixel_width(test_line, font, stroke_width) <= max_pixel_width:
            current_words.append(word)
            continue

        flush_current()

        # 한 단어가 너무 길면 문자 단위로 분리
        if text_pixel_width(word, font, stroke_width) > max_pixel_width:
            chunk = ""
            for ch in word:
                if text_pixel_width(chunk + ch, font, stroke_width) <= max_pixel_width:
                    chunk += ch
                else:
                    if chunk:
                        lines.append(chunk)
                    chunk = ch
            if chunk:
                current_words = [chunk]
        else:
            current_words = [word]

        if len(lines) >= max_lines:
            break

    if len(lines) < max_lines:
        flush_current()

    return "\n".join(lines[:max_lines])


def _split_long_subtitle_text(text: str, max_chars: int) -> List[str]:
    """Patch #7: 한 자막 chunk가 너무 길면 (max_chars 초과) 자연 경계로 2~3개로 분할.

    경계 우선순위:
      1) 한국어 구두점 (,，·、)
      2) 한국어 연결어미 종결 (는데, 면서, 지만, 그런데, 하지만, 그래서)
      3) 띄어쓰기
      4) 글자수 균등 분할 (마지막 수단)
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    # 1) 구두점 기준
    parts = [p.strip() for p in re.split(r"(?<=[,，·、])\s+", cleaned) if p.strip()]
    if len(parts) > 1 and all(len(p) <= max_chars for p in parts):
        return parts

    # 2) 연결어미 기준 (어절 끝에 붙은 경우만)
    conj_pattern = re.compile(r"(?<=(?:는데|면서|지만))\s+|(?:(?<=그런데|하지만|그래서))\s+")
    parts2 = [p.strip() for p in conj_pattern.split(cleaned) if p and p.strip()]
    if len(parts2) > 1 and all(len(p) <= max_chars for p in parts2):
        return parts2

    # 3) 띄어쓰기 기반 balanced 분할 — 균등 길이 (Patch #41-A2 후속)
    # 옛 greedy는 28자에 가깝게 채우고 나머지 5자 정도 짧게 떨어짐 → "있습니다." 만 0.6초 표시 = 어색
    # balanced: 총 길이 / chunk 수 = 목표. 각 chunk가 target ± 어절 단위로 균등하게
    import math
    words = cleaned.split()
    if len(words) >= 2:
        total_chars = sum(len(w) for w in words) + (len(words) - 1)  # 띄어쓰기 포함
        # chunk 수: max_chars 기준 최소값
        n_parts = max(2, math.ceil(total_chars / max(1, max_chars)))
        target = total_chars / n_parts  # 목표 길이
        out: List[str] = []
        buf: List[str] = []
        buf_len = 0
        for w in words:
            test_len = buf_len + (len(w) + 1 if buf else len(w))
            # 목표 길이 도달 + 남은 chunk가 있어야 (마지막 chunk는 알아서)
            if buf and test_len > target and len(out) < n_parts - 1:
                # 현재 chunk를 추가하지 말지 결정 — 어절 단위니까 약간 짧을 수 있음
                if buf_len >= target * 0.6:  # 너무 짧지 않으면 분할
                    out.append(" ".join(buf).strip())
                    buf = [w]
                    buf_len = len(w)
                    continue
            buf.append(w)
            buf_len = test_len
        if buf:
            out.append(" ".join(buf).strip())
        # 마지막 항목이 여전히 max_chars 초과면 재귀로 더 쪼갬
        final: List[str] = []
        for p in out:
            if len(p) > max_chars:
                final.extend(_split_long_subtitle_text(p, max_chars))
            else:
                final.append(p)
        if len(final) >= 2:
            return final

    # 4) 글자수 균등 분할 (단어 분리 불가)
    n_parts = max(2, (len(cleaned) + max_chars - 1) // max_chars)
    chunk_size = (len(cleaned) + n_parts - 1) // n_parts
    return [cleaned[i:i + chunk_size] for i in range(0, len(cleaned), chunk_size)]


def _expand_overlong_subtitles(chunks: List["SubtitleChunk"], max_chars: int) -> List["SubtitleChunk"]:
    """Patch #7: 긴 자막 chunk를 글자수 비례 timing으로 분할. 2줄 cap 유지하면서 전체 표시."""
    if not chunks or max_chars <= 0:
        return list(chunks or [])
    out: List[SubtitleChunk] = []
    for ch in chunks:
        text = (getattr(ch, "text", "") or "").strip()
        if not text:
            out.append(ch)
            continue
        parts = _split_long_subtitle_text(text, max_chars)
        if len(parts) <= 1:
            out.append(ch)
            continue
        total_chars = sum(len(p) for p in parts) or 1
        seg_start = float(ch.start)
        seg_end = float(ch.end)
        seg_dur = max(0.4, seg_end - seg_start)
        cursor = seg_start
        for i, p in enumerate(parts):
            share = (len(p) / total_chars) * seg_dur
            sub_end = seg_end if i == len(parts) - 1 else min(seg_end, cursor + share)
            sub_end = max(cursor + 0.25, sub_end)
            out.append(SubtitleChunk(text=p, start=cursor, end=sub_end))
            cursor = sub_end
    return out


def split_to_subtitles(script_lines: List[str], duration: float) -> List[SubtitleChunk]:
    if not script_lines:
        return [SubtitleChunk("지금 뜨는 이슈 정리", 0, duration)]
    total_chars = sum(max(1, len(x)) for x in script_lines)
    chunks: List[SubtitleChunk] = []
    cursor = 0.0
    for line in script_lines:
        sec = max(1.5, duration * max(1, len(line)) / total_chars)
        start = cursor
        end = min(duration, cursor + sec)
        chunks.append(SubtitleChunk(line, start, end))
        cursor = end
    chunks[-1].end = duration
    return chunks


def _normalize_word_for_match(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]", "", value or "").lower()


def split_to_subtitles_word_aware(script_lines: List[str], word_timestamps: List[Dict[str, Any]], total_duration: float) -> List[SubtitleChunk]:
    """edge-tts WordBoundary를 문장 단위로 직접 배분해 자막 싱크를 맞춥니다.

    원칙:
    1) 각 대본 문장의 단어 수만큼 WordBoundary를 순서대로 소비합니다.
    2) 문장 시작은 첫 단어 offset, 문장 끝은 마지막 단어 offset+duration으로 계산합니다.
    3) Boundary가 부족하거나 실패하면 기존 비율 방식으로 폴백합니다.
    """
    if not script_lines:
        return [SubtitleChunk("지금 뜨는 이슈 정리", 0, total_duration)]
    if not word_timestamps:
        return split_to_subtitles(script_lines, total_duration)

    clean_lines = [clean_text(line) for line in script_lines if clean_text(line)]
    if not clean_lines:
        return split_to_subtitles(script_lines, total_duration)

    subtitles: List[SubtitleChunk] = []
    timestamp_index = 0

    for line_index, line in enumerate(clean_lines):
        line_words = [w for w in line.split() if w.strip()]
        if not line_words:
            continue

        matched_stamps: List[Dict[str, Any]] = []
        for _ in line_words:
            if timestamp_index >= len(word_timestamps):
                break
            matched_stamps.append(word_timestamps[timestamp_index])
            timestamp_index += 1

        if matched_stamps:
            start_time = float(matched_stamps[0].get("offset", 0.0))
            last = matched_stamps[-1]
            end_time = float(last.get("offset", start_time)) + max(0.18, float(last.get("duration", 0.18)))
        else:
            start_time = total_duration * line_index / max(1, len(clean_lines))
            end_time = total_duration * (line_index + 1) / max(1, len(clean_lines))

        start_time = min(max(0.0, start_time), total_duration)
        end_time = min(max(start_time + 0.35, end_time), total_duration)
        subtitles.append(SubtitleChunk(text=line, start=start_time, end=end_time))

    # 자막 사이 빈틈/겹침 보정
    for i in range(len(subtitles) - 1):
        if subtitles[i].end > subtitles[i + 1].start:
            subtitles[i].end = max(subtitles[i].start + 0.2, subtitles[i + 1].start)
    if subtitles:
        subtitles[-1].end = total_duration
    return subtitles


def load_font(size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(CUSTOM_FONT, size)
    except Exception as exc:
        raise RuntimeError(f"폰트 로딩 실패: {CUSTOM_FONT} / {exc}")


def create_text_clip(text: str, fontsize: int, duration: float, start: float, pos: Tuple[str, int] | Tuple[str, str], color: str = "white", stroke_width: int = 5, width: int = 960, align: str = "center") -> ImageClip:
    value = str(text or " ").replace("\r", "").strip() or " "
    font = load_font(fontsize)
    lines = value.split("\n")
    dummy = Image.new("RGBA", (width, 10), (0, 0, 0, 0))
    draw = ImageDraw.Draw(dummy)
    boxes = [draw.textbbox((0, 0), line, font=font, stroke_width=stroke_width) for line in lines]
    heights = [max(1, b[3] - b[1]) for b in boxes]
    h = max(1, sum(heights) + int(fontsize * 0.35) * max(0, len(lines) - 1) + stroke_width * 4)
    img = Image.new("RGBA", (width, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    y = stroke_width * 2
    for line, box, lh in zip(lines, boxes, heights):
        tw = box[2] - box[0]
        if align == "left":
            x = stroke_width * 2
        elif align == "right":
            x = max(stroke_width * 2, width - tw - stroke_width * 2)
        else:
            x = max(stroke_width * 2, (width - tw) // 2)
        draw.text((x, y), line, font=font, fill=color, stroke_width=stroke_width, stroke_fill="black")
        y += lh + int(fontsize * 0.35)
    return ImageClip(np.array(img)).set_start(start).set_duration(duration).set_position(pos)


def create_subtitle_text_clip(
    wrapped_text: str,
    fontsize: int,
    duration: float,
    start: float,
    pos: Tuple[str, int] | Tuple[str, str],
    *,
    emphasis_terms: Optional[List[str]] = None,
    color: str = "white",
    stroke_width: int = 5,
    width: int = 960,
    emphasis_scale: float = 1.12,
) -> ImageClip:
    """동적 강조어: term별 font scale/stroke만 미세 조정 (색상 무지개 금지)."""
    from subtitle_emphasis import apply_subtitle_emphasis

    terms = [t for t in (emphasis_terms or []) if t]
    lines = (wrapped_text or " ").split("\n")
    dummy = Image.new("RGBA", (width, 10), (0, 0, 0, 0))
    draw = ImageDraw.Draw(dummy)
    line_heights: List[int] = []
    line_width = width
    for line in lines:
        segments = apply_subtitle_emphasis(line, terms) if terms else [(line, False)]
        y_acc = stroke_width * 2
        max_h = 0
        for seg_text, emph in segments:
            if not seg_text:
                continue
            fs = max(28, int(round(fontsize * (emphasis_scale if emph else 1.0))))
            sw = stroke_width + (2 if emph else 0)
            font = load_font(fs)
            bbox = draw.textbbox((0, 0), seg_text, font=font, stroke_width=sw)
            lh = max(1, bbox[3] - bbox[1])
            y_acc += lh + int(fs * 0.35)
            max_h = y_acc
        line_heights.append(max(max_h, fontsize + stroke_width * 2))
    total_h = max(1, sum(line_heights) + int(fontsize * 0.2))
    img = Image.new("RGBA", (line_width, total_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    y = stroke_width * 2
    for line, lh in zip(lines, line_heights):
        segments = apply_subtitle_emphasis(line, terms) if terms else [(line, False)]
        x_cursor = stroke_width * 2
        line_y = y
        max_line_h = 0
        for seg_text, emph in segments:
            if not seg_text:
                continue
            fs = max(28, int(round(fontsize * (emphasis_scale if emph else 1.0))))
            sw = stroke_width + (2 if emph else 0)
            font = load_font(fs)
            # Patch #41-A: 강조어에 컬러 적용 (SUBTITLE_EMPHASIS_COLOR env, 예 #FFD700 노란색)
            fill = color
            if emph and SUBTITLE_EMPHASIS_COLOR:
                fill = SUBTITLE_EMPHASIS_COLOR
            draw.text(
                (x_cursor, line_y),
                seg_text,
                font=font,
                fill=fill,
                stroke_width=sw,
                stroke_fill="black",
            )
            bbox = draw.textbbox((0, 0), seg_text, font=font, stroke_width=sw)
            x_cursor += max(1, bbox[2] - bbox[0])
            max_line_h = max(max_line_h, bbox[3] - bbox[1])
        y += max(max_line_h, lh - stroke_width) + int(fontsize * 0.12)
    return ImageClip(np.array(img)).set_start(start).set_duration(duration).set_position(pos)


def animated_text_clip(text: str, fontsize: int, start: float, duration: float, pos_y: int, color: str = "white", stroke_width: int = 6, width: int = 960) -> ImageClip:
    font = load_font(fontsize)
    if ENABLE_PIXEL_AWARE_SUBTITLES:
        wrapped = wrap_korean_pixel_aware(text, font, max(200, width - stroke_width * 6), stroke_width, SUBTITLE_MAX_LINES)
    else:
        wrapped = wrap_korean(text)
    clip = create_text_clip(wrapped, fontsize, duration, start, ("center", pos_y), color=color, stroke_width=stroke_width, width=width)

    def scale_func(t: float) -> float:
        lt = max(0.0, t)
        if lt < 0.10:
            return 0.88 + (lt / 0.10) * 0.16
        if lt < 0.22:
            return 1.04 - ((lt - 0.10) / 0.12) * 0.04
        return 1.0

    try:
        clip = clip_resize(clip, scale_func)
    except Exception:
        pass
    return clip


def _subtitle_driven_minimum_clip(subtitle_duration: float) -> float:
    """자막/대사 한 줄 길이에 따른 최소 허용 영상 장면 길이."""
    if subtitle_duration <= 0:
        return MIN_SCENE_SEC_FOR_EDIT
    if subtitle_duration <= 3.0:
        return 4.0
    if subtitle_duration <= 6.0:
        return 6.0
    return MAX_SCENE_SEC_FOR_EDIT


def infer_scene_content_type_from_plan(scene_plan: Dict[str, Any]) -> str:
    text = clean_text(str(scene_plan.get("script_text", ""))).lower()
    emotions = [str(e).lower() for e in (scene_plan.get("emotion_tags") or [])]
    visuals = [str(v).lower() for v in (scene_plan.get("visual_tags") or [])]
    blob = " ".join([text] + emotions + visuals)
    if any(k in blob for k in ["아기", "유아", "신생아", "baby", "infant", "젖병"]):
        return "baby"
    if any(k in blob for k in ["강아지", "고양이", "반려", "동물", "animal", "pet", "puppy", "kitten", "zoo", "야생"]):
        return "animal"
    if any(k in blob for k in ["웃김", "웃긴", "funny", "개그", "코미디", "lol"]):
        return "funny"
    if "reaction" in emotions:
        return "reaction"
    if any(e in emotions for e in ["shock", "fear", "panic", "tension", "conflict", "hook"]):
        return "emotion"
    return "default"


def choose_safe_scene_segment(
    clip_duration: float,
    subtitle_duration: float = 0.0,
    content_type: str = "default",
    hint_center: Optional[float] = None,
) -> Tuple[float, float, str]:
    """원본 클립 길이·자막·소재 유형에 맞춰 subclip(s,e) 구간을 안전하게 고릅니다."""
    MIN_SCENE_SEC = MIN_SCENE_SEC_FOR_EDIT
    TARGET_SCENE_SEC = TARGET_SCENE_SEC_FOR_EDIT
    MAX_SCENE_SEC = MAX_SCENE_SEC_FOR_EDIT

    if clip_duration <= 0:
        return 0.0, 0.0, "invalid"

    subtitle_floor = _subtitle_driven_minimum_clip(subtitle_duration) if subtitle_duration > 0 else MIN_SCENE_SEC

    if content_type in ["reaction", "emotion", "baby", "animal", "funny"]:
        target = 7.0
    else:
        target = TARGET_SCENE_SEC

    if subtitle_duration > 0:
        target = max(target, subtitle_duration + 0.5)
    target = max(target, subtitle_floor)
    target = min(target, MAX_SCENE_SEC)

    short_full_label = "짧은 원본 전체 사용"
    if clip_duration <= MIN_SCENE_SEC:
        return 0.0, round(clip_duration, 2), short_full_label

    use_duration = min(target, clip_duration)
    half = use_duration / 2.0
    hc = float(hint_center) if hint_center is not None else clip_duration / 2.0
    hc = max(half, min(hc, clip_duration - half)) if clip_duration >= use_duration else clip_duration / 2.0
    start = max(0.0, hc - half)
    end = min(clip_duration, start + use_duration)

    if end - start < use_duration - 1e-4:
        end = clip_duration
        start = max(0.0, end - use_duration)

    if end - start < MIN_SCENE_SEC:
        start = 0.0
        end = min(clip_duration, MAX_SCENE_SEC)

    seg_len = end - start
    if seg_len < 1.5:
        if clip_duration <= MAX_SCENE_SEC:
            return 0.0, round(clip_duration, 2), short_full_label
        start = 0.0
        end = min(clip_duration, MAX_SCENE_SEC)
        seg_len = end - start
        if seg_len < 1.5:
            return 0.0, 0.0, "too_short_skip"

    if subtitle_duration > 0:
        reason = "자막 길이 맞춤"
    else:
        reason = "중앙부 사용"

    return round(start, 2), round(end, 2), reason


def repeat_video_clip(clip: VideoFileClip, duration: float):
    if clip.duration >= duration:
        start = random.uniform(0, max(0, clip.duration - duration))
        return clip.subclip(start, start + duration)
    loops = int(duration // max(0.1, clip.duration)) + 1
    return concatenate_videoclips([clip.copy() for _ in range(loops)]).subclip(0, duration)


def _content_rect() -> Tuple[int, int, int, int]:
    if USE_SHORTS_FRAME_TEMPLATE:
        return (VIDEO_AREA_X, VIDEO_AREA_Y, VIDEO_AREA_W, VIDEO_AREA_H)
    return (0, 0, TARGET_W, TARGET_H)


def _fit_clip_into_rect(clip: Any, rect_w: int, rect_h: int) -> Any:
    """
    Patch #40: **contain-based** 단일 기준선 (사용자 의도)
      · 1.0  = contain (좌우폭 가득, 위아래 검정 자연 발생) ← 원래 사용자 base
      · 1.3  = contain × 1.3 (영상 크게, 검정 띠 줄어듦, 좌우 일부 잘림)
      · 0.9  = contain × 0.9 (영상 더 작게, 검정 띠 더 큼)
      · 1.78 = cover 도달 (검정 X, 좌우 많이 잘림)
    """
    cw = max(1, int(getattr(clip, "w", rect_w)))
    ch = max(1, int(getattr(clip, "h", rect_h)))
    base_scale = min(rect_w / cw, rect_h / ch)  # contain (좌우폭 가득)
    scale = base_scale * BROLL_BASE_ZOOM
    new_w = max(2, int(cw * scale))
    new_h = max(2, int(ch * scale))
    resized = clip_resize(clip, newsize=(new_w, new_h))
    # 한 축이라도 rect 초과면 가운데 crop, 둘 다 미만이면 그대로 (_place_clip_on_canvas가 배치)
    if new_w >= rect_w and new_h >= rect_h:
        try:
            return resized.crop(
                x_center=resized.w / 2, y_center=resized.h / 2,
                width=rect_w, height=rect_h,
            )
        except Exception:
            return resized
    if new_w > rect_w:
        try:
            resized = resized.crop(
                x_center=resized.w / 2, y_center=resized.h / 2,
                width=rect_w, height=new_h,
            )
        except Exception:
            pass
    if new_h > rect_h:
        try:
            resized = resized.crop(
                x_center=resized.w / 2, y_center=resized.h / 2,
                width=resized.w, height=rect_h,
            )
        except Exception:
            pass
    return resized


def _place_clip_on_canvas(content_clip: Any, duration: float) -> Any:
    """
    1080x1920 캔버스에 영상을 배치합니다.
    템플릿 사용 시 기본은 전체 프레임 cover(상하단 템플릿이 위에 overlay).
    FIT_MEDIA_CONTAIN_IN_TEMPLATE=true 일 때만 중앙 영상 영역 contain.
    """
    x, y, w, h = _content_rect()
    bg = ColorClip(size=(TARGET_W, TARGET_H), color=(0, 0, 0)).set_duration(duration)
    px = int(x + (w - int(getattr(content_clip, "w", w))) / 2)
    py = int(y + (h - int(getattr(content_clip, "h", h))) / 2)
    return CompositeVideoClip(
        [bg, content_clip.set_position((px, py))],
        size=(TARGET_W, TARGET_H),
    ).set_duration(duration)


def fit_video_clip(
    path: Path,
    duration: float,
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
    *,
    subtitle_duration: float = 0.0,
    content_type: str = "default",
    clip_role: str = "body",
    target_clip_duration: Optional[float] = None,
    prefer_motion: bool = False,
):
    """
    배경 영상을 쇼츠 중앙 영상 영역에 맞춥니다.
    hook/cta 구간은 center-weighted rhythm trim(choose_rhythm_scene_segment)을 우선합니다.
    """
    from visual_rhythm import choose_rhythm_scene_segment, target_clip_duration_for_role

    raw = VideoFileClip(str(path))
    cdur = float(raw.duration or 0.0)

    hint_center: Optional[float] = None
    hint_start: Optional[float] = None
    hint_end: Optional[float] = None
    if start_time is not None and end_time is not None and float(end_time) > float(start_time):
        hint_start = float(start_time)
        hint_end = float(end_time)
        hint_center = (hint_start + hint_end) / 2.0

    tgt = float(target_clip_duration) if target_clip_duration else target_clip_duration_for_role(clip_role)
    use_rhythm = clip_role in {"hook", "cta"} or target_clip_duration is not None

    if use_rhythm:
        safe_start, safe_end, seg_tag = choose_rhythm_scene_segment(
            cdur,
            target_duration=tgt,
            clip_role=clip_role,
            hint_start=hint_start,
            hint_end=hint_end,
            prefer_motion=prefer_motion or clip_role == "hook",
        )
    else:
        safe_start, safe_end, seg_tag = choose_safe_scene_segment(
            cdur,
            subtitle_duration=max(0.0, float(subtitle_duration)),
            content_type=content_type,
            hint_center=hint_center,
        )

    if seg_tag == "invalid":
        raise RuntimeError(f"클립 길이 무효: {path.name}")

    if seg_tag == "too_short_skip":
        safe_start, safe_end = 0.0, min(MAX_SCENE_SEC_FOR_EDIT, cdur)
        seg_tag = "폴백 최대 구간"
        if safe_end - safe_start < 1.5:
            safe_start, safe_end = 0.0, cdur
            seg_tag = "폴백 원본 전체"

    span = safe_end - safe_start
    if span < MIN_SCENE_SEC_FOR_EDIT:
        print(f"⚠️ 실제 스마트 구간 {span:.2f}s < 권장 최소 {MIN_SCENE_SEC_FOR_EDIT}s ({path.name}, 원본 {cdur:.2f}s)")

    source = raw.subclip(safe_start, safe_end)
    print(f"🎯 스마트 구간 사용: {path.name} / {safe_start:.1f}s~{safe_end:.1f}s / {span:.2f}s / {seg_tag}")

    clip = repeat_video_clip(source, duration)

    if USE_SHORTS_FRAME_TEMPLATE and FIT_MEDIA_CONTAIN_IN_TEMPLATE:
        _, _, rect_w, rect_h = _content_rect()
        clip = _fit_clip_into_rect(clip, rect_w, rect_h)
        return _place_clip_on_canvas(clip.set_duration(duration), duration)

    # Patch #40: contain-based 단일 기준선 (사용자 의도)
    # base = contain scale (좌우폭 가득, 위아래 검정 자연) × BROLL_BASE_ZOOM
    src_w = max(1, int(getattr(clip, "w", TARGET_W)))
    src_h = max(1, int(getattr(clip, "h", TARGET_H)))
    base_scale = min(TARGET_W / src_w, TARGET_H / src_h)  # contain
    scale = base_scale * BROLL_BASE_ZOOM
    new_w = max(2, int(src_w * scale))
    new_h = max(2, int(src_h * scale))
    clip = clip_resize(clip, newsize=(new_w, new_h))
    # 한 축이라도 캔버스 넘으면 그 축 crop
    if new_w > TARGET_W:
        clip = clip.crop(x_center=clip.w / 2, y_center=clip.h / 2, width=TARGET_W, height=clip.h)
    if new_h > TARGET_H:
        clip = clip.crop(x_center=clip.w / 2, y_center=clip.h / 2, width=clip.w, height=TARGET_H)
    # 검정 캔버스에 가운데 배치 (한 축 부족 시 위아래/양옆 자동 검정)
    if clip.w < TARGET_W or clip.h < TARGET_H:
        bg = ColorClip(size=(TARGET_W, TARGET_H), color=(0, 0, 0)).set_duration(duration)
        clip = CompositeVideoClip(
            [bg, clip.set_position("center")],
            size=(TARGET_W, TARGET_H),
        )
    return clip.set_duration(duration)


def fit_image_clip(path: Path, duration: float):
    clip = ImageClip(str(path)).set_duration(duration)

    if USE_SHORTS_FRAME_TEMPLATE and FIT_MEDIA_CONTAIN_IN_TEMPLATE:
        _, _, rect_w, rect_h = _content_rect()
        clip = _fit_clip_into_rect(clip, rect_w, rect_h)
        return _place_clip_on_canvas(clip.set_duration(duration), duration)

    # Patch #40: contain-based 단일 기준선 (영상과 동일)
    src_w = max(1, int(getattr(clip, "w", TARGET_W)))
    src_h = max(1, int(getattr(clip, "h", TARGET_H)))
    base_scale = min(TARGET_W / src_w, TARGET_H / src_h)  # contain
    scale = base_scale * BROLL_BASE_ZOOM
    new_w = max(2, int(src_w * scale))
    new_h = max(2, int(src_h * scale))
    clip = clip_resize(clip, newsize=(new_w, new_h))
    if new_w > TARGET_W:
        clip = clip.crop(x_center=clip.w / 2, y_center=clip.h / 2, width=TARGET_W, height=clip.h)
    if new_h > TARGET_H:
        clip = clip.crop(x_center=clip.w / 2, y_center=clip.h / 2, width=clip.w, height=TARGET_H)
    if clip.w < TARGET_W or clip.h < TARGET_H:
        bg = ColorClip(size=(TARGET_W, TARGET_H), color=(0, 0, 0)).set_duration(duration)
        clip = CompositeVideoClip(
            [bg, clip.set_position("center")],
            size=(TARGET_W, TARGET_H),
        )
    try:
        clip = clip_resize(clip, lambda t: 1 + 0.018 * t)
    except Exception:
        pass
    return clip.set_duration(duration)



def make_clean_card_clip(title: str, subtext: str, duration: float):
    bg = ColorClip(size=(TARGET_W, TARGET_H), color=(12, 15, 24)).set_duration(duration)
    headline = create_text_clip(wrap_korean(title, 10), 94, duration, 0, ("center", 500), color="yellow", stroke_width=5)
    body = create_text_clip(wrap_korean(subtext, 16), 58, duration, 0, ("center", 780), color="white", stroke_width=3)
    return CompositeVideoClip([bg, headline, body], size=(TARGET_W, TARGET_H)).set_duration(duration)




# =========================================================
# 2차 패치: PySceneDetect 기반 영상 컷 분리
# =========================================================

def _seconds_from_timecode(value: Any) -> float:
    """PySceneDetect FrameTimecode 또는 숫자 값을 초 단위로 변환합니다."""
    try:
        if hasattr(value, "get_seconds"):
            return float(value.get_seconds())
        return float(value)
    except Exception:
        return 0.0


def _seg_dur(seg: Dict[str, Any]) -> float:
    return float(seg["end"]) - float(seg["start"])


def _merge_seg_dict(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "start": float(a["start"]),
        "end": float(b["end"]),
        "merged_from": list(a.get("merged_from") or []) + list(b.get("merged_from") or []),
    }


def refine_scene_segments_for_shorts(
    normalized: List[Tuple[float, float]],
    *,
    video_duration: float,
    log_prefix: str = "",
) -> Tuple[List[Tuple[float, float]], List[Dict[str, Any]], Dict[str, Any]]:
    """
    MIN_SCENE_CUT_SECONDS 미만 컷은 인접 컷과 merge, MAX_MERGED_SCENE_SECONDS 초과는 split.
    """
    empty_stats: Dict[str, Any] = {
        "pre_merge_scene_count": 0,
        "pre_merge_short_scene_ratio": 0.0,
        "merged_short_scenes": 0,
        "merged_duration_hint": 0.0,
        "final_scene_count": 0,
        "avg_scene_duration": 0.0,
        "short_scene_ratio": 0.0,
        "scene_count": 0,
        "video_duration": round(float(video_duration or 0.0), 3),
    }
    if not normalized:
        return [], [], dict(empty_stats)

    segs: List[Dict[str, Any]] = [
        {"start": float(s), "end": float(e), "merged_from": [i + 1]}
        for i, (s, e) in enumerate(normalized)
    ]
    pre_count = len(segs)
    short_pre = sum(1 for x in segs if _seg_dur(x) < float(MIN_SCENE_CUT_SECONDS) - 1e-3)
    short_ratio_pre = short_pre / max(1, pre_count)

    merged_rounds = 0
    merged_duration_hint = 0.0
    changed = True
    while changed and len(segs) > 1:
        changed = False
        for k in range(len(segs)):
            if _seg_dur(segs[k]) >= float(MIN_SCENE_CUT_SECONDS) - 1e-3:
                continue
            merged_duration_hint += _seg_dur(segs[k])
            merged_rounds += 1
            if k == 0:
                segs = [_merge_seg_dict(segs[0], segs[1])] + segs[2:]
            elif k == len(segs) - 1:
                segs = segs[:-2] + [_merge_seg_dict(segs[-2], segs[-1])]
            else:
                segs = segs[:k] + [_merge_seg_dict(segs[k], segs[k + 1])] + segs[k + 2 :]
            changed = True
            break

    split_segs: List[Dict[str, Any]] = []
    for seg in segs:
        s, e = float(seg["start"]), float(seg["end"])
        mf = list(seg.get("merged_from") or [])
        d = e - s
        if d <= float(MAX_MERGED_SCENE_SECONDS) + 1e-3:
            split_segs.append(seg)
            continue
        cur = s
        while e - cur > float(MAX_MERGED_SCENE_SECONDS) + 1e-3:
            step = min(float(TARGET_SCENE_SECONDS), e - cur)
            if e - (cur + step) < float(MIN_SCENE_CUT_SECONDS) - 1e-3 and e - cur > float(MAX_MERGED_SCENE_SECONDS) + 1e-3:
                step = max(float(MIN_SCENE_CUT_SECONDS), (e - cur) / 2.0)
            nxt = min(e, cur + step)
            if nxt - cur < 0.25:
                nxt = e
            split_segs.append({"start": cur, "end": nxt, "merged_from": list(mf)})
            cur = nxt
        if e - cur > 1e-3:
            split_segs.append({"start": cur, "end": e, "merged_from": list(mf)})

    i = len(split_segs) - 1
    while i >= 1 and _seg_dur(split_segs[i]) < float(MIN_SCENE_CUT_SECONDS) - 1e-3:
        split_segs[i - 1] = _merge_seg_dict(split_segs[i - 1], split_segs[i])
        split_segs.pop(i)
        i -= 1

    tuples_out = [(float(s["start"]), float(s["end"])) for s in split_segs][: int(SCENE_MAX_PER_ASSET)]
    split_segs = split_segs[: int(SCENE_MAX_PER_ASSET)]

    metas: List[Dict[str, Any]] = []
    for si, seg in enumerate(split_segs, 1):
        s, ed = float(seg["start"]), float(seg["end"])
        metas.append({
            "scene_index": si,
            "start": s,
            "end": ed,
            "duration": round(ed - s, 3),
            "merged_from": list(seg.get("merged_from") or [si]),
        })

    n = len(tuples_out)
    avg_d = sum(ed - ss for ss, ed in tuples_out) / max(1, n) if tuples_out else 0.0
    short_post = sum(1 for ss, ed in tuples_out if ed - ss < float(MIN_SCENE_CUT_SECONDS) - 1e-3)
    stats: Dict[str, Any] = {
        "pre_merge_scene_count": pre_count,
        "pre_merge_short_scene_ratio": round(short_ratio_pre, 4),
        "merged_short_scenes": merged_rounds,
        "merged_duration_hint": round(merged_duration_hint, 3),
        "final_scene_count": n,
        "avg_scene_duration": round(avg_d, 3),
        "short_scene_ratio": round(short_post / max(1, n), 4) if n else 0.0,
        "scene_count": n,
        "video_duration": round(float(video_duration or 0.0), 3),
    }
    print(
        f"{log_prefix}✂️ SceneDetect refine: merged_short_scenes={merged_rounds} "
        f"merged_duration≈{stats['merged_duration_hint']}s final_scene_count={n} (pre_merge={pre_count})"
    )
    print(
        f"{log_prefix}📊 SceneDetect quality: avg_scene_duration={stats['avg_scene_duration']}s "
        f"short_scene_ratio={stats['short_scene_ratio']} scene_count={stats['scene_count']}"
    )
    return tuples_out, metas, stats


def detect_video_scenes_with_meta(video_path: Path) -> Tuple[List[Tuple[float, float]], List[Dict[str, Any]], Dict[str, Any]]:
    """
    PySceneDetect로 영상 내부 컷을 찾고 Shorts 친화 merge/split·메타를 붙입니다.
    """
    try:
        duration = ffprobe_duration(video_path)
    except Exception as exc:
        print(f"⚠️ 장면 감지 duration 확인 실패: {video_path.name} / {exc}")
        return [], [], {
            "pre_merge_scene_count": 0,
            "pre_merge_short_scene_ratio": 0.0,
            "merged_short_scenes": 0,
            "merged_duration_hint": 0.0,
            "final_scene_count": 0,
            "avg_scene_duration": 0.0,
            "short_scene_ratio": 0.0,
            "scene_count": 0,
            "video_duration": 0.0,
        }

    if duration <= SCENE_MIN_DURATION:
        meta = {
            "scene_index": 1,
            "start": 0.0,
            "end": float(duration),
            "duration": round(float(duration), 3),
            "merged_from": [1],
        }
        st = {
            "pre_merge_scene_count": 1,
            "pre_merge_short_scene_ratio": 0.0,
            "merged_short_scenes": 0,
            "merged_duration_hint": 0.0,
            "final_scene_count": 1,
            "avg_scene_duration": round(float(duration), 3),
            "short_scene_ratio": 0.0,
            "scene_count": 1,
            "video_duration": round(float(duration), 3),
        }
        return [(0.0, duration)], [meta], st

    scenes: List[Tuple[float, float]] = []
    try:
        from scenedetect import SceneManager, open_video  # type: ignore
        from scenedetect.detectors import ContentDetector  # type: ignore

        video = open_video(str(video_path))
        manager = SceneManager()
        manager.add_detector(ContentDetector(threshold=float(SCENE_DETECT_THRESHOLD), min_scene_len=max(1, int(FPS * SCENE_MIN_DURATION))))
        manager.detect_scenes(video=video, show_progress=False)
        detected = manager.get_scene_list()
        for start_tc, end_tc in detected:
            start = max(0.0, _seconds_from_timecode(start_tc))
            end = min(duration, _seconds_from_timecode(end_tc))
            if end - start >= SCENE_MIN_DURATION:
                scenes.append((start, end))
    except ImportError:
        print("⚠️ scenedetect 미설치: pip install scenedetect[opencv]")
    except Exception as exc:
        print(f"⚠️ PySceneDetect 장면 감지 실패: {video_path.name} / {exc}")

    if len(scenes) <= 1 and duration > max(SCENE_MAX_DURATION, SCENE_DETECT_FALLBACK_CHUNK_SECONDS * 2):
        scenes = []
        step = max(SCENE_MIN_DURATION, float(SCENE_DETECT_FALLBACK_CHUNK_SECONDS))
        t = 0.0
        while t < duration - SCENE_MIN_DURATION and len(scenes) < SCENE_MAX_PER_ASSET:
            end = min(duration, t + min(SCENE_MAX_DURATION, step))
            if end - t >= SCENE_MIN_DURATION:
                scenes.append((t, end))
            t += step

    normalized: List[Tuple[float, float]] = []
    for start, end in scenes:
        dur = end - start
        if dur > SCENE_MAX_DURATION:
            normalized.append((start, min(end, start + SCENE_MAX_DURATION)))
        else:
            normalized.append((start, end))
        if len(normalized) >= SCENE_MAX_PER_ASSET:
            break

    refined, metas, stats = refine_scene_segments_for_shorts(
        normalized,
        video_duration=duration,
        log_prefix=f"[{video_path.name}] ",
    )
    return refined, metas, stats


def detect_video_scenes(video_path: Path) -> List[Tuple[float, float]]:
    """컷 (start,end) 튜플만 필요할 때 — 내부적으로 with_meta 사용."""
    return detect_video_scenes_with_meta(video_path)[0]


def extract_scene_clip(source_path: Path, output_path: Path, start: float, end: float) -> bool:
    """ffmpeg로 특정 구간을 별도 mp4 장면 파일로 추출합니다."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists() and output_path.stat().st_size > 0:
        return True
    duration = max(0.2, float(end) - float(start))
    pline("ffmpeg", f"scene_extract file={source_path.name} span={start:.2f}-{end:.2f}s dur={duration:.2f}s -> {output_path.name}")
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{float(start):.3f}",
        "-i", str(source_path),
        "-t", f"{duration:.3f}",
        "-an",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "23",
        "-pix_fmt", "yuv420p",
        str(output_path),
    ]
    try:
        proc = run_subprocess(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            subprocess_log_tag="ffmpeg-scene",
        )
        if proc.returncode != 0:
            print(f"⚠️ 장면 추출 실패: {source_path.name} / {proc.stderr[-300:]}")
            return False
        return output_path.exists() and output_path.stat().st_size > 0
    except Exception as exc:
        print(f"⚠️ 장면 추출 예외: {source_path.name} / {exc}")
        return False


def analyze_scene_clip_basic(scene_path: Path) -> Dict[str, Any]:
    """OpenCV가 있으면 밝기/움직임을 가볍게 추정합니다. 실패해도 편집은 계속됩니다."""
    result: Dict[str, Any] = {"brightness": "unknown", "motion": "medium", "analysis_ok": False}
    try:
        import cv2  # type: ignore
        cap = cv2.VideoCapture(str(scene_path))
        prev_gray = None
        brightness_values: List[float] = []
        motion_values: List[float] = []
        frame_idx = 0
        while frame_idx < 18:
            ok, frame = cap.read()
            if not ok:
                break
            frame_idx += 1
            if frame_idx % 3 != 0:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            small = cv2.resize(gray, (160, 90))
            brightness_values.append(float(small.mean()))
            if prev_gray is not None:
                diff = cv2.absdiff(small, prev_gray)
                motion_values.append(float(diff.mean()))
            prev_gray = small
        cap.release()
        if brightness_values:
            b = sum(brightness_values) / len(brightness_values)
            if b < 65:
                result["brightness"] = "dark"
            elif b > 165:
                result["brightness"] = "bright"
            else:
                result["brightness"] = "normal"
        if motion_values:
            m = sum(motion_values) / len(motion_values)
            if m >= 12:
                result["motion"] = "fast"
            elif m <= 4:
                result["motion"] = "slow"
            else:
                result["motion"] = "medium"
        result["analysis_ok"] = True
    except Exception:
        pass
    return result


def _scene_source_mtime_ns(st: os.stat_result) -> int:
    return int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))


def _scene_source_stable_dir_name(source_path: Path) -> str:
    """원본 경로 기준 안정 해시(출력 디렉터리명). mtime/size는 scene_manifest.json source_stat로 검증."""
    try:
        key = str(source_path.resolve())
    except OSError:
        key = str(source_path)
    digest = hashlib.sha256(key.encode("utf-8", errors="replace")).hexdigest()
    return f"s_{digest[:22]}"


def split_single_video_asset_to_scenes(asset: Dict[str, Any], scene_root: Path, asset_index: int) -> List[Dict[str, Any]]:
    source_path = Path(str(asset.get("local_path") or asset.get("path") or ""))
    if not source_path.exists() or source_path.suffix.lower() not in {".mp4", ".mov", ".mkv", ".webm"}:
        return []

    try:
        st_now = source_path.stat()
    except OSError:
        return []

    src_stat_now = {
        "path": str(source_path.resolve()),
        "size": int(st_now.st_size),
        "mtime_ns": _scene_source_mtime_ns(st_now),
    }
    out_dir = scene_root / _scene_source_stable_dir_name(source_path)
    manifest_path = out_dir / "scene_manifest.json"
    if SCENE_REUSE_CACHE:
        cached = load_json(manifest_path)
        if cached and isinstance(cached.get("scenes"), list):
            sm = cached.get("source_stat") if isinstance(cached.get("source_stat"), dict) else {}
            meta_ok = (
                int(sm.get("size", -1)) == int(src_stat_now["size"])
                and int(sm.get("mtime_ns", -1)) == int(src_stat_now["mtime_ns"])
                and str(sm.get("path") or "") == str(src_stat_now["path"])
            )
            scenes_cached: List[Dict[str, Any]] = []
            if meta_ok:
                for item in cached.get("scenes", []):
                    p = Path(str(item.get("local_path", "")))
                    if p.exists() and p.stat().st_size > 0:
                        scenes_cached.append(dict(item))
                if scenes_cached:
                    pline(
                        "scene-detect",
                        f"reuse_cache file={source_path.name} scenes={len(scenes_cached)} asset_index={asset_index}",
                    )
                    return scenes_cached

    set_pipeline_stage("scene_detect", source_path.name)
    pline("scene-detect", f"detect_scenes asset_index={asset_index} file={source_path.name}")
    with progress_span("ffmpeg", f"detect_video_scenes {source_path.name}"):
        boundaries, cut_metas, scene_quality = detect_video_scenes_with_meta(source_path)
    scenes: List[Dict[str, Any]] = []
    scene_cut_definitions: List[Dict[str, Any]] = []
    _bounds = boundaries[: int(SCENE_MAX_PER_ASSET)]
    for bi, (start, end) in enumerate(_bounds):
        duration = max(0.0, float(end) - float(start))
        if duration < float(MIN_SCENE_EXTRACT_SECONDS) - 1e-3:
            print(
                f"⚠️ scene skip: {source_path.name} 구간 {start:.2f}~{end:.2f}s "
                f"({duration:.2f}s < MIN_SCENE_EXTRACT_SECONDS={MIN_SCENE_EXTRACT_SECONDS})"
            )
            continue
        scene_idx = len(scenes) + 1
        output_path = out_dir / f"scene_{scene_idx:03d}_{start:.1f}_{end:.1f}.mp4"
        pline(
            "broll",
            f"scene_extract {bi + 1}/{len(_bounds)} in={source_path.name} out={output_path.name} "
            f"range={start:.2f}-{end:.2f}s",
        )
        if not extract_scene_clip(source_path, output_path, start, end):
            continue
        basic = analyze_scene_clip_basic(output_path)
        raw_mf = cut_metas[bi].get("merged_from") if bi < len(cut_metas) and isinstance(cut_metas[bi], dict) else None
        if isinstance(raw_mf, list) and raw_mf:
            mf = [int(x) for x in raw_mf]
        else:
            mf = [bi + 1]
        scene_cut_metadata = {
            "scene_index": scene_idx,
            "start": float(start),
            "end": float(end),
            "duration": round(duration, 3),
            "merged_from": mf,
        }
        scene_cut_definitions.append(dict(scene_cut_metadata))
        title = clean_text(" ".join([
            str(asset.get("title", source_path.stem)),
            f"scene {scene_idx}",
            str(asset.get("query", "")),
            str(basic.get("motion", "")),
            str(basic.get("brightness", "")),
        ]))
        scene_asset = dict(asset)
        # 3차 패치: 부모 로컬 B-roll 태그를 장면 컷에도 승계합니다.
        parent_visual_tags = asset.get("broll_visual_tags") or asset.get("visual_tags") or []
        parent_emotion_tags = asset.get("broll_emotion_tags") or asset.get("emotion_tags") or []
        parent_motion_tags = asset.get("broll_motion_tags") or asset.get("motion_tags") or []

        scene_asset.update({
            "local_path": str(output_path),
            "path": str(output_path),
            "asset_type": "video",
            "source": f"scene_clip:{asset.get('source', 'video')}",
            "title": title,
            "parent_path": str(source_path),
            "parent_title": asset.get("title", source_path.stem),
            "scene_index": scene_idx,
            "scene_start": start,
            "scene_end": end,
            "scene_duration": duration,
            "scene_motion": basic.get("motion", "medium"),
            "scene_brightness": basic.get("brightness", "unknown"),
            "scene_analysis": basic,
            "scene_cut_metadata": scene_cut_metadata,
            "broll_visual_tags": parent_visual_tags,
            "broll_emotion_tags": parent_emotion_tags,
            "broll_motion_tags": parent_motion_tags if parent_motion_tags else [basic.get("motion", "medium")],
            "visual_tags": parent_visual_tags,
            "emotion_tags": parent_emotion_tags,
            "motion_tags": parent_motion_tags if parent_motion_tags else [basic.get("motion", "medium")],
            "broll_category": asset.get("broll_category", "scene_clip"),
        })
        scenes.append(scene_asset)

    save_json(manifest_path, {
        "source_path": str(source_path),
        "source_stat": src_stat_now,
        "source_title": asset.get("title", source_path.stem),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scene_detect_quality": scene_quality,
        "scene_cut_definitions": scene_cut_definitions,
        "scenes": scenes,
    })
    return scenes


def _keywords_for_scene_detect_ranking(visual_assets: Dict[str, Any]) -> List[str]:
    kws: List[str] = []
    for x in visual_assets.get("visual_queries") or []:
        s = str(x).strip()
        if s:
            kws.append(s)
    for item in visual_assets.get("scene_visual_keywords") or []:
        if isinstance(item, dict):
            for x in item.get("keywords") or []:
                s = str(x).strip()
                if s:
                    kws.append(s)
    seen: Set[str] = set()
    out: List[str] = []
    for k in kws:
        low = k.lower()
        if low not in seen:
            seen.add(low)
            out.append(k)
    return out[:96]


def _scene_detect_effective_max_sources() -> int:
    base = max(4, int(SCENE_DETECT_MAX_SOURCE_VIDEOS))
    v = str(os.getenv("TODAYDDM_NIGHT_RENDER_TEST", "")).strip().lower()
    if v in {"1", "true", "yes", "on"}:
        return max(4, min(base, int(NIGHT_RENDER_SCENE_DETECT_MAX)))
    return base


def build_scene_clip_assets(visual_assets: Dict[str, Any]) -> Dict[str, Any]:
    """다운로드된 비디오 에셋을 컷 단위 에셋으로 확장합니다."""
    if not ENABLE_SCENE_DETECTION:
        return {"downloaded": [], "note": "disabled"}

    print("\n✂️ [SceneDetect] 다운로드 영상 컷 분리 중...")
    asset_dir = Path(str(visual_assets.get("asset_dir", RESOURCE_DIR)))
    scene_root = asset_dir / "scenes"
    video_exts = {".mp4", ".mov", ".mkv", ".webm"}
    max_total = _scene_detect_effective_max_sources()
    rank_keywords = _keywords_for_scene_detect_ranking(visual_assets)

    y_items: List[Dict[str, Any]] = []
    for item in visual_assets.get("youtube", {}).get("downloaded", []):
        p = Path(str(item.get("local_path", "")))
        if p.exists() and p.suffix.lower() in video_exts:
            d = dict(item)
            d["source_group"] = "youtube"
            y_items.append(d)

    p_items: List[Dict[str, Any]] = []
    for item in visual_assets.get("pexels_videos", {}).get("downloaded", []):
        p = Path(str(item.get("local_path", "")))
        if p.exists() and p.suffix.lower() in video_exts:
            d = dict(item)
            d["source_group"] = "pexels_videos"
            p_items.append(d)

    loc_all: List[Dict[str, Any]] = []
    for item in visual_assets.get("local_stock", {}).get("downloaded", []):
        p = Path(str(item.get("local_path", "")))
        if p.exists() and p.suffix.lower() in video_exts:
            d = dict(item)
            d["source_group"] = "local_stock"
            loc_all.append(d)

    remain = max(0, int(max_total))
    y_take = y_items[:remain]
    remain = max(0, remain - len(y_take))
    p_take = p_items[:remain]
    remain = max(0, remain - len(p_take))
    loc_sorted = sorted(
        loc_all,
        key=lambda it: -asset_match_score(
            str(it.get("title", "")) + " " + Path(str(it.get("local_path", ""))).stem,
            rank_keywords,
        ),
    )
    loc_take = loc_sorted[:remain] if remain > 0 else []

    source_assets: List[Dict[str, Any]] = y_take + p_take + loc_take
    scene_detect_stats = {
        "scene_detect_targets": len(source_assets),
        "scene_detect_max_sources": max_total,
        "youtube_videos": len(y_take),
        "pexels_videos": len(p_take),
        "local_stock_videos_total": len(loc_all),
        "local_stock_videos_included": len(loc_take),
    }
    pline(
        "scene-detect",
        f"scene_detect_targets={scene_detect_stats['scene_detect_targets']} max_sources={max_total} "
        f"youtube={scene_detect_stats['youtube_videos']} pexels={scene_detect_stats['pexels_videos']} "
        f"local_stock_total={scene_detect_stats['local_stock_videos_total']} "
        f"local_included={scene_detect_stats['local_stock_videos_included']}",
    )
    scenes: List[Dict[str, Any]] = []
    report: List[Dict[str, Any]] = []
    n_src = len(source_assets)
    for idx, asset in enumerate(source_assets, 1):
        try:
            pline(
                "scene-detect",
                f"source video {idx}/{n_src} file={Path(str(asset.get('local_path'))).name}",
            )
            asset_scenes = split_single_video_asset_to_scenes(asset, scene_root, idx)
            scenes.extend(asset_scenes)
            report.append({
                "source": asset.get("local_path", ""),
                "title": asset.get("title", ""),
                "scene_count": len(asset_scenes),
            })
            print(f"✅ 컷 분리: {Path(str(asset.get('local_path'))).name} → {len(asset_scenes)}개")
        except Exception as exc:
            print(f"⚠️ 컷 분리 실패: {asset.get('local_path', '')} / {exc}")
            report.append({"source": asset.get("local_path", ""), "error": str(exc)})

    payload = {
        "downloaded": scenes,
        "note": "PySceneDetect scene clips",
        "source_video_count": len(source_assets),
        "scene_count": len(scenes),
        "report": report,
        "scene_detect_stats": scene_detect_stats,
    }
    if SAVE_SCENE_DETECTION_REPORT:
        try:
            save_json(asset_dir / "scene_detection_report.json", payload)
        except Exception as exc:
            print(f"⚠️ scene_detection_report 저장 실패: {exc}")
    print(f"✂️ [SceneDetect] 총 장면 컷 {len(scenes)}개 생성")
    return payload

# =========================================================
# 1차 패치: 감정 태그 + 장면 선택 점수화
# =========================================================

EMOTION_KEYWORD_MAP: Dict[str, List[str]] = {
    "hook": ["지금", "방금", "난리", "폭발", "심상치", "이 장면", "터졌", "소름"],
    "tension": ["긴장", "심상치", "불안", "위험", "급박", "경고", "주의", "비상"],
    "shock": ["충격", "놀라", "경악", "당황", "믿기", "역대급", "갑자기"],
    "panic": ["뛰", "도망", "대피", "혼란", "아수라장", "급하게", "몰려", "인파"],
    "fear": ["공포", "무섭", "소름", "연기", "화재", "폭발", "사이렌", "비명"],
    "conflict": ["논란", "갈리", "분노", "항의", "싸움", "충돌", "비판", "반박"],
    "reaction": ["반응", "댓글", "커뮤니티", "사람들", "다들", "온라인", "SNS", "화제"],
    "twist": ["근데", "그런데", "하지만", "문제는", "더 충격", "여기서 끝", "알고보니", "반전"],
    "calm": ["결국", "마지막", "여운", "생각", "어떻게", "왜냐면", "핵심"],
}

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

EMOTION_TO_VISUAL_HINTS: Dict[str, List[str]] = {
    "hook": ["news", "phone_sns", "city"],
    "tension": ["city", "police", "news"],
    "shock": ["reaction", "phone_sns", "news"],
    "panic": ["crowd", "running", "police"],
    "fear": ["fire_smoke", "police", "city"],
    "conflict": ["crowd", "phone_sns", "news"],
    "reaction": ["phone_sns", "crowd", "news"],
    "twist": ["phone_sns", "news", "city"],
    "calm": ["city", "phone_sns", "news"],
}


def _tokens_for_scoring(text: str) -> List[str]:
    tokens = re.findall(r"[가-힣A-Za-z0-9]{2,}", clean_text(text).lower())
    blocked = {
        "오늘", "지금", "영상", "현장", "쇼츠", "유튜브", "반응", "관련", "장면",
        "today", "video", "shorts", "youtube", "scene", "vertical", "official"
    }
    result: List[str] = []
    for t in tokens:
        if t in blocked:
            continue
        if t not in result:
            result.append(t)
    return result[:18]


def infer_emotion_tags(text: str, line_index: int = 0, total_lines: int = 1) -> List[str]:
    """자막 한 줄의 감정 역할을 규칙 기반으로 추정합니다. GPT 호출 없이 빠르게 동작합니다."""
    base = clean_text(text)
    tags: List[str] = []
    for tag, keys in EMOTION_KEYWORD_MAP.items():
        if any(k.lower() in base.lower() for k in keys):
            tags.append(tag)
    if line_index == 0 and "hook" not in tags:
        tags.insert(0, "hook")
    if total_lines >= 4 and line_index >= total_lines - 2 and not any(t in tags for t in ["calm", "reaction"]):
        tags.append("calm")
    if not tags:
        tags.append("tension")
    return tags[:3]


def infer_visual_tags_from_text(text: str) -> List[str]:
    found: List[str] = []
    low = clean_text(text).lower()
    for tag, keys in VISUAL_TAG_KEYWORD_MAP.items():
        if any(k.lower() in low for k in keys):
            found.append(tag)
    return found[:5]


def build_scene_plan(script_data: Dict[str, Any], visual_assets: Dict[str, Any]) -> List[Dict[str, Any]]:
    """script_lines를 컷 단위 scene_plan으로 변환합니다."""
    lines = normalize_script_lines(script_data)
    if not lines:
        lines = ["지금 난리난 이유", "현장 분위기 심상치 않습니다", "근데 더 충격인 건", "여러분은 어떻게 보시나요"]

    scene_count = max(5, min(8, len(lines) or 6))
    grouped: List[List[str]] = [[] for _ in range(scene_count)]
    for idx, line in enumerate(lines):
        bucket = min(scene_count - 1, int(idx * scene_count / max(1, len(lines))))
        grouped[bucket].append(line)

    plan: List[Dict[str, Any]] = []
    for i, group in enumerate(grouped):
        scene_text = " ".join(group).strip() or lines[min(i, len(lines) - 1)]
        keywords = scene_keywords_for_index(visual_assets, i)
        keyword_text = " ".join(keywords)
        emotion_tags = infer_emotion_tags(scene_text, i, scene_count)
        visual_tags = infer_visual_tags_from_text(scene_text + " " + keyword_text)
        for emotion in emotion_tags:
            for hint in EMOTION_TO_VISUAL_HINTS.get(emotion, []):
                if hint not in visual_tags:
                    visual_tags.append(hint)
        motion_tags: List[str] = []
        if any(t in emotion_tags for t in ["panic", "shock", "fear"]):
            motion_tags.append("fast")
        elif any(t in emotion_tags for t in ["twist", "calm"]):
            motion_tags.append("slow")
        else:
            motion_tags.append("medium")
        plan.append({
            "scene_index": i,
            "script_text": scene_text,
            "keywords": keywords,
            "emotion_tags": emotion_tags,
            "visual_tags": visual_tags[:6],
            "motion_tags": motion_tags,
        })
    visual_assets["scene_plan"] = plan
    return plan


def describe_asset_for_scoring(item: Dict[str, Any]) -> str:
    path = Path(str(item.get("path") or item.get("local_path") or ""))
    bvc = item.get("broll_visual_content") if isinstance(item.get("broll_visual_content"), dict) else {}
    bvc_tags = " ".join([str(x) for x in bvc.get("visual_tags", [])]) if isinstance(bvc.get("visual_tags"), list) else ""
    bvc_use = " ".join([str(x) for x in bvc.get("recommended_use", [])]) if isinstance(bvc.get("recommended_use"), list) else ""
    fields = [
        str(item.get("title", "")),
        str(item.get("query", "")),
        str(item.get("source", "")),
        str(item.get("source_type", "")),
        str(item.get("asset_type", "")),
        str(item.get("broll_category", "")),
        " ".join([str(x) for x in item.get("broll_words", [])]) if isinstance(item.get("broll_words"), list) else "",
        " ".join([str(x) for x in item.get("broll_visual_tags", [])]) if isinstance(item.get("broll_visual_tags"), list) else "",
        " ".join([str(x) for x in item.get("broll_emotion_tags", [])]) if isinstance(item.get("broll_emotion_tags"), list) else "",
        " ".join([str(x) for x in item.get("broll_motion_tags", [])]) if isinstance(item.get("broll_motion_tags"), list) else "",
        " ".join([str(x) for x in item.get("visual_tags", [])]) if isinstance(item.get("visual_tags"), list) else "",
        " ".join([str(x) for x in item.get("emotion_tags", [])]) if isinstance(item.get("emotion_tags"), list) else "",
        " ".join([str(x) for x in item.get("motion_tags", [])]) if isinstance(item.get("motion_tags"), list) else "",
        bvc_tags,
        bvc_use,
        str(bvc.get("scene_type", "")),
        str(bvc.get("motion_level", "")),
        str(bvc.get("brightness_level", "")),
        str(bvc.get("quality_level", "")),
        str(bvc.get("orientation", "")),
        path.stem,
        str(item.get("url", "")),
    ]
    return clean_text(" ".join(fields))


def score_asset_for_scene(item: Dict[str, Any], scene_plan: Dict[str, Any], scene_duration: float) -> Tuple[int, Dict[str, Any]]:
    """키워드 + 감정 + 비주얼 + 출처 + 전사 구간 점수를 합산합니다."""
    keywords = [str(x) for x in scene_plan.get("keywords", [])]
    emotion_tags = [str(x) for x in scene_plan.get("emotion_tags", [])]
    visual_tags = [str(x) for x in scene_plan.get("visual_tags", [])]
    motion_tags = [str(x) for x in scene_plan.get("motion_tags", [])]

    desc = describe_asset_for_scoring(item)
    desc_low = desc.lower()
    score = 0
    reasons: List[str] = []

    # 2차 패치: 컷 분리된 장면의 실제 움직임/밝기 메타데이터를 감정 점수에 반영
    scene_motion = str(item.get("scene_motion", "")).lower()
    scene_brightness = str(item.get("scene_brightness", "")).lower()
    if scene_motion and scene_motion in [str(x).lower() for x in motion_tags]:
        score += MOTION_SCORE_WEIGHT * 3
        reasons.append(f"scene_motion={scene_motion}")
    if scene_brightness == "dark" and any(t in emotion_tags for t in ["tension", "fear", "panic"]):
        score += EMOTION_SCORE_WEIGHT
        reasons.append("dark_tension_bonus")
    if item.get("source", "").startswith("scene_clip:"):
        score += SOURCE_SCORE_WEIGHT * 3
        reasons.append("scene_clip_bonus")

    keyword_score = asset_match_score(desc, keywords)
    if keyword_score:
        score += keyword_score * VISUAL_SCORE_WEIGHT
        reasons.append(f"keyword={keyword_score}")

    # scene text의 의미 토큰도 반영
    script_tokens = _tokens_for_scoring(str(scene_plan.get("script_text", "")))
    script_match = sum(1 for token in script_tokens if token.lower() in desc_low)
    if script_match:
        score += script_match * VISUAL_SCORE_WEIGHT
        reasons.append(f"script_token={script_match}")

    # 감정 태그 자체가 파일명/검색어에 들어간 경우 가산
    emotion_match = sum(1 for tag in emotion_tags if tag.lower() in desc_low)
    if emotion_match:
        score += emotion_match * EMOTION_SCORE_WEIGHT
        reasons.append(f"emotion={emotion_match}")

    # 감정에서 유도한 시각 태그와 에셋 설명 매칭
    visual_match = 0
    for tag in visual_tags:
        candidates = [tag] + VISUAL_TAG_KEYWORD_MAP.get(tag, [])
        if any(str(c).lower() in desc_low for c in candidates):
            visual_match += 1
    if visual_match:
        score += visual_match * VISUAL_SCORE_WEIGHT
        reasons.append(f"visual_tag={visual_match}")

    # 3차 패치: 로컬 B-roll 자동 태그 필드와 scene_plan 태그를 직접 비교
    broll_visual_tags = [str(x) for x in item.get("broll_visual_tags", [])] if isinstance(item.get("broll_visual_tags"), list) else []
    broll_emotion_tags = [str(x) for x in item.get("broll_emotion_tags", [])] if isinstance(item.get("broll_emotion_tags"), list) else []
    broll_motion_tags = [str(x) for x in item.get("broll_motion_tags", [])] if isinstance(item.get("broll_motion_tags"), list) else []
    direct_visual = len(set([x.lower() for x in visual_tags]) & set([x.lower() for x in broll_visual_tags]))
    direct_emotion = len(set([x.lower() for x in emotion_tags]) & set([x.lower() for x in broll_emotion_tags]))
    direct_motion = len(set([x.lower() for x in motion_tags]) & set([x.lower() for x in broll_motion_tags]))
    if direct_visual:
        score += direct_visual * VISUAL_SCORE_WEIGHT * 2
        reasons.append(f"broll_visual={direct_visual}")
    if direct_emotion:
        score += direct_emotion * EMOTION_SCORE_WEIGHT * 2
        reasons.append(f"broll_emotion={direct_emotion}")
    if direct_motion:
        score += direct_motion * MOTION_SCORE_WEIGHT * 2
        reasons.append(f"broll_motion={direct_motion}")

    bvc = item.get("broll_visual_content") if isinstance(item.get("broll_visual_content"), dict) else {}
    ml = str(bvc.get("motion_level", "")).lower()
    scene_motion_map = {"high": "fast", "medium": "medium", "low": "slow"}
    mapped = scene_motion_map.get(ml, "")
    if mapped and mapped in [str(x).lower() for x in motion_tags]:
        score += int(MOTION_SCORE_WEIGHT * 2)
        reasons.append(f"broll_motion_level={ml}")
    bl = str(bvc.get("brightness_level", "")).lower()
    if bl == "dark" and any(t in emotion_tags for t in ["tension", "fear", "panic"]):
        score += int(EMOTION_SCORE_WEIGHT)
        reasons.append("broll_brightness_dark_emotion")
    for vt in bvc.get("visual_tags") or []:
        if not isinstance(vt, str):
            continue
        vlow = vt.lower()
        if any(vlow == str(x).lower() for x in visual_tags):
            score += int(VISUAL_SCORE_WEIGHT)
            reasons.append(f"broll_visual_signal={vt}")

    motion_match = 0
    for tag in motion_tags:
        if tag in {"fast", "medium", "slow"} and tag in desc_low:
            motion_match += 1
    if motion_match:
        score += motion_match * MOTION_SCORE_WEIGHT
        reasons.append(f"motion={motion_match}")

    # 출처 품질 가중치: 실제 유튜브/로컬 스톡을 Pexels generic보다 우선
    source_hint = desc_low
    source_bonus = 0
    if "youtube" in source_hint or "youtu" in source_hint:
        source_bonus += SOURCE_SCORE_WEIGHT * 2
    if "local_broll_tagged" in source_hint:
        source_bonus += SOURCE_SCORE_WEIGHT * 4
    elif "local" in source_hint or "stock" in source_hint:
        source_bonus += SOURCE_SCORE_WEIGHT * 2
    if "pexels" in source_hint:
        source_bonus += SOURCE_SCORE_WEIGHT
    if source_bonus:
        score += source_bonus
        reasons.append(f"source={source_bonus}")

    # 전사 기반 스마트 구간이 있으면 기존 로직과 연결
    transcript = item.get("transcript", [])
    segment_info: Optional[Tuple[float, float, int]] = None
    if isinstance(transcript, list) and transcript:
        combined_keywords = keywords + visual_tags + emotion_tags + script_tokens
        segment = find_best_video_segment(cast(List[Dict[str, Any]], transcript), combined_keywords, scene_duration)
        if segment:
            segment_info = segment
            segment_bonus = int(segment[2]) * 2
            score += segment_bonus
            reasons.append(f"transcript_segment={segment[2]}")

    brightness_profile = _broll_brightness_profile(item)
    dark_penalty = float(brightness_profile.get("dark_penalty") or 0.0)
    brightness_bonus = float(brightness_profile.get("brightness_bonus") or 0.0)
    if dark_penalty:
        score -= int(round(dark_penalty))
        reasons.append(f"dark_penalty=-{dark_penalty:g}")
    if brightness_bonus:
        score += int(round(brightness_bonus))
        reasons.append(f"brightness_bonus=+{brightness_bonus:g}")

    semantic_fields: Dict[str, Any] = {}
    if evaluate_semantic_relevance_from_index is not None:
        try:
            semantic = evaluate_semantic_relevance_from_index(item, scene_plan)
            sem_penalty = int(round(float(semantic.get("semantic_penalty") or 0.0)))
            sem_bonus = int(round(float(semantic.get("semantic_bonus") or 0.0)))
            if sem_penalty:
                score -= sem_penalty
                reasons.append(f"semantic_penalty=-{sem_penalty}")
            if sem_bonus:
                score += sem_bonus
                reasons.append(f"semantic_bonus=+{sem_bonus}")
            semantic_fields = {
                "topic_visual_profile": str(semantic.get("topic_visual_profile") or ""),
                "forbidden_tag_hits": list(semantic.get("forbidden_tag_hits") or []),
                "allowed_tag_hits": list(semantic.get("allowed_tag_hits") or []),
                "semantic_relevance_level": str(semantic.get("semantic_relevance_level") or ""),
                "reject_reason": str(semantic.get("reject_reason") or ""),
                "selected_reason": "legacy_keyword_score",
            }
        except Exception:
            pass

    detail = {
        "score": score,
        "reasons": reasons,
        "emotion_tags": emotion_tags,
        "visual_tags": visual_tags,
        "motion_tags": motion_tags,
        "segment": segment_info,
        "dark_penalty": round(dark_penalty, 3),
        "brightness_bonus": round(brightness_bonus, 3),
        "brightness_profile": brightness_profile,
        **semantic_fields,
    }
    return score, detail

def asset_pool_from_visual_assets(visual_assets: Dict[str, Any]) -> List[Dict[str, Any]]:
    pool: List[Dict[str, Any]] = []
    priority = ["scene_clips", "youtube", "local_stock", "pexels_videos", "pexels_photos"]
    for key in priority:
        for item in visual_assets.get(key, {}).get("downloaded", []):
            p = item.get("local_path")
            if not p:
                continue
            path = Path(str(p))
            if not path.exists():
                continue
            asset_type = item.get("asset_type") or ("video" if path.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"} else "image")
            enriched = dict(item)
            if str(item.get("source", "")).startswith("scene_clip:"):
                try:
                    sd = float(item.get("scene_duration") or 0)
                except (TypeError, ValueError):
                    sd = 0.0
                if sd > 0 and sd < float(MIN_SCENE_EXTRACT_SECONDS) - 1e-3:
                    continue
                enriched["is_aroll"] = True
                enriched["source_type"] = "scene_clip"
            enriched["asset_type"] = str(asset_type)
            enriched["path"] = str(path)
            enriched["title"] = str(item.get("title", key))
            if key == "youtube":
                enriched["source_group"] = "youtube"
                enriched["source_type"] = "youtube"
                enriched["is_aroll"] = True
            pool.append(enriched)
    return pool


def asset_match_score(asset_title: str, keywords: List[str]) -> int:
    haystack = clean_text(asset_title).lower()
    score = 0
    for kw in keywords:
        for token in re.findall(r"[가-힣A-Za-z0-9]{2,}", str(kw).lower()):
            if token in haystack:
                score += 2
    return score


def apply_dynamic_zoom_pan(clip: Any, duration: float) -> Any:
    """배경에 미세한 줌/팬을 넣습니다. 템플릿 모드에서는 과확대를 방지하기 위해 끕니다."""
    if USE_SHORTS_FRAME_TEMPLATE:
        return clip.set_duration(duration)

    if not ENABLE_DYNAMIC_ZOOM_PAN or random.random() > ZOOM_PAN_PROBABILITY:
        return clip.set_duration(duration)

    zoom_factor = random.uniform(max(1.0, ZOOM_PAN_MIN), max(ZOOM_PAN_MIN, ZOOM_PAN_MAX))
    pan_x = random.uniform(-0.035, 0.035) * TARGET_W
    pan_y = random.uniform(-0.025, 0.025) * TARGET_H

    try:
        zoomed = clip_resize(clip, lambda t: 1.0 + (zoom_factor - 1.0) * min(1.0, max(0.0, t / max(0.1, duration))))

        def pos(t: float):
            ratio = min(1.0, max(0.0, t / max(0.1, duration)))
            x = -abs(zoomed.w - TARGET_W) / 2 + pan_x * (1 - 2 * ratio)
            y = -abs(zoomed.h - TARGET_H) / 2 + pan_y * (1 - 2 * ratio)
            return (x, y)

        return CompositeVideoClip(
            [zoomed.set_position(pos)],
            size=(TARGET_W, TARGET_H)
        ).set_duration(duration)
    except Exception:
        return clip.set_duration(duration)



def scene_keywords_for_index(visual_assets: Dict[str, Any], index: int) -> List[str]:
    result: List[str] = []
    scene_visual_keywords = visual_assets.get("scene_visual_keywords", [])
    if isinstance(scene_visual_keywords, list):
        for item in scene_visual_keywords:
            if isinstance(item, dict) and int(item.get("line_index", -1)) == index:
                result += [str(x) for x in item.get("keywords", [])]
    if not result:
        result += [str(x) for x in visual_assets.get("visual_queries", [])[:8]]
    return result


def choose_asset_for_scene(
    pool: List[Dict[str, Any]],
    keywords: List[str],
    fallback_index: int,
    scene_duration: float,
    usage_counts: Optional[Dict[str, int]] = None,
    scene_plan: Optional[Dict[str, Any]] = None,
    selection_report: Optional[List[Dict[str, Any]]] = None,
    prev_selected_path: Optional[str] = None,
    recent_path_history: Optional[List[str]] = None,
    cross_run_path_history: Optional[List[str]] = None,
    youtube_aroll_prefer: bool = False,
) -> Dict[str, Any]:
    """
    1차 패치 적용:
    - 기존 키워드 매칭
    - 자막 줄 기반 emotion_tags / visual_tags / motion_tags
    - 출처 품질 가중치
    - 전사 구간 매칭
    을 합산해서 장면별 최적 에셋을 고릅니다.
    """
    if not pool:
        raise ValueError("empty asset pool")

    usage_counts = usage_counts or {}
    scene_plan = scene_plan or {"keywords": keywords, "emotion_tags": ["tension"], "visual_tags": [], "motion_tags": ["medium"], "script_text": ""}
    scored: List[Tuple[int, int, Dict[str, Any], Dict[str, Any]]] = []
    used_paths = {p for p, n in usage_counts.items() if int(n or 0) > 0}
    recent_paths = list(recent_path_history or [])
    cross_run_paths = list(cross_run_path_history or [])
    recent_stems = [
        broll_asset_stem_key_from_index(p) if broll_asset_stem_key_from_index else Path(p).stem
        for p in recent_paths
    ]
    prev_source_id = (
        broll_asset_source_id_key_from_index({"path": prev_selected_path})
        if prev_selected_path and broll_asset_source_id_key_from_index
        else None
    )

    # broll_index 기반 scene 선택 엔진을 우선 시도합니다.
    if pick_broll_for_scene_from_index is not None and not youtube_aroll_prefer:
        try:
            scene_ctx = {
                "emotion": (scene_plan.get("emotion_tags") or [None])[0],
                "keywords": [str(x) for x in scene_plan.get("keywords", [])],
                "visual_tags": [str(x) for x in scene_plan.get("visual_tags", [])],
                "motion_tags": [str(x) for x in scene_plan.get("motion_tags", [])],
                "duration": float(scene_duration),
                "topic": str(scene_plan.get("topic") or ""),
                "script_text": str(scene_plan.get("script_text") or ""),
                "visual_substitution_mode": str(scene_plan.get("visual_substitution_mode") or ""),
                "aroll_pool_count": int(scene_plan.get("aroll_pool_count") or 0),
                "min_aroll_scenes_for_aroll_only": int(scene_plan.get("min_aroll_scenes_for_aroll_only") or MIN_AROLL_SCENES_FOR_AROLL_ONLY),
                "enough_aroll": bool(scene_plan.get("enough_aroll")),
            }
            selected = pick_broll_for_scene_from_index(
                scene_ctx,
                used_paths=used_paths,
                recent_paths=recent_paths,
                cross_run_paths=cross_run_paths,
                prev_path=prev_selected_path,
            )
            if not selected and pick_random_broll_from_index is not None:
                selected = pick_random_broll_from_index(
                    emotion=str(scene_ctx["emotion"] or "") or None,
                    keyword=(scene_ctx["keywords"][0] if scene_ctx["keywords"] else None),
                    min_quality=0,
                )
            if isinstance(selected, dict):
                selected_path = str(selected.get("local_path") or selected.get("path") or "")
                if selected_path:
                    matched_pool = None
                    for item in pool:
                        p = str(item.get("path") or item.get("local_path") or "")
                        if p == selected_path:
                            matched_pool = dict(item)
                            break
                    picked = matched_pool if matched_pool is not None else dict(selected)
                    picked["path"] = selected_path
                    picked["local_path"] = selected_path
                    picked["asset_type"] = str(
                        picked.get("asset_type")
                        or ("video" if Path(selected_path).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"} else "image")
                    )
                    picked["title"] = str(picked.get("title") or Path(selected_path).stem)
                    picked["source_type"] = _asset_source_type_label(picked)
                    picked["is_aroll"] = picked["source_type"] == "youtube"
                    picked["scene_match_score"] = int(float(selected.get("scene_pick_score") or 999))
                    picked["scene_match_detail"] = {
                        "score": picked["scene_match_score"],
                        "reasons": list(selected.get("scene_pick_matched") or ["selector_pick"]),
                        "emotion_tags": scene_plan.get("emotion_tags", []),
                        "visual_tags": scene_plan.get("visual_tags", []),
                        "motion_tags": scene_plan.get("motion_tags", []),
                        "asset_visual_tags": list(selected.get("visual_tags") or selected.get("broll_visual_tags") or []),
                        "dark_penalty": float(selected.get("scene_pick_dark_penalty") or 0.0),
                        "brightness_bonus": float(selected.get("scene_pick_brightness_bonus") or 0.0),
                        "brightness_profile": dict(selected.get("scene_pick_brightness_profile") or {}),
                        "selected_reason": str(selected.get("scene_pick_selected_reason") or "selector_pick"),
                        "reject_reason": str(selected.get("scene_pick_reject_reason") or ""),
                    }
                    block_prev = bool(prev_selected_path and str(selected_path) == str(prev_selected_path) and len(pool) > 1)
                    block_usage = int(usage_counts.get(str(selected_path), 0) or 0) >= int(MAX_SAME_ASSET_USES) and len(pool) > 1
                    if not block_prev and not block_usage:
                        if selection_report is not None:
                            sem_row = _semantic_fields_from_pick(selected, scene_plan)
                            selection_report.append({
                                "scene_index": int(scene_plan.get("scene_index", fallback_index)),
                                "script_text": scene_plan.get("script_text", ""),
                                "keywords": keywords[:8],
                                "emotion_tags": scene_plan.get("emotion_tags", []),
                                "visual_tags": scene_plan.get("visual_tags", []),
                                "selected_title": picked.get("title", ""),
                                "selected_path": selected_path,
                                "source_type": picked.get("source_type", ""),
                                "is_aroll": bool(picked.get("is_aroll")),
                                "selected_score": picked["scene_match_score"],
                                "selected_reasons": picked["scene_match_detail"].get("reasons", []),
                                "selected_visual_tags": picked["scene_match_detail"].get("asset_visual_tags", []),
                                "dark_penalty": picked["scene_match_detail"].get("dark_penalty", 0.0),
                                "brightness_bonus": picked["scene_match_detail"].get("brightness_bonus", 0.0),
                                "brightness_profile": picked["scene_match_detail"].get("brightness_profile", {}),
                                "selected_reason": sem_row.get("selected_reason") or picked["scene_match_detail"].get("selected_reason", ""),
                                "reject_reason": sem_row.get("reject_reason") or picked["scene_match_detail"].get("reject_reason", ""),
                                "topic_visual_profile": sem_row.get("topic_visual_profile", ""),
                                "forbidden_tag_hits": sem_row.get("forbidden_tag_hits", []),
                                "allowed_tag_hits": sem_row.get("allowed_tag_hits", []),
                                "semantic_relevance_level": sem_row.get("semantic_relevance_level", ""),
                                "top_candidates": [],
                            })
                        return picked
                    print("⚠️ broll 인덱스 픽이 직전 컷/재사용 제한과 충돌 — 키워드 점수 경로로 폴백합니다.")
        except Exception as exc:
            print(f"⚠️ broll selector fallback: {exc}")

    effective_pool = pool
    black_reject_reason = ""
    non_black_pool = [item for item in pool if not bool(_broll_brightness_profile(item).get("black_screen_risk"))]
    if len(non_black_pool) >= 3:
        effective_pool = non_black_pool
        black_reject_reason = "black_screen_risk_excluded_alternatives_available"

    for idx, item in enumerate(effective_pool):
        path = Path(str(item.get("path")))
        used_count = usage_counts.get(str(path), 0)

        if prev_selected_path and str(path) == prev_selected_path and len(pool) > 1:
            continue
        if (
            is_consecutive_asset_duplicate_from_index
            and is_consecutive_asset_duplicate_from_index(
                item,
                prev_path=prev_selected_path,
                prev_source_id=prev_source_id,
            )
            and len(pool) > 1
        ):
            continue

        # 같은 에셋이 너무 많이 쓰였으면 다른 후보를 우선합니다.
        if used_count >= MAX_SAME_ASSET_USES and len(pool) > 1:
            continue

        if ENABLE_EMOTION_SCENE_SCORING:
            base_score, detail = score_asset_for_scene(item, scene_plan, scene_duration)
        else:
            base_score = asset_match_score(str(item.get("title", "")) + " " + path.stem, keywords)
            detail = {"score": base_score, "reasons": ["legacy_keyword"], "emotion_tags": [], "visual_tags": [], "motion_tags": []}

        # 이미 사용한 에셋은 점수를 낮춰 반복 장면을 줄입니다.
        if used_count > 0:
            penalty = used_count * 4
            base_score -= penalty
            detail.setdefault("reasons", []).append(f"reuse_penalty=-{penalty}")

        if diversity_penalty_for_item_from_index:
            div_pen, div_notes = diversity_penalty_for_item_from_index(
                item,
                prev_path=prev_selected_path,
                prev_source_id=prev_source_id,
                recent_paths=recent_paths,
                recent_stems=recent_stems,
                cross_run_paths=cross_run_paths,
            )
            if div_pen:
                base_score -= int(div_pen)
                detail.setdefault("reasons", []).extend(div_notes)

        if youtube_aroll_prefer and _is_youtube_aroll_item(item) and _youtube_aroll_safe(item):
            base_score += SOURCE_SCORE_WEIGHT * 6
            detail.setdefault("reasons", []).append("youtube_aroll_prefer_bonus")

        segment = detail.get("segment")
        if isinstance(segment, (tuple, list)) and len(segment) >= 2:
            item = dict(item)
            item["selected_segment_times"] = (float(segment[0]), float(segment[1]))
            item["segment_match_score"] = segment[2] if len(segment) >= 3 else 0

        item = dict(item)
        item["source_type"] = _asset_source_type_label(item)
        item["is_aroll"] = item["source_type"] == "youtube"
        item["scene_match_score"] = base_score
        item["scene_match_detail"] = detail
        if black_reject_reason:
            item["scene_match_detail"]["reject_reason"] = black_reject_reason
        scored.append((base_score, idx, item, detail))

    # 모든 후보가 사용 제한에 걸리면 제한을 풀고 다시 선택합니다.
    if not scored:
        print("⚠️ 소스 부족으로 재사용 (에셋 제한 완화)")
        return choose_asset_for_scene(
            pool,
            keywords,
            fallback_index,
            scene_duration,
            usage_counts={},
            scene_plan=scene_plan,
            selection_report=selection_report,
            prev_selected_path=prev_selected_path,
            recent_path_history=recent_paths,
            cross_run_path_history=cross_run_paths,
        )

    scored.sort(key=lambda x: (x[0], -abs(x[1] - fallback_index)), reverse=True)
    best_score, best_idx, best_item, best_detail = scored[0]

    if selection_report is not None:
        sem_row = {
            "topic_visual_profile": str(best_detail.get("topic_visual_profile") or ""),
            "forbidden_tag_hits": list(best_detail.get("forbidden_tag_hits") or []),
            "allowed_tag_hits": list(best_detail.get("allowed_tag_hits") or []),
            "semantic_relevance_level": str(best_detail.get("semantic_relevance_level") or ""),
            "reject_reason": str(best_detail.get("reject_reason") or ""),
            "selected_reason": str(best_detail.get("selected_reason") or "highest_scene_score_after_dark_brightness_adjustment"),
        }
        selection_report.append({
            "scene_index": int(scene_plan.get("scene_index", fallback_index)),
            "script_text": scene_plan.get("script_text", ""),
            "keywords": keywords[:8],
            "emotion_tags": scene_plan.get("emotion_tags", []),
            "visual_tags": scene_plan.get("visual_tags", []),
            "selected_title": best_item.get("title", ""),
            "selected_path": str(best_item.get("path") or best_item.get("local_path") or ""),
            "source_type": best_item.get("source_type", ""),
            "is_aroll": bool(best_item.get("is_aroll")),
            "selected_score": best_score,
            "selected_reasons": best_detail.get("reasons", []),
            "selected_visual_tags": list(best_item.get("visual_tags") or best_item.get("broll_visual_tags") or []),
            "dark_penalty": best_detail.get("dark_penalty", 0.0),
            "brightness_bonus": best_detail.get("brightness_bonus", 0.0),
            "brightness_profile": best_detail.get("brightness_profile", {}),
            "selected_reason": sem_row["selected_reason"],
            "reject_reason": best_detail.get("reject_reason", "") or sem_row["reject_reason"],
            "topic_visual_profile": sem_row["topic_visual_profile"],
            "forbidden_tag_hits": sem_row["forbidden_tag_hits"],
            "allowed_tag_hits": sem_row["allowed_tag_hits"],
            "semantic_relevance_level": sem_row["semantic_relevance_level"],
            "top_candidates": [
                {
                    "title": str(x[2].get("title", ""))[:90],
                    "path": str(x[2].get("path") or x[2].get("local_path") or ""),
                    "score": x[0],
                    "reasons": x[3].get("reasons", []),
                    "dark_penalty": x[3].get("dark_penalty", 0.0),
                    "brightness_bonus": x[3].get("brightness_bonus", 0.0),
                    "brightness_profile": x[3].get("brightness_profile", {}),
                }
                for x in scored[:5]
            ],
        })

    threshold = max(MIN_ASSET_RELEVANCE_SCORE, MIN_EMOTION_SCENE_SCORE if ENABLE_EMOTION_SCENE_SCORING else MIN_ASSET_RELEVANCE_SCORE)
    if best_score >= threshold:
        return best_item

    best_title = str(best_item.get("title", ""))
    if ENABLE_GENERIC_FILLER_VIDEO:
        print(f"⚠️ 관련 에셋 부족: score={best_score}, filler 사용: {best_title}")
        return pool[fallback_index % len(pool)]

    raise RuntimeError(
        "장면과 감정이 맞는 배경 영상을 찾지 못했습니다. "
        f"best_score={best_score}, 필요={threshold}, best={best_title}. "
        "검색어를 구체화하거나 LOCAL_STOCK_DIR에 관련 영상을 넣으세요."
    )



def normalize_subtitle_chunks_for_rhythm_visual(subtitle_chunks: List[SubtitleChunk], duration: float) -> List[SubtitleChunk]:
    """Per-line TTS 자막 구간을 유지하고, 줄 사이 pause까지 visual이 덮도록 확장합니다."""
    cleaned: List[SubtitleChunk] = []
    for ch in subtitle_chunks:
        text = clean_text(ch.text)
        if not text:
            continue
        start = max(0.0, min(float(ch.start), duration))
        end = max(start + 0.05, min(float(ch.end), duration))
        if end <= start:
            continue
        cleaned.append(SubtitleChunk(text=text, start=start, end=end))

    if not cleaned:
        return [SubtitleChunk("지금 뜨는 이슈 정리", 0.0, duration)]

    cleaned.sort(key=lambda x: x.start)
    expanded: List[SubtitleChunk] = []
    cap = max(1, LINE_PLACEMENT_MAX_CLIPS)
    n = min(len(cleaned), cap)
    for i in range(n):
        ch = cleaned[i]
        start = float(ch.start)
        if i + 1 < n:
            end = min(float(cleaned[i + 1].start), duration)
        else:
            end = duration
        end = max(start + 0.05, min(end, duration))
        expanded.append(SubtitleChunk(ch.text, start, end))

    if expanded and expanded[0].start > 0.05:
        expanded[0].start = 0.0
    if expanded:
        expanded[-1].end = duration
    return expanded


def normalize_subtitle_chunks_for_line_placement(subtitle_chunks: List[SubtitleChunk], duration: float) -> List[SubtitleChunk]:
    """자막 타이밍을 기준으로 컷 배치용 구간을 정리합니다."""
    if USE_PER_UNIT_TTS:
        return normalize_subtitle_chunks_for_rhythm_visual(subtitle_chunks, duration)
    cleaned: List[SubtitleChunk] = []
    for ch in subtitle_chunks:
        text = clean_text(ch.text)
        if not text:
            continue
        start = max(0.0, min(float(ch.start), duration))
        end = max(start + 0.05, min(float(ch.end), duration))
        if end <= start:
            continue
        cleaned.append(SubtitleChunk(text=text, start=start, end=end))

    if not cleaned:
        return [SubtitleChunk("지금 뜨는 이슈 정리", 0.0, duration)]

    cleaned.sort(key=lambda x: x.start)
    fixed: List[SubtitleChunk] = []
    cursor = 0.0
    for ch in cleaned[:max(1, LINE_PLACEMENT_MAX_CLIPS)]:
        start = cursor if not LINE_PLACEMENT_USE_SUBTITLE_TIMING else max(cursor, ch.start)
        sub_span = max(1e-3, float(ch.end) - float(ch.start))
        floor_sec = max(float(LINE_PLACEMENT_MIN_CLIP_SECONDS), _subtitle_driven_minimum_clip(sub_span))
        end = max(start + floor_sec, float(ch.end))
        end = min(end, duration)
        if end <= start:
            continue
        fixed.append(SubtitleChunk(ch.text, start, end))
        cursor = end
        if cursor >= duration:
            break

    # 마지막 컷이 전체 오디오 끝까지 이어지게 보정합니다.
    if fixed:
        if fixed[0].start > 0.05:
            fixed[0].start = 0.0
        fixed[-1].end = duration
    return fixed


def build_line_level_scene_plan(script_data: Dict[str, Any], visual_assets: Dict[str, Any], subtitle_chunks: List[SubtitleChunk], duration: float) -> List[Dict[str, Any]]:
    """자막/스크립트 기반 scene timeline을 생성해 컷 배치 단위로 사용합니다."""
    video_topic = str(visual_assets.get("topic") or script_data.get("topic") or "").strip()
    sub_mode = str(visual_assets.get("visual_substitution_mode") or "none")
    chunks = normalize_subtitle_chunks_for_line_placement(subtitle_chunks, duration)
    subtitle_segments = [
        {
            "text": ch.text,
            "start": float(ch.start),
            "end": float(ch.end),
        }
        for ch in chunks
    ]
    if USE_PER_UNIT_TTS:
        timeline = [
            {
                "scene_index": i,
                "text": clean_text(ch.text),
                "start": float(ch.start),
                "end": float(ch.end),
                "emotion": "news",
                "intensity": 0.5,
                "keywords": scene_keywords_for_index(visual_assets, i),
                "visual_tags": [],
                "topic": video_topic,
                "visual_substitution_mode": sub_mode,
            }
            for i, ch in enumerate(chunks)
        ]
    else:
        timeline = analyze_scene_timeline(
            script_data=script_data,
            subtitle_segments=subtitle_segments,
            total_duration=duration,
        )
    if not timeline:
        timeline = [
            {
                "scene_index": i,
                "text": clean_text(ch.text),
                "start": float(ch.start),
                "end": float(ch.end),
                "emotion": "news",
                "intensity": 0.5,
                "keywords": scene_keywords_for_index(visual_assets, i),
                "visual_tags": [],
            }
            for i, ch in enumerate(chunks)
        ]

    for row in timeline:
        if isinstance(row, dict):
            row.setdefault("visual_substitution_mode", sub_mode)
            row.setdefault("topic", video_topic)

    plan: List[Dict[str, Any]] = []
    total = len(timeline)
    for i, row in enumerate(timeline):
        scene_text = clean_text(str(row.get("text") or ""))
        start = float(row.get("start") or 0.0)
        end = float(row.get("end") or start + 0.1)
        scene_emotion = str(row.get("emotion") or "news").lower()
        scene_intensity = float(row.get("intensity") or 0.5)
        keywords = [str(x) for x in row.get("keywords", []) if str(x).strip()]
        if not keywords:
            keywords = scene_keywords_for_index(visual_assets, i)
        keyword_text = " ".join(keywords)
        emotion_tags = [scene_emotion] + [x for x in infer_emotion_tags(scene_text, i, total) if x != scene_emotion]
        visual_tags = [str(x) for x in row.get("visual_tags", []) if str(x).strip()]
        for x in infer_visual_tags_from_text(scene_text + " " + keyword_text):
            if x not in visual_tags:
                visual_tags.append(x)
        for emotion in emotion_tags:
            for hint in EMOTION_TO_VISUAL_HINTS.get(emotion, []):
                if hint not in visual_tags:
                    visual_tags.append(hint)
        motion_tags: List[str] = []
        if scene_intensity >= 0.8 or any(t in emotion_tags for t in ["panic", "shock", "fear"]):
            motion_tags.append("fast")
        elif scene_intensity <= 0.35 or any(t in emotion_tags for t in ["twist", "calm", "sad"]):
            motion_tags.append("slow")
        else:
            motion_tags.append("medium")
        plan.append({
            "scene_index": i,
            "line_index": i,
            "script_text": scene_text,
            "start": start,
            "end": end,
            "duration": max(0.1, end - start),
            "keywords": keywords,
            "emotion_tags": emotion_tags,
            "visual_tags": visual_tags[:8],
            "motion_tags": motion_tags,
            "emotion": scene_emotion,
            "intensity": scene_intensity,
            "placement_mode": "line_level",
            "topic": video_topic,
            "visual_substitution_mode": sub_mode,
        })
    visual_assets["line_level_scene_plan"] = plan
    visual_assets["scene_timeline"] = timeline
    return plan


def make_clip_from_selected_asset(
    asset: Dict[str, Any],
    clip_duration: float,
    scene_plan: Optional[Dict[str, Any]] = None,
) -> Any:
    """선택된 에셋 dict를 실제 MoviePy clip으로 변환합니다."""
    from visual_rhythm import target_clip_duration_for_role

    scene_plan = scene_plan or {}
    asset_type = str(asset.get("asset_type", "video"))
    path = Path(str(asset.get("path") or asset.get("local_path")))
    segment = asset.get("selected_segment_times")
    subtitle_dur = float(scene_plan.get("subtitle_duration") or scene_plan.get("duration") or clip_duration)
    content_type = infer_scene_content_type_from_plan(scene_plan)
    clip_role = str(scene_plan.get("clip_role") or "body")
    target_dur = float(scene_plan.get("target_clip_duration") or target_clip_duration_for_role(clip_role))
    prefer_motion = clip_role == "hook"
    if asset_type == "video":
        if isinstance(segment, (tuple, list)) and len(segment) >= 2:
            base = fit_video_clip(
                path,
                clip_duration,
                float(segment[0]),
                float(segment[1]),
                subtitle_duration=subtitle_dur,
                content_type=content_type,
                clip_role=clip_role,
                target_clip_duration=target_dur,
                prefer_motion=prefer_motion,
            )
        else:
            base = fit_video_clip(
                path,
                clip_duration,
                subtitle_duration=subtitle_dur,
                content_type=content_type,
                clip_role=clip_role,
                target_clip_duration=target_dur,
                prefer_motion=prefer_motion,
            )
    else:
        base = fit_image_clip(path, clip_duration)
    base = apply_dynamic_zoom_pan(base, clip_duration)
    if clip_role == "hook":
        overlay_opacity = 0.04 if USE_SHORTS_FRAME_TEMPLATE else 0.08
    else:
        overlay_opacity = 0.06 if USE_SHORTS_FRAME_TEMPLATE else 0.16
    overlay = ColorClip(size=(TARGET_W, TARGET_H), color=(0, 0, 0)).set_opacity(overlay_opacity).set_duration(clip_duration)
    return CompositeVideoClip([base, overlay], size=(TARGET_W, TARGET_H)).set_duration(clip_duration)


def compose_clips_with_transitions(clips: List[Any], transition_plan: Optional[List[Dict[str, Any]]], duration: float) -> Any:
    """scene transition 계획을 반영해 clip들을 합성합니다."""
    if not clips:
        return ColorClip(size=(TARGET_W, TARGET_H), color=(0, 0, 0)).set_duration(duration)
    if not transition_plan or len(transition_plan) != len(clips):
        return concatenate_videoclips(clips, method="compose").set_duration(duration)

    layers: List[Any] = []
    cursor = 0.0
    for i, clip in enumerate(clips):
        trans = str(transition_plan[i].get("transition") or "hard_cut").lower()
        overlap = 0.0
        if i > 0:
            if trans == "quick_cut":
                overlap = 0.15
            elif trans == "fade":
                overlap = 0.4
        start = max(0.0, cursor - overlap)
        placed = clip.set_start(start)
        if overlap > 1e-3:
            try:
                placed = placed.crossfadein(overlap)
            except Exception:
                pass
        layers.append(placed)
        cursor = start + float(clip.duration or 0.0)
    return CompositeVideoClip(layers, size=(TARGET_W, TARGET_H)).set_duration(duration)


def build_line_level_asset_sequence(visual_assets: Dict[str, Any], metadata: Dict[str, Any], script_data: Dict[str, Any], duration: float, subtitle_chunks: List[SubtitleChunk]) -> List[Any]:
    """
    4차 패치 핵심:
    - 자막 한 줄마다 scene_plan 생성
    - 각 줄의 감정/비주얼/모션 태그로 최적 컷 선택
    - 선택 결과를 line_level_placement_report.json에 저장
    """
    pool = asset_pool_from_visual_assets(visual_assets)
    pool_by_path = {str(x.get("path") or x.get("local_path") or ""): x for x in pool}
    try:
        from broll_category_index import allowed_categories_for_topic, resolve_topic_categories

        video_topic = str(visual_assets.get("topic") or script_data.get("topic") or "")
        script_blob = " ".join(str(x) for x in (script_data.get("script_lines") or [])[:8])
        primary, secondary = resolve_topic_categories(video_topic, script_blob)
        visual_assets["broll_topic_category_meta"] = {
            "topic_primary_category": primary,
            "topic_secondary_categories": list(secondary),
            "allowed_categories": sorted(allowed_categories_for_topic(primary, secondary)),
        }
    except Exception:
        pass
    line_plan = build_line_level_scene_plan(script_data, visual_assets, subtitle_chunks, duration)
    sub_mode = str(visual_assets.get("visual_substitution_mode") or "none")
    clips: List[Any] = []
    usage_counts: Dict[str, int] = {}
    selection_report: List[Dict[str, Any]] = []
    used_paths: Set[str] = set()
    cross_run_paths = load_cross_run_recent_broll_paths()
    recent_paths: List[str] = list(cross_run_paths)
    youtube_aroll_cut_count = 0
    # per-source 컷 카운트. 같은 source mp4(같은 인물·장소)에서 AROLL_PER_SOURCE_MAX_CUTS 이상의
    # 컷을 사용하지 않도록 추적. scene-detect로 같은 영상을 여러 컷으로 쪼개도 시청자에게는
    # 같은 영상 반복으로 보이기 때문.
    aroll_per_source_counts: Dict[str, int] = {}
    # Patch 16: 직전 N컷에 사용된 source_id 리스트. sliding window 검사용.
    aroll_recent_source_ids: List[str] = []
    aroll_pool = _aroll_pool_from(pool)
    enough_aroll = len(aroll_pool) >= MIN_AROLL_SCENES_FOR_AROLL_ONLY
    aroll_only_mode = (
        AROLL_ONLY_WHEN_AVAILABLE
        and enough_aroll
        and sub_mode != "news_generic_replacement"
    )
    broll_deferred = BROLL_ONLY_WHEN_AROLL_EMPTY and enough_aroll
    aroll_context = {
        "aroll_pool_count": len(aroll_pool),
        "min_aroll_scenes_for_aroll_only": MIN_AROLL_SCENES_FOR_AROLL_ONLY,
        "enough_aroll": enough_aroll,
        "aroll_only_mode": aroll_only_mode,
    }
    if aroll_only_mode:
        print(
            f"🎬 [A-roll first] safe_a-roll={len(aroll_pool)} scenes={len(line_plan)} "
            f"(B-roll은 A-roll 선택 실패 시에만 사용)"
        )
    visual_assets["aroll_only_mode"] = aroll_only_mode
    visual_assets["aroll_pool_count"] = len(aroll_pool)
    visual_assets["enough_aroll"] = enough_aroll
    scene_timeline = list(visual_assets.get("scene_timeline") or [])
    scene_broll_plan = build_scene_broll_plan(scene_timeline, used_paths=used_paths) if scene_timeline else []
    rendered_scene_broll_plan: List[Dict[str, Any]] = []

    cursor = 0.0
    prev_path: Optional[str] = None
    prev_clip_identity: Optional[str] = None
    prev_planned_dur = 0.0
    rhythm_visual = USE_PER_UNIT_TTS
    from hook_visual_history import flatten_hook_history_keys, load_recent_hook_visuals
    from visual_rhythm import (
        HOOK_SCENE_MAX_DURATION,
        HOOK_VISUAL_MODE,
        asset_clip_identity,
        count_hook_visual_changes,
        resolve_clip_role,
        split_hook_visual_durations,
        summarize_visual_rhythm,
        target_clip_duration_for_role,
    )

    hook_history = flatten_hook_history_keys(load_recent_hook_visuals())
    hook_session_source_ids: List[str] = []
    hook_session_stems: List[str] = []
    topic_meta = visual_assets.get("broll_topic_category_meta") if isinstance(visual_assets.get("broll_topic_category_meta"), dict) else {}
    total_lines = len(line_plan)
    for i, plan in enumerate(line_plan):
        plan_start = float(plan.get("start") or cursor)
        plan_end = float(plan.get("end") or plan_start + 0.1)
        raw_sub_dur = max(0.1, float(plan.get("duration", plan_end - plan_start)))
        is_cta_line = i >= max(0, total_lines - 2)
        clip_role = resolve_clip_role(
            line_index=i,
            scene_start=plan_start,
            total_lines=total_lines,
            is_cta_line=is_cta_line,
        )
        row_plan = scene_broll_plan[i] if i < len(scene_broll_plan) else {}
        recommended_cut = float(row_plan.get("cut_duration") or raw_sub_dur)
        if rhythm_visual:
            planned_duration = max(0.1, min(plan_end - plan_start, max(0.1, duration - cursor)))
        else:
            # subtitle timing 기반이지만 concatenate 방식이라 실제 clip duration만 정확히 맞춥니다.
            planned_duration = max(
                float(MIN_SCENE_CUT_SEC),
                _subtitle_driven_minimum_clip(raw_sub_dur),
                raw_sub_dur,
                recommended_cut,
            )
            if i < len(line_plan) - 1:
                planned_duration = max(planned_duration, float(LINE_LEVEL_MIN_PLANNED_SECONDS))
            if prev_planned_dur > 0 and prev_planned_dur < float(LINE_LEVEL_SHORT_PREV_THRESHOLD):
                planned_duration = max(planned_duration, float(LINE_LEVEL_MIN_AFTER_SHORT))
            if i == len(line_plan) - 1:
                planned_duration = max(0.1, duration - cursor)
            else:
                planned_duration = min(planned_duration, max(0.1, duration - cursor))
        if planned_duration <= 0.05:
            break

        pline(
            "render",
            f"clip {i + 1}/{len(line_plan)} planned={planned_duration:.2f}s "
            f"line={str(plan.get('script_text', ''))[:56]!r} "
            f"broll={Path(str(row_plan.get('broll_path') or '')).name or '-'}",
        )

        plan = dict(plan)
        plan.update(aroll_context)
        plan["clip_role"] = clip_role
        plan["target_clip_duration"] = target_clip_duration_for_role(clip_role)

        line_base_cursor = cursor
        if clip_role == "hook" and HOOK_VISUAL_MODE:
            segment_durations = split_hook_visual_durations(
                planned_duration,
                line_start=plan_start,
                hook_changes_so_far=count_hook_visual_changes(rendered_scene_broll_plan),
            )
        else:
            segment_durations = [planned_duration]
        if len(segment_durations) > 1:
            print(
                f"🪝 [hook split] line={i + 1} audio_dur={planned_duration:.2f}s "
                f"visual_segments={len(segment_durations)} {segment_durations}",
                flush=True,
            )

        for seg_i, seg_dur in enumerate(segment_durations):
            seg_start = line_base_cursor + sum(segment_durations[:seg_i])
            seg_plan = dict(plan)
            seg_plan["duration"] = seg_dur
            seg_plan["hook_segment_index"] = seg_i
            seg_plan["line_index"] = i
            seg_plan["hook_segment_source_ids"] = list(hook_session_source_ids)
            seg_plan["hook_segment_stems"] = list(hook_session_stems)

            scene_debug_row: Dict[str, Any] = {
                "scene_index": int(plan.get("scene_index", i)),
                "line_index": i,
                "hook_segment_index": seg_i,
                "parent_line_duration": float(planned_duration),
                "start": float(seg_start),
                "end": float(seg_start + seg_dur),
                "duration": float(seg_dur),
                "emotion": str(plan.get("emotion") or (plan.get("emotion_tags") or ["news"])[0]),
                "intensity": float(plan.get("intensity") or 0.5),
                "broll_path": str(row_plan.get("broll_path") or ""),
                "cut_duration": float(recommended_cut),
                "transition": str(row_plan.get("transition") or "hard_cut"),
                "matched_tags": list(row_plan.get("scene_pick_matched") or []),
                "score": row_plan.get("scene_pick_score"),
                "selected_visual_tags": [],
                "dark_penalty": 0.0,
                "brightness_bonus": 0.0,
                "brightness_profile": {},
                "selected_reason": "",
                "reject_reason": "",
                "topic_visual_profile": str(row_plan.get("topic_visual_profile") or ""),
                "forbidden_tag_hits": list(row_plan.get("forbidden_tag_hits") or []),
                "allowed_tag_hits": list(row_plan.get("allowed_tag_hits") or []),
                "semantic_relevance_level": str(row_plan.get("semantic_relevance_level") or ""),
                "asset_category": str(row_plan.get("asset_category") or ""),
                "matched_topic_category": str(row_plan.get("matched_topic_category") or ""),
                "category_fallback_generic": bool(row_plan.get("category_fallback_generic")),
                "category_score": row_plan.get("category_score"),
                "rejected_by_category": bool(row_plan.get("rejected_by_category")),
                "fallback_used": False,
                "trim_reason": "hook_multi_segment" if len(segment_durations) > 1 else "",
            }
            segment_picked = False

            # 0순위: A-roll (YouTube·scene_clip) — 컷마다 독립 평가
            if not segment_picked and pool and sub_mode != "news_generic_replacement":
                try_aroll = enough_aroll or youtube_aroll_cut_count < YOUTUBE_AROLL_MAX_CUTS
                # 같은 source mp4에서 너무 많이 뽑힌 자산은 후보 풀에서 제외. scene_001/_002/_003가
                # 별도 컷이어도 source가 같으면 시청자에겐 동일 영상으로 보임.
                # Patch 15: _scene_dir_source_id 사용 — scene 디렉토리(s_xxx) 단위로 정규화.
                # Patch 16: 추가로 직전 AROLL_RECENT_SOURCE_BLOCK_WINDOW 컷에 같은 source 사용 금지.
                if try_aroll:
                    # Patch 17.5: 자산 0개 방지를 위해 단계적 fallback 복원.
                    _recent_block = set(aroll_recent_source_ids[-AROLL_RECENT_SOURCE_BLOCK_WINDOW:]) \
                        if AROLL_RECENT_SOURCE_BLOCK_WINDOW > 0 else set()
                    filtered_pool = [
                        item for item in pool
                        if (
                            int(aroll_per_source_counts.get(
                                _scene_dir_source_id(item), 0,
                            )) < AROLL_PER_SOURCE_MAX_CUTS
                            and _scene_dir_source_id(item) not in _recent_block
                        )
                    ]
                    # 1단 fallback: 풀 비면 인접 제한만 적용 (per-source 임계 풀기)
                    if not filtered_pool and pool:
                        filtered_pool = [
                            item for item in pool
                            if _scene_dir_source_id(item) not in _recent_block
                        ]
                    # 2단 fallback: 그래도 비면 전체 풀 사용 (영상 깨지는 것보다 낫음)
                    if not filtered_pool and pool:
                        filtered_pool = pool
                else:
                    filtered_pool = pool
                if try_aroll:
                    yt_asset = _try_pick_aroll(
                        filtered_pool,
                        scene_plan=seg_plan,
                        scene_duration=seg_dur,
                        usage_counts=usage_counts,
                        prev_selected_path=prev_path,
                        recent_paths=recent_paths,
                        prev_clip_identity=prev_clip_identity,
                        hook_history=hook_history,
                    )
                else:
                    yt_asset = None
                if yt_asset:
                    path = Path(str(yt_asset.get("path") or yt_asset.get("local_path")))
                    plan_for_clip = dict(seg_plan)
                    plan_for_clip["subtitle_duration"] = raw_sub_dur
                    plan_for_clip["duration"] = seg_dur
                    clips.append(make_clip_from_selected_asset(yt_asset, seg_dur, scene_plan=plan_for_clip))
                    prev_path = str(path)
                    used_paths.add(str(path))
                    recent_paths.append(str(path))
                    youtube_aroll_cut_count += 1
                    # Patch 15: scene 디렉토리 기반 source_id로 카운트
                    _picked_sid = _scene_dir_source_id(yt_asset)
                    if _picked_sid:
                        aroll_per_source_counts[_picked_sid] = (
                            int(aroll_per_source_counts.get(_picked_sid, 0)) + 1
                        )
                        aroll_recent_source_ids.append(_picked_sid)
                    scene_debug_row["broll_path"] = str(path)
                    scene_debug_row["source_type"] = str(yt_asset.get("source_type") or "youtube")
                    scene_debug_row["is_aroll"] = True
                    scene_debug_row["score"] = yt_asset.get("scene_match_score")
                    scene_debug_row["selected_reason"] = "aroll_priority"
                    scene_debug_row["matched_tags"] = ["aroll_priority"]
                    _apply_rhythm_meta_to_row(scene_debug_row, yt_asset, seg_plan, seg_dur, cursor=seg_start)
                    _apply_category_meta_to_row(scene_debug_row, yt_asset, topic_meta, is_aroll=True)
                    prev_clip_identity = asset_clip_identity(yt_asset)
                    if broll_asset_source_id_key_from_index:
                        sid = broll_asset_source_id_key_from_index(yt_asset)
                        if sid:
                            hook_session_source_ids.append(sid)
                    if broll_asset_stem_key_from_index:
                        stem = broll_asset_stem_key_from_index(str(path))
                        if stem:
                            hook_session_stems.append(stem)
                    rendered_scene_broll_plan.append(scene_debug_row)
                    segment_picked = True

            # 1순위: scene_broll_plan (A-roll 충분 시 B-roll 사전 선택 건너뜀)
            if not segment_picked:
                direct_path = Path(str(row_plan.get("broll_path") or ""))
                direct_blocked = False
                if aroll_only_mode or broll_deferred:
                    direct_path = Path("")
                elif str(direct_path).strip() and direct_path.exists():
                    if prev_path and str(direct_path) == prev_path:
                        direct_blocked = True
                    elif is_consecutive_asset_duplicate_from_index and is_consecutive_asset_duplicate_from_index(
                        {"path": str(direct_path)},
                        prev_path=prev_path,
                    ):
                        direct_blocked = True
                    else:
                        # Patch 17: per-source 임계 + recent_block 검사 (0순위와 동일 정책)
                        _direct_item_for_sid = {"path": str(direct_path), "local_path": str(direct_path)}
                        _direct_sid = _scene_dir_source_id(_direct_item_for_sid)
                        if _direct_sid:
                            if int(aroll_per_source_counts.get(_direct_sid, 0)) >= AROLL_PER_SOURCE_MAX_CUTS:
                                direct_blocked = True
                            elif AROLL_RECENT_SOURCE_BLOCK_WINDOW > 0 and _direct_sid in set(
                                aroll_recent_source_ids[-AROLL_RECENT_SOURCE_BLOCK_WINDOW:]
                            ):
                                direct_blocked = True
                if str(direct_path).strip() and direct_path.exists() and not direct_blocked:
                    try:
                        asset_from_plan = {
                            "asset_type": "video" if direct_path.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"} else "image",
                            "path": str(direct_path),
                            "local_path": str(direct_path),
                            "title": f"scene_plan_{i}",
                            "scene_match_score": row_plan.get("scene_pick_score", 0),
                            "scene_pick_matched": row_plan.get("scene_pick_matched", []),
                        }
                        known_item = pool_by_path.get(str(direct_path))
                        if known_item:
                            asset_from_plan.update(known_item)
                        brightness_profile = _broll_brightness_profile(asset_from_plan)
                        scene_debug_row["selected_visual_tags"] = list(asset_from_plan.get("visual_tags") or asset_from_plan.get("broll_visual_tags") or [])
                        scene_debug_row["dark_penalty"] = float(brightness_profile.get("dark_penalty") or 0.0)
                        scene_debug_row["brightness_bonus"] = float(brightness_profile.get("brightness_bonus") or 0.0)
                        scene_debug_row["brightness_profile"] = brightness_profile
                        scene_debug_row["selected_reason"] = str(row_plan.get("selected_reason") or "scene_broll_plan_direct")
                        scene_debug_row["reject_reason"] = str(row_plan.get("reject_reason") or "")
                        scene_debug_row["topic_visual_profile"] = str(row_plan.get("topic_visual_profile") or "")
                        scene_debug_row["forbidden_tag_hits"] = list(row_plan.get("forbidden_tag_hits") or [])
                        scene_debug_row["allowed_tag_hits"] = list(row_plan.get("allowed_tag_hits") or [])
                        scene_debug_row["semantic_relevance_level"] = str(row_plan.get("semantic_relevance_level") or "")
                        plan_for_clip = dict(seg_plan)
                        plan_for_clip["subtitle_duration"] = raw_sub_dur
                        plan_for_clip["duration"] = seg_dur
                        clips.append(make_clip_from_selected_asset(asset_from_plan, seg_dur, scene_plan=plan_for_clip))
                        prev_path = str(direct_path)
                        prev_clip_identity = asset_clip_identity(asset_from_plan)
                        used_paths.add(str(direct_path))
                        recent_paths.append(str(direct_path))
                        scene_debug_row["source_type"] = _asset_source_type_label(asset_from_plan)
                        scene_debug_row["is_aroll"] = scene_debug_row["source_type"] == "youtube"
                        if scene_debug_row["is_aroll"]:
                            youtube_aroll_cut_count += 1
                            _sid_p1 = _scene_dir_source_id(asset_from_plan)
                            if _sid_p1:
                                aroll_per_source_counts[_sid_p1] = (
                                    int(aroll_per_source_counts.get(_sid_p1, 0)) + 1
                                )
                                aroll_recent_source_ids.append(_sid_p1)
                        usage_counts[str(direct_path)] = usage_counts.get(str(direct_path), 0) + 1
                        _apply_rhythm_meta_to_row(scene_debug_row, asset_from_plan, seg_plan, seg_dur, cursor=seg_start)
                        _apply_category_meta_to_row(
                            scene_debug_row,
                            asset_from_plan,
                            topic_meta,
                            is_aroll=bool(scene_debug_row.get("is_aroll")),
                        )
                        rendered_scene_broll_plan.append(scene_debug_row)
                        segment_picked = True
                    except Exception as exc:
                        scene_debug_row["fallback_used"] = True
                        scene_debug_row["fallback_reason"] = f"scene_broll_plan_clip_fail: {exc}"
                elif direct_blocked:
                    scene_debug_row["fallback_used"] = True
                    scene_debug_row["fallback_reason"] = "scene_broll_plan_blocked_consecutive_duplicate"

            # 2순위: choose_asset_for_scene — A-roll 부족할 때만 gap-fill B-roll
            if not segment_picked and pool and not (aroll_only_mode or broll_deferred):
                keywords = [str(x) for x in plan.get("keywords", [])]
                # Patch 17.5: per-source + recent_block 사전 필터, 단계적 fallback
                _p2_recent_block = set(aroll_recent_source_ids[-AROLL_RECENT_SOURCE_BLOCK_WINDOW:]) \
                    if AROLL_RECENT_SOURCE_BLOCK_WINDOW > 0 else set()
                _p2_filtered_pool = [
                    item for item in pool
                    if (
                        int(aroll_per_source_counts.get(_scene_dir_source_id(item), 0))
                        < AROLL_PER_SOURCE_MAX_CUTS
                        and _scene_dir_source_id(item) not in _p2_recent_block
                    )
                ]
                # 1단: 풀 비면 인접 제한만
                if not _p2_filtered_pool:
                    _p2_filtered_pool = [
                        item for item in pool
                        if _scene_dir_source_id(item) not in _p2_recent_block
                    ]
                # 2단: 그래도 비면 전체 풀 (영상 깨지는 것보다 낫음)
                if not _p2_filtered_pool:
                    _p2_filtered_pool = pool
                try:
                    asset = choose_asset_for_scene(
                        _p2_filtered_pool,
                        keywords,
                        i,
                        seg_dur,
                        usage_counts=usage_counts,
                        scene_plan=seg_plan,
                        selection_report=selection_report,
                        prev_selected_path=prev_path,
                        recent_path_history=recent_paths,
                        cross_run_path_history=cross_run_paths,
                        youtube_aroll_prefer=(
                            (enough_aroll or youtube_aroll_cut_count < YOUTUBE_AROLL_MAX_CUTS)
                            and sub_mode != "news_generic_replacement"
                        ),
                    )
                    path = Path(str(asset.get("path") or asset.get("local_path")))
                    usage_counts[str(path)] = usage_counts.get(str(path), 0) + 1
                    plan_for_clip = dict(seg_plan)
                    plan_for_clip["subtitle_duration"] = raw_sub_dur
                    plan_for_clip["duration"] = seg_dur
                    clips.append(make_clip_from_selected_asset(asset, seg_dur, scene_plan=plan_for_clip))
                    prev_path = str(path)
                    prev_clip_identity = asset_clip_identity(asset)
                    used_paths.add(str(path))
                    recent_paths.append(str(path))
                    scene_debug_row["broll_path"] = str(path)
                    scene_debug_row["source_type"] = str(asset.get("source_type") or _asset_source_type_label(asset))
                    scene_debug_row["is_aroll"] = bool(asset.get("is_aroll")) or scene_debug_row["source_type"] == "youtube"
                    if scene_debug_row["is_aroll"]:
                        youtube_aroll_cut_count += 1
                        _sid_p2 = _scene_dir_source_id(asset)
                        if _sid_p2:
                            aroll_per_source_counts[_sid_p2] = (
                                int(aroll_per_source_counts.get(_sid_p2, 0)) + 1
                            )
                            aroll_recent_source_ids.append(_sid_p2)
                    scene_debug_row["score"] = asset.get("scene_match_score")
                    scene_debug_row["matched_tags"] = (asset.get("scene_match_detail") or {}).get("reasons", [])
                    detail = asset.get("scene_match_detail") if isinstance(asset.get("scene_match_detail"), dict) else {}
                    scene_debug_row["selected_visual_tags"] = list(asset.get("visual_tags") or asset.get("broll_visual_tags") or detail.get("asset_visual_tags") or [])
                    scene_debug_row["dark_penalty"] = float(detail.get("dark_penalty") or 0.0)
                    scene_debug_row["brightness_bonus"] = float(detail.get("brightness_bonus") or 0.0)
                    scene_debug_row["brightness_profile"] = dict(detail.get("brightness_profile") or {})
                    scene_debug_row["selected_reason"] = str(detail.get("selected_reason") or "choose_asset_for_scene")
                    scene_debug_row["reject_reason"] = str(detail.get("reject_reason") or "")
                    scene_debug_row["topic_visual_profile"] = str(
                        detail.get("topic_visual_profile") or asset.get("scene_pick_topic_visual_profile") or ""
                    )
                    scene_debug_row["forbidden_tag_hits"] = list(
                        detail.get("forbidden_tag_hits") or asset.get("scene_pick_forbidden_tag_hits") or []
                    )
                    scene_debug_row["allowed_tag_hits"] = list(
                        detail.get("allowed_tag_hits") or asset.get("scene_pick_allowed_tag_hits") or []
                    )
                    scene_debug_row["semantic_relevance_level"] = str(
                        detail.get("semantic_relevance_level") or asset.get("scene_pick_semantic_relevance_level") or ""
                    )
                    scene_debug_row["asset_category"] = str(asset.get("asset_category") or "")
                    scene_debug_row["matched_topic_category"] = str(asset.get("matched_topic_category") or "")
                    scene_debug_row["category_fallback_generic"] = bool(asset.get("category_fallback_generic"))
                    scene_debug_row["category_score"] = asset.get("category_score")
                    scene_debug_row["rejected_by_category"] = bool(asset.get("rejected_by_category"))
                    if scene_debug_row.get("fallback_reason"):
                        scene_debug_row["fallback_used"] = True
                    if not scene_debug_row["is_aroll"] and enough_aroll:
                        scene_debug_row["selected_reason"] = str(
                            scene_debug_row.get("selected_reason") or "aroll_gap_fill"
                        )
                    _apply_rhythm_meta_to_row(scene_debug_row, asset, seg_plan, seg_dur, cursor=seg_start)
                    _apply_category_meta_to_row(scene_debug_row, asset, topic_meta, is_aroll=bool(scene_debug_row.get("is_aroll")))
                    rendered_scene_broll_plan.append(scene_debug_row)
                    segment_picked = True
                except Exception as exc:
                    print(f"⚠️ 줄별 에셋 선택 실패: line={i}, text={plan.get('script_text', '')} / {exc}")
                    selection_report.append({
                        "scene_index": i,
                        "line_index": i,
                        "script_text": plan.get("script_text", ""),
                        "emotion_tags": plan.get("emotion_tags", []),
                        "visual_tags": plan.get("visual_tags", []),
                        "duration": planned_duration,
                        "error": str(exc),
                    })
                    scene_debug_row["fallback_used"] = True
                    scene_debug_row["fallback_reason"] = f"choose_asset_for_scene_fail: {exc}"

            elif broll_deferred and not pool:
                scene_debug_row["fallback_used"] = True
                scene_debug_row["fallback_reason"] = "aroll_gap_no_pool"

            if not segment_picked:
                clips.append(make_clean_card_clip(metadata.get("thumbnail_text", "지금 뜨는 이유"), str(plan.get("script_text", "핵심만 빠르게 정리합니다."))[:28], seg_dur))
                rendered_scene_broll_plan.append(scene_debug_row)

        cursor = line_base_cursor + planned_duration
        prev_planned_dur = planned_duration
        continue

    # 총 길이가 모자라면 마지막 B-roll(가능 시) 또는 카드로 채웁니다.
    if cursor < duration - 0.05:
        gap = duration - cursor
        tail_filled = False
        if prev_path and Path(prev_path).exists():
            try:
                tail_asset = {
                    "asset_type": "video" if Path(prev_path).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"} else "image",
                    "path": str(prev_path),
                    "local_path": str(prev_path),
                    "title": "rhythm_tail_hold",
                }
                clips.append(make_clip_from_selected_asset(tail_asset, gap))
                tail_filled = True
            except Exception as tail_exc:
                print(f"⚠️ [visual] tail b-roll hold 실패, 카드 fallback: {tail_exc}")
        if not tail_filled:
            clips.append(make_clean_card_clip(metadata.get("thumbnail_text", "지금 뜨는 이유"), "끝까지 확인해보세요", gap))
        rendered_scene_broll_plan.append({
            "scene_index": len(rendered_scene_broll_plan),
            "start": float(cursor),
            "end": float(duration),
            "duration": float(duration - cursor),
            "emotion": "calm",
            "intensity": 0.3,
            "broll_path": "",
            "cut_duration": float(duration - cursor),
            "transition": "fade",
            "matched_tags": [],
            "score": None,
            "selected_visual_tags": [],
            "dark_penalty": 0.0,
            "brightness_bonus": 0.0,
            "brightness_profile": {},
            "selected_reason": "tail_fill",
            "reject_reason": "",
            "fallback_used": True,
            "fallback_reason": "tail_fill",
        })

    visual_assets["scene_plan"] = line_plan
    visual_assets["line_level_placement_report"] = selection_report
    visual_assets["scene_broll_plan"] = scene_broll_plan
    visual_assets["scene_broll_plan_rendered"] = rendered_scene_broll_plan
    visual_assets["scene_transition_plan"] = [{"transition": str(x.get("transition") or "hard_cut")} for x in rendered_scene_broll_plan]
    visual_assets["broll_darkness_summary"] = _summarize_selected_broll_darkness(visual_assets)
    visual_assets["broll_semantic_summary"] = _summarize_selected_broll_semantic(visual_assets)
    visual_assets["broll_category_summary"] = _summarize_selected_broll_category(visual_assets)
    visual_assets["asset_diversity_summary"] = _summarize_asset_diversity(visual_assets)
    visual_assets["youtube_aroll_summary"] = _summarize_youtube_aroll_usage(
        pool,
        rendered_scene_broll_plan,
        download_meta=visual_assets.get("youtube") if isinstance(visual_assets.get("youtube"), dict) else {},
        aroll_first_mode=aroll_only_mode,
    )
    visual_assets["visual_rhythm_summary"] = summarize_visual_rhythm(rendered_scene_broll_plan)
    try:
        asset_dir = Path(str(visual_assets.get("asset_dir", RESOURCE_DIR)))
        save_json(asset_dir / "scene_broll_plan.json", {
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "mode": "scene_broll_plan_render",
            "items": rendered_scene_broll_plan,
            "broll_darkness_summary": visual_assets["broll_darkness_summary"],
            "broll_semantic_summary": visual_assets["broll_semantic_summary"],
            "broll_category_summary": visual_assets.get("broll_category_summary", {}),
        })
    except Exception as exc:
        print(f"⚠️ scene_broll_plan 저장 실패: {exc}")
    if LINE_PLACEMENT_SAVE_REPORT:
        try:
            asset_dir = Path(str(visual_assets.get("asset_dir", RESOURCE_DIR)))
            save_json(asset_dir / "line_level_placement_report.json", {
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "mode": "subtitle_line_level",
                "total_duration": duration,
                "line_plan": line_plan,
                "selection_report": selection_report,
                "usage_counts": usage_counts,
                "broll_darkness_summary": visual_assets["broll_darkness_summary"],
                "broll_semantic_summary": visual_assets["broll_semantic_summary"],
                "broll_category_summary": visual_assets.get("broll_category_summary", {}),
            })
        except Exception as exc:
            print(f"⚠️ line_level_placement_report 저장 실패: {exc}")
    return clips


def build_asset_sequence(visual_assets: Dict[str, Any], metadata: Dict[str, Any], script_data: Dict[str, Any], duration: float, subtitle_chunks: Optional[List[SubtitleChunk]] = None) -> List[Any]:
    if ENABLE_LINE_LEVEL_ASSET_PLACEMENT and subtitle_chunks:
        return build_line_level_asset_sequence(visual_assets, metadata, script_data, duration, subtitle_chunks)
    pool = asset_pool_from_visual_assets(visual_assets)
    scene_plan = build_scene_plan(script_data, visual_assets)
    scene_count = len(scene_plan)
    base_sd = duration / max(1, scene_count)
    scene_duration = max(MIN_SCENE_SEC_FOR_EDIT, base_sd)
    if scene_duration * scene_count > duration + 0.5:
        scene_duration = base_sd
    clips = []
    usage_counts: Dict[str, int] = {}
    selection_report: List[Dict[str, Any]] = []
    prev_path: Optional[str] = None
    set_pipeline_stage("render", "build_asset_sequence_legacy")
    pline("render", f"legacy_scene_plan scenes={scene_count} duration={duration:.1f}s scene_dur={scene_duration:.2f}s")

    for i in range(scene_count):
        plan = scene_plan[i]
        pline(
            "render",
            f"clip {i + 1}/{scene_count} line={str(plan.get('script_text', ''))[:56]!r}",
        )
        if pool:
            keywords = [str(x) for x in plan.get("keywords", [])]
            try:
                asset = choose_asset_for_scene(
                    pool,
                    keywords,
                    i,
                    scene_duration,
                    usage_counts=usage_counts,
                    scene_plan=plan,
                    selection_report=selection_report,
                    prev_selected_path=prev_path,
                )
                path = Path(str(asset.get("path") or asset.get("local_path")))
                usage_counts[str(path)] = usage_counts.get(str(path), 0) + 1
                prev_path = str(path)
                plan_for_clip = dict(plan)
                plan_for_clip["subtitle_duration"] = scene_duration
                plan_for_clip["duration"] = scene_duration
                clips.append(make_clip_from_selected_asset(asset, scene_duration, scene_plan=plan_for_clip))
                continue
            except Exception as exc:
                print(f"⚠️ 에셋 클립 실패: scene={i}, emotion={plan.get('emotion_tags', [])}, keywords={keywords[:2]} / {exc}")
                selection_report.append({
                    "scene_index": i,
                    "script_text": plan.get("script_text", ""),
                    "emotion_tags": plan.get("emotion_tags", []),
                    "visual_tags": plan.get("visual_tags", []),
                    "error": str(exc),
                })

        clips.append(make_clean_card_clip(metadata.get("thumbnail_text", "지금 뜨는 이유"), "핵심만 빠르게 정리합니다.", scene_duration))

    visual_assets["scene_plan"] = scene_plan
    visual_assets["scene_selection_report"] = selection_report
    visual_assets["broll_darkness_summary"] = _summarize_selected_broll_darkness(visual_assets)
    visual_assets["broll_semantic_summary"] = _summarize_selected_broll_semantic(visual_assets)
    if SAVE_SCENE_SELECTION_REPORT:
        try:
            asset_dir = Path(str(visual_assets.get("asset_dir", RESOURCE_DIR)))
            save_json(asset_dir / "scene_selection_report.json", {
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "scene_plan": scene_plan,
                "selection_report": selection_report,
                "broll_darkness_summary": visual_assets["broll_darkness_summary"],
                "broll_semantic_summary": visual_assets["broll_semantic_summary"],
            })
        except Exception as exc:
            print(f"⚠️ scene_selection_report 저장 실패: {exc}")

    return clips



def progress_bar_clip(duration: float) -> VideoClip:
    def make_frame(t: float):
        frame = np.zeros((8, TARGET_W, 3), dtype=np.uint8)
        width = max(1, int(TARGET_W * min(1, t / duration)))
        frame[:, :width] = [255, 255, 255]
        return frame

    y = FRAME_BOTTOM_Y - 8 if USE_SHORTS_FRAME_TEMPLATE else TARGET_H - 12
    return VideoClip(make_frame=make_frame, duration=duration).set_position(("left", y))



def estimate_wrapped_text_height(wrapped_text: str, fontsize: int, stroke_width: int) -> int:
    line_count = max(1, len((wrapped_text or "").split("\n")))
    return int(line_count * fontsize * 1.28 + stroke_width * 4)


def estimate_wrapped_text_width(wrapped_text: str, font: ImageFont.FreeTypeFont, stroke_width: int) -> int:
    lines = (wrapped_text or "").split("\n")
    if not lines:
        return 1
    return max(text_pixel_width(line, font, stroke_width) for line in lines if line.strip()) if any(line.strip() for line in lines) else 1


def parse_rgb_color(value: str) -> Tuple[int, int, int]:
    v = clean_text(value).lower()
    named = {
        "black": (0, 0, 0),
        "white": (255, 255, 255),
        "navy": (12, 15, 24),
        "dark": (12, 15, 24),
    }
    if v in named:
        return named[v]
    if v.startswith("#") and len(v) == 7:
        try:
            return (int(v[1:3], 16), int(v[3:5], 16), int(v[5:7], 16))
        except ValueError:
            pass
    return (0, 0, 0)


def build_bgm_audio(duration: float):
    if not ENABLE_BGM:
        return None
    if not BGM_PATH.exists():
        print(f"⚠️ BGM 파일 없음: {BGM_PATH}")
        return None
    try:
        bgm = clip_volumex(AudioFileClip(str(BGM_PATH)), BGM_VOLUME)
        if bgm.duration < duration:
            loops = int(duration // max(0.1, bgm.duration)) + 1
            bgm = concatenate_audioclips([bgm.copy() for _ in range(loops)])
        return bgm.subclip(0, duration)
    except Exception as exc:
        print(f"⚠️ BGM 로딩 실패: {exc}")
        return None


def _position_from_name(name: str, width: int = 420, height: int = 90) -> Tuple[int, int]:
    margin = 40
    pos = (name or "top-left").strip().lower()
    mapping = {
        "top-left": (margin, margin),
        "top-right": (TARGET_W - width - margin, margin),
        "bottom-left": (margin, TARGET_H - height - margin),
        "bottom-right": (TARGET_W - width - margin, TARGET_H - height - margin),
    }
    return mapping.get(pos, mapping["top-left"])


def add_logo_to_video(layers: List[Any], duration: float, start_time: float = 0.0) -> None:
    """
    좌측 상단 별도 로고는 제거합니다.
    템플릿을 쓰지 않는 경우에만 SHOW_STANDALONE_LOGO=true일 때 로고를 표시합니다.
    """
    if USE_SHORTS_FRAME_TEMPLATE or not SHOW_STANDALONE_LOGO:
        return

    visible_duration = max(0.1, duration - start_time)
    if has_logo():
        try:
            pos = _position_from_name(LOGO_POSITION, LOGO_WIDTH, LOGO_WIDTH)
            logo_clip = (
                ImageClip(LOGO_PATH)
                .resize(width=LOGO_WIDTH)
                .set_opacity(LOGO_OPACITY)
                .set_start(start_time)
                .set_duration(visible_duration)
                .set_position(pos)
            )
            layers.append(logo_clip)
            print(f"✅ 로고 이미지 추가 완료: {LOGO_PATH} / {LOGO_POSITION}")
            return
        except Exception as exc:
            print(f"⚠️ 로고 이미지 로드 실패, 채널명 텍스트로 대체: {exc}")

    if SHOW_CHANNEL_NAME_IN_VIDEO or SHOW_CHANNEL_TAG:
        pos = _position_from_name(CHANNEL_NAME_POSITION, 420, 80)
        layers.append(create_text_clip(
            CHANNEL_NAME,
            34,
            visible_duration,
            start_time,
            pos,
            color="white",
            stroke_width=2,
            width=420,
            align="left",
        ))


def add_shorts_template_layers(layers: List[Any], duration: float) -> None:
    """
    첨부 쇼츠 템플릿을 상단/하단 배너로 올립니다.
    가운데 검정 영역은 잘라내고, 영상/자막은 그 아래 레이어에서 보이게 합니다.
    """
    if not USE_SHORTS_FRAME_TEMPLATE:
        return

    if not SHORTS_TEMPLATE_PATH.exists():
        print(f"⚠️ 쇼츠 템플릿 파일 없음: {SHORTS_TEMPLATE_PATH}")
        return

    try:
        img = Image.open(SHORTS_TEMPLATE_PATH).convert("RGBA").resize((TARGET_W, TARGET_H), Image.LANCZOS)
        top_h = max(0, min(TARGET_H, FRAME_TOP_H))
        bottom_y = max(0, min(TARGET_H, FRAME_BOTTOM_Y))

        if top_h > 0:
            top_img = np.array(img.crop((0, 0, TARGET_W, top_h)))
            layers.append(
                ImageClip(top_img)
                .set_start(0)
                .set_duration(duration)
                .set_position((0, 0))
            )

        if bottom_y < TARGET_H:
            bottom_img = np.array(img.crop((0, bottom_y, TARGET_W, TARGET_H)))
            layers.append(
                ImageClip(bottom_img)
                .set_start(0)
                .set_duration(duration)
                .set_position((0, bottom_y))
            )

        print(f"✅ 쇼츠 상하단 템플릿 적용: {SHORTS_TEMPLATE_PATH}")
    except Exception as exc:
        print(f"⚠️ 쇼츠 템플릿 적용 실패: {exc}")



def _sum_clip_sequence_seconds(clips: List[Any]) -> float:
    total = 0.0
    for clip in clips:
        try:
            total += float(clip.duration or 0.0)
        except Exception:
            pass
    return total


def _extend_visual_clips_to_audio_duration(
    clips: List[Any],
    visual_assets: Dict[str, Any],
    metadata: Dict[str, Any],
    target_duration: float,
    prev_path: Optional[str] = None,
) -> List[Any]:
    """concatenate 합성 전 클립 시퀀스가 오디오보다 짧을 때 tail을 보강합니다."""
    seq_dur = _sum_clip_sequence_seconds(clips)
    gap = max(0.0, float(target_duration) - seq_dur)
    if gap <= 0.15 or not clips:
        return clips
    hold_path = prev_path
    if not hold_path:
        for row in reversed(visual_assets.get("scene_broll_plan_rendered") or []):
            bp = str(row.get("broll_path") or "").strip()
            if bp and Path(bp).exists():
                hold_path = bp
                break
    extended = list(clips)
    if hold_path and Path(hold_path).exists():
        try:
            hold_asset = {
                "asset_type": "video" if Path(hold_path).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"} else "image",
                "path": str(hold_path),
                "local_path": str(hold_path),
                "title": "visual_gap_hold",
            }
            extended.append(make_clip_from_selected_asset(hold_asset, gap))
            print(f"[visual] gap_fill=last_broll hold={gap:.2f}s", flush=True)
            return extended
        except Exception as exc:
            print(f"⚠️ [visual] gap_fill b-roll 실패: {exc}", flush=True)
    extended.append(make_clean_card_clip(metadata.get("thumbnail_text", "지금 뜨는 이유"), "끝까지 확인해보세요", gap))
    print(f"[visual] gap_fill=card hold={gap:.2f}s", flush=True)
    return extended


def _subtitle_wrap_max_lines(text: str) -> int:
    """문단(줄바꿈) 자막은 문장 수만큼 최소 1줄씩 확보."""
    sentence_count = max(1, len([ln for ln in clean_subtitle_text(text).split("\n") if ln.strip()]))
    cap = max(1, SUBTITLE_MAX_VISUAL_LINES)
    return min(cap, max(max(1, SUBTITLE_DISPLAY_MAX_LINES), sentence_count * 2))


def _subtitle_wrap_max_lines_for_height(text: str, font_size: int, stroke_width: int, max_pixel_height: int) -> int:
    """텍스트가 잘리지 않도록 safe height 안에서 허용 가능한 줄 수를 동적으로 산정."""
    base_lines = _subtitle_wrap_max_lines(text)
    line_h = max(1, int(round((font_size + stroke_width * 2) * 1.18)))
    height_cap = max(base_lines, int(max(1, max_pixel_height) // line_h))
    paragraph_lines = len([ln for ln in clean_subtitle_text(text).split("\n") if ln.strip()])
    needed_floor = max(base_lines, paragraph_lines)
    return max(1, min(8, max(needed_floor, height_cap)))


def _subtitle_wrap_preserves_text(original: str, wrapped: str) -> bool:
    src = re.sub(r"\s+", "", clean_subtitle_text(original))
    dst = re.sub(r"\s+", "", clean_subtitle_text(wrapped))
    return bool(src) and src == dst


def _scaled_subtitle_font(base_size: int) -> int:
    return max(28, int(round(float(base_size) * SUBTITLE_FONT_SCALE)))


def _effective_subtitle_safe_bounds() -> Tuple[int, int, int]:
    """(top, bottom, max_height) — SUBTITLE_SAFE_AREA_SCALE 적용."""
    safe_top = TEMPLATE_SUBTITLE_SAFE_TOP if USE_SHORTS_FRAME_TEMPLATE else SUBTITLE_SAFE_TOP
    safe_bottom = TEMPLATE_SUBTITLE_SAFE_BOTTOM if USE_SHORTS_FRAME_TEMPLATE else SUBTITLE_SAFE_BOTTOM
    center = (safe_top + safe_bottom) / 2.0
    half = max(40.0, (safe_bottom - safe_top) / 2.0 * SUBTITLE_SAFE_AREA_SCALE)
    eff_top = int(round(center - half))
    eff_bottom = int(round(center + half))
    max_h = max(80, eff_bottom - eff_top - SUBTITLE_BACKGROUND_PADDING_Y * 2)
    return eff_top, eff_bottom, max_h


def resolve_subtitle_font_and_wrap(
    text: str,
    *,
    max_pixel_width: int,
    stroke_width: int,
    highlight: bool = False,
    max_pixel_height: Optional[int] = None,
) -> Tuple[int, str, ImageFont.FreeTypeFont]:
    """자막: 폭·높이 safe 영역에 맞게 글자 크기를 줄여 표시."""
    base_raw = SUBTITLE_HIGHLIGHT_FONT_SIZE if highlight else SUBTITLE_FONT_SIZE
    base = _scaled_subtitle_font(base_raw)
    floor_size = 28
    min_size = max(floor_size, _scaled_subtitle_font(SUBTITLE_FONT_SIZE_MIN))
    max_lines = _subtitle_wrap_max_lines(text)
    content_width = max(200, max_pixel_width - stroke_width * 6)
    if max_pixel_height is None:
        _, _, max_pixel_height = _effective_subtitle_safe_bounds()

    for size in range(base, floor_size - 1, -2):
        font = load_font(size)
        dynamic_max_lines = _subtitle_wrap_max_lines_for_height(text, size, stroke_width, max_pixel_height)
        if ENABLE_PIXEL_AWARE_SUBTITLES:
            wrapped = wrap_korean_pixel_aware(text, font, content_width, stroke_width, dynamic_max_lines)
        else:
            wrapped = wrap_korean(text, line_chars=max(len(text), SUBTITLE_LINE_CHARS))
        line_count = len([ln for ln in wrapped.split("\n") if ln.strip()])
        text_height = estimate_wrapped_text_height(wrapped, size, stroke_width)
        if not _subtitle_wrap_preserves_text(text, wrapped):
            continue
        if line_count > dynamic_max_lines:
            continue
        if text_height > max_pixel_height:
            continue
        if estimate_wrapped_text_width(wrapped, font, stroke_width) <= max_pixel_width + 6:
            return size, wrapped, font

    font = load_font(min_size)
    dynamic_max_lines = _subtitle_wrap_max_lines_for_height(text, min_size, stroke_width, max_pixel_height)
    if ENABLE_PIXEL_AWARE_SUBTITLES:
        wrapped = wrap_korean_pixel_aware(text, font, content_width, stroke_width, dynamic_max_lines)
    else:
        wrapped = wrap_korean(text, line_chars=max(len(text), SUBTITLE_LINE_CHARS))
    return min_size, wrapped, font


def build_shorts_video(audio_path: Path, script_data: Dict[str, Any], metadata: Dict[str, Any], visual_assets: Dict[str, Any], output_path: Path, subtitles: Optional[List[SubtitleChunk]] = None, line_subtitle_chunks: Optional[List[SubtitleChunk]] = None) -> Path:
    print("\n🎞️ [렌더링] 고퀄 쇼츠 영상 생성 중...", flush=True)
    set_pipeline_stage("render", "build_shorts_video")
    status = visual_assets.get("resource_status", {})
    if STRICT_RESOURCE_MODE and int(status.get("downloaded_asset_count", 0)) < MIN_REAL_ASSETS:
        raise RuntimeError(f"실제 영상/사진 리소스 부족으로 중단: {status.get('downloaded_asset_count', 0)} / {MIN_REAL_ASSETS}")

    audio = AudioFileClip(str(audio_path))
    raw_audio_duration = float(audio.duration or 0.0)
    duration = raw_audio_duration if USE_PER_UNIT_TTS else min(raw_audio_duration, float(TARGET_MAX_SECONDS))
    if USE_PER_UNIT_TTS and duration > float(TARGET_MAX_SECONDS):
        print(
            f"⚠️ rhythm_warning: audio duration {duration:.2f}s exceeds TARGET_MAX_SECONDS={TARGET_MAX_SECONDS}; "
            "visual timeline follows audio to avoid black tail",
            flush=True,
        )
    if duration < float(TARGET_MIN_SECONDS):
        print(f"⚠️ short_warning: audio 기반 길이 {duration:.1f}s < 권장 {TARGET_MIN_SECONDS}s")
    line_chunks = line_subtitle_chunks if line_subtitle_chunks is not None else subtitles
    display_chunks = subtitles if subtitles is not None else line_chunks
    if not line_chunks:
        line_chunks = split_to_subtitles(normalize_script_lines(script_data), duration)
    if not display_chunks:
        display_chunks = line_chunks
    # Patch #7: 자막 max_lines=2로 인한 truncate 방지 — 긴 chunk를 자동 분할
    try:
        _orig_display_n = len(display_chunks)
        display_chunks = _expand_overlong_subtitles(list(display_chunks), SUBTITLE_CHUNK_MAX_CHARS)
        if len(display_chunks) != _orig_display_n:
            print(f"[subtitle] split_long_chunks display: {_orig_display_n} → {len(display_chunks)} (max_chars={SUBTITLE_CHUNK_MAX_CHARS})", flush=True)
        if line_chunks is not display_chunks:
            _orig_line_n = len(line_chunks)
            line_chunks = _expand_overlong_subtitles(list(line_chunks), SUBTITLE_CHUNK_MAX_CHARS)
            if len(line_chunks) != _orig_line_n:
                print(f"[subtitle] split_long_chunks line: {_orig_line_n} → {len(line_chunks)} (max_chars={SUBTITLE_CHUNK_MAX_CHARS})", flush=True)
    except Exception as _split_exc:
        print(f"⚠️ [subtitle] _expand_overlong_subtitles 실패 — 원본 유지: {_split_exc}", flush=True)
    base_clips = build_asset_sequence(visual_assets, metadata, script_data, duration, subtitle_chunks=line_chunks)
    audio_duration = float(duration)
    visual_seq_dur = _sum_clip_sequence_seconds(base_clips)
    gap_before = max(0.0, audio_duration - visual_seq_dur)
    if USE_PER_UNIT_TTS:
        print(f"[rhythm] audio_duration={audio_duration:.3f}s", flush=True)
        print(
            f"[visual] asset_sequence_duration={visual_seq_dur:.3f}s gap={gap_before:.3f}s clips={len(base_clips)}",
            flush=True,
        )
        if gap_before > 0.15:
            print(f"⚠️ [visual] sequence shorter than audio by {gap_before:.2f}s — auto-correcting", flush=True)
            last_broll = ""
            for row in reversed(visual_assets.get("scene_broll_plan_rendered") or []):
                bp = str(row.get("broll_path") or "").strip()
                if bp:
                    last_broll = bp
                    break
            base_clips = _extend_visual_clips_to_audio_duration(
                base_clips, visual_assets, metadata, audio_duration, prev_path=last_broll or None
            )
            visual_seq_dur = _sum_clip_sequence_seconds(base_clips)
            gap_after = max(0.0, audio_duration - visual_seq_dur)
            print(f"[visual] final_visual_duration={visual_seq_dur:.3f}s gap={gap_after:.3f}s", flush=True)
    visual_assets["visual_timeline_metrics"] = {
        "audio_duration_sec": round(audio_duration, 3),
        "asset_sequence_duration_sec": round(visual_seq_dur, 3),
        "visual_audio_duration_gap_sec": round(max(0.0, audio_duration - visual_seq_dur), 3),
        "clip_count": len(base_clips),
        "rhythm_visual_mode": bool(USE_PER_UNIT_TTS),
    }
    if USE_PER_UNIT_TTS:
        print(
            f"[visual] visual_audio_duration_gap_sec={visual_assets['visual_timeline_metrics']['visual_audio_duration_gap_sec']:.3f} "
            f"asset_sequence_duration_sec={visual_assets['visual_timeline_metrics']['asset_sequence_duration_sec']:.3f}",
            flush=True,
        )
    nclips = len(base_clips)
    pline("render", f"clips_ready count={nclips} duration={duration:.1f}s visual_seq={visual_seq_dur:.1f}s")
    transition_plan = visual_assets.get("scene_transition_plan")
    set_pipeline_stage("render_concat", f"clips={nclips}")
    with progress_span("render", f"concat_or_compose clips={nclips} dur={duration:.1f}s"):
        if isinstance(transition_plan, list) and transition_plan:
            base = compose_clips_with_transitions(base_clips, transition_plan, duration).set_duration(duration)
        else:
            base = concatenate_videoclips(base_clips, method="compose").set_duration(duration)

    layers = [base]
    layers.append(ColorClip(size=(TARGET_W, TARGET_H), color=(0, 0, 0)).set_opacity(0.10).set_duration(duration))

    # 상단 그림자만 필요한 경우에만 표시합니다. 상단 훅/채널명/헤드라인 겹침 방지.
    if not NO_TOP_TEXT_OVERLAY:
        layers.append(ColorClip(size=(TARGET_W, 270), color=(0, 0, 0)).set_opacity(0.16).set_duration(duration).set_position(("left", 0)))

    # 로고/채널명 브랜딩은 좌측 상단에 통합 표시합니다.
    # LOGO_PATH가 유효하면 SHOW_CHANNEL_TAG와 관계없이 로고를 우선 표시하고,
    # 로고가 없을 때만 SHOW_CHANNEL_TAG 설정에 따라 채널명 텍스트를 표시합니다.
    add_logo_to_video(layers, duration, 0.0)

    keywords = [str(x) for x in metadata.get("highlight_keywords", [])]
    subtitle_width = 980
    subtitle_stroke = 7
    bg_color = parse_rgb_color(SUBTITLE_BACKGROUND_COLOR)

    emphasis_pack = visual_assets.get("subtitle_emphasis_pack")
    emphasis_terms: List[str] = []
    if SUBTITLE_DYNAMIC_EMPHASIS:
        if not isinstance(emphasis_pack, dict):
            from subtitle_emphasis import extract_dynamic_emphasis_terms

            emphasis_pack = extract_dynamic_emphasis_terms(
                normalize_script_lines(script_data),
                {"topic": metadata.get("main_title"), "title": metadata.get("main_title")},
                ctr_metadata=metadata,
                issue_details=visual_assets.get("issue_details") if isinstance(visual_assets.get("issue_details"), dict) else None,
                max_terms=SUBTITLE_EMPHASIS_MAX_TERMS,
            )
            visual_assets["subtitle_emphasis_pack"] = emphasis_pack
        emphasis_terms = list(emphasis_pack.get("subtitle_emphasis_terms") or [])[:SUBTITLE_EMPHASIS_MAX_TERMS]
    else:
        visual_assets["subtitle_emphasis_pack"] = {
            "subtitle_emphasis_terms": [],
            "subtitle_emphasis_count": 0,
            "subtitle_emphasis_source": {},
            "disabled": True,
        }

    effective_safe_top, effective_safe_bottom, subtitle_max_height = _effective_subtitle_safe_bounds()
    subtitle_fit_meta: Dict[str, Any] = {
        "subtitle_max_lines_used": 0,
        "subtitle_fit_pass": True,
        "subtitle_safe_area_scale": SUBTITLE_SAFE_AREA_SCALE,
        "subtitle_emphasis_terms": emphasis_terms,
        "subtitle_emphasis_count": len(emphasis_terms),
        "subtitle_emphasis_source": dict(emphasis_pack.get("subtitle_emphasis_source") or {}),
    }

    for ch in display_chunks:
        text = clean_subtitle_text(ch.text)
        if not text:
            continue
        highlight = any(k and k in text for k in keywords)
        fontsize, wrapped_text, font = resolve_subtitle_font_and_wrap(
            text,
            max_pixel_width=subtitle_width,
            stroke_width=subtitle_stroke,
            highlight=highlight,
            max_pixel_height=subtitle_max_height,
        )
        color = "yellow" if highlight else "white"
        text_height = estimate_wrapped_text_height(wrapped_text, fontsize, subtitle_stroke)
        line_count_used = len([ln for ln in wrapped_text.split("\n") if ln.strip()])
        subtitle_fit_meta["subtitle_max_lines_used"] = max(
            int(subtitle_fit_meta["subtitle_max_lines_used"]),
            line_count_used,
        )
        if text_height > subtitle_max_height:
            subtitle_fit_meta["subtitle_fit_pass"] = False
        safe_height = max(1, effective_safe_bottom - effective_safe_top)
        if SUBTITLE_PLACEMENT == "bottom":
            dynamic_y = int(effective_safe_top + (safe_height - text_height) / 2)
            dynamic_y = max(effective_safe_top, min(dynamic_y, effective_safe_bottom - text_height))
        else:
            dynamic_y = int(effective_safe_top + (safe_height - text_height) / 2)
            dynamic_y = max(effective_safe_top, min(dynamic_y, effective_safe_bottom - text_height))

        clip_duration = max(0.1, ch.end - ch.start)

        # 고정 하단 박스 대신 자막 크기에 맞춘 동적 배경 박스
        if ENABLE_SUBTITLE_BACKGROUND:
            actual_text_width = min(subtitle_width, estimate_wrapped_text_width(wrapped_text, font, subtitle_stroke) + subtitle_stroke * 4)
            bg_width = int(min(TARGET_W - 80, actual_text_width + SUBTITLE_BACKGROUND_PADDING_X * 2))
            bg_height = int(text_height + SUBTITLE_BACKGROUND_PADDING_Y * 2)
            bg_x = int((TARGET_W - bg_width) / 2)
            bg_y = int(max(0, dynamic_y - SUBTITLE_BACKGROUND_PADDING_Y))
            layers.append(
                ColorClip(size=(bg_width, bg_height), color=bg_color)
                .set_opacity(SUBTITLE_BACKGROUND_OPACITY)
                .set_start(ch.start)
                .set_duration(clip_duration)
                .set_position((bg_x, bg_y))
            )

        if emphasis_terms and SUBTITLE_DYNAMIC_EMPHASIS:
            layers.append(create_subtitle_text_clip(
                wrapped_text,
                fontsize,
                clip_duration,
                ch.start,
                ("center", dynamic_y),
                emphasis_terms=emphasis_terms,
                color=color,
                stroke_width=subtitle_stroke,
                width=subtitle_width,
                emphasis_scale=max(1.02, SUBTITLE_EMPHASIS_SCALE),  # Patch #41-A: clamp 풀어서 1.18+ 허용
            ))
        else:
            layers.append(create_text_clip(
                wrapped_text,
                fontsize,
                clip_duration,
                ch.start,
                ("center", dynamic_y),
                color=color,
                stroke_width=subtitle_stroke,
                width=subtitle_width,
            ))

    if SHOW_BOTTOM_COMMENT_CTA:
        layers.append(create_text_clip(str(metadata.get("comment_question", "여러분 생각은?"))[:30], 46, min(4.0, duration), max(0, duration - 4.0), ("center", 1660), color="white", stroke_width=3, width=900))

    add_shorts_template_layers(layers, duration)
    layers.append(progress_bar_clip(duration))

    final = CompositeVideoClip(layers, size=(TARGET_W, TARGET_H))
    bgm_audio = build_bgm_audio(duration)
    if bgm_audio is not None:
        final_audio = CompositeAudioClip([clip_volumex(audio, TTS_VOLUME), clip_volumex(bgm_audio, 1.0)])
        final = final.set_audio(final_audio)
    else:
        final_audio = None
        final = final.set_audio(clip_volumex(audio, TTS_VOLUME))

    try:
        rendered_path = atomic_write_videofile(final, output_path, duration)
    finally:
        try:
            audio.close()
            base.close()
            final.close()
            if final_audio is not None:
                final_audio.close()
            for clip in base_clips:
                clip.close()
        except Exception:
            pass
        # MoviePy 1.0.3은 close() 후에도 ffmpeg reader buffer 해제가 늦어 job-worker
        # 장기 실행 시 RSS가 누적됩니다. 영상 1편 경계에서 명시적 GC로 즉시 회수합니다.
        gc.collect()

    print(f"✅ 렌더링 완료: {rendered_path}")
    visual_assets["subtitle_render_meta"] = subtitle_fit_meta
    return rendered_path


def build_attribution_text(visual_assets: Dict[str, Any]) -> str:
    lines = []
    for key in ["youtube", "pexels_videos", "pexels_photos"]:
        for item in visual_assets.get(key, {}).get("downloaded", []):
            src = item.get("source", key)
            title = item.get("title") or item.get("url") or item.get("id", "")
            url = item.get("url", "")
            lines.append(f"- {src}: {title} {url}")
    return "\n\n[자료 출처]\n" + "\n".join(lines) if lines else ""


def get_youtube_service():
    creds: Any = None
    token_path = Path("youtube_token.pickle")
    if token_path.exists():
        with token_path.open("rb") as token:
            creds = pickle.load(token)
    if creds is None or not getattr(creds, "valid", False):
        if creds is not None and getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
            creds.refresh(Request())
        else:
            secret_path = Path("client_secret.json")
            if not secret_path.exists():
                raise RuntimeError("client_secret.json 파일이 없습니다.")
            flow = InstalledAppFlow.from_client_secrets_file(str(secret_path), YOUTUBE_SCOPES)
            creds = flow.run_local_server(port=0)
        with token_path.open("wb") as token:
            pickle.dump(creds, token)
    return build("youtube", "v3", credentials=creds)


def parse_tz_offset(offset: str) -> timezone:
    m = re.match(r"([+-])(\d{2}):(\d{2})", offset)
    if not m:
        return timezone(timedelta(hours=9))
    sign = 1 if m.group(1) == "+" else -1
    return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))


def scheduled_publish_time(index: int) -> Optional[str]:
    if not SCHEDULE_UPLOADS:
        return None
    tz = parse_tz_offset(SCHEDULE_TIMEZONE_OFFSET)
    if SCHEDULE_START_DATE:
        base_date = datetime.strptime(SCHEDULE_START_DATE, "%Y-%m-%d").replace(tzinfo=tz)
    else:
        base_date = datetime.now(tz)
    base = base_date.replace(hour=SCHEDULE_START_HOUR, minute=0, second=0, microsecond=0)
    if base <= datetime.now(tz):
        base += timedelta(days=1)
    publish = base + timedelta(hours=SCHEDULE_INTERVAL_HOURS * max(0, index - 1))
    return publish.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def upload_to_youtube(video_path: Path, metadata: Dict[str, Any], visual_assets: Dict[str, Any], index: int) -> str:
    print("\n📤 [YouTube] 업로드 시작...")
    youtube = get_youtube_service()
    title = str(metadata.get("main_title", "지금 뜨는 이슈"))[:95]
    hashtags = [str(x) for x in metadata.get("hashtags", ["#쇼츠", "#지금뭐뜸"])]
    desc = str(metadata.get("description", ""))
    pinned = str(metadata.get("pinned_comment", ""))
    description = f"{desc}\n\n{pinned}\n\n{' '.join(hashtags)}{build_attribution_text(visual_assets)}"[:4500]
    publish_at = scheduled_publish_time(index)
    privacy = "private" if publish_at else YOUTUBE_PRIVACY
    status: Dict[str, Any] = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}
    if publish_at:
        status["publishAt"] = publish_at
    body = {"snippet": {"title": title, "description": description, "tags": [h.replace("#", "") for h in hashtags], "categoryId": "22"}, "status": status}
    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype="video/*")
    req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    res = None
    while res is None:
        status_obj, res = req.next_chunk()
        if status_obj:
            print(f"업로드 진행률: {int(status_obj.progress() * 100)}%")
    vid = str(res.get("id"))
    print(f"✅ YouTube 업로드 완료: {vid} / 예약: {publish_at or '없음'}")
    return vid


def export_tiktok_package(video_path: Path, metadata: Dict[str, Any], visual_assets: Dict[str, Any], stamp: str) -> Path:
    folder = EXPORT_DIR / f"tiktok_{stamp}"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / video_path.name
    if video_path.resolve() != target.resolve():
        target.write_bytes(video_path.read_bytes())
    caption = f"{metadata.get('main_title', '')}\n\n{metadata.get('description', '')}\n\n{metadata.get('pinned_comment', '')}\n\n{' '.join([str(x) for x in metadata.get('hashtags', [])])}"
    (folder / "caption.txt").write_text(caption, encoding="utf-8")
    (folder / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "visual_assets.json").write_text(json.dumps(visual_assets, ensure_ascii=False, indent=2), encoding="utf-8")
    return folder


# =========================================================
# 9. PIPELINE
# =========================================================

def _classify_pipeline_failure(exc: BaseException) -> str:
    """Telegram/로그용 짧은 실패 단계 라벨."""
    name = type(exc).__name__
    blob = f"{name}: {exc}"
    low = blob.lower()
    if name == "PDReviewBlock":
        return "pd_review"
    if "validate_rendered_mp4" in blob or "렌더링 결과" in blob:
        return "validate_rendered_mp4"
    if "ffprobe" in low or "ffmpeg" in low or "moov" in low or "손상" in blob:
        return "ffprobe_or_decode"
    if "communicate" in low or "edge_tts" in low or "edge-tts" in low or ("edge" in low and "tts" in low):
        return "tts"
    if "장면과 감정" in blob or "asset pool" in low or "broll" in low:
        return "asset_or_broll"
    return "other"


def _save_pipeline_failure_quality_reports(
    *,
    stamp: str,
    topic_name: str,
    video_index: int,
    exc: BaseException,
    video_path: Optional[Path],
    run_hist: Path,
) -> Tuple[Optional[Path], Optional[Path]]:
    run_hist.mkdir(parents=True, exist_ok=True)
    qr: Dict[str, Any] = {
        "overall_status": "error",
        "failure_stage": _classify_pipeline_failure(exc),
        "stamp": stamp,
        "topic": topic_name,
        "video_index": int(video_index),
        "video_path": str(video_path) if video_path else "",
        "error_type": type(exc).__name__,
        "error_message": str(exc),
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    p_out = OUTPUT_DIR / f"quality_report_{stamp}.json"
    p_hist = run_hist / f"quality_report_{stamp}.json"
    try:
        save_json(p_out, qr)
        save_json(p_hist, qr)
    except Exception as sav_exc:
        print(f"⚠️ 실패 quality_report 저장 실패: {sav_exc}")
        return None, None
    print(f"📝 실패 quality_report 저장: {p_out} / {p_hist}")
    return p_out, p_hist


def run_one_video(
    video_index: int,
    selected_topic: Dict[str, Any],
    trend_pack: Dict[str, Any],
    *,
    force_pd_review: bool = False,
) -> Dict[str, Any]:
    stamp = now_stamp()
    topic_name = selected_topic.get("topic", "오늘 핫토픽")
    print("\n" + "=" * 70)
    print(f"🚀 {CHANNEL_NAME} 쇼츠 제작 시작 #{video_index} / {topic_name} / {stamp}")
    print("=" * 70)
    reset_pipeline_clock()

    log_pipeline_step(1, 8, "CTR 제목 생성")
    ctr_pack = generate_ctr_metadata(selected_topic, trend_pack)

    # Patch #78-B: 토픽 분해 — 대본 작성 전 핵심 키워드·의도·검색 쿼리 추출
    print("\n🔍 [Patch #78] 토픽 분해 (gpt-5.5)...", flush=True)
    topic_analysis = analyze_topic_keywords(
        str(selected_topic.get("topic", "")),
        hook=str(selected_topic.get("hook", "")),
        why_hot=str(selected_topic.get("why_hot", "")),
    )
    if topic_analysis:
        mk = topic_analysis.get("must_keywords") or []
        if mk:
            print(f"  ⭐ 핵심 키워드: {', '.join(str(k) for k in mk[:6])}", flush=True)
        it = topic_analysis.get("intent") or ""
        if it:
            print(f"  ⭐ 의도: {it}", flush=True)

    log_pipeline_step(2, 8, "근거 수집")
    article_pack = collect_article_pack(selected_topic, trend_pack, topic_analysis=topic_analysis)

    log_pipeline_step(3, 8, "디테일 추출")
    issue_details = extract_issue_details(selected_topic, article_pack)

    log_pipeline_step(4, 8, "대본 생성")
    script_data: Dict[str, Any] = {}
    reject = ""
    last_ok = False
    # Patch #37: retry 6 → 2 (단순화). prompt가 짧고 명확해서 첫 응답에서 통과 기대.
    _MAX_RETRY = 2
    for _attempt in range(_MAX_RETRY):
        script_data = write_viral_shorts_script(
            selected_topic, issue_details, ctr_pack, reject,
            article_pack=article_pack,
            topic_analysis=topic_analysis,  # Patch #78-E
        )
        ok, reason = script_qc(script_data)
        if ok:
            last_ok = True
            break
        reject = reason
        print(f"⚠️ 대본 QC 반려 ({_attempt+1}/{_MAX_RETRY}): {reason}", flush=True)
    # 3회 다 실패 → lines를 직접 sanitize: 반말/책 문체(~다/~지/~냐) 줄 제거 후 최소 8줄 유지
    # 해요체(~요/~어요)는 자연스러운 톤이므로 유지
    if not last_ok:
        print(f"⚠️ 대본 QC 3회 실패 — sanitize 진입 (마지막 사유: {reject})")
        sanitized = []
        _SANITIZE_BAD_TAIL = re.compile(
            r"(?:이다|아니다|한다|된다|있다|없다|보인다|간다|온다|준다|받는다|만든다"
            r"|했다|였다|됐다|봤다|왔다|갔다|줬다|받았다|만들었다|시작했다"
            r"|이었다|였었다|되었다|있었다|없었다"
            r"|는다|던다|냐|니|지)"
            r"[\.\?\!\s]*$"
        )
        cur_lines = normalize_script_lines(script_data)
        for ln in cur_lines:
            if _SANITIZE_BAD_TAIL.search(clean_text(ln)):
                print(f"  sanitize 제거: {ln[:48]}")
                continue
            sanitized.append(ln)
        # 만약 8줄 미만이면 원본 유지 (더 위험)
        if len(sanitized) >= 8:
            script_data["script_lines"] = sanitized
            script_data["full_text"] = " ".join(sanitized)
            print(f"  sanitize 적용 — 최종 {len(sanitized)}줄")
        else:
            print(f"  sanitize 미적용 (남은 줄 {len(sanitized)}개 < 8) — 원본 유지")
    if not script_data.get("full_text"):
        script_data["full_text"] = " ".join(normalize_script_lines(script_data))

    scene_plan_payload = build_scene_plan_from_script(script_data, issue_details, selected_topic)
    script_data["scene_plan"] = scene_plan_payload.get("scene_plan", [])

    log_pipeline_step(4, 8, "패키징 변형 (CTR·대본 반영)")
    packaging_payload = generate_packaging_variants(selected_topic, script_data, ctr_pack)
    run_hist = RESOURCE_DIR / "run_history"
    run_hist.mkdir(parents=True, exist_ok=True)
    _pkg_saved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        save_json(
            run_hist / "scene_plan.json",
            {
                "stamp": stamp,
                "topic": topic_name,
                "saved_at": _pkg_saved_at,
                **scene_plan_payload,
            },
        )
        save_json(
            RESOURCE_DIR / f"scene_plan_{stamp}.json",
            {
                "stamp": stamp,
                "topic": topic_name,
                "saved_at": _pkg_saved_at,
                **scene_plan_payload,
            },
        )
        save_json(
            run_hist / "packaging_variants.json",
            {
                "stamp": stamp,
                "topic": topic_name,
                "saved_at": _pkg_saved_at,
                **packaging_payload,
            },
        )
        save_json(
            RESOURCE_DIR / f"packaging_variants_{stamp}.json",
            {
                "stamp": stamp,
                "topic": topic_name,
                "saved_at": _pkg_saved_at,
                **packaging_payload,
            },
        )
    except Exception as exc:
        print(f"⚠️ packaging_variants.json 저장 실패: {exc}")

    log_pipeline_step(5, 8, "메타데이터 구성")
    metadata = make_metadata(
        selected_topic,
        script_data,
        issue_details,
        ctr_pack,
        packaging=packaging_payload,
    )

    log_pipeline_step(6, 8, "영상/사진 리소스 수집")
    visual_assets = collect_visual_assets(selected_topic, issue_details, metadata, stamp)
    visual_assets["scene_plan"] = scene_plan_payload.get("scene_plan", [])
    visual_assets["retention_hooks"] = script_data.get("retention_hooks", [])

    resource_pack = {
        "stamp": stamp, "selected_topic": selected_topic, "ctr_pack": ctr_pack, "article_pack": article_pack,
        "issue_details": issue_details, "script_data": script_data, "metadata": metadata, "visual_assets": visual_assets,
        "packaging": packaging_payload,
    }
    resource_json = RESOURCE_DIR / f"resource_layered_{stamp}.json"
    save_json(resource_json, resource_pack)

    topic_for_pd = dict(selected_topic)
    cand_payload = load_json(LATEST_CANDIDATES_JSON) or {}
    for c in cand_payload.get("candidates") or []:
        if int(c.get("original_index", -1)) == int(video_index):
            if isinstance(c.get("asset_preflight"), dict):
                topic_for_pd["asset_preflight"] = c["asset_preflight"]
            if isinstance(c.get("monetization"), dict):
                topic_for_pd["monetization"] = c["monetization"]
            if isinstance(c.get("success_prediction"), dict):
                topic_for_pd["success_prediction"] = c["success_prediction"]
            break
    asset_pf = topic_for_pd.get("asset_preflight") if isinstance(topic_for_pd.get("asset_preflight"), dict) else {}
    if not isinstance(asset_pf, dict) or asset_pf.get("asset_ready_score") is None:
        asset_pf = dict(get_preflight_for_topic(selected_topic))

    # ─── Patch #83-B (2026-06-07) ──────────────────────────────────
    # 진단: 김연경 똥볼 토픽에서 YouTube 검색·다운로드는 성공(2개 mp4)했는데
    # PD가 youtube_candidates_count=0으로 보고 #83-A FATAL 차단. 원인:
    # `asset_preflight`는 사전 lightweight 검사 결과 → 실제 다운로드 시점
    # 후의 visual_assets["youtube"]["downloaded"] 카운트를 PD가 못 봄.
    #
    # 해결: PD 호출 직전 visual_assets에서 실제 다운로드된 mp4 카운트를
    # 가져와 asset_pf["youtube_candidates_count"] 보정. 이게 없으면
    # 다운로드 성공해도 PD가 차단해서 사용자 의도("진짜 클립 넣어줘")가
    # 영원히 실현 안 됨.
    # ──────────────────────────────────────────────────────────────
    try:
        yt_block = visual_assets.get("youtube") if isinstance(visual_assets, dict) else None
        if isinstance(yt_block, dict):
            downloaded = yt_block.get("downloaded") or []
            if isinstance(downloaded, list):
                real_count = 0
                for d in downloaded:
                    if not isinstance(d, dict):
                        continue
                    p = str(d.get("path") or d.get("local_path") or "").strip()
                    if not p:
                        continue
                    try:
                        if Path(p).exists() and Path(p).stat().st_size > 1024:
                            real_count += 1
                    except (OSError, ValueError):
                        pass
                old_count = int(asset_pf.get("youtube_candidates_count", 0) or 0)
                if real_count > old_count:
                    asset_pf = dict(asset_pf)
                    asset_pf["youtube_candidates_count"] = real_count
                    asset_pf["_patch83b_corrected_from"] = old_count
                    print(
                        f"  🔧 Patch #83-B: youtube_candidates_count 보정 "
                        f"preflight={old_count} → 실제 다운로드={real_count}"
                    )
    except Exception as exc:
        print(f"  ⚠️ Patch #83-B preflight 보정 실패: {exc}")

    mon_row = topic_for_pd.get("monetization") if isinstance(topic_for_pd.get("monetization"), dict) else None
    sp_row = topic_for_pd.get("success_prediction") if isinstance(topic_for_pd.get("success_prediction"), dict) else None

    log_pipeline_step(6, 8, "PD 검수 (AI PD)", extra="6b")
    pd_review = critique_video_plan(
        topic_for_pd,
        script_data,
        ctr_pack,
        asset_pf,
        monetization=mon_row,
        success_prediction=sp_row,
    )
    try:
        pd_score = int(pd_review.get("pd_score", 0) or 0)
    except (TypeError, ValueError):
        pd_score = 0
    if (
        40 <= pd_score < int(PD_PASS_THRESHOLD)
        and not pd_review.get("fatal_issues")
        and not force_pd_review
    ):
        hint = _pd_rewrite_hint(pd_review)
        if hint:
            print(f"🔁 PD 경계 점수({pd_score}) — 제안 반영해 대본 1회 재작성", flush=True)
            rewritten = write_viral_shorts_script(
                selected_topic,
                issue_details,
                ctr_pack,
                reject_reason=f"PD 재작성 요청: {hint}",
                article_pack=article_pack,
                topic_analysis=topic_analysis,
            )
            ok_rewrite, rewrite_reason = script_qc(rewritten)
            if ok_rewrite:
                script_data = rewritten
                if not script_data.get("full_text"):
                    script_data["full_text"] = " ".join(normalize_script_lines(script_data))
                scene_plan_payload = build_scene_plan_from_script(script_data, issue_details, selected_topic)
                script_data["scene_plan"] = scene_plan_payload.get("scene_plan", [])
                packaging_payload = generate_packaging_variants(selected_topic, script_data, ctr_pack)
                metadata = make_metadata(
                    selected_topic,
                    script_data,
                    issue_details,
                    ctr_pack,
                    packaging=packaging_payload,
                )
                visual_assets["scene_plan"] = scene_plan_payload.get("scene_plan", [])
                visual_assets["retention_hooks"] = script_data.get("retention_hooks", [])
                pd_review_after = critique_video_plan(
                    topic_for_pd,
                    script_data,
                    ctr_pack,
                    asset_pf,
                    monetization=mon_row,
                    success_prediction=sp_row,
                )
                pd_review_after["auto_rewrite_from_pd"] = {
                    "before_score": pd_score,
                    "hint": hint,
                    "accepted": True,
                }
                pd_review = pd_review_after
            else:
                pd_review["auto_rewrite_from_pd"] = {
                    "before_score": pd_score,
                    "hint": hint,
                    "accepted": False,
                    "reason": rewrite_reason,
                }
    resource_pack.update({
        "script_data": script_data,
        "metadata": metadata,
        "visual_assets": visual_assets,
        "packaging": packaging_payload,
    })
    try:
        save_json(resource_json, resource_pack)
    except Exception as exc:
        print(f"⚠️ resource_layered 최종 갱신 실패: {exc}")
    review_payload: Dict[str, Any] = {
        "stamp": stamp,
        "video_index": video_index,
        "topic": topic_name,
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "review": pd_review,
    }
    latest_review_path = run_hist / "video_plan_review.json"
    stamped_review_path = RESOURCE_DIR / f"video_plan_review_{stamp}.json"
    try:
        save_json(latest_review_path, review_payload)
        save_json(stamped_review_path, review_payload)
    except Exception as exc:
        print(f"⚠️ PD 검수 결과 저장 실패: {exc}")
    print(
        f"🎬 PD 점수 {pd_review.get('pd_score')} / 결정 {pd_review.get('final_decision')} "
        f"/ 통과제작 {pd_review.get('pass_to_make')}"
    )
    if pd_review_should_block(pd_review, force_pd_review=force_pd_review):
        pd_review["review_paths"] = {"latest": str(latest_review_path), "stamped": str(stamped_review_path)}
        raise PDReviewBlock(pd_review)

    stamp_visual_substitution_meta(visual_assets, pd_review)
    stamp_visual_substitution_meta(selected_topic, pd_review)
    if pd_review.get("pd_warning_real_person_aroll_missing"):
        print(
            "[pd-warning] real-person A-roll missing; continue with news_generic_replacement visuals",
            flush=True,
        )

    log_pipeline_step(7, 8, "TTS 생성 및 자막 동기화")
    audio_path = RESOURCE_DIR / f"voice_{stamp}.mp3"
    subtitles_path = RESOURCE_DIR / f"voice_subtitles_{stamp}.json"
    script_lines_for_tts = normalize_script_lines(script_data)
    # Patch #65: TTS 직전 안전망 — 후처리 우회 케이스 방어 (예: "입니다입니다" 잔존)
    # _postprocess가 적용된 후에도 normalize_script_lines가 다시 line을 합치는 경우 대비
    script_lines_for_tts = _patch53_clean_all(script_lines_for_tts)
    if USE_PER_UNIT_TTS:
        from todayddm_speech_timeline import render_per_line_tts_timeline

        set_pipeline_stage("tts", "per_line_rhythm")
        print("\n🎙️ [TTS] per-line rhythm (USE_PER_UNIT_TTS=true)", flush=True)
        with heartbeat_while(8.0):
            rhythm_result = render_per_line_tts_timeline(
                script_lines_for_tts,
                audio_path,
                subtitles_path,
                voice=EDGE_TTS_VOICE,
                rate=EDGE_TTS_RATE,
            )
        total_duration = float(rhythm_result.get("total_duration", TARGET_MAX_SECONDS))
        word_timestamps: List[Dict[str, Any]] = []
        synced_subtitles = [
            SubtitleChunk(
                text=str(row.get("text", "")),
                start=float(row.get("start", 0.0)),
                end=float(row.get("end", 0.0)),
            )
            for row in rhythm_result.get("subtitle_payloads", [])
            if clean_text(str(row.get("text", "")))
        ]
        if not synced_subtitles:
            synced_subtitles = split_to_subtitles(script_lines_for_tts, total_duration)
        line_subtitles = synced_subtitles
        if SUBTITLE_PARAGRAPH_LINES > 1:
            display_subtitles = group_subtitle_chunks_by_paragraph(synced_subtitles, SUBTITLE_PARAGRAPH_LINES)
            print(
                f"[subtitle] paragraph display enabled lines_per_paragraph={SUBTITLE_PARAGRAPH_LINES} "
                f"cards={len(display_subtitles)} (tts_lines={len(line_subtitles)})",
                flush=True,
            )
        else:
            display_subtitles = synced_subtitles
        script_data["full_text"] = " ".join(script_lines_for_tts)
        script_data["tts_mode"] = "per_line_rhythm"
        script_data["subtitle_paragraph_lines"] = int(SUBTITLE_PARAGRAPH_LINES)
    else:
        tts_result = generate_tts_with_boundaries(str(script_data.get("full_text")), audio_path, subtitles_path)
        word_timestamps = cast(List[Dict[str, Any]], tts_result.get("word_timestamps", []))
        total_duration = float(tts_result.get("total_duration", TARGET_MAX_SECONDS))
        if USE_SUBTITLE_AUDIO_OFFSETS and not word_timestamps:
            synced_subtitles = split_to_subtitles(script_lines_for_tts, total_duration)
        else:
            synced_subtitles = split_to_subtitles_word_aware(
                script_lines_for_tts, word_timestamps, total_duration
            )
        script_data.setdefault("tts_mode", "full_text_legacy")
        line_subtitles = synced_subtitles
        if SUBTITLE_PARAGRAPH_LINES > 1:
            display_subtitles = group_subtitle_chunks_by_paragraph(synced_subtitles, SUBTITLE_PARAGRAPH_LINES)
        else:
            display_subtitles = synced_subtitles
    tts_emotion_map = build_tts_emotion_map(script_data, synced_subtitles)
    save_json(run_hist / "tts_emotion_map.json", {"stamp": stamp, **tts_emotion_map})
    save_json(RESOURCE_DIR / f"tts_emotion_map_{stamp}.json", {"stamp": stamp, **tts_emotion_map})

    print("STEP 8/8 렌더링/내보내기")
    visual_assets["issue_details"] = issue_details
    if SUBTITLE_DYNAMIC_EMPHASIS:
        from subtitle_emphasis import extract_dynamic_emphasis_terms

        visual_assets["subtitle_emphasis_pack"] = extract_dynamic_emphasis_terms(
            script_lines_for_tts,
            selected_topic,
            ctr_metadata=ctr_pack,
            issue_details=issue_details,
            max_terms=SUBTITLE_EMPHASIS_MAX_TERMS,
        )
    else:
        visual_assets["subtitle_emphasis_pack"] = {
            "subtitle_emphasis_terms": [],
            "subtitle_emphasis_count": 0,
            "subtitle_emphasis_source": {},
            "disabled": True,
        }
    video_path: Optional[Path] = None
    try:
        video_path = build_shorts_video(
            audio_path,
            script_data,
            metadata,
            visual_assets,
            OUTPUT_DIR / f"todayddm_layered_{stamp}.mp4",
            subtitles=display_subtitles,
            line_subtitle_chunks=line_subtitles,
        )
    except BaseException as render_exc:
        _save_pipeline_failure_quality_reports(
            stamp=stamp,
            topic_name=str(topic_name),
            video_index=int(video_index),
            exc=render_exc,
            video_path=None,
            run_hist=run_hist,
        )
        raise

    quality_report_path: Optional[Path] = None
    license_report_path: Optional[Path] = None
    quality_status = "unknown"
    qr: Dict[str, Any] = {}
    try:
        ctr_for_hook = dict(ctr_pack)
        ctr_for_hook.setdefault("main_title", str(metadata.get("main_title", "") or ""))
        first_pack = score_first_3_seconds(
            normalize_script_lines(script_data),
            ctr_for_hook,
            visual_assets,
        )
        vt_metrics = visual_assets.get("visual_timeline_metrics") if isinstance(visual_assets.get("visual_timeline_metrics"), dict) else {}
        q_ctx = {
            "subtitle_chunk_count": len(synced_subtitles),
            "subtitle_image_count": 0,
            "template_applied": bool(USE_SHORTS_FRAME_TEMPLATE and Path(str(SHORTS_TEMPLATE_PATH)).exists()),
            "repeated_asset_warning": _repeated_asset_warning(visual_assets),
            "asset_diversity_summary": visual_assets.get("asset_diversity_summary", {}),
            "youtube_aroll_summary": visual_assets.get("youtube_aroll_summary", {}),
            "video_duration_expected": float(total_duration),
            "first_3_seconds": first_pack,
            "script_data": script_data,
            "scene_plan": visual_assets.get("scene_plan") or scene_plan_payload.get("scene_plan", []),
            "estimated_tts_duration": float(total_duration),
            "visual_audio_duration_gap_sec": vt_metrics.get("visual_audio_duration_gap_sec"),
            "asset_sequence_duration_sec": vt_metrics.get("asset_sequence_duration_sec"),
            "broll_darkness_summary": visual_assets.get("broll_darkness_summary", {}),
            "broll_semantic_summary": visual_assets.get("broll_semantic_summary", {}),
            "broll_category_summary": visual_assets.get("broll_category_summary", {}),
            "real_person_required": bool(visual_assets.get("real_person_required")),
            "youtube_aroll_available": bool(visual_assets.get("youtube_aroll_available")),
            "visual_substitution_mode": str(visual_assets.get("visual_substitution_mode") or "none"),
            "pd_warning_real_person_aroll_missing": bool(visual_assets.get("pd_warning_real_person_aroll_missing")),
            "cta_text": str(script_data.get("cta") or metadata.get("comment_question") or ""),
            "retention_hooks": list(script_data.get("retention_hooks") or []),
            "subtitle_render_meta": visual_assets.get("subtitle_render_meta") if isinstance(visual_assets.get("subtitle_render_meta"), dict) else {},
            "aroll_broll_summary": visual_assets.get("youtube_aroll_summary") if isinstance(visual_assets.get("youtube_aroll_summary"), dict) else {},
            "visual_rhythm_summary": visual_assets.get("visual_rhythm_summary") if isinstance(visual_assets.get("visual_rhythm_summary"), dict) else {},
            "subtitle_emphasis_pack": visual_assets.get("subtitle_emphasis_pack") if isinstance(visual_assets.get("subtitle_emphasis_pack"), dict) else {},
        }
        qr = generate_quality_report(video_path, q_ctx)
        quality_status = str(qr.get("overall_status", "warn"))
        quality_report_path = video_path.parent / f"{video_path.stem}_quality_report.json"
        save_json(quality_report_path, qr)
        try:
            save_json(run_hist / f"quality_report_{stamp}.json", qr)
        except Exception as mirror_exc:
            print(f"⚠️ quality_report run_history 미러 저장 실패: {mirror_exc}")
        try:
            license_report_path = generate_source_license_report(
                video_path,
                visual_assets,
                {"stamp": stamp, "topic": topic_name, "main_title": metadata.get("main_title")},
            )
        except Exception as lic_exc:
            print(f"⚠️ source_license_report 실패: {lic_exc}")
        if license_report_path:
            try:
                from db import try_record_source_license

                try_record_source_license(
                    topic_name,
                    str(video_path),
                    str(license_report_path),
                    {"stamp": stamp, "main_title": str(metadata.get("main_title", "") or "")},
                )
            except Exception as _db_lic_exc:
                print(f"⚠️ SQLite 라이선스 기록 실패(무시): {_db_lic_exc}")
        if quality_status != "pass":
            for w in qr.get("warnings") or []:
                if "black_frame" in str(w).lower():
                    print("⚠️ quality warning: black_frame_ratio 높음")
                    break
    except Exception as exc:
        print(f"⚠️ quality_report 단계 실패(영상은 유지): {exc}")
        q_partial: Dict[str, Any] = {
            "overall_status": "error",
            "failure_stage": "quality_report",
            "stamp": stamp,
            "topic": topic_name,
            "video_index": int(video_index),
            "video_path": str(video_path) if video_path else "",
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            p_out = OUTPUT_DIR / f"quality_report_{stamp}.json"
            p_hist = run_hist / f"quality_report_{stamp}.json"
            save_json(p_out, q_partial)
            save_json(p_hist, q_partial)
            quality_report_path = p_out
            print(f"📝 quality_report 단계 실패 기록 저장: {p_out}")
        except Exception as sav2:
            print(f"⚠️ quality_report 실패 기록 저장도 불가: {sav2}")

    try:
        if quality_status in {"pass", "warn"}:
            broll_paths = collect_broll_paths_from_visual_assets(visual_assets)
            append_recent_broll_paths(broll_paths)
            try:
                from hook_visual_history import append_hook_visual_history

                append_hook_visual_history(
                    video_path=str(video_path),
                    hook_rows=visual_assets.get("scene_broll_plan_rendered") or [],
                )
            except Exception as hook_hist_exc:
                print(f"⚠️ hook visual history append 실패: {hook_hist_exc}")
            append_recent_video_record({
                "topic": topic_name,
                "original_index": int(video_index),
                "video_path": str(video_path),
                "quality_report_path": str(quality_report_path) if quality_report_path else "",
                "quality_status": quality_status,
                "duration_sec": float(total_duration),
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "quality_score": float(qr.get("quality_score", 0) or 0) if isinstance(qr, dict) else 0.0,
                "total_score": resolve_canonical_total_score(selected_topic),
                "selected_broll_paths": broll_paths[:40],
            })
    except Exception as exc:
        print(f"⚠️ recent_videos append 실패: {exc}")

    youtube_id = None
    if UPLOAD_TO_YOUTUBE:
        youtube_id = upload_to_youtube(video_path, metadata, visual_assets, video_index)
        if youtube_id:
            try:
                pf_u = get_preflight_for_topic(selected_topic)
                save_upload_context_for_performance(
                    youtube_id,
                    topic=topic_name,
                    title=str(metadata.get("main_title", "") or ""),
                    content_type=str(selected_topic.get("content_type", "") or ""),
                    hook=str(selected_topic.get("hook", "") or ""),
                    retention_device=str(selected_topic.get("retention_device", "") or ""),
                    asset_ready_score=pf_u.get("asset_ready_score"),
                )
                perf_row = track_uploaded_video_performance(
                    youtube_id,
                    topic=topic_name,
                    title=str(metadata.get("main_title", "") or ""),
                )
                try:
                    from db import try_record_performance_snapshot

                    try_record_performance_snapshot(perf_row)
                except Exception as _db_perf_exc:
                    print(f"⚠️ SQLite 성과 스냅샷 실패(무시): {_db_perf_exc}")
            except Exception as exc:
                print(f"⚠️ 업로드 성과 기록 실패: {exc}")

    tiktok_folder = None
    if EXPORT_FOR_TIKTOK:
        tiktok_folder = export_tiktok_package(video_path, metadata, visual_assets, stamp)

    result = {
        "video_path": str(video_path), "youtube_id": youtube_id, "tiktok_export_folder": str(tiktok_folder) if tiktok_folder else None,
        "resource_json": str(resource_json), "title": metadata.get("main_title"), "topic": topic_name,
        "quality_report_path": str(quality_report_path) if quality_report_path else None,
        "source_license_report_path": str(license_report_path) if license_report_path else None,
        "quality_status": quality_status,
        "made_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "pd_score": pd_review.get("pd_score"),
        "pd_decision": pd_review.get("final_decision"),
        "pd_review_path": str(run_hist / "video_plan_review.json"),
        "pd_review": pd_review,
        "packaging_recommended_variant": packaging_payload.get("recommended_variant"),
        "packaging_variants_path": str(run_hist / "packaging_variants.json"),
        "packaging_variants_stamp_path": str(RESOURCE_DIR / f"packaging_variants_{stamp}.json"),
        "packaging": packaging_payload,
    }
    save_json(RESOURCE_DIR / f"result_layered_{stamp}.json", result)
    # 영상 1편 사이클 경계에서 명시적 GC. job-worker가 영상을 N편 연속 만들 때 RSS 누적을 줄입니다.
    gc.collect()
    return result


def download_youtube_original_ytdlp(video_id: str, dest_dir: Path) -> Optional[Path]:
    """yt-dlp로 원본 영상을 내려받습니다."""
    _announce_youtube_gates_once()
    base = _ytdlp_base_cmd()
    if not base:
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    url = f"https://www.youtube.com/watch?v={video_id}"
    out_tmpl = str(dest_dir / f"{video_id}.%(ext)s")
    try:
        proc = run_subprocess(
            base
            + _ytdlp_extraction_args(include_format=True)
            + [
                "--merge-output-format",
                "mp4",
                "--no-playlist",
                "-o",
                out_tmpl,
                url,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            subprocess_log_tag="yt-dlp-download",
        )
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "")[-500:]
            print(f"⚠️ yt-dlp 실패 {video_id}: {tail}")
            return None
    except FileNotFoundError:
        return None
    except Exception as exc:
        print(f"⚠️ yt-dlp 예외 {video_id}: {exc}")
        return None
    for ext in (".mp4", ".webm", ".mkv", ".mov"):
        cand = dest_dir / f"{video_id}{ext}"
        if cand.exists() and cand.stat().st_size > 0:
            return cand
    return None


def _heuristic_shorts_patterns(row: Dict[str, Any]) -> Dict[str, str]:
    title = str(row.get("title", ""))
    views = int(row.get("view_count", 0) or 0)
    comments = int(row.get("comment_count", 0) or 0)
    duration = int(row.get("duration", 0) or 0)
    ratio = comments / max(views, 1)
    hook = "질문형 훅"
    if "?" in title or "뭐" in title or "왜" in title or "어떻게" in title:
        hook = "질문형 훅"
    elif any(x in title for x in ["순간", "촬영", "반응", "실화", "레전드"]):
        hook = "현장·반응 강조 훅"
    else:
        hook = "선언·강조형 첫 문장"
    topic = "논란·감정 이슈" if ratio > 0.0018 and comments > 400 else "정보·생활·밈"
    if views >= 3_000_000:
        topic = "초대형 확산(밈/사건)"
    c_trig = "찬반·의견 유도" if ratio > 0.002 else "공감·리액션 유도"
    visual = "세로 9:16 + 큰 자막 + 2~3초 컷"
    if duration and duration <= 34:
        visual = "초단타 컷 + 자막 중심"
    elif duration >= 55:
        visual = "장면 체류 + 내레이션 비중"
    strat = (
        "첫 1~2초에 결론/반전 한 줄을 박고, 원본 장면 대신 스톡·요약·해설로 재구성한다. "
        "자막은 짧은 구절로 리듬을 맞추고, 법·윤리 리스크는 단정을 피한다."
    )
    if ratio > 0.002:
        strat += " 마지막에 선택형 질문으로 댓글을 유도한다."
    return {
        "hook_pattern": hook,
        "topic_pattern": topic,
        "comment_trigger_pattern": c_trig,
        "visual_style_hint": visual,
        "recreate_strategy": strat,
    }


def _why_popular_line(row: Dict[str, Any], patterns: Dict[str, str]) -> str:
    v = int(row.get("view_count", 0) or 0)
    cc = int(row.get("comment_count", 0) or 0)
    ratio = cc / max(v, 1)
    bits: List[str] = [f"조회 {v:,}"]
    if patterns.get("topic_pattern"):
        bits.append(str(patterns["topic_pattern"]))
    if row.get("is_recent"):
        bits.append("최근 업로드")
    if ratio > 0.0015:
        bits.append("댓글 참여 높음")
    lk = int(row.get("like_count", 0) or 0)
    if v and lk > v * 0.04:
        bits.append("좋아요 비율 양호")
    return " / ".join(bits)


def run_popular_shorts_analysis(query: str, limit: int = 10) -> Dict[str, Any]:
    """인기 쇼츠 메타 수집 + yt-dlp 원본 + 휴리스틱/GPT 패턴 분석."""
    q = clean_text(query)
    if not q:
        print("❌ query가 비었습니다.")
        return {"items": [], "error": "empty_query"}
    limit = max(1, min(50, int(limit)))
    SHORTS_ANALYSIS_DIR.mkdir(parents=True, exist_ok=True)
    dl_dir = SHORTS_ANALYSIS_DIR / "downloads"
    rows = fetch_youtube_shorts_metrics(q, limit)
    if not rows:
        print("⚠️ YouTube Data API 결과 없음 — YOUTUBE_API_KEY·쿼리를 확인하세요.")
        payload = {"query": q, "limit": limit, "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "items": []}
        save_json(LATEST_SHORTS_ANALYSIS_JSON, payload)
        return payload

    items: List[Dict[str, Any]] = []
    for rank, m in enumerate(rows, 1):
        vid = str(m.get("video_id", ""))
        local_path: Optional[Path] = None
        if vid:
            local_path = download_youtube_original_ytdlp(vid, dl_dir)
        pat = _heuristic_shorts_patterns(m)
        row_out: Dict[str, Any] = {
            "rank": rank,
            **m,
            "local_download_path": str(local_path) if local_path else "",
            **pat,
            "why_popular": _why_popular_line(m, pat),
        }
        items.append(row_out)

    if OPENAI_API_KEY:
        gpt_prompt = f"""
다음은 검색어 "{q}" 기준 인기 쇼츠 후보 메타데이터 배열이다.
각 항목에 대해 hook_pattern, topic_pattern, comment_trigger_pattern, visual_style_hint, recreate_strategy 필드를
한국어로 한 문장씩 다듬어서 반환하라. 입력의 수치는 존중하되 표현만 정리한다.

입력:
{json.dumps(items, ensure_ascii=False, indent=2)[:24000]}

출력 JSON:
{{ "analysis_items": [ {{ "rank": 1, "hook_pattern": "", "topic_pattern": "", "comment_trigger_pattern": "", "visual_style_hint": "", "recreate_strategy": "" }} ] }}
"""
        gpt = ask_gpt_json(
            "인기 쇼츠 패턴 정리",
            gpt_prompt,
            model="gpt-5-mini",  # Patch #62: 단순 패턴 분석 다운그레이드
            timeout=120,
            fallback={"analysis_items": []},
        )
        gpt_list = list(gpt.get("analysis_items") or gpt.get("items") or [])
        by_rank = {int(x.get("rank", 0)): x for x in gpt_list if int(x.get("rank", 0) or 0) > 0}
        for it in items:
            r = int(it.get("rank", 0) or 0)
            g = by_rank.get(r)
            if not g:
                continue
            for key in ("hook_pattern", "topic_pattern", "comment_trigger_pattern", "visual_style_hint", "recreate_strategy"):
                if g.get(key):
                    it[key] = str(g[key])

    payload = {
        "query": q,
        "limit": limit,
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "items": items,
    }
    save_json(LATEST_SHORTS_ANALYSIS_JSON, payload)
    print("\n" + "=" * 72)
    print(f"📊 인기 쇼츠 분석 ({q}) / {len(items)}개 — 저장: {LATEST_SHORTS_ANALYSIS_JSON}")
    print("=" * 72)
    for it in items:
        print(f"\n#{it.get('rank')} {str(it.get('title', ''))[:72]}")
        print(f"   조회수: {int(it.get('view_count', 0) or 0):,}  댓글: {int(it.get('comment_count', 0) or 0):,}  업로드: {it.get('published_at', '')}  길이: {it.get('duration', '')}초")
        print(f"   왜 떴는지: {it.get('why_popular', '')}")
        print(f"   재제작 전략: {str(it.get('recreate_strategy', ''))[:200]}")
    print("\n" + "=" * 72 + "\n")
    return payload


def _cli_safe_int_list(raw: str) -> List[int]:
    nums: List[int] = []
    for part in (raw or "").replace("번", "").replace(" ", "").split(","):
        if part.isdigit():
            n = int(part)
            if n > 0 and n not in nums:
                nums.append(n)
    return nums


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="TodayDDM trend factory")
    parser.add_argument(
        "--mode",
        type=str,
        default="interactive",
        choices=[
            "interactive", "collect", "candidates", "detail", "make",
            "retry-failed", "preflight", "recent-videos", "analyze-shorts",
            "monetization", "channel-plan", "pd-review", "packaging",
        ],
        help="…|analyze-shorts|monetization|channel-plan|…",
    )
    parser.add_argument("--keyword", type=str, default=None, help="직접 주제/키워드 입력")
    parser.add_argument("--query", type=str, default=None, help="analyze-shorts: YouTube 검색어")
    parser.add_argument("--limit", type=int, default=10, help="analyze-shorts: 후보 개수 (기본 10)")
    parser.add_argument("--refresh", action="store_true", help="오늘 트렌드 캐시 무시하고 새로 수집")
    parser.add_argument("--auto", action="store_true", help="상위 N개 자동 선택 (interactive만)")
    parser.add_argument("--detail-index", type=int, default=0, help="detail|monetization|preflight|pd-review|packaging: 후보 번호(1~) ")
    parser.add_argument("--select", type=str, default="", help='make 모드: "1,3,7"')
    parser.add_argument("--force-preflight", action="store_true", help="preflight 차단 무시하고 제작")
    parser.add_argument("--force-pd-review", action="store_true", help="PD 검수 점수·치명 이슈 무시하고 제작")
    args = parser.parse_args()

    global AUTO_SELECT_TOPICS
    if args.auto:
        AUTO_SELECT_TOPICS = True

    if args.mode == "candidates":
        payload = load_json(LATEST_CANDIDATES_JSON)
        if not payload:
            print(f"❌ 후보 파일 없음: {LATEST_CANDIDATES_JSON} — 먼저 collect를 실행하세요.")
            return
        print_candidates_summary(list(payload.get("candidates") or []))
        return

    if args.mode == "detail":
        idx = int(args.detail_index or 0)
        if idx <= 0:
            print("❌ --detail-index 번호(1~)를 지정하세요.")
            return
        print_candidate_detail(idx)
        return

    if args.mode == "retry-failed":
        retry_failed()
        return

    if args.mode == "preflight":
        idx = int(args.detail_index or 0)
        if idx <= 0:
            print("❌ preflight 모드는 --detail-index 번호(1~)가 필요합니다.")
            return
        try:
            pf = run_preflight_persist_candidate(idx)
            print(json.dumps(pf, ensure_ascii=False, indent=2))
        except Exception as exc:
            print(f"❌ preflight 실패: {exc}")
        return

    if args.mode == "recent-videos":
        print_recent_videos_cli()
        return

    if args.mode == "analyze-shorts":
        q = (args.query or args.keyword or "").strip()
        if not q:
            print("❌ analyze-shorts 모드는 --query 또는 --keyword 가 필요합니다.")
            return
        run_popular_shorts_analysis(q, limit=int(args.limit or 10))
        return

    if args.mode == "monetization":
        idx = int(args.detail_index or 0)
        if idx <= 0:
            print("❌ monetization 모드는 --detail-index 번호(1~)가 필요합니다.")
            return
        print_monetization_for_candidate(idx)
        return

    if args.mode == "channel-plan":
        print_channel_upload_plan_cli(limit=5)
        return

    if args.mode == "pd-review":
        idx = int(args.detail_index or 0)
        if idx <= 0:
            print("❌ pd-review 모드는 --detail-index 번호(1~)가 필요합니다.")
            return
        print_pd_review_for_candidate(idx)
        return

    if args.mode == "packaging":
        idx = int(args.detail_index or 0)
        if idx <= 0:
            print("❌ packaging 모드는 --detail-index 번호(1~)가 필요합니다.")
            return
        print_packaging_for_candidate(idx)
        return

    seed_keyword = args.keyword
    force_refresh = args.refresh

    trend_pack = collect_today_trends(seed_keyword, force_refresh=force_refresh)
    topic_pack = recommend_hot_topics(trend_pack)
    candidates = [normalize_topic_candidate(x) for x in topic_pack.get("topic_candidates", [])]
    candidates = enrich_topic_candidates_youtube_metrics(candidates)
    candidates = [attach_monetization_to_topic(c) for c in candidates]
    candidates = filter_viral_topics(candidates)

    if not candidates:
        print("⚠️ 필터를 통과한 핫토픽이 없습니다. MIN_VIRAL_SCORE를 낮추거나 --refresh로 다시 수집하세요.")
        raw = [normalize_topic_candidate(x) for x in topic_pack.get("topic_candidates", [])]
        raw = enrich_topic_candidates_youtube_metrics(raw)
        raw = [attach_monetization_to_topic(c) for c in raw]
        cluster_stats = None
        if raw:
            raw.sort(key=lambda x: int(x.get("total_score", 0)), reverse=True)
            pool = raw[: max(TOTAL_RECOMMEND_TOPICS * 4, 48)]
            from todayddm_topic_cluster import cluster_and_dedupe_candidates

            trimmed, cluster_stats = cluster_and_dedupe_candidates(
                pool,
                target_count=TOTAL_RECOMMEND_TOPICS,
            )
        else:
            return
    else:
        candidates.sort(key=lambda x: int(x.get("total_score", 0)), reverse=True)
        from todayddm_topic_cluster import cluster_and_dedupe_candidates

        trimmed, cluster_stats = cluster_and_dedupe_candidates(
            candidates,
            target_count=TOTAL_RECOMMEND_TOPICS,
        )

    save_latest_candidates_file(
        trend_pack, trimmed, keyword=seed_keyword or "", cluster_stats=cluster_stats
    )

    if args.mode == "collect":
        _hist = snapshot_success_historical_data()
        print_candidates_summary([enrich_candidate_for_storage(c, i + 1, historical_data=_hist) for i, c in enumerate(trimmed)])
        if cluster_stats:
            print(
                f"📎 클러스터: 입력 {cluster_stats.get('before')}건 → "
                f"병합 {cluster_stats.get('merged')}건 → 최종 {cluster_stats.get('after')}건"
            )
        print(f"✅ 저장: {LATEST_CANDIDATES_JSON}")
        return

    if args.mode == "make":
        indexes = _cli_safe_int_list(args.select)
        if not indexes:
            print('❌ make 모드는 --select "1,3,7" 형식이 필요합니다.')
            return
        cand_payload = load_json(LATEST_CANDIDATES_JSON) or {}
        clist = list(cand_payload.get("candidates") or trimmed)
        by_idx = {int(c.get("original_index", 0)): c for c in clist if int(c.get("original_index", 0) or 0)}
        items: List[Dict[str, Any]] = []
        trend_for_make = cand_payload.get("trend_pack") or trend_pack
        for order, num in enumerate(indexes, 1):
            topic_row = by_idx.get(num) or (clist[num - 1] if 0 < num <= len(clist) else None)
            if not topic_row:
                items.append({"original_index": num, "status": "error", "error": "후보 범위 밖"})
                continue
            topic_name = str(topic_row.get("topic", ""))
            skip, reason, pf = should_skip_for_preflight(topic_row, force=bool(args.force_preflight))
            if skip:
                print(f"⚠️ preflight 차단: #{num} ({topic_name}) {reason}")
                items.append({
                    "original_index": num,
                    "topic": topic_name,
                    "status": "skipped_preflight",
                    "asset_ready_score": pf.get("asset_ready_score"),
                    "asset_preflight": pf,
                    "skip_reason": reason,
                })
                continue
            pipeline_topic = {k: v for k, v in topic_row.items() if k not in {"scores", "search_queries", "asset_preflight"}}
            print(f"🎬 제작 시작 #{num} ({order}/{len(indexes)}) {topic_name}")
            try:
                result = run_one_video(
                    num,
                    pipeline_topic,
                    trend_for_make,
                    force_pd_review=bool(args.force_pd_review),
                )
                items.append({
                    "original_index": num,
                    "topic": topic_name,
                    "status": "success",
                    "video_path": result.get("video_path"),
                    "quality_report_path": result.get("quality_report_path"),
                    "quality_status": result.get("quality_status"),
                    "made_at": result.get("made_at"),
                    "pd_score": result.get("pd_score"),
                    "pd_decision": result.get("pd_decision"),
                    "result": result,
                })
            except PDReviewBlock as e:
                rev = e.review
                items.append({
                    "original_index": num,
                    "topic": topic_name,
                    "status": "skipped_pd_review",
                    "pd_score": rev.get("pd_score"),
                    "pd_decision": rev.get("final_decision"),
                    "pd_review": rev,
                    "skip_reason": rev.get("block_reason"),
                })
                print(f"⏭️ PD 검수 스킵: #{num} ({topic_name}) 점수={rev.get('pd_score')} 결정={rev.get('final_decision')}")
            except Exception as exc:
                items.append({
                    "original_index": num,
                    "topic": topic_name,
                    "status": "failed",
                    "error": str(exc),
                    "failed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                })
                print(f"❌ #{num} 제작 실패: {exc}")
        failed_for_retry = [x for x in items if x.get("status") == "failed"]
        save_latest_make_result({
            "batch_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "mode": "make",
            "selection": args.select,
            "items": items,
            "failed_for_retry": failed_for_retry,
        })
        print(json.dumps({"items": items}, ensure_ascii=False, indent=2))
        return

    # interactive (기본)
    _hist_i = snapshot_success_historical_data()
    enriched_list = [enrich_candidate_for_storage(c, i + 1, historical_data=_hist_i) for i, c in enumerate(trimmed)]
    print_candidates_summary(enriched_list)
    selected_topics = select_topics_interactive(enriched_list)
    if not selected_topics:
        print("선택된 토픽이 없습니다.")
        return

    results = []
    make_items: List[Dict[str, Any]] = []
    for i, topic in enumerate(selected_topics, 1):
        orig = int(topic.get("original_index", i) or i)
        skip, reason, pf = should_skip_for_preflight(topic, force=bool(args.force_preflight))
        if skip:
            print(f"⚠️ preflight 차단: #{orig} {reason}")
            make_items.append({
                "original_index": orig,
                "topic": topic.get("topic", ""),
                "status": "skipped_preflight",
                "asset_ready_score": pf.get("asset_ready_score"),
                "asset_preflight": pf,
                "skip_reason": reason,
            })
            continue
        pipeline_topic = {k: v for k, v in topic.items() if k not in {"scores", "search_queries", "asset_preflight"}}
        try:
            res = run_one_video(
                orig,
                pipeline_topic,
                trend_pack,
                force_pd_review=bool(args.force_pd_review),
            )
            results.append(res)
            make_items.append({
                "original_index": orig,
                "topic": topic.get("topic", ""),
                "status": "success",
                "video_path": res.get("video_path"),
                "quality_report_path": res.get("quality_report_path"),
                "quality_status": res.get("quality_status"),
                "made_at": res.get("made_at"),
                "pd_score": res.get("pd_score"),
                "pd_decision": res.get("pd_decision"),
                "result": res,
            })
        except PDReviewBlock as e:
            rev = e.review
            print(f"⏭️ PD 검수 스킵: #{orig} 점수={rev.get('pd_score')} 결정={rev.get('final_decision')}")
            make_items.append({
                "original_index": orig,
                "topic": topic.get("topic", ""),
                "status": "skipped_pd_review",
                "pd_score": rev.get("pd_score"),
                "pd_decision": rev.get("final_decision"),
                "pd_review": rev,
                "skip_reason": rev.get("block_reason"),
            })
        except Exception as exc:
            print(f"❌ #{orig} 제작 실패: {exc}")
            make_items.append({
                "original_index": orig,
                "topic": topic.get("topic", ""),
                "status": "failed",
                "error": str(exc),
                "failed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
    save_latest_make_result({
        "batch_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "interactive",
        "items": make_items,
        "failed_for_retry": [x for x in make_items if x.get("status") == "failed"],
    })
    print("\n" + "=" * 70)
    print("✅ 전체 작업 완료")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
