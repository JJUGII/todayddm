# -*- coding: utf-8 -*-
"""외부 소스 수집 안전장치: domain blacklist, YouTube quota, yt-dlp/whisper 경고."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import List, Optional, Sequence, Tuple
from urllib.parse import urlparse

UNSAFE_DOMAIN_SUBSTRING_KEYWORDS: Tuple[str, ...] = (
    "yasyadong",
    "ydparty",
    "mingky",
    "porn",
    "adult",
    "jav",
    "야동",
)

# "av"는 naver 등 정상 도메인 substring 오탐 방지를 위해 별도 규칙으로만 매칭.
UNSAFE_AV_TOKEN = "av"

_AV_DOMAIN_LABEL_RE = re.compile(r"^av(?:[-._]|$)", re.IGNORECASE)

YTDLP_DEFAULT_FORMAT = "bv*+ba/b"
YTDLP_DEFAULT_REMOTE_COMPONENTS = "ejs:github"

_YOUTUBE_API_DISABLED_FOR_RUN = False
_YOUTUBE_API_LIMIT_LOGGED = False
_YTDLP_JS_MISSING_LOGGED = False
_YTDLP_YOUTUBE_EXTRACTION_SKIP = False
_WHISPER_MISSING_LOGGED = False


def reset_source_safety_run_state() -> None:
    """unittest용 run-scoped 상태 초기화."""
    global _YOUTUBE_API_DISABLED_FOR_RUN, _YOUTUBE_API_LIMIT_LOGGED
    global _YTDLP_JS_MISSING_LOGGED, _YTDLP_YOUTUBE_EXTRACTION_SKIP, _WHISPER_MISSING_LOGGED
    _YOUTUBE_API_DISABLED_FOR_RUN = False
    _YOUTUBE_API_LIMIT_LOGGED = False
    _YTDLP_JS_MISSING_LOGGED = False
    _YTDLP_YOUTUBE_EXTRACTION_SKIP = False
    _WHISPER_MISSING_LOGGED = False


def is_night_render_test() -> bool:
    return os.getenv("TODAYDDM_NIGHT_RENDER_TEST", "").strip().lower() in {"1", "true", "yes", "on"}


def extract_domain(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        host = urlparse(raw).netloc.lower()
    except Exception:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _match_unsafe_substring_keywords(domain: str, url_lower: str) -> Optional[str]:
    blob = f"{domain} {url_lower}"
    for token in UNSAFE_DOMAIN_SUBSTRING_KEYWORDS:
        if token in blob:
            return token
    return None


def _match_av_as_independent_token(domain: str, url_lower: str) -> Optional[str]:
    """av는 독립 토큰(도메인 라벨·경로 세그먼트·av-xxx 도메인)일 때만 차단."""
    host = (domain or "").strip().lower()
    if not host and url_lower:
        host = extract_domain(url_lower)

    if host == UNSAFE_AV_TOKEN or host.startswith(f"{UNSAFE_AV_TOKEN}."):
        return UNSAFE_AV_TOKEN

    labels = [x for x in host.split(".") if x]
    if UNSAFE_AV_TOKEN in labels:
        return UNSAFE_AV_TOKEN

    if labels and _AV_DOMAIN_LABEL_RE.match(labels[0]):
        return UNSAFE_AV_TOKEN

    try:
        path = urlparse(url_lower).path.lower()
    except Exception:
        path = url_lower.lower()

    segments = [seg for seg in path.split("/") if seg]
    for seg in segments:
        if seg == UNSAFE_AV_TOKEN:
            return UNSAFE_AV_TOKEN
        if seg.startswith(f"{UNSAFE_AV_TOKEN}-") or seg.startswith(f"{UNSAFE_AV_TOKEN}_"):
            return UNSAFE_AV_TOKEN

    return None


def unsafe_domain_match(url: str) -> Optional[str]:
    """차단 키워드가 domain/path에 있으면 matched token 반환."""
    raw = str(url or "").strip()
    if not raw:
        return None
    domain = extract_domain(raw)
    url_lower = raw.lower()
    matched = _match_unsafe_substring_keywords(domain, url_lower)
    if matched:
        return matched
    return _match_av_as_independent_token(domain, url_lower)


def is_blocked_source_url(url: str) -> Tuple[bool, str]:
    matched = unsafe_domain_match(url)
    if matched:
        return True, matched
    return False, ""


def log_blocked_unsafe_domain(url: str, *, matched: str = "") -> None:
    domain = extract_domain(url) or "(unknown)"
    token = matched or unsafe_domain_match(url) or "unsafe"
    print(f"[source-filter] blocked unsafe domain: {domain} (match={token})", flush=True)


def should_skip_youtube_api_call() -> bool:
    return _YOUTUBE_API_DISABLED_FOR_RUN


def disable_youtube_api_for_run(reason: str = "quota/rate-limit") -> None:
    global _YOUTUBE_API_DISABLED_FOR_RUN, _YOUTUBE_API_LIMIT_LOGGED
    _YOUTUBE_API_DISABLED_FOR_RUN = True
    if not _YOUTUBE_API_LIMIT_LOGGED:
        _YOUTUBE_API_LIMIT_LOGGED = True
        print(f"[youtube] {reason} hit; skip remaining youtube searches for this run", flush=True)


def is_youtube_api_rate_limit_error(exc: Exception) -> bool:
    text = str(exc).lower()
    if "429" in text or "ratelimitexceeded" in text or "quotaexceeded" in text:
        return True
    resp = getattr(exc, "resp", None)
    try:
        status = getattr(resp, "status", None)
        if status == 429:
            return True
    except Exception:
        pass
    return False


def sanitize_api_error_text(exc: Exception) -> str:
    text = str(exc)
    text = re.sub(r"([?&]key=)[^&\\s>]+", r"\1<redacted>", text)
    return text[:500]


def log_external_source_failure(kind: str, *, domain: str = "", reason: str = "") -> None:
    dom = domain or "unknown"
    why = (reason or "failed")[:160]
    print(f"[source] {kind} failed ({dom}): {why}", flush=True)


def resolve_ytdlp_node_path() -> Optional[str]:
    """node 경로: YTDLP_NODE_PATH → Homebrew → /usr/local → PATH."""
    candidates: List[str] = []
    env_node = os.getenv("YTDLP_NODE_PATH", "").strip().strip('"').strip("'")
    if env_node:
        candidates.append(env_node)
    candidates.extend(["/opt/homebrew/bin/node", "/usr/local/bin/node"])
    which_node = shutil.which("node")
    if which_node:
        candidates.append(which_node)
    seen: set[str] = set()
    for raw in candidates:
        p = str(raw or "").strip()
        if not p or p in seen:
            continue
        seen.add(p)
        path = Path(p)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
    return None


def js_runtime_available() -> bool:
    if shutil.which("deno"):
        return True
    return resolve_ytdlp_node_path() is not None


def build_ytdlp_js_runtime_args() -> List[str]:
    js_env = os.getenv("YTDLP_JS_RUNTIME", "auto").strip()
    if js_env.lower() in {"none", "off", "false"}:
        return []
    if js_env.lower() not in {"auto", ""}:
        return ["--js-runtimes", js_env]
    if shutil.which("deno"):
        return ["--js-runtimes", "deno"]
    node_path = resolve_ytdlp_node_path()
    if node_path:
        return ["--js-runtimes", f"node:{node_path}"]
    return []


def build_ytdlp_remote_component_args() -> List[str]:
    rc = os.getenv("YTDLP_REMOTE_COMPONENTS", YTDLP_DEFAULT_REMOTE_COMPONENTS).strip()
    if rc.lower() in {"none", "off", "false", ""}:
        return []
    return ["--remote-components", rc]


def build_ytdlp_extraction_args(*, include_format: bool = True) -> List[str]:
    """yt-dlp search/download 공통 옵션(JS runtime, remote-components, format)."""
    args: List[str] = []
    js_args = build_ytdlp_js_runtime_args()
    if js_args:
        args.extend(js_args)
    args.extend(build_ytdlp_remote_component_args())
    if include_format:
        fmt = os.getenv("YTDLP_FORMAT", YTDLP_DEFAULT_FORMAT).strip() or YTDLP_DEFAULT_FORMAT
        args.extend(["-f", fmt])
    return args


def build_ytdlp_command(module_prefix: Sequence[str], *tail: str, include_format: bool = True) -> List[str]:
    """`python -m yt_dlp` prefix + 공통 extraction args + tail."""
    return list(module_prefix) + build_ytdlp_extraction_args(include_format=include_format) + list(tail)


def should_skip_ytdlp_youtube_extraction() -> bool:
    return _YTDLP_YOUTUBE_EXTRACTION_SKIP


def mark_ytdlp_youtube_extraction_skipped(*, night_test_only: bool = False) -> None:
    global _YTDLP_JS_MISSING_LOGGED, _YTDLP_YOUTUBE_EXTRACTION_SKIP
    if not _YTDLP_JS_MISSING_LOGGED:
        _YTDLP_JS_MISSING_LOGGED = True
        print("[yt-dlp] JS runtime missing; youtube extraction may be skipped", flush=True)
    if night_test_only or is_night_render_test():
        _YTDLP_YOUTUBE_EXTRACTION_SKIP = True


def ensure_ytdlp_youtube_extraction_gate() -> bool:
    """True면 YouTube extraction 진행 가능. False면 skip."""
    if _YTDLP_YOUTUBE_EXTRACTION_SKIP:
        return False
    if js_runtime_available():
        return True
    mark_ytdlp_youtube_extraction_skipped(night_test_only=is_night_render_test())
    return False


def log_whisper_missing_once() -> None:
    global _WHISPER_MISSING_LOGGED
    if _WHISPER_MISSING_LOGGED:
        return
    _WHISPER_MISSING_LOGGED = True
    print("⚠️ openai-whisper 미설치: pip install openai-whisper (ASR 경로만 해당)", flush=True)


def should_suppress_external_source_traceback(exc: BaseException, *, night_mode: bool) -> bool:
    if not night_mode:
        return False
    text = str(exc).lower()
    markers = (
        "429",
        "ratelimit",
        "quotaexceeded",
        "youtube data api",
        "yt-dlp",
        "ddgs",
        "duckduckgo",
        "requests.exceptions",
        "connection",
        "timeout",
        "pexels",
    )
    return any(m in text for m in markers)


def filter_safe_url(url: str) -> str:
    """차단 URL이면 빈 문자열."""
    blocked, _matched = is_blocked_source_url(url)
    if blocked:
        log_blocked_unsafe_domain(url, matched=_matched)
        return ""
    return str(url or "").strip()
