# -*- coding: utf-8 -*-
"""
야간 실제 영상 생성 테스트: collect → 필터 → B-roll 보강 → candidate snapshot 렌더 → ffprobe 검증 → 로그·Telegram 요약.

todayddm_cli.py --mode night-render-test 에서만 호출된다(circular import 회피용 lazy import).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from dotenv import load_dotenv

from common import clean_text, ffprobe_show_json, load_json, save_json, slugify
from todayddm_broll_precheck import format_precheck_human, run_broll_precheck_for_selection
from todayddm_broll_retag import run_broll_retag

FALLBACK_NOTICE = (
    "⚠️ 필터 통과 후보가 없어 렌더 테스트용 fallback 후보를 사용했습니다.\n"
    "이 영상은 업로드용 추천이 아니라 렌더 파이프라인 테스트용입니다."
)

NIGHT_RENDER_MIN_POOL_SIZE = 6
NIGHT_RENDER_EXPANDED_TARGET = 8

_PERSON_FOOTAGE_TOPIC_MARKERS: Tuple[str, ...] = (
    "영화제",
    "칸",
    "연예인",
    "배우",
    "가수",
    "아이돌",
    "인물",
    "경호원",
    "celebrity",
    "festival",
    "red carpet",
    "시상",
)


def _risk_ok(cand: Dict[str, Any], *, allow_medium: bool) -> bool:
    r = str(cand.get("risk_level") or "medium").strip().lower()
    if r == "low":
        return True
    if allow_medium and r == "medium":
        return True
    return False


def _score(cand: Dict[str, Any]) -> int:
    try:
        return int(cand.get("total_score", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _is_temp_export_path(p: Path) -> bool:
    s = str(p.resolve()).lower()
    name = p.name.lower()
    if any(x in s for x in ("/tmp/", "\\tmp\\", "/temp/", "\\temp\\")):
        return True
    if any(x in name for x in (".tmp", ".part", "_part", "temp_", "tmp_", ".temp")):
        return True
    return False


def validate_export_mp4(path: Path) -> Tuple[bool, Dict[str, Any]]:
    """ffprobe 기반 완성 mp4 검증. PASS/FAIL 및 상세 dict."""
    info: Dict[str, Any] = {"path": str(path)}
    if not path.exists():
        info["error"] = "파일 없음"
        return False, info
    if _is_temp_export_path(path):
        info["error"] = "tmp/part/temp 경로 제외 규칙 위반"
        return False, info
    try:
        size = path.stat().st_size
    except OSError as exc:
        info["error"] = f"stat 실패: {exc}"
        return False, info
    info["size_bytes"] = size
    if size < 3 * 1024 * 1024:
        info["error"] = f"파일 크기 3MB 미만 ({size} bytes)"
        return False, info
    try:
        meta = ffprobe_show_json(path)
    except Exception as exc:
        info["error"] = f"ffprobe 실패: {exc}"
        return False, info
    info["ffprobe_ok"] = True
    fmt = meta.get("format") or {}
    dur_s = 0.0
    try:
        dur_s = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        dur_s = 0.0
    info["duration"] = dur_s
    if dur_s < 10.0:
        info["error"] = f"길이 10초 미만 ({dur_s:.2f}s)"
        return False, info
    streams = list(meta.get("streams") or [])
    v_streams = [s for s in streams if str(s.get("codec_type", "")).lower() == "video"]
    a_streams = [s for s in streams if str(s.get("codec_type", "")).lower() == "audio"]
    info["video_streams"] = len(v_streams)
    info["audio_streams"] = len(a_streams)
    if not v_streams:
        info["error"] = "비디오 스트림 없음"
        return False, info
    if not a_streams:
        info["error"] = "오디오 스트림 없음"
        return False, info
    v0 = v_streams[0]
    w = int(float(v0.get("width") or 0))
    h = int(float(v0.get("height") or 0))
    info["width"] = w
    info["height"] = h
    vertical_ok = (w == 1080 and h == 1920) or (w > 0 and h > 0 and h > w * 1.1)
    if not vertical_ok:
        info["error"] = f"세로 해상도 조건 불충족 ({w}x{h}, 기대: 1080x1920 또는 height>width)"
        return False, info
    return True, info


def _send_telegram_text(text: str) -> Tuple[bool, str]:
    load_dotenv()
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (os.getenv("ALLOWED_CHAT_ID") or "").strip()
    if not token or not chat:
        return False, "TELEGRAM_BOT_TOKEN 또는 ALLOWED_CHAT_ID 없음"
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks: List[str] = []
    t = text or ""
    while t:
        chunks.append(t[:4000])
        t = t[4000:]
    if not chunks:
        chunks = ["(empty)"]
    for i, part in enumerate(chunks):
        body = json.dumps(
            {"chat_id": chat, "text": part, "disable_web_page_preview": True},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw or "{}")
            if not data.get("ok"):
                return False, str(data.get("description") or raw)[:500]
        except urllib.error.HTTPError as exc:
            return False, f"HTTP {exc.code}: {(exc.read() or b'').decode('utf-8', errors='replace')[:500]}"
        except Exception as exc:
            return False, str(exc)[:500]
    return True, f"ok parts={len(chunks)}"


def _send_telegram_video(video_path: str, caption: str = "", reply_markup: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """Telegram sendVideo로 mp4 파일을 직접 전송. 봇 프로세스 의존성 없음 (HTTP API + curl).
    caption은 Telegram 한도 1024자.
    width/height/duration을 ffprobe로 추출해 명시 — Telegram이 비율을 정확히 인식하도록.
    """
    load_dotenv()
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (os.getenv("ALLOWED_CHAT_ID") or "").strip()
    if not token or not chat:
        return False, "TELEGRAM_BOT_TOKEN 또는 ALLOWED_CHAT_ID 없음"
    p = Path(video_path or "")
    if not p.exists():
        return False, f"파일 없음: {video_path}"
    if p.stat().st_size > 50 * 1024 * 1024:
        return False, f"파일이 너무 큼(>50MB): {p.stat().st_size} bytes"

    # ffprobe로 영상 메타 추출 — Telegram이 정확한 비율(1080×1920 Shorts)로 표시하도록
    width, height, duration_sec = 0, 0, 0
    try:
        from common import ffprobe_video_size, ffprobe_duration
        w, h = ffprobe_video_size(p)
        if w and h:
            width, height = int(w), int(h)
        d = ffprobe_duration(p)
        if d:
            duration_sec = int(round(float(d)))
    except Exception:
        pass  # 메타 없어도 진행

    url = f"https://api.telegram.org/bot{token}/sendVideo"
    cmd = [
        "curl", "-sS", "-X", "POST",
        "-F", f"chat_id={chat}",
        "-F", f"video=@{p}",
        "-F", "supports_streaming=true",
    ]
    if width > 0:
        cmd += ["-F", f"width={width}"]
    if height > 0:
        cmd += ["-F", f"height={height}"]
    if duration_sec > 0:
        cmd += ["-F", f"duration={duration_sec}"]
    if caption:
        cmd += ["-F", f"caption={caption[:1024]}"]
    if reply_markup:
        cmd += ["-F", f"reply_markup={json.dumps(reply_markup, ensure_ascii=False)}"]
    cmd.append(url)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            return False, f"curl rc={proc.returncode}: {(proc.stderr or '')[:300]}"
        data = json.loads(proc.stdout or "{}")
        if not data.get("ok"):
            return False, str(data.get("description") or proc.stdout)[:500]
        return True, f"ok size={p.stat().st_size}"
    except subprocess.TimeoutExpired:
        return False, "sendVideo timeout (300s)"
    except Exception as exc:
        return False, str(exc)[:500]


NIGHT_SUMMARY_STATUSES = frozenset({
    "PASS",
    "FAIL",
    "NO_RENDERABLE_CANDIDATE",
    "SKIPPED_PREFLIGHT",
    "PD_BLOCKED",
    "SKIPPED_BUSY",
})


@dataclass
class NightRunState:
    collect_summary: str = ""
    selected: List[Tuple[int, Dict[str, Any]]] = field(default_factory=list)
    precheck_text: str = ""
    render_started: Optional[float] = None
    render_ended: Optional[float] = None
    mp4_path: Optional[str] = None
    verify: Dict[str, Any] = field(default_factory=dict)
    pass_flag: bool = False
    fail_stage: str = ""
    fail_error: str = ""
    worker_msg: str = ""
    suggestions: List[str] = field(default_factory=list)
    used_fallback: bool = False
    fallback_tier: str = ""
    quality_report: Dict[str, Any] = field(default_factory=dict)
    quality_report_path: str = ""
    voice_subtitles_path: str = ""
    prefilter_picked_count: int = 0
    pd_filtered_count: int = 0
    pd_fatal_count: int = 0
    pd_upload_blocked_count: int = 0
    candidates_before_pd: int = 0
    candidates_after_pd: int = 0
    youtube_quota_disabled: bool = False
    expanded_fallback_attempted: bool = False
    expanded_fallback_candidate_count: int = 0
    final_picked_title: str = ""
    selected_candidate_snapshot_path: str = ""
    summary_status: str = ""
    summary_path: str = ""


def _pick_candidates(
    candidates: List[Dict[str, Any]],
    *,
    should_skip_for_preflight: Any,
    max_count: int,
    min_score: int,
    allow_medium: bool,
) -> List[Tuple[int, Dict[str, Any]]]:
    ranked: List[Tuple[int, Dict[str, Any], int]] = []
    for i, cand in enumerate(candidates):
        if not isinstance(cand, dict):
            continue
        idx = i + 1
        skip, _reason, _pf = should_skip_for_preflight(cand, force=False)
        if skip:
            continue
        if not _risk_ok(cand, allow_medium=allow_medium):
            continue
        sc = _score(cand)
        if sc < min_score:
            continue
        ranked.append((idx, cand, sc))
    ranked.sort(key=lambda x: -x[2])
    out: List[Tuple[int, Dict[str, Any]]] = []
    for idx, cand, _sc in ranked[: max(1, min(max_count, 10))]:
        out.append((idx, cand))
    return out


def _youtube_quota_disabled() -> bool:
    try:
        from source_safety import should_skip_youtube_api_call

        return bool(should_skip_youtube_api_call())
    except Exception:
        return False


def _candidate_topic_key(cand: Dict[str, Any]) -> str:
    topic = clean_text(str(cand.get("topic") or cand.get("title") or ""))
    return slugify(topic.lower(), 60) if topic else ""


def _merge_candidates_by_topic(
    primary: List[Dict[str, Any]],
    extra: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    seen: set[str] = set()
    out: List[Dict[str, Any]] = []
    for cand in list(primary) + list(extra):
        if not isinstance(cand, dict):
            continue
        key = _candidate_topic_key(cand)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(cand)
    return out


def _topic_suggests_exact_person_footage(cand: Dict[str, Any]) -> bool:
    if bool(cand.get("needs_exact_person_footage")):
        return True
    blob = " ".join(
        str(cand.get(k) or "")
        for k in ("topic", "title", "why_hot", "content_type", "hook", "viewer_click_reason")
    ).lower()
    return any(m in blob for m in _PERSON_FOOTAGE_TOPIC_MARKERS)


def _night_candidate_rank(
    cand: Dict[str, Any],
    cli: Any,
    *,
    youtube_quota_disabled: bool,
) -> Tuple[int, int, int, int, int]:
    pf = _preflight_for_cand(cand, cli)
    person_penalty = 0
    if youtube_quota_disabled:
        if _topic_suggests_exact_person_footage(cand):
            person_penalty += 300
        yt_c = int(pf.get("youtube_candidates_count") or 0)
        if _topic_suggests_exact_person_footage(cand) and yt_c < 1:
            person_penalty += 500
    stock_penalty = 0 if cand.get("stock_friendly", True) is not False else 40
    local_assets = (
        int(pf.get("local_broll_count") or 0)
        + int(pf.get("pexels_video_count") or 0)
        + int(pf.get("pexels_photo_count") or 0)
        + int(pf.get("web_image_count") or 0)
    )
    return (
        person_penalty,
        stock_penalty,
        -local_assets,
        -int(pf.get("asset_ready_score") or 0),
        -_score(cand),
    )


def _collect_night_candidates(
    cli: Any,
    *,
    keyword: Any,
    use_refresh: bool,
    log_fn: Callable[[str], None],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], bool]:
    payload = cli.collect_candidates(keyword=keyword, refresh=use_refresh)
    cands = list(payload.get("candidates") or [])
    refresh_attempted = bool(use_refresh)
    if len(cands) < NIGHT_RENDER_MIN_POOL_SIZE and not use_refresh:
        log_fn(
            f"[1-expand] candidates={len(cands)} < {NIGHT_RENDER_MIN_POOL_SIZE}; "
            "refresh collect once"
        )
        payload2 = cli.collect_candidates(keyword=keyword, refresh=True)
        cands = _merge_candidates_by_topic(cands, list(payload2.get("candidates") or []))
        payload = payload2
        refresh_attempted = True
        log_fn(f"[1-expand] after refresh merge candidates={len(cands)}")
    return payload, cands, refresh_attempted


def _build_expanded_night_pool(
    cli: Any,
    *,
    keyword: Any,
    force_refresh: bool,
    log_fn: Callable[[str], None],
) -> List[Dict[str, Any]]:
    """PD 필터 후 0건일 때 topic_pack 기반 완화 풀(viral filter 생략, score>=45)."""
    try:
        from monetization import attach_monetization_to_topic
        from todayddm_topic_cluster import cluster_and_dedupe_candidates
        from todayddm_trend_factory import (
            collect_today_trends,
            enrich_topic_candidates_youtube_metrics,
            normalize_topic_candidate,
            recommend_hot_topics,
        )
    except Exception as exc:
        log_fn(f"[3-expand] expanded pool import 실패: {exc}")
        return []

    try:
        trend = collect_today_trends(keyword, force_refresh=force_refresh)
        topic_pack = recommend_hot_topics(trend)
        raw = [
            normalize_topic_candidate(x)
            for x in (topic_pack.get("topic_candidates") or [])
            if isinstance(x, dict)
        ]
        if not raw:
            return []
        raw = enrich_topic_candidates_youtube_metrics(raw)
        raw = [attach_monetization_to_topic(c) for c in raw]
        relaxed = [c for c in raw if _score(c) >= 45]
        if not relaxed:
            relaxed = list(raw)
        yq = _youtube_quota_disabled()
        relaxed.sort(key=lambda c: _night_candidate_rank(c, cli, youtube_quota_disabled=yq))
        pool = relaxed[: max(NIGHT_RENDER_EXPANDED_TARGET * 3, 24)]
        trimmed, stats = cluster_and_dedupe_candidates(
            pool,
            target_count=max(NIGHT_RENDER_EXPANDED_TARGET, NIGHT_RENDER_MIN_POOL_SIZE),
        )
        log_fn(
            f"[3-expand] expanded pool: raw={len(raw)} relaxed={len(relaxed)} "
            f"trimmed={len(trimmed)} cluster={stats}"
        )
        return list(trimmed)
    except Exception as exc:
        log_fn(f"[3-expand] expanded pool build 실패: {exc}")
        return []


def _pick_relaxed_for_night(
    candidates: List[Dict[str, Any]],
    *,
    should_skip_for_preflight: Any,
    max_count: int,
    min_score: int,
    allow_medium: bool,
    cli: Any,
    youtube_quota_disabled: bool,
) -> List[Tuple[int, Dict[str, Any]]]:
    effective_min = max(40, int(min_score) - 15)
    ranked: List[Tuple[int, Dict[str, Any], Tuple[int, ...]]] = []
    for i, cand in enumerate(candidates):
        if not isinstance(cand, dict):
            continue
        idx = i + 1
        skip, _reason, pf = should_skip_for_preflight(cand, force=False)
        if skip and not bool(pf.get("can_make", True)):
            continue
        if not _risk_ok(cand, allow_medium=allow_medium):
            continue
        if _score(cand) < effective_min:
            continue
        ranked.append(
            (
                idx,
                cand,
                _night_candidate_rank(cand, cli, youtube_quota_disabled=youtube_quota_disabled),
            )
        )
    ranked.sort(key=lambda x: x[2])
    limit = max(1, min(max(max_count, NIGHT_RENDER_MIN_POOL_SIZE), len(candidates), 10))
    return [(idx, cand) for idx, cand, _ in ranked[:limit]]


def _apply_pd_filter(
    rows: List[Tuple[int, Dict[str, Any]]],
    cli: Any,
    *,
    force_pd_review: bool,
    log_fn: Callable[[str], None],
    stats: Optional[Dict[str, int]] = None,
) -> List[Tuple[int, Dict[str, Any]]]:
    return filter_candidates_by_pd(
        rows,
        cli,
        force_pd_review=force_pd_review,
        log_fn=log_fn,
        stats=stats,
    )


def _log_pd_selection_summary(
    log_fn: Callable[[str], None],
    *,
    youtube_quota_disabled: bool,
    candidates_before_pd: int,
    candidates_after_pd: int,
    pd_stats: Dict[str, int],
    expanded_fallback_attempted: bool,
    expanded_fallback_candidate_count: int,
    final_picked_title: str = "",
) -> None:
    log_fn(
        "[pd-summary] "
        f"youtube_quota_disabled={youtube_quota_disabled} "
        f"candidates_before_pd={candidates_before_pd} "
        f"candidates_after_pd={candidates_after_pd} "
        f"pd_filter_removed_count={int(pd_stats.get('filtered_count', 0))} "
        f"pd_fatal={int(pd_stats.get('pd_fatal', 0))} "
        f"pd_real_person_warning={int(pd_stats.get('pd_real_person_warning', 0))} "
        f"upload_blocked={int(pd_stats.get('upload_blocked', 0))} "
        f"expanded_fallback_attempted={expanded_fallback_attempted} "
        f"expanded_fallback_candidate_count={expanded_fallback_candidate_count}"
    )
    if final_picked_title:
        log_fn(f"[pd-summary] final_picked_candidate_title={final_picked_title[:200]}")


def _preflight_for_cand(cand: Dict[str, Any], cli: Any) -> Dict[str, Any]:
    pf = cand.get("asset_preflight")
    if isinstance(pf, dict) and pf:
        return pf
    return cli.get_preflight_for_topic(cand)


def _best_source_score(cand: Dict[str, Any]) -> int:
    v = cand.get("source_score")
    if v is not None:
        try:
            return int(v)
        except (TypeError, ValueError):
            pass
    best = 0
    for s in cand.get("sources") or []:
        if not isinstance(s, dict):
            continue
        try:
            best = max(best, int(s.get("source_score", 0) or 0))
        except (TypeError, ValueError):
            continue
    return best


def _asset_count_summary(pf: Dict[str, Any]) -> str:
    return (
        f"deep={bool(pf.get('deep_checked'))} "
        f"yt={int(pf.get('youtube_candidates_count') or 0)} "
        f"pexels_v={int(pf.get('pexels_video_count') or 0)} "
        f"pexels_p={int(pf.get('pexels_photo_count') or 0)} "
        f"local={int(pf.get('local_broll_count') or 0)} "
        f"web={int(pf.get('web_image_count') or 0)} "
        f"score={int(pf.get('asset_ready_score') or 0)} "
        f"can_make={bool(pf.get('can_make', True))}"
    )


def _pd_preview_review(cand: Dict[str, Any], cli: Any) -> Dict[str, Any]:
    """렌더 전 PD 검수와 동일한 휴리스틱으로 후보 단계 미리보기."""
    from pd_reviewer import critique_video_plan

    full = dict(cand)
    if not full.get("asset_preflight"):
        full["asset_preflight"] = cli.get_preflight_for_topic(cand)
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
    return critique_video_plan(
        full,
        script_stub,
        ctr_stub,
        full.get("asset_preflight") or {},
        monetization=mon,
        success_prediction=sp,
    )


def _pd_exclude_reason(review: Dict[str, Any]) -> Optional[str]:
    """
    렌더 차단 예상 사유.
    - pd_fatal: fatal_issues 존재
    - upload_blocked: PD 점수/통과제작 등으로 제작 차단(치명 이슈 제외)
    """
    from pd_reviewer import pd_review_should_block

    fatal = review.get("fatal_issues")
    if isinstance(fatal, list) and fatal:
        return "pd_fatal"
    if pd_review_should_block(review, force_pd_review=False):
        return "upload_blocked"
    return None


NO_VIDEO_EXPECTED_FAIL_STAGES = frozenset({
    "NO_RENDERABLE_CANDIDATE",
    "SKIPPED_PREFLIGHT",
    "SKIPPED_PD_REVIEW",
    "RENDER_FAILED_NO_VIDEO",
    "SELECTION_OUT_OF_RANGE",
})


def filter_candidates_by_pd(
    rows: List[Tuple[int, Dict[str, Any]]],
    cli: Any,
    *,
    force_pd_review: bool,
    log_fn: Callable[[str], None],
    preview_review_fn: Optional[Callable[[Dict[str, Any], Any], Dict[str, Any]]] = None,
    stats: Optional[Dict[str, int]] = None,
) -> List[Tuple[int, Dict[str, Any]]]:
    if stats is not None:
        stats.clear()
        stats.update({
            "input_count": len(rows),
            "pd_fatal": 0,
            "upload_blocked": 0,
            "pd_real_person_warning": 0,
            "kept": 0,
            "filtered_count": 0,
        })
    if force_pd_review:
        log_fn("[3-pd] --force-pd-review: PD fatal/upload_blocked 필터 생략(검증용)")
        if stats is not None:
            stats["kept"] = len(rows)
        return rows
    if not rows:
        return rows

    review_fn = preview_review_fn or _pd_preview_review
    log_fn(f"[3-pd] PD fatal/upload_blocked 필터 적용: 후보 {len(rows)}건")
    kept: List[Tuple[int, Dict[str, Any]]] = []
    try:
        from pd_reviewer import stamp_visual_substitution_meta
    except Exception:
        stamp_visual_substitution_meta = None  # type: ignore
    for idx, cand in rows:
        review = review_fn(cand, cli)
        reason = _pd_exclude_reason(review)
        topic = str(cand.get("topic") or cand.get("title") or "")[:80]
        if review.get("pd_warning_real_person_aroll_missing"):
            if stats is not None:
                stats["pd_real_person_warning"] = int(stats.get("pd_real_person_warning", 0)) + 1
            log_fn(
                f"[pd-warning] real-person A-roll missing; continue with news_generic_replacement visuals: "
                f"#{idx} {topic}"
            )
            if stamp_visual_substitution_meta is not None:
                stamp_visual_substitution_meta(cand, review)
            cand["night_pd_preview"] = review
            kept.append((idx, cand))
            continue
        if reason == "pd_fatal":
            if stats is not None:
                stats["pd_fatal"] = int(stats.get("pd_fatal", 0)) + 1
            fatal = review.get("fatal_issues") or []
            log_fn(f"  skipped pd_fatal: #{idx} {topic} | {fatal[0] if fatal else 'fatal'}")
            continue
        if reason == "upload_blocked":
            if stats is not None:
                stats["upload_blocked"] = int(stats.get("upload_blocked", 0)) + 1
            log_fn(
                f"  skipped upload_blocked: #{idx} {topic} | "
                f"pd_score={review.get('pd_score')} decision={review.get('final_decision')} "
                f"pass_to_make={review.get('pass_to_make')}"
            )
            continue
        cand["night_pd_preview"] = review
        kept.append((idx, cand))
    if stats is not None:
        stats["kept"] = len(kept)
        stats["filtered_count"] = max(0, len(rows) - len(kept))
    if not kept:
        log_fn("no renderable candidate after pd filter")
    else:
        log_fn(f"[3-pd] PD 필터 통과: {len(kept)}건")
    return kept


def pd_exclude_reason(review: Dict[str, Any]) -> Optional[str]:
    return _pd_exclude_reason(review)


def classify_no_video_last_result(last_result_row: Dict[str, Any]) -> Tuple[str, str, List[str]]:
    """video_path 없을 때 fail_stage / fail_error / suggestions."""
    status = str(last_result_row.get("status") or "").lower()
    skip_reason = str(last_result_row.get("skip_reason") or last_result_row.get("error") or "").strip()
    if status == "skipped_preflight" or "can_make=false" in skip_reason:
        return (
            "SKIPPED_PREFLIGHT",
            "렌더 가능한 후보 없음 또는 preflight 차단",
            [
                "broll-precheck 결과의 부족 키워드 보강",
                "collect --refresh 후 can_make=true 후보 재선택",
                "preflight는 우회하지 말고 후보/리소스를 보강",
            ],
        )
    if status == "skipped_pd_review":
        return (
            "SKIPPED_PD_REVIEW",
            f"PD 검수 차단으로 렌더 미실행 ({skip_reason or status})",
            [
                "렌더 파이프 검증만 필요하면 --force-pd-review 를 명시적으로 사용",
                "운영 렌더는 PD fatal 이슈가 없는 후보를 선택",
                "실인물 영상/YouTube 소스 후보 보강",
            ],
        )
    if status in {"failed", "error"} or skip_reason:
        return (
            "RENDER_FAILED_NO_VIDEO",
            f"렌더 실패: video_path 없음 ({skip_reason or status})",
            [
                "logs/job_worker 및 night-render-test 로그 확인",
                "MoviePy/ffmpeg 오류 메시지 확인",
                "해당 후보 B-roll/asset 상태 재점검",
            ],
        )
    return (
        "NO_RENDERABLE_CANDIDATE",
        "렌더 가능한 후보 없음 또는 preflight 차단",
        [
            "collect --refresh 후 재시도",
            "min_score 낮추기 또는 --allow-medium-risk true",
            "부족 B-roll 보강 후 재시도",
        ],
    )


def should_suppress_failure_traceback(fail_stage: str) -> bool:
    return str(fail_stage or "") in NO_VIDEO_EXPECTED_FAIL_STAGES


def assess_mp4_probe_contract(probe_info: Dict[str, Any]) -> Tuple[bool, str]:
    """validate_export_mp4 성공 dict 기준 shorts mp4 계약."""
    if int(probe_info.get("video_streams") or 0) != 1:
        return False, f"video_streams={probe_info.get('video_streams')}"
    if int(probe_info.get("audio_streams") or 0) != 1:
        return False, f"audio_streams={probe_info.get('audio_streams')}"
    w = int(probe_info.get("width") or 0)
    h = int(probe_info.get("height") or 0)
    if w != 1080 or h != 1920:
        return False, f"resolution={w}x{h}"
    if not probe_info.get("ffprobe_ok"):
        return False, str(probe_info.get("error") or "ffprobe_ok=false")
    return True, ""


_filter_candidates_by_pd = filter_candidates_by_pd


def _resolve_voice_subtitles_path(
    video_path: str,
    base: Path,
    last_row: Optional[Dict[str, Any]] = None,
) -> str:
    if isinstance(last_row, dict):
        for key in ("voice_subtitles_path", "subtitles_path"):
            raw = str(last_row.get(key) or "").strip()
            if raw:
                return raw
    vp = Path(video_path or "")
    if not vp.name:
        return ""
    stem = vp.stem
    stamp = stem.replace("todayddm_layered_", "", 1) if stem.startswith("todayddm_layered_") else stem
    res_name = Path(os.getenv("RESOURCE_DIR", "todayddm_resources").strip() or "todayddm_resources")
    candidates = [
        base / res_name / f"voice_subtitles_{stamp}.json",
        base / "todayddm_resources" / f"voice_subtitles_{stamp}.json",
        vp.parent / f"voice_subtitles_{stamp}.json",
    ]
    for p in candidates:
        if p.is_file():
            return str(p.resolve())
    return ""


def resolve_night_summary_status(
    state: NightRunState,
    *,
    dry_run: bool = False,
) -> str:
    if state.pass_flag:
        return "PASS"
    stage = str(state.fail_stage or "").strip()
    if stage == "SKIPPED_PREFLIGHT":
        return "SKIPPED_PREFLIGHT"
    if stage == "SKIPPED_PD_REVIEW":
        return "PD_BLOCKED"
    if stage == "NO_RENDERABLE_CANDIDATE":
        if state.prefilter_picked_count > 0 and state.pd_filtered_count >= state.prefilter_picked_count:
            return "PD_BLOCKED"
        if state.pd_fatal_count > 0 or state.pd_upload_blocked_count > 0:
            if state.prefilter_picked_count == 0:
                return "NO_RENDERABLE_CANDIDATE"
            return "PD_BLOCKED"
        return "NO_RENDERABLE_CANDIDATE"
    if dry_run and not stage:
        return "FAIL"
    return "FAIL"


def build_night_run_summary(
    state: NightRunState,
    *,
    stamp: str,
    log_path: Path,
    cron_log_path: str = "",
    elapsed_sec: float = 0.0,
    dry_run: bool = False,
    lock_info: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    status = state.summary_status or resolve_night_summary_status(state, dry_run=dry_run)
    qr = state.quality_report if isinstance(state.quality_report, dict) else {}
    warnings = list(qr.get("warnings") or []) if isinstance(qr.get("warnings"), list) else []
    status_reasons = list(qr.get("status_reasons") or []) if isinstance(qr.get("status_reasons"), list) else []
    duration = float(state.verify.get("duration") or qr.get("audio_duration_sec") or 0.0)
    return {
        "stamp": stamp,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "dry_run": dry_run,
        "video_path": state.mp4_path or "",
        "quality_report_path": state.quality_report_path or "",
        "voice_subtitles_path": state.voice_subtitles_path or "",
        "duration": duration,
        "fail_stage": state.fail_stage or "",
        "fail_error": state.fail_error or "",
        "pd_filtered_count": int(state.pd_filtered_count),
        "pd_fatal_count": int(state.pd_fatal_count),
        "pd_upload_blocked_count": int(state.pd_upload_blocked_count),
        "prefilter_picked_count": int(state.prefilter_picked_count),
        "candidates_before_pd": int(state.candidates_before_pd),
        "candidates_after_pd": int(state.candidates_after_pd),
        "youtube_quota_disabled": bool(state.youtube_quota_disabled),
        "expanded_fallback_attempted": bool(state.expanded_fallback_attempted),
        "expanded_fallback_candidate_count": int(state.expanded_fallback_candidate_count),
        "final_picked_title": state.final_picked_title or "",
        "selected_candidate_snapshot_path": state.selected_candidate_snapshot_path or "",
        "warnings": warnings,
        "status_reasons": status_reasons,
        "overall_status": str(qr.get("overall_status") or ""),
        "quality_grade": str(qr.get("quality_grade") or ""),
        "visual_audio_duration_gap_sec": qr.get("visual_audio_duration_gap_sec"),
        "used_fallback": bool(state.used_fallback),
        "fallback_tier": state.fallback_tier or "",
        "collect_summary": state.collect_summary or "",
        "worker_msg": state.worker_msg or "",
        "suggestions": list(state.suggestions or []),
        "elapsed_sec": round(float(elapsed_sec), 3),
        "log_path": str(log_path),
        "cron_log_path": cron_log_path or "",
        "lock": lock_info or {},
    }


def write_night_render_summary_json(logs_dir: Path, summary: Dict[str, Any]) -> Path:
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = str(summary.get("stamp") or datetime.now().strftime("%Y%m%d_%H%M%S"))
    out = logs_dir / f"night_render_test_summary_{stamp}.json"
    save_json(out, summary)
    return out


def write_skipped_busy_summary(
    logs_dir: Path,
    *,
    stamp: str,
    cron_log_path: str = "",
    lock_dir: str = "",
    lock_pid: str = "",
) -> Path:
    summary = {
        "stamp": stamp,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "status": "SKIPPED_BUSY",
        "dry_run": False,
        "video_path": "",
        "quality_report_path": "",
        "voice_subtitles_path": "",
        "duration": 0.0,
        "fail_stage": "SKIPPED_BUSY",
        "fail_error": "another night-render-test run is already in progress",
        "pd_filtered_count": 0,
        "pd_fatal_count": 0,
        "pd_upload_blocked_count": 0,
        "prefilter_picked_count": 0,
        "warnings": [],
        "status_reasons": [],
        "overall_status": "",
        "quality_grade": "",
        "visual_audio_duration_gap_sec": None,
        "used_fallback": False,
        "fallback_tier": "",
        "collect_summary": "",
        "worker_msg": "",
        "suggestions": ["기존 실행이 끝난 뒤 재시도", "stale lock이면 lockdir 정리 후 재실행"],
        "elapsed_sec": 0.0,
        "log_path": "",
        "cron_log_path": cron_log_path or "",
        "lock": {"lock_dir": lock_dir, "pid": lock_pid},
    }
    return write_night_render_summary_json(logs_dir, summary)


def night_run_exit_code(status: str) -> int:
    s = str(status or "").upper()
    if s == "PASS":
        return 0
    if s == "SKIPPED_BUSY":
        return 2
    return 1


def format_night_telegram_message(
    state: NightRunState,
    *,
    summary: Dict[str, Any],
    dry_run: bool,
    elapsed_sec: float,
) -> str:
    status = str(summary.get("status") or resolve_night_summary_status(state, dry_run=dry_run))
    lines: List[str] = ["🌙 야간 렌더 테스트"]
    lines.append(f"상태: {status}")
    lines.append("")

    if status == "SKIPPED_BUSY":
        lines.append("⏭️ 중복 실행으로 이번 회차는 건너뜀")
        lock = summary.get("lock") if isinstance(summary.get("lock"), dict) else {}
        if lock.get("lock_dir"):
            lines.append(f"🔒 lock: {lock.get('lock_dir')}")
        if lock.get("pid"):
            lines.append(f"pid: {lock.get('pid')}")
        return "\n".join(lines)

    if status == "PASS":
        if dry_run:
            lines.append("✅ 드라이런(렌더 생략)")
        else:
            lines.append("✅ PASS")
        if state.mp4_path:
            lines.append(f"🎬 {state.mp4_path}")
        dur = float(summary.get("duration") or 0.0)
        if dur > 0:
            lines.append(f"📏 {dur:.1f}초")
        overall = str(summary.get("overall_status") or state.quality_report.get("overall_status") or "")
        grade = str(summary.get("quality_grade") or state.quality_report.get("quality_grade") or "")
        if overall:
            lines.append(f"🏁 quality: {overall} (grade {grade or '-'})")
        gap = summary.get("visual_audio_duration_gap_sec")
        if gap is not None:
            lines.append(f"🎚️ visual_audio_gap: {gap}")
        if state.used_fallback:
            lines.append("")
            lines.append(FALLBACK_NOTICE)
    elif status in {"NO_RENDERABLE_CANDIDATE", "PD_BLOCKED", "SKIPPED_PREFLIGHT"}:
        if status == "PD_BLOCKED":
            lines.append("🚫 렌더 가능 후보 없음 — PD 차단")
            lines.append(
                f"PD 제외: {summary.get('pd_filtered_count', 0)}건 "
                f"(fatal={summary.get('pd_fatal_count', 0)}, blocked={summary.get('pd_upload_blocked_count', 0)})"
            )
        elif status == "SKIPPED_PREFLIGHT":
            lines.append("🚫 렌더 가능 후보 없음 — Preflight 차단")
            lines.append("can_make=false 또는 preflight 미통과 후보만 남았을 수 있음")
        else:
            lines.append("🚫 렌더 가능 후보 없음")
            if int(summary.get("pd_filtered_count") or 0) > 0:
                lines.append(f"PD 제외: {summary.get('pd_filtered_count')}건")
        lines.append(f"단계: {state.fail_stage or status}")
        if state.fail_error:
            lines.append(f"원인: {state.fail_error[:800]}")
    else:
        lines.append("❌ FAIL")
        lines.append(f"단계: {state.fail_stage or 'unknown'}")
        if state.fail_error:
            lines.append(f"원인: {state.fail_error[:800]}")
        if state.worker_msg:
            lines.append(f"worker: {state.worker_msg[:400]}")

    lines.append("")
    lines.append(f"⏱️ 총 {int(elapsed_sec // 60)}분 {int(elapsed_sec % 60)}초")
    if summary.get("cron_log_path"):
        lines.append(f"📋 cron log: {summary.get('cron_log_path')}")
    if summary.get("log_path"):
        lines.append(f"📋 run log: {summary.get('log_path')}")
    sp = str(summary.get("summary_path") or state.summary_path or "")
    if sp:
        lines.append(f"📄 summary: {sp}")
    return "\n".join(lines)


def _pick_fallback_one(
    candidates: List[Dict[str, Any]],
    cli: Any,
    *,
    log_fn: Callable[[str], None],
    force_pd_review: bool = False,
    deep_limit: int = 8,
) -> Optional[Tuple[int, Dict[str, Any], str]]:
    """
    night-render-test 전용: 엄격 필터로 0건일 때 파이프 검증용 1건.
    1) fallback 전 deep preflight/source check 재시도
    2) deep can_make=True 후보 중 total_score 최고(동점 시 source_score)
    3) can_make=False 후보는 마지막 수단
    """
    rows: List[Tuple[int, Dict[str, Any]]] = []
    for i, c in enumerate(candidates):
        if isinstance(c, dict):
            rows.append((i + 1, c))
    if not rows:
        return None

    if _youtube_quota_disabled():
        rows.sort(key=lambda ic: _night_candidate_rank(ic[1], cli, youtube_quota_disabled=True))

    rows = _filter_candidates_by_pd(rows, cli, force_pd_review=force_pd_review, log_fn=log_fn)
    if not rows:
        return None

    rows.sort(
        key=lambda ic: (
            not bool(_preflight_for_cand(ic[1], cli).get("can_make", True)),
            -_score(ic[1]),
            -_best_source_score(ic[1]),
            ic[0],
        )
    )

    try:
        from asset_preflight import preflight_topic_assets
    except Exception as exc:
        preflight_topic_assets = None  # type: ignore[assignment]
        log_fn(f"[3a] deep preflight import 실패, cached preflight 사용: {exc}")

    checked = 0
    for idx, cand in rows[: max(1, int(deep_limit))]:
        cached_pf = _preflight_for_cand(cand, cli)
        log_fn(f"[3a] fallback deep preflight 후보 #{idx} cached {_asset_count_summary(cached_pf)}")
        if preflight_topic_assets is None:
            continue
        try:
            deep_pf = preflight_topic_assets(cand, deep=True)
            cand["asset_preflight"] = deep_pf
            checked += 1
            log_fn(f"[3a] fallback deep preflight 후보 #{idx} result {_asset_count_summary(deep_pf)}")
        except Exception as exc:
            log_fn(f"[3a] fallback deep preflight 실패 #{idx}: {exc}")

    if checked:
        log_fn(f"[3a] fallback 전 deep preflight/source check 완료: {checked}건")

    can_make_rows = [
        (idx, c)
        for idx, c in rows
        if bool(_preflight_for_cand(c, cli).get("can_make", True))
    ]
    if can_make_rows:
        can_make_rows.sort(key=lambda ic: (-_score(ic[1]), -_best_source_score(ic[1]), ic[0]))
        idx, c = can_make_rows[0]
        return (idx, c, "deep_can_make_true" if checked else "cached_can_make_true")

    rows.sort(key=lambda ic: (-_best_source_score(ic[1]), -_score(ic[1]), -ic[0]))
    idx, c = rows[0]
    pf = _preflight_for_cand(c, cli)
    log_fn(
        f"⚠️ [3a] can_make=true fallback 후보 없음. 마지막 수단으로 can_make=false 후보 선택: "
        f"#{idx} {_asset_count_summary(pf)}"
    )
    return (idx, c, "last_resort_can_make_false")


def _video_path_from_last_result(last_result_path: Path) -> Optional[Path]:
    data = load_json(last_result_path) or {}
    results = data.get("results") or []
    if not isinstance(results, list):
        return None
    for row in reversed(results):
        if not isinstance(row, dict):
            continue
        vp = row.get("video_path")
        if not vp:
            continue
        if row.get("ok") is True:
            return Path(str(vp))
        if str(row.get("status", "")).lower() == "success":
            return Path(str(vp))
    return None


def _last_result_row(last_result_path: Path) -> Dict[str, Any]:
    data = load_json(last_result_path) or {}
    results = data.get("results") or []
    if not isinstance(results, list):
        return {}
    for row in reversed(results):
        if not isinstance(row, dict):
            continue
        return row
    return {}


def run_night_render_test(args: Any, *, log_fn: Callable[[str], None]) -> None:
    """
    args: Namespace with max_count, min_score, allow_medium_risk (str true/false),
    dry_run, send_telegram (str true/false), refresh (bool, collect와 동일),
    strict_filter (str true/false, 기본 false → 후보 없을 때 fallback 1건)
    """
    start_ts = time.time()
    load_dotenv()

    import todayddm_cli as cli

    base = Path(cli.BASE_DIR).resolve()
    logs_dir = base / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = (os.getenv("TODAYDDM_NIGHT_RENDER_STAMP") or "").strip() or datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )
    cron_log_path = (os.getenv("TODAYDDM_NIGHT_RENDER_CRON_LOG") or "").strip()
    log_path = logs_dir / f"night_render_test_{stamp}.log"
    log_path.write_text("", encoding="utf-8")

    max_count = max(1, min(int(getattr(args, "max_count", 1) or 1), 10))
    min_score = int(getattr(args, "min_score", 60) or 60)
    allow_medium = str(getattr(args, "allow_medium_risk", "false") or "false").lower() == "true"
    dry_run = bool(getattr(args, "dry_run", False))
    send_tg = str(getattr(args, "send_telegram", "true") or "true").lower() == "true"
    use_refresh = bool(getattr(args, "refresh", False))
    strict_filter = str(getattr(args, "strict_filter", "false") or "false").lower() == "true"
    force_pd_review = bool(getattr(args, "force_pd_review", False))

    state = NightRunState()

    def tee(msg: str = "") -> None:
        line = msg if msg is not None else ""
        # 콘솔은 log_fn 한 경로만 (기본 todayddm_cli.log = print). 이중 print 금지.
        try:
            log_fn(line)
        except Exception:
            print(line, flush=True)
        try:
            with log_path.open("a", encoding="utf-8") as fp:
                fp.write(line + "\n")
        except Exception:
            pass

    cleanup_scene_detect_max = False
    try:
        if not (os.getenv("SCENE_DETECT_MAX_SOURCE_VIDEOS") or "").strip():
            os.environ["SCENE_DETECT_MAX_SOURCE_VIDEOS"] = str(max(8, min(40, max_count * 12)))
            cleanup_scene_detect_max = True
        os.environ["TODAYDDM_NIGHT_RENDER_TEST"] = "1"
    except Exception:
        pass

    try:
        from pipeline_progress import reset_pipeline_clock

        reset_pipeline_clock(silent=True)
    except Exception:
        pass
    tee("[pipeline] clock_reset elapsed=0.0s (night-render-test session)")
    tee(f"=== night-render-test 시작 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ===")
    tee(
        f"옵션: max_count={max_count} min_score={min_score} allow_medium_risk={allow_medium} "
        f"refresh={use_refresh} strict_filter={strict_filter} dry_run={dry_run} "
        f"force_pd_review={force_pd_review} send_telegram={send_tg}"
    )

    try:
        state.youtube_quota_disabled = _youtube_quota_disabled()
        tee(f"[night] youtube_quota_disabled={state.youtube_quota_disabled}")

        tee(f"[1] 후보 수집: refresh={use_refresh}")
        payload, cands, _refresh_attempted = _collect_night_candidates(
            cli,
            keyword=getattr(args, "keyword", None),
            use_refresh=use_refresh,
            log_fn=tee,
        )
        state.collect_summary = f"후보 {len(cands)}건 (keyword={getattr(args, 'keyword', None)!r})"
        tee(state.collect_summary)
        cs = payload.get("cluster_stats") or {}
        if isinstance(cs, dict) and cs.get("before") is not None:
            tee(
                f"[2] 중복 후보 제거: 입력 {cs.get('before')}건 → 병합 {cs.get('merged', 0)}건 "
                f"→ 클러스터 {cs.get('clusters', 0)}개 → 최종 {len(cands)}건"
            )
        else:
            tee("[2] 중복 후보 제거: cluster_stats 없음 또는 빈 수집")

        tee(
            "[3] 기본 필터: 제작가능(preflight 통과) + total_score>=min_score + risk "
            f"(allow_medium={allow_medium})"
        )
        should_skip = cli.should_skip_for_preflight
        picked = _pick_candidates(
            cands,
            should_skip_for_preflight=should_skip,
            max_count=max_count,
            min_score=min_score,
            allow_medium=allow_medium,
        )
        state.prefilter_picked_count = len(picked)
        pd_stats: Dict[str, int] = {}
        state.candidates_before_pd = len(picked)
        picked = _apply_pd_filter(
            picked,
            cli,
            force_pd_review=force_pd_review,
            log_fn=tee,
            stats=pd_stats,
        )
        state.candidates_after_pd = len(picked)
        state.pd_filtered_count = int(pd_stats.get("filtered_count", 0))
        state.pd_fatal_count = int(pd_stats.get("pd_fatal", 0))
        state.pd_upload_blocked_count = int(pd_stats.get("upload_blocked", 0))

        if not picked and not strict_filter:
            state.expanded_fallback_attempted = True
            tee("[3-expand] PD filter empty → expanded fallback retry once")
            expanded = _build_expanded_night_pool(
                cli,
                keyword=getattr(args, "keyword", None),
                force_refresh=not _refresh_attempted,
                log_fn=tee,
            )
            cands = _merge_candidates_by_topic(cands, expanded)
            state.expanded_fallback_candidate_count = len(cands)
            tee(f"[3-expand] merged candidate pool count={len(cands)}")
            try:
                cli.save_json(cli.CANDIDATES_PATH, {**payload, "candidates": cands, "count": len(cands)})
            except Exception as exc:
                tee(f"[3-expand] candidates json merge 저장 실패(계속): {exc}")

            picked = _pick_relaxed_for_night(
                cands,
                should_skip_for_preflight=should_skip,
                max_count=max_count,
                min_score=min_score,
                allow_medium=allow_medium,
                cli=cli,
                youtube_quota_disabled=state.youtube_quota_disabled,
            )
            state.prefilter_picked_count = len(picked)
            state.candidates_before_pd = len(picked)
            pd_stats = {}
            picked = _apply_pd_filter(
                picked,
                cli,
                force_pd_review=force_pd_review,
                log_fn=tee,
                stats=pd_stats,
            )
            state.candidates_after_pd = len(picked)
            state.pd_filtered_count = int(pd_stats.get("filtered_count", 0))
            state.pd_fatal_count = int(pd_stats.get("pd_fatal", 0))
            state.pd_upload_blocked_count = int(pd_stats.get("upload_blocked", 0))

        if not picked:
            if strict_filter:
                state.fail_stage = "NO_RENDERABLE_CANDIDATE"
                state.fail_error = (
                    "렌더 가능한 후보 없음 (preflight·점수·리스크·PD 필터). "
                    "--strict-filter=true 이므로 fallback 없이 종료합니다."
                )
                state.suggestions = [
                    "min_score 낮추기 또는 --allow-medium-risk true",
                    "collect --refresh 후 재시도",
                    "PD fatal/upload_blocked 후보가 많으면 소재·YouTube 소스 보강",
                    "렌더 파이프만 검증하려면 --strict-filter false (기본)",
                    "검증용으로 PD 무시: --force-pd-review",
                ]
                tee(f"FAIL: {state.fail_error}")
                state.pass_flag = False
            else:
                fb = _pick_fallback_one(
                    cands,
                    cli,
                    log_fn=tee,
                    force_pd_review=force_pd_review,
                    deep_limit=16,
                )
                if not fb:
                    _log_pd_selection_summary(
                        tee,
                        youtube_quota_disabled=state.youtube_quota_disabled,
                        candidates_before_pd=state.candidates_before_pd,
                        candidates_after_pd=state.candidates_after_pd,
                        pd_stats=pd_stats,
                        expanded_fallback_attempted=state.expanded_fallback_attempted,
                        expanded_fallback_candidate_count=state.expanded_fallback_candidate_count,
                    )
                    state.fail_stage = "NO_RENDERABLE_CANDIDATE"
                    state.fail_error = "no renderable candidate after pd filter"
                    state.suggestions = [
                        "collect --refresh 후 재시도",
                        "keyword/네트워크 확인",
                        "PD fatal/upload_blocked 후보 제외 후 남은 후보가 없음",
                        "검증용으로 PD 무시: --force-pd-review",
                    ]
                    tee(f"FAIL: {state.fail_error}")
                    state.pass_flag = False
                else:
                    idx, cand, tier = fb
                    picked = [(idx, cand)]
                    state.used_fallback = True
                    state.fallback_tier = tier
                    try:
                        cli.save_json(cli.CANDIDATES_PATH, payload)
                        tee("[3c] deep preflight 결과를 state/todayddm_candidates.json에 반영")
                    except Exception as exc:
                        tee(f"[3c] deep preflight 결과 저장 실패(계속 진행): {exc}")
                    for ln in FALLBACK_NOTICE.split("\n"):
                        tee(ln)
                    tee(
                        f"[3b] night-render-test 전용 fallback 1건 (업로드 추천 아님): "
                        f"tier={tier} #{idx} score={_score(cand)} source_score={_best_source_score(cand)} "
                        f"{_asset_count_summary(_preflight_for_cand(cand, cli))}"
                    )
                    if tier == "last_resort_can_make_false":
                        tee("⚠️ [3b] can_make=false 후보는 마지막 수단입니다. preflight 차단은 우회하지 않습니다.")

        if picked:
            for idx, cand in picked:
                title = str(cand.get("topic") or cand.get("title") or "")[:200]
                tee(f"  [4] 선택 #{idx} | 점수 {_score(cand)} | 리스크 {cand.get('risk_level')} | 제목 {title}")
            state.selected = picked
            state.final_picked_title = str(picked[0][1].get("topic") or picked[0][1].get("title") or "")[:200]
            _log_pd_selection_summary(
                tee,
                youtube_quota_disabled=state.youtube_quota_disabled,
                candidates_before_pd=state.candidates_before_pd,
                candidates_after_pd=state.candidates_after_pd,
                pd_stats=pd_stats,
                expanded_fallback_attempted=state.expanded_fallback_attempted,
                expanded_fallback_candidate_count=state.expanded_fallback_candidate_count,
                final_picked_title=state.final_picked_title,
            )

            nums = [idx for idx, _c in picked]
            sel_csv = ",".join(str(n) for n in nums)
            tee(f"[4] 선택 번호 CSV(참고): {sel_csv}")

            trend_pack = payload.get("trend_pack") if isinstance(payload.get("trend_pack"), dict) else {}
            snapshot_path = cli.night_render_candidate_snapshot_path(stamp)
            cli.save_night_render_candidate_snapshot(
                snapshot_path,
                picked=picked,
                trend_pack=trend_pack,
                stamp=stamp,
            )
            state.selected_candidate_snapshot_path = str(snapshot_path)
            tee(f"[4b] candidate snapshot 저장: {snapshot_path}")

            picked_only = [c for _idx, c in picked]
            tee("[5] B-roll precheck (picked snapshot 기준)")
            pre = run_broll_precheck_for_selection(
                picked_only,
                list(range(1, len(picked_only) + 1)),
            )
            state.precheck_text = format_precheck_human(pre)
            tee(state.precheck_text)

            missing = list(pre.get("missing_keywords") or [])
            # Patch #45: SKIP_BROLL_PIPELINE=1 — broll 자산 자체 사용 안 함 (Patch 14로 pexels_* 100% 차단됨)
            #            collect_broll + retag 전체 skip. broll missing 검증 자체를 무시하고 aroll만으로 진행.
            if os.getenv("SKIP_BROLL_PIPELINE", "").strip().lower() in ("1", "true", "yes", "y"):
                if missing:
                    tee(f"[6] B-roll pipeline SKIPPED (SKIP_BROLL_PIPELINE=1) — missing 무시: {missing}")
                else:
                    tee("[6] B-roll pipeline SKIPPED (SKIP_BROLL_PIPELINE=1)")
            elif missing and not dry_run:
                tee(f"[6] 부족 B-roll 수집: {missing}")
                from todayddm_stock.collect_broll import run_collect_broll

                run_collect_broll(missing, per_keyword=None, min_quality=None)
                # Patch #44: SKIP_BROLL_RETAG=1 로 retag stage 우회 (긴급 영상 생성용)
                if os.getenv("SKIP_BROLL_RETAG", "").strip().lower() in ("1", "true", "yes", "y"):
                    tee("[6b] broll-retag SKIPPED (SKIP_BROLL_RETAG=1) — 기존 broll_index.json 사용")
                else:
                    tee("[6b] broll-retag")
                    run_broll_retag(incremental=True, force_retag=False)
            elif missing and dry_run:
                tee(f"[6] dry-run 이므로 collect-broll 생략 (부족: {missing})")

            if dry_run:
                tee("[7][8] dry-run: snapshot 렌더 생략")
                state.pass_flag = True
                state.suggestions = ["dry-run 해제 후 실제 렌더", "max_count 2~3은 파이프 안정 후 확장"]
                tee("RESULT: PASS (dry-run)")
            else:
                tee("[7] snapshot 기반 렌더 (selection 번호 재매칭 없음)")
                state.render_started = time.time()
                tee(f"렌더 시작 시각: {datetime.fromtimestamp(state.render_started).isoformat(timespec='seconds')}")

                try:
                    cli.make_selected_from_snapshot(
                        snapshot_path,
                        force_preflight=False,
                        force_pd_review=force_pd_review,
                    )
                    state.worker_msg = f"snapshot:{snapshot_path.name}"
                except cli.SelectionOutOfRangeError as exc:
                    state.fail_stage = "SELECTION_OUT_OF_RANGE"
                    state.fail_error = "night-render selected index does not match current candidate list"
                    state.suggestions = [
                        f"snapshot 확인: {snapshot_path}",
                        "collect 후 후보 목록이 바뀌었는지 확인",
                    ]
                    tee(f"FAIL: {state.fail_error} ({exc})")
                    raise RuntimeError(state.fail_error) from exc

                state.render_ended = time.time()
                tee(f"렌더 종료 시각: {datetime.fromtimestamp(state.render_ended).isoformat(timespec='seconds')}")

                tee("[9][10] 완성 mp4 검증")
                lr = _last_result_row(cli.LAST_RESULT_PATH)
                vp_raw = str(lr.get("video_path") or "").strip()
                if not vp_raw:
                    tee("[9][10] 완성 mp4 검증 생략: 렌더된 video_path 없음")
                    stage, err, suggestions = classify_no_video_last_result(lr)
                    state.fail_stage = stage
                    state.fail_error = err
                    state.suggestions = suggestions
                    tee(f"FAIL: {state.fail_error}")
                    state.pass_flag = False
                else:
                    vp = Path(vp_raw)
                    state.mp4_path = str(vp)
                    ok, vinfo = validate_export_mp4(vp)
                    state.verify = vinfo
                    qr_path = str(lr.get("quality_report_path") or "").strip()
                    state.quality_report_path = qr_path
                    if qr_path:
                        qj = load_json(Path(qr_path))
                        if isinstance(qj, dict):
                            state.quality_report = qj
                    state.voice_subtitles_path = _resolve_voice_subtitles_path(
                        state.mp4_path or "",
                        base,
                        lr,
                    )
                    if not ok:
                        state.fail_stage = "ffprobe"
                        state.fail_error = str(vinfo.get("error") or "ffprobe FAIL")
                        state.suggestions = [
                            "logs/job_worker 및 todayddm 로그 확인",
                            "해당 후보 B-roll 재점검(broll-precheck)",
                            "MoviePy/ffmpeg 오류 메시지 확인",
                        ]
                        tee(f"ffprobe 검증: FAIL — {state.fail_error}")
                        raise RuntimeError(state.fail_error)
                    state.pass_flag = True
                    state.suggestions = [
                        "아침에 영상 품질 확인",
                        "자막 위치 확인",
                        "B-roll 적합성 확인",
                    ]
                    tee(
                        "ffprobe 검증: PASS — "
                        f"size={vinfo.get('size_bytes')}B duration={float(vinfo.get('duration') or 0):.2f}s "
                        f"{vinfo.get('width')}x{vinfo.get('height')} v/a={vinfo.get('video_streams')}/{vinfo.get('audio_streams')}"
                    )
                    tee(f"RESULT: PASS mp4={state.mp4_path}")
                    tee(json.dumps(vinfo, ensure_ascii=False, indent=2))

    except Exception as exc:
        from todayddm_cli import SelectionOutOfRangeError

        if isinstance(exc, SelectionOutOfRangeError) or (
            isinstance(exc, RuntimeError)
            and "night-render selected index does not match current candidate list" in str(exc)
        ):
            if not state.fail_stage:
                state.fail_stage = "SELECTION_OUT_OF_RANGE"
            if not state.fail_error:
                state.fail_error = "night-render selected index does not match current candidate list"
        if not state.fail_error:
            state.fail_stage = state.fail_stage or "exception"
            state.fail_error = str(exc)
        tee(f"FAIL: {state.fail_stage} / {state.fail_error}")
        from source_safety import is_night_render_test, should_suppress_external_source_traceback

        suppress = should_suppress_failure_traceback(state.fail_stage) or (
            is_night_render_test() and should_suppress_external_source_traceback(exc, night_mode=True)
        )
        if not suppress:
            tee(traceback.format_exc())
        state.pass_flag = False
    finally:
        end_ts = time.time()
        elapsed = max(0.0, end_ts - start_ts)
        r_human = "n/a"
        if state.render_started is not None and state.render_ended is not None:
            render_elapsed = max(0.0, float(state.render_ended) - float(state.render_started))
            r_human = f"{int(render_elapsed // 60)}분 {int(render_elapsed % 60)}초 ({render_elapsed:.1f}s)"
        tee(
            f"총 소요: {int(elapsed // 60)}분 {int(elapsed % 60)}초 ({elapsed:.1f}s) | 렌더 구간: {r_human}"
        )
        tee(f"PASS/FAIL: {'PASS' if state.pass_flag else 'FAIL'}")
        for s in state.suggestions:
            tee(f"다음 확인: {s}")

        state.summary_status = resolve_night_summary_status(state, dry_run=dry_run)
        summary = build_night_run_summary(
            state,
            stamp=stamp,
            log_path=log_path,
            cron_log_path=cron_log_path,
            elapsed_sec=elapsed,
            dry_run=dry_run,
        )
        try:
            summary_path = write_night_render_summary_json(logs_dir, summary)
            state.summary_path = str(summary_path)
            summary["summary_path"] = state.summary_path
            save_json(summary_path, summary)
        except Exception as exc:
            tee(f"[summary] JSON 저장 실패: {exc}")
            summary_path = None

        tee(f"요약 JSON: {state.summary_path or '(저장 실패)'}")
        tee(f"요약 status={state.summary_status}")
        tee(f"로그 파일: {log_path}")
        if cron_log_path:
            tee(f"cron 로그: {cron_log_path}")

        if send_tg:
            body = format_night_telegram_message(
                state,
                summary={**summary, "summary_path": state.summary_path},
                dry_run=dry_run,
                elapsed_sec=elapsed,
            )
            ok_t, note = _send_telegram_text(body)
            tee(f"[telegram] text send={ok_t} note={note}")
            # 영상 파일도 직접 전송 (sendVideo, 봇 프로세스 의존성 없음)
            if state.mp4_path and state.summary_status == "PASS" and not dry_run:
                topic_title = str(summary.get("final_picked_title") or "").strip()
                duration = float(summary.get("duration") or 0)
                grade = str(summary.get("quality_grade") or "?")
                weighted = summary.get("weighted_score")
                video_caption_lines = [
                    f"🎬 {topic_title}" if topic_title else "🎬 새 영상",
                    f"⏱️ {duration:.1f}초  |  🎯 Grade {grade}"
                    + (f"  |  📊 {weighted}점" if weighted is not None else ""),
                    f"📦 {state.mp4_path.split('/')[-1]}",
                ]
                video_caption = "\n".join(video_caption_lines)
                ok_v, note_v = _send_telegram_video(state.mp4_path, video_caption)
                tee(f"[telegram] video send={ok_v} note={note_v}")
            elif state.summary_status != "PASS":
                tee(f"[telegram] 영상 전송 생략 (status={state.summary_status})")
            elif dry_run:
                tee("[telegram] dry-run — 영상 전송 생략")
            else:
                tee("[telegram] mp4_path 없음 — 영상 전송 생략")
        else:
            tee("[telegram] send_telegram=false 로 전송 생략")

        try:
            os.environ.pop("TODAYDDM_NIGHT_RENDER_TEST", None)
            if cleanup_scene_detect_max:
                os.environ.pop("SCENE_DETECT_MAX_SOURCE_VIDEOS", None)
        except Exception:
            pass

        sys.exit(night_run_exit_code(state.summary_status))
