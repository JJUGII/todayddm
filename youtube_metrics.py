# -*- coding: utf-8 -*-
"""
YouTube Data API v3 기반 실측 메트릭 (트렌드 후보 보강 / 성과 추적).
OAuth 업로드용 client와 별도로 API 키(YOUTUBE_API_KEY)만 있으면 검색·통계 조회가 가능합니다.
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from source_safety import (
    disable_youtube_api_for_run,
    is_youtube_api_rate_limit_error,
    sanitize_api_error_text,
    should_skip_youtube_api_call,
)


def _resource_dir() -> Path:
    return Path(os.getenv("RESOURCE_DIR", "todayddm_resources")).resolve()


def _performance_path() -> Path:
    p = _resource_dir() / "performance" / "upload_performance.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _sanitize_google_api_error(exc: Exception) -> str:
    text = str(exc)
    text = re.sub(r"([?&]key=)[^&\\s>]+", r"\1<redacted>", text)
    return text[:1000]


def _parse_iso8601_duration(s: str) -> int:
    """PT#H#M#S → 초."""
    if not s or not s.startswith("P"):
        return 0
    h = m = sec = 0
    mo = re.search(r"(\d+)H", s)
    if mo:
        h = int(mo.group(1))
    mo = re.search(r"(\d+)M", s)
    if mo:
        m = int(mo.group(1))
    mo = re.search(r"(\d+)S", s)
    if mo:
        sec = int(mo.group(1))
    return h * 3600 + m * 60 + sec


def _parse_rfc3339(dt: str) -> Optional[datetime]:
    if not dt:
        return None
    try:
        if dt.endswith("Z"):
            dt = dt[:-1] + "+00:00"
        return datetime.fromisoformat(dt)
    except ValueError:
        return None


