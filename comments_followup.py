# -*- coding: utf-8 -*-
"""
YouTube 댓글 기반 후속 영상 소재 (TodayDDM 10차).

- commentThreads.list (Data API v3, API 키)
- 휴리스틱 분류 + 짧은 예시만 JSON 저장 (개인정보·악성 원문 장문 비저장)
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError


def _resource_dir() -> Path:
    return Path(os.getenv("RESOURCE_DIR", "todayddm_resources")).resolve()


def _followup_dir() -> Path:
    d = _resource_dir() / "comments_followup"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _performance_path() -> Path:
    p = _resource_dir() / "performance" / "upload_performance.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _recent_videos_path() -> Path:
    return _resource_dir() / "run_history" / "recent_videos.json"


def resolve_latest_uploaded_video_id() -> str:
    """upload_performance.json → recent_videos.json 순으로 가장 최근 YouTube video_id."""
    p = _performance_path()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            rows = [
                x
                for x in (data.get("records") or [])
                if isinstance(x, dict) and str(x.get("uploaded_video_id", "")).strip()
            ]
            if rows:
                return str(rows[-1].get("uploaded_video_id", "") or "").strip()
        except Exception:
            pass
    rv = _recent_videos_path()
    if not rv.exists():
        return ""
    try:
        data = json.loads(rv.read_text(encoding="utf-8"))
        for it in reversed(list(data.get("items") or [])):
            if not isinstance(it, dict):
                continue
            yid = str(it.get("youtube_id") or "").strip()
            if yid:
                return yid
    except Exception:
        return ""
    return ""


def _redact_pii(text: str) -> str:
    s = text
    s = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[메일]", s)
    s = re.sub(r"\b010[\s-]?\d{3,4}[\s-]?\d{4}\b", "[전화]", s)
    s = re.sub(r"\b\d{2,4}[\s-]?\d{3,4}[\s-]?\d{4}\b", "[번호]", s)
    return s


def _sanitize_snippet(text: str, max_len: int = 42) -> str:
    t = _redact_pii(str(text or "").replace("\n", " ").strip())
    t = re.sub(r"\s+", " ", t)
    if len(t) > max_len:
        t = t[: max_len - 1] + "…"
    return t


_TOXIC_PATTERNS = [
    r"씨발", r"시발", r"ㅅㅂ", r"병신", r"좆", r"개새", r"ㄱㅅㄲ", r"느금", r"애미", r"느그",
    r"fuck", r"shit", r"bitch", r"nigger", r"rape",
]
_TOXIC_RE = re.compile("|".join(_TOXIC_PATTERNS), re.I)


def _is_toxic(text: str) -> bool:
    return bool(_TOXIC_RE.search(text or ""))


_QUESTION_HINTS = ("?", "왜", "어떻게", "무슨", "언제", "어디", "누가", "진짜냐", "맞냐", "사실", "근거")
_CONFUSION_HINTS = ("이해", "모르겠", "헷갈", "애매", "잘못", "틀린", "무슨말")
_SUPPORT_HINTS = ("굿", "최고", "좋", "ㅋㅋ", "ㅎㅎ", "고맙", "유익", "잘봤", "대박", "멋")
_NEGATIVE_MILD = ("별로", "아쉽", "실망", "지루", "별루", "재미없", "노잼", "그냥")
_CONTROVERSY_HINTS = ("논란", "거짓", "펙트", "fact", "조작", "억까", "무고", "정치", "편파", "비난", "욕", "싸움")


def _classify_one(text: str) -> Tuple[str, bool]:
    """
    Returns (bucket, skip_for_followup_topic).
    bucket: question|confusion|support|negative|controversy|neutral
    skip_for_followup_topic True if toxic (only controversy aggregate).
    """
    low = (text or "").lower()
    if _is_toxic(text):
        return "controversy", True
    if any(h in text for h in _CONTROVERSY_HINTS) or any(h in low for h in ("fake", "liar", "scam")):
        return "controversy", False
    if any(h in text for h in _QUESTION_HINTS):
        return "question", False
    if any(h in text for h in _CONFUSION_HINTS):
        return "confusion", False
    if any(h in text for h in _SUPPORT_HINTS):
        return "support", False
    if any(h in text for h in _NEGATIVE_MILD):
        return "negative", False
    return "neutral", False


def collect_video_comments(video_id: str, max_results: int = 100) -> List[Dict[str, Any]]:
    """
    YouTube Data API v3 commentThreads.list 로 최상위 댓글 수집.
    API 키 없음·video_id 없음·비공개/댓글 비허용 시 빈 리스트.
    """
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    vid = (video_id or "").strip()
    out: List[Dict[str, Any]] = []
    if not vid:
        return out
    if not api_key:
        print("ℹ️ YOUTUBE_API_KEY가 없어 댓글을 가져오지 않습니다.")
        return out
    max_results = max(1, min(500, int(max_results)))
    try:
        yt = build("youtube", "v3", developerKey=api_key)
        page_token: Optional[str] = None
        while len(out) < max_results:
            batch = min(100, max_results - len(out))
            req = yt.commentThreads().list(
                part="snippet",
                videoId=vid,
                maxResults=batch,
                textFormat="plainText",
                order="relevance",
            )
            if page_token:
                req = req.pageToken(page_token)
            data = req.execute()
            items = data.get("items") or []
            for item in items:
                top = (item.get("snippet") or {}).get("topLevelComment", {}) or {}
                sn = top.get("snippet") or {}
                text = str(sn.get("textDisplay", "") or "")
                like = int(sn.get("likeCount", 0) or 0)
                author = str(sn.get("authorDisplayName", "") or "")
                out.append({"text": text, "like_count": like, "author": author})
            page_token = data.get("nextPageToken")
            if not page_token or not items:
                break
    except HttpError as exc:
        # 403 댓글 비활성, 404 등
        print(f"⚠️ 댓글 API: {exc}")
    except Exception as exc:
        print(f"⚠️ 댓글 수집 실패: {exc}")
    return out[:max_results]


def _aggregate(
    comments: List[Dict[str, Any]],
) -> Tuple[List[str], List[str], List[str], List[str], List[str], List[Dict[str, Any]]]:
    """짧은 요약 문자열 리스트 + followup 후보용 (toxic 제외 예시)."""
    top_questions: List[str] = []
    controversy_points: List[str] = []
    confusion_points: List[str] = []
    supporting_reactions: List[str] = []
    negative_reactions: List[str] = []
    question_rows: List[Dict[str, Any]] = []

    for c in comments:
        text = str(c.get("text", "") or "")
        if not text.strip():
            continue
        likes = int(c.get("like_count", 0) or 0)
        bucket, toxic_only = _classify_one(text)
        snippet = _sanitize_snippet(text, 48)

        if bucket == "question":
            if len(top_questions) < 12 and snippet not in top_questions:
                top_questions.append(snippet)
            question_rows.append({"snippet": snippet, "likes": likes, "toxic_only": toxic_only})
        elif bucket == "confusion":
            if len(confusion_points) < 10 and snippet not in confusion_points:
                confusion_points.append(snippet)
        elif bucket == "support":
            if len(supporting_reactions) < 10 and snippet not in supporting_reactions:
                supporting_reactions.append(snippet)
        elif bucket == "negative":
            if len(negative_reactions) < 10 and snippet not in negative_reactions:
                negative_reactions.append(snippet)
        elif bucket == "controversy":
            summary = "욕설·인신공격성 댓글(원문 비저장)" if _is_toxic(text) else snippet
            if summary not in controversy_points and len(controversy_points) < 8:
                controversy_points.append(summary)

    question_rows.sort(key=lambda x: int(x.get("likes", 0)), reverse=True)
    return top_questions, controversy_points, confusion_points, supporting_reactions, negative_reactions, question_rows


def _build_followup_topics(
    video_id: str,
    question_rows: List[Dict[str, Any]],
    confusion_points: List[str],
    supporting_reactions: List[str],
) -> List[Dict[str, Any]]:
    topics: List[Dict[str, Any]] = []
    used: set[str] = set()

    for row in question_rows[:8]:
        if row.get("toxic_only"):
            continue
        sn = str(row.get("snippet", "") or "")
        if not sn or sn in used:
            continue
        used.add(sn)
        topics.append({
            "topic": f"시청자 질문에 답하는 쇼츠: {sn[:32]}",
            "hook": f"댓글에서 많이 물어본 그 질문 — {sn[:28]}",
            "why_followup": "동일 영상 댓글에서 반복 질문·공감이 있어 후속 각도로 적합",
            "priority": min(100, 45 + int(row.get("likes", 0) or 0)),
            "source_comment_examples": [sn[:40]],
        })

    if confusion_points and len(topics) < 6:
        c0 = confusion_points[0]
        key = f"conf:{c0}"
        if key not in used:
            used.add(key)
            topics.append({
                "topic": "헷갈리는 포인트만 60초에 정리",
                "hook": f"아직 헷갈린다면 이것만 보세요 — {c0[:24]}",
                "why_followup": "이해·오해 관련 댓글이 있어 정리형 후속이 유효",
                "priority": 62,
                "source_comment_examples": [_sanitize_snippet(c0, 40)],
            })

    if supporting_reactions and len(topics) < 8:
        s0 = supporting_reactions[0]
        topics.append({
            "topic": "시청자 호응 이어가기: 감사·Q&A 쇼츠",
            "hook": f"좋은 반응 감사합니다 — 다음엔 이렇게 갈게요",
            "why_followup": "긍정 반응이 많아 시리즈·감사·다음 편 예고에 유리",
            "priority": 55,
            "source_comment_examples": [_sanitize_snippet(s0, 40)],
        })

    topics.sort(key=lambda x: int(x.get("priority", 0)), reverse=True)
    return topics[:10]


_FOLLOWUP_DISK_KEYS = frozenset({
    "video_id",
    "comment_count_analyzed",
    "top_questions",
    "controversy_points",
    "confusion_points",
    "supporting_reactions",
    "negative_reactions",
    "followup_topics",
    "notice",
    "saved_at",
})


def _payload_for_disk(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {k: payload[k] for k in _FOLLOWUP_DISK_KEYS if k in payload}


def _save_followups(video_id: str, payload: Dict[str, Any]) -> Tuple[Path, Path]:
    d = _followup_dir()
    disk = _payload_for_disk(payload)
    per = d / f"{video_id}_followups.json"
    latest = d / "latest_followups.json"
    body = json.dumps(disk, ensure_ascii=False, indent=2)
    per.write_text(body, encoding="utf-8")
    latest.write_text(body, encoding="utf-8")
    return per, latest


def generate_followup_topics_from_comments(video_id: str) -> Dict[str, Any]:
    """
    댓글 수집 → 분류 → 후속 소재 JSON 생성 및 저장.
    """
    vid = (video_id or "").strip()
    base: Dict[str, Any] = {
        "video_id": vid,
        "comment_count_analyzed": 0,
        "top_questions": [],
        "controversy_points": [],
        "confusion_points": [],
        "supporting_reactions": [],
        "negative_reactions": [],
        "followup_topics": [],
    }
    if not vid:
        base["notice"] = "video_id가 비었습니다."
        return base

    comments = collect_video_comments(vid, max_results=100)
    base["comment_count_analyzed"] = len(comments)

    if not comments:
        base["notice"] = (
            "댓글을 가져오지 못했습니다. 영상이 비공개이거나 댓글이 꺼졌거나, "
            "YOUTUBE_API_KEY·video_id를 확인하세요."
        )
        try:
            _save_followups(vid, base)
        except Exception as exc:
            print(f"⚠️ followups JSON 저장 실패: {exc}")
        return base

    tq, cp, cf, sup, neg, qrows = _aggregate(comments)
    base["top_questions"] = tq
    base["controversy_points"] = cp
    base["confusion_points"] = cf
    base["supporting_reactions"] = sup
    base["negative_reactions"] = neg
    base["followup_topics"] = _build_followup_topics(vid, qrows, cf, sup)
    base["saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        _save_followups(vid, base)
    except Exception as exc:
        print(f"⚠️ followups JSON 저장 실패: {exc}")

    return base


def print_followups_report(payload: Dict[str, Any]) -> None:
    """CLI / 텔레그램용 짧은 요약."""
    vid = str(payload.get("video_id", "") or "")
    print(f"댓글 기반 후속 소재 — video_id={vid}")
    if payload.get("notice"):
        print(f"ℹ️ {payload['notice']}")
    n = int(payload.get("comment_count_analyzed", 0) or 0)
    print(f"분석 댓글 수: {n}")
    if payload.get("top_questions"):
        print("질문·궁금증 예시:")
        for x in payload["top_questions"][:5]:
            print(f"  · {x}")
    if payload.get("controversy_points"):
        print("논쟁/비판 요약(원문 비저장):")
        for x in payload["controversy_points"][:5]:
            print(f"  · {x}")
    fts = payload.get("followup_topics") or []
    print(f"\n후속 소재 후보 {len(fts)}개:")
    for i, t in enumerate(fts, 1):
        if not isinstance(t, dict):
            continue
        print(f"  {i}) [p{t.get('priority', 0)}] {t.get('topic', '')}")
        print(f"      훅: {t.get('hook', '')}")
    latest = _followup_dir() / "latest_followups.json"
    print(f"\n저장: {latest}")


def run_followups_cli(*, video_id: str = "", use_recent: bool = False) -> Dict[str, Any]:
    """
    CLI 진입점. --followups-recent 이면 최근 업로드 video_id 사용.
    텔레그램 문구 예: '댓글 기반 후속 소재 뽑아줘 VIDEO_ID' / '최근 영상 댓글 후속 소재 뽑아줘'
    """
    vid = (video_id or "").strip()
    if use_recent and not vid:
        vid = resolve_latest_uploaded_video_id()
        if not vid:
            payload = generate_followup_topics_from_comments("")
            print_followups_report(payload)
            print("ℹ️ 최근 업로드 video_id를 performance 기록에서 찾지 못했습니다. --video-id 로 지정해 주세요.")
            return payload
    if not vid:
        payload = generate_followup_topics_from_comments("")
        print_followups_report(payload)
        print("ℹ️ --video-id VIDEO_ID 또는 --followups-recent 로 실행해 주세요.")
        return payload
    print(f"댓글 기반 후속 소재 분석 시작: {vid}")
    payload = generate_followup_topics_from_comments(vid)
    print_followups_report(payload)
    return payload