def fetch_youtube_video_metrics(
    query: str,
    max_results: int = 10,
    *,
    video_duration: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    검색어 기준 YouTube Data API로 영상 메타·통계를 가져옵니다.
    max_results는 검색 API 상한(보통 50 이하 권장).
    """
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if not api_key or not (query or "").strip():
        return []
    if should_skip_youtube_api_call():
        return []

    max_results = max(1, min(50, int(max_results)))
    out: List[Dict[str, Any]] = []

    try:
        yt = build("youtube", "v3", developerKey=api_key)
        req = yt.search().list(
            q=query.strip(),
            part="id,snippet",
            type="video",
            maxResults=max_results,
            order="viewCount",
        )
        if video_duration in {"short", "medium", "long"}:
            req = req.videoDuration(video_duration)
        search = req.execute()
        ids: List[str] = []
        for it in search.get("items", []) or []:
            vid = (it.get("id") or {}).get("videoId")
            if vid:
                ids.append(vid)
        if not ids:
            return []

        # videos().list 는 id 최대 50
        chunk = ",".join(ids[:50])
        detail = yt.videos().list(id=chunk, part="snippet,statistics,contentDetails").execute()

        now = datetime.now(timezone.utc)
        for it in detail.get("items", []) or []:
            vid = str(it.get("id", ""))
            sn = it.get("snippet") or {}
            st = it.get("statistics") or {}
            cd = it.get("contentDetails") or {}
            title = str(sn.get("title", ""))
            channel = str(sn.get("channelTitle", ""))
            published_raw = str(sn.get("publishedAt", ""))
            published = _parse_rfc3339(published_raw)
            duration_sec = _parse_iso8601_duration(str(cd.get("duration", "")))

            views = int(st.get("viewCount", 0) or 0)
            likes = int(st.get("likeCount", 0) or 0)
            comments = int(st.get("commentCount", 0) or 0)

            is_recent = False
            hours_since = 0.0
            if published:
                delta = now - published.astimezone(timezone.utc)
                hours_since = max(0.01, delta.total_seconds() / 3600.0)
                is_recent = delta.total_seconds() <= 48 * 3600

            title_l = title.lower()
            is_shorts_candidate = duration_sec > 0 and duration_sec <= 60 and (
                "#shorts" in title_l or "쇼츠" in title or "shorts" in title_l
            )

            vph = views / hours_since if hours_since > 0 else float(views)
            trend_score = int(
                min(
                    100,
                    min(38, math.log10(max(views, 10)) * 9.5)
                    + min(28, math.log10(max(comments, 1) + 10) * 5.5)
                    + min(18, math.log10(max(likes, 1) + 10) * 4.0)
                    + (14 if is_recent else 0)
                    + (10 if is_shorts_candidate else 0),
                )
            )

            out.append(
                {
                    "video_id": vid,
                    "title": title,
                    "channel_title": channel,
                    "published_at": published_raw,
                    "view_count": views,
                    "like_count": likes,
                    "comment_count": comments,
                    "duration": duration_sec,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "is_recent": is_recent,
                    "is_shorts_candidate": is_shorts_candidate,
                    "trend_score": trend_score,
                    "views_per_hour_approx": round(vph, 2),
                }
            )
    except HttpError as exc:
        if is_youtube_api_rate_limit_error(exc):
            disable_youtube_api_for_run("quota/rate-limit")
            return []
        print(f"⚠️ YouTube Data API 오류: {sanitize_api_error_text(exc)}")
    except Exception as exc:
        if is_youtube_api_rate_limit_error(exc):
            disable_youtube_api_for_run("quota/rate-limit")
            return []
        print(f"⚠️ fetch_youtube_video_metrics 실패: {exc}")

    out.sort(key=lambda x: int(x.get("trend_score", 0)), reverse=True)
    return out


def fetch_youtube_shorts_metrics(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """1분 이하(short) 위주 검색 — 인기 쇼츠 분석용."""
    return fetch_youtube_video_metrics(query, max_results=limit, video_duration="short")


def _performance_level(vph: float, views: int) -> str:
    if vph >= 800 or views >= 500_000:
        return "high"
    if vph >= 120 or views >= 50_000:
        return "medium"
    return "low"


def track_uploaded_video_performance(
    video_id: str,
    *,
    topic: str = "",
    title: str = "",
    uploaded_at: Optional[str] = None,
) -> Dict[str, Any]:
    """업로드된 영상의 최신 통계를 조회해 performance JSON에 누적 저장합니다."""
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    path = _performance_path()
    rows: List[Dict[str, Any]] = []
    if path.exists():
        try:
            prev = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(prev.get("records"), list):
                rows = list(prev["records"])
        except Exception:
            rows = []

    checked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    merge_idx = -1
    for i in range(len(rows) - 1, -1, -1):
        r = rows[i]
        if str(r.get("uploaded_video_id", "")) != str(video_id):
            continue
        if r.get("pending_metrics"):
            merge_idx = i
            break

    base: Dict[str, Any] = {}
    if merge_idx >= 0:
        base = dict(rows[merge_idx])

    entry: Dict[str, Any] = {
        **base,
        "uploaded_video_id": video_id,
        "topic": topic or base.get("topic", ""),
        "title": title or base.get("title", ""),
        "uploaded_at": uploaded_at or base.get("uploaded_at", ""),
        "checked_at": checked_at,
        "view_count": 0,
        "like_count": 0,
        "comment_count": 0,
        "hours_since_upload": 0.0,
        "views_per_hour": 0.0,
        "performance_level": "unknown",
    }
    entry.pop("pending_metrics", None)

    if not api_key:
        print("⚠️ YOUTUBE_API_KEY 없음 — 성과 추적 생략")
        if merge_idx >= 0:
            rows[merge_idx] = entry
        else:
            rows.append(entry)
        path.write_text(json.dumps({"updated_at": checked_at, "records": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
        return entry

    try:
        yt = build("youtube", "v3", developerKey=api_key)
        res = yt.videos().list(id=video_id, part="snippet,statistics,contentDetails").execute()
        it = (res.get("items") or [None])[0]
        if not it:
            entry["performance_level"] = "unknown"
            if merge_idx >= 0:
                rows[merge_idx] = entry
            else:
                rows.append(entry)
            path.write_text(json.dumps({"updated_at": checked_at, "records": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
            return entry
        st = it.get("statistics") or {}
        sn = it.get("snippet") or {}
        views = int(st.get("viewCount", 0) or 0)
        likes = int(st.get("likeCount", 0) or 0)
        comments = int(st.get("commentCount", 0) or 0)
        pub = _parse_rfc3339(str(sn.get("publishedAt", "")))
        now = datetime.now(timezone.utc)
        hours = 1.0
        if pub:
            hours = max(0.05, (now - pub.astimezone(timezone.utc)).total_seconds() / 3600.0)
        vph = views / hours
        entry.update(
            {
                "title": entry.get("title") or title or str(sn.get("title", "")),
                "view_count": views,
                "like_count": likes,
                "comment_count": comments,
                "hours_since_upload": round(hours, 3),
                "views_per_hour": round(vph, 3),
                "performance_level": _performance_level(vph, views),
            }
        )
    except Exception as exc:
        print(f"⚠️ track_uploaded_video_performance 실패: {exc}")
        entry["error"] = str(exc)

    if merge_idx >= 0:
        rows[merge_idx] = entry
    else:
        rows.append(entry)
    path.write_text(
        json.dumps({"updated_at": checked_at, "records": rows[-500:]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return entry


def build_performance_learning_context(max_records: int = 24) -> List[Dict[str, Any]]:
    """recommend_hot_topics 프롬프트에 넣을 최근 성과 요약."""
    path = _performance_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    recs = [x for x in (data.get("records") or []) if isinstance(x, dict)]
    recs.sort(key=lambda x: float(x.get("views_per_hour", 0) or 0), reverse=True)
    picked: List[Dict[str, Any]] = []
    for r in recs[: max(1, max_records)]:
        if str(r.get("performance_level", "")).lower() not in {"high", "medium"}:
            continue
        picked.append(
            {
                "topic": r.get("topic", ""),
                "content_type": r.get("content_type", ""),
                "hook": r.get("hook", ""),
                "title": r.get("title", ""),
                "retention_device": r.get("retention_device", ""),
                "asset_ready_score": r.get("asset_ready_score", ""),
                "views_per_hour": r.get("views_per_hour", 0),
                "performance_level": r.get("performance_level", ""),
            }
        )
    return picked[:max_records]


def save_upload_context_for_performance(
    video_id: str,
    *,
    topic: str,
    title: str,
    content_type: str = "",
    hook: str = "",
    retention_device: str = "",
    asset_ready_score: Any = "",
) -> None:
    """업로드 직후 메타를 performance 파일에 남겨 이후 track 시 참조합니다."""
    path = _performance_path()
    rows: List[Dict[str, Any]] = []
    if path.exists():
        try:
            prev = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(prev.get("records"), list):
                rows = list(prev["records"])
        except Exception:
            rows = []
    rows.append(
        {
            "uploaded_video_id": video_id,
            "topic": topic,
            "title": title,
            "content_type": content_type,
            "hook": hook,
            "retention_device": retention_device,
            "asset_ready_score": asset_ready_score,
            "uploaded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "pending_metrics": True,
        }
    )
    path.write_text(
        json.dumps({"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "records": rows[-500:]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
