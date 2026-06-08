# -*- coding: utf-8 -*-
"""
TodayDDM YouTube 자동 업로드 모듈 (Patch #43)

기능:
  - OAuth 2.0 인증 (첫 1회 브라우저 인증 → token.json 영구 저장)
  - upload_video(): 영상 + 메타데이터 → YouTube API insert
  - generate_metadata(): GPT-5.5로 SEO 제목·설명·태그 생성
  - daily_upload_window(): 하루 2-3편 6-8시간 간격 분산
  - record_upload(): 업로드 이력 저장 + 통계

사용:
  python todayddm_youtube_uploader.py --authorize         # 첫 인증
  python todayddm_youtube_uploader.py --upload <mp4>      # 단건 업로드
  python todayddm_youtube_uploader.py --whoami            # 채널 정보

보안:
  - credentials.json (OAuth client) — git ignore
  - state/youtube_token.json (refresh token) — git ignore
  - SCOPES = youtube.upload (최소 권한)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")

# YouTube Data API v3 — upload + readonly (채널 정보 조회)
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    # Patch #59 (대기): videos.update·delete 필요 시 아래 줄 추가 + 1회 재인증
    # "https://www.googleapis.com/auth/youtube.force-ssl",
]

CREDS_PATH = PROJECT_ROOT / "credentials.json"
TOKEN_PATH = PROJECT_ROOT / "state" / "youtube_token.json"
UPLOAD_HISTORY_PATH = PROJECT_ROOT / "state" / "youtube_upload_history.json"

# YouTube 카테고리 ID (https://developers.google.com/youtube/v3/docs/videoCategories/list)
# 22 = People & Blogs, 24 = Entertainment, 25 = News & Politics, 27 = Education
DEFAULT_CATEGORY_ID = os.getenv("YT_CATEGORY_ID", "24")

# 하루 분산 정책
YT_DAILY_MAX_UPLOADS = int(os.getenv("YT_DAILY_MAX_UPLOADS", "3"))
YT_MIN_GAP_HOURS = float(os.getenv("YT_MIN_GAP_HOURS", "6"))

DEFAULT_PRIVACY = os.getenv("YT_DEFAULT_PRIVACY", "public")
DEFAULT_LANGUAGE = "ko"


# ────────────────────────────────────────────
# OAuth
# ────────────────────────────────────────────

def get_authenticated_service():
    """token.json이 있으면 재사용, 없거나 만료면 refresh, 그것도 없으면 브라우저 인증."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)

    if TOKEN_PATH.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
        except Exception as exc:
            print(f"⚠️ token.json 로드 실패: {exc} — 재인증 진행", flush=True)
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                print("✓ token refresh 성공", flush=True)
            except Exception as exc:
                print(f"⚠️ refresh 실패: {exc} — 브라우저 재인증 진행", flush=True)
                creds = None
        if not creds:
            if not CREDS_PATH.exists():
                raise FileNotFoundError(
                    f"credentials.json 없음: {CREDS_PATH}\n"
                    "Google Cloud Console에서 OAuth 클라이언트(데스크톱) JSON 다운로드 필요"
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_PATH), SCOPES)
            # 브라우저 자동 열림 — port 0 = 사용 가능한 포트 자동 할당
            # prompt="select_account consent" — 매번 계정 선택 + 동의 화면 강제 (브랜드 채널 선택 위해)
            creds = flow.run_local_server(
                port=0,
                prompt="select_account",
                authorization_prompt_message=(
                    "\n🔗 브라우저에서 다음 단계 따라하세요:\n"
                    "  1. Gmail 선택 화면 → @쭈기 Gmail (또는 운영 Gmail)\n"
                    "  2. ★ '계정 선택' 화면이 나오면 → @Todayddm (브랜드 계정) 선택!\n"
                    "  3. 권한 동의\n"
                    "  4. 인증 완료\n"
                ),
            )
            print("✓ 브라우저 인증 성공", flush=True)

        # 저장 (rw 권한만)
        TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
        try:
            TOKEN_PATH.chmod(0o600)
        except Exception:
            pass
        print(f"✓ token 저장: {TOKEN_PATH}", flush=True)

    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def whoami() -> Dict[str, Any]:
    """채널 정보 조회 — 인증 검증용."""
    youtube = get_authenticated_service()
    r = youtube.channels().list(part="snippet,statistics", mine=True).execute()
    items = r.get("items") or []
    if not items:
        return {"error": "no channel"}
    ch = items[0]
    return {
        "id": ch.get("id"),
        "title": ch.get("snippet", {}).get("title"),
        "description": (ch.get("snippet", {}).get("description") or "")[:200],
        "subscribers": int(ch.get("statistics", {}).get("subscriberCount", 0)),
        "video_count": int(ch.get("statistics", {}).get("videoCount", 0)),
        "view_count": int(ch.get("statistics", {}).get("viewCount", 0)),
    }


# ────────────────────────────────────────────
# 메타데이터 생성 (GPT-5.5)
# ────────────────────────────────────────────

def generate_metadata(
    topic: str,
    script_paragraph: str,
    hook: str = "",
    *,
    extra_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """topic + 대본으로 YouTube 메타데이터 생성.

    Returns: {"title": str (≤100자, ≤60자 권장), "description": str (≤5000자),
              "tags": List[str] (총 ≤500자), "category_id": str}
    """
    from todayddm_trend_factory import ask_gpt_json

    prompt = f"""
유튜브 쇼츠 영상의 메타데이터를 작성해주세요.

토픽: "{topic}"
훅: "{hook or '(없음)'}"
대본 본문:
{script_paragraph[:1500]}

조건:
- title: 60자 이내, 시청자 클릭 유도, 토픽 단어 포함. #shorts 태그는 본문 끝에. 광고성 X
- description: 200~400자, 대본 핵심 요약 + 해시태그 5~7개
- tags: 한국어 위주 8~12개. 토픽 핵심·관련 키워드. 각 태그 짧게 (2~6자)
- category_id: 24 (Entertainment) 또는 27 (Education) 또는 25 (News & Politics) 중 하나

JSON만 출력:
{{
  "title": "...",
  "description": "...",
  "tags": ["...", "..."],
  "category_id": "24"
}}
"""
    fallback = {
        "title": f"{topic[:50]} #shorts",
        "description": f"{topic}\n\n{script_paragraph[:300]}\n\n#shorts #지금뭐뜸",
        "tags": [topic[:20], "쇼츠", "shorts", "정보", "트렌드"],
        "category_id": DEFAULT_CATEGORY_ID,
    }
    data = ask_gpt_json(
        "YouTube 메타데이터 생성",
        prompt,
        model="gpt-5.5",
        # Patch #49: temperature 제거 (gpt-5.5는 default 1.0만 허용)
        fallback=fallback,
        required_keys=["title", "description", "tags"],
    )
    # 검증 + 정리
    title = str(data.get("title") or fallback["title"]).strip()
    if "#shorts" not in title.lower() and len(title) + 8 <= 100:
        title = title + " #shorts"
    title = title[:100]

    description = str(data.get("description") or fallback["description"]).strip()
    description = description[:5000]

    raw_tags = data.get("tags") or fallback["tags"]
    tags: List[str] = []
    total_chars = 0
    for t in raw_tags:
        if not isinstance(t, str):
            continue
        t = t.strip().lstrip("#")
        if not t or t in tags:
            continue
        if total_chars + len(t) + 1 > 480:  # YouTube tag 총합 ≤500자
            break
        tags.append(t)
        total_chars += len(t) + 1

    category_id = str(data.get("category_id") or DEFAULT_CATEGORY_ID).strip()
    if category_id not in ("22", "24", "25", "27"):
        category_id = DEFAULT_CATEGORY_ID

    return {
        "title": title,
        "description": description,
        "tags": tags,
        "category_id": category_id,
    }


# ────────────────────────────────────────────
# 업로드
# ────────────────────────────────────────────

def upload_video(
    video_path: Path | str,
    *,
    title: str,
    description: str,
    tags: Optional[List[str]] = None,
    category_id: str = DEFAULT_CATEGORY_ID,
    privacy: str = DEFAULT_PRIVACY,
    language: str = DEFAULT_LANGUAGE,
    progress_callback: Optional[Any] = None,
) -> Dict[str, Any]:
    """영상을 YouTube에 업로드 (resumable upload).

    Returns: {"ok": bool, "video_id": str, "url": str, "title": str, "uploaded_at": ts, ...}
    """
    from googleapiclient.http import MediaFileUpload
    from googleapiclient.errors import HttpError

    p = Path(video_path)
    if not p.exists():
        return {"ok": False, "error": f"video not found: {p}"}

    youtube = get_authenticated_service()

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": (tags or [])[:30],
            "categoryId": str(category_id),
            "defaultLanguage": language,
            "defaultAudioLanguage": language,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "embeddable": True,
            "publicStatsViewable": True,
        },
    }

    media = MediaFileUpload(
        str(p),
        chunksize=4 * 1024 * 1024,  # 4MB chunks
        resumable=True,
        mimetype="video/mp4",
    )

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )

    print(f"📤 업로드 시작: {p.name} ({p.stat().st_size/(1024*1024):.1f}MB) → '{title[:50]}'", flush=True)
    response = None
    retries = 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status and progress_callback:
                progress_callback(status.progress())
            elif status:
                print(f"  ... {int(status.progress() * 100)}%", flush=True)
        except HttpError as exc:
            if exc.resp.status in (500, 502, 503, 504) and retries < 5:
                retries += 1
                wait = 2 ** retries
                print(f"⚠️ {exc.resp.status} 일시 오류 — {wait}s 후 재시도 ({retries}/5)", flush=True)
                time.sleep(wait)
                continue
            return {"ok": False, "error": f"HttpError {exc.resp.status}: {exc}"}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    video_id = response.get("id")
    url = f"https://www.youtube.com/watch?v={video_id}"
    short_url = f"https://youtube.com/shorts/{video_id}"
    result = {
        "ok": True,
        "video_id": video_id,
        "url": url,
        "shorts_url": short_url,
        "title": title,
        "privacy": privacy,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
        "local_path": str(p),
    }
    print(f"✅ 업로드 완료: {short_url}", flush=True)
    record_upload(result)
    return result


# ────────────────────────────────────────────
# 이력·하루 분산
# ────────────────────────────────────────────

def _load_history() -> List[Dict[str, Any]]:
    if not UPLOAD_HISTORY_PATH.exists():
        return []
    try:
        data = json.loads(UPLOAD_HISTORY_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def record_upload(result: Dict[str, Any]) -> None:
    history = _load_history()
    history.append(result)
    UPLOAD_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    UPLOAD_HISTORY_PATH.write_text(
        json.dumps(history, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def can_upload_now(now: Optional[datetime] = None) -> Tuple[bool, str]:
    """일일 cap·간격 check.

    Returns: (allowed: bool, reason: str)
    """
    now = now or datetime.now()
    history = _load_history()
    today_uploads = []
    today_str = now.strftime("%Y-%m-%d")
    for h in history:
        ts = h.get("uploaded_at") or ""
        if ts.startswith(today_str) and h.get("ok"):
            today_uploads.append(h)
    if len(today_uploads) >= YT_DAILY_MAX_UPLOADS:
        return False, f"오늘 {len(today_uploads)}편 업로드됨 (cap {YT_DAILY_MAX_UPLOADS})"

    # 최근 업로드와 간격 체크
    if today_uploads:
        last = max(today_uploads, key=lambda x: x.get("uploaded_at", ""))
        try:
            last_dt = datetime.fromisoformat(last["uploaded_at"])
        except Exception:
            last_dt = None
        if last_dt:
            gap_hours = (now - last_dt).total_seconds() / 3600
            if gap_hours < YT_MIN_GAP_HOURS:
                next_ok = last_dt + timedelta(hours=YT_MIN_GAP_HOURS)
                return False, (
                    f"마지막 업로드 {gap_hours:.1f}시간 전 (최소 {YT_MIN_GAP_HOURS}h 필요). "
                    f"다음 가능 시각: {next_ok.strftime('%H:%M')}"
                )
    return True, "OK"


def upload_history_summary() -> Dict[str, Any]:
    history = _load_history()
    today_str = datetime.now().strftime("%Y-%m-%d")
    today = [h for h in history if (h.get("uploaded_at") or "").startswith(today_str) and h.get("ok")]
    return {
        "total": len(history),
        "today": len(today),
        "today_cap": YT_DAILY_MAX_UPLOADS,
        "recent": [
            {
                "title": h.get("title", "")[:60],
                "url": h.get("shorts_url") or h.get("url"),
                "uploaded_at": h.get("uploaded_at"),
            }
            for h in history[-5:]
        ],
    }


# ────────────────────────────────────────────
# CLI
# ────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description="TodayDDM YouTube 업로드 도구")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("authorize", help="첫 OAuth 인증 (브라우저 열림)")
    sub.add_parser("whoami", help="채널 정보 조회")
    sub.add_parser("history", help="업로드 이력 요약")
    up = sub.add_parser("upload", help="영상 업로드 (메타데이터 자동 생성)")
    up.add_argument("video", help="업로드할 mp4 경로")
    up.add_argument("--topic", default="", help="영상 토픽 (메타데이터 생성용)")
    up.add_argument("--title", default="", help="제목 직접 지정 (없으면 GPT 생성)")
    up.add_argument("--privacy", default=DEFAULT_PRIVACY, choices=["public", "unlisted", "private"])

    args = ap.parse_args()

    if args.cmd == "authorize":
        get_authenticated_service()
        info = whoami()
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return

    if args.cmd == "whoami":
        info = whoami()
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return

    if args.cmd == "history":
        summary = upload_history_summary()
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return

    if args.cmd == "upload":
        video_path = Path(args.video)
        if not video_path.exists():
            print(f"❌ 영상 없음: {video_path}")
            sys.exit(1)

        # 메타데이터 생성
        # Patch #58: --topic 안 주면 result_layered_*.json에서 자동 추출 (파일명 fallback 방지)
        stamp = video_path.stem.replace("todayddm_layered_", "")
        topic = args.topic
        hook_text = ""
        if not topic:
            rl_path = PROJECT_ROOT / "todayddm_resources" / f"result_layered_{stamp}.json"
            if rl_path.exists():
                try:
                    rl = json.loads(rl_path.read_text(encoding="utf-8"))
                    topic = (rl.get("topic") or "").strip()
                    hook_text = (rl.get("title") or rl.get("hook") or "").strip()
                except Exception:
                    pass
        if not topic:
            # 최후 fallback — 파일명. 단 이상한 제목 나옴 (Patch #58 경고)
            print(f"⚠️  topic 추출 실패 — 파일명 사용. --topic 인자 권장: {video_path.stem}")
            topic = video_path.stem
        title = args.title
        if not title:
            # script_paragraph 찾기 (voice_subtitles JSON에서)
            vs_path = PROJECT_ROOT / "todayddm_resources" / f"voice_subtitles_{stamp}.json"
            paragraph = ""
            if vs_path.exists():
                vs = json.loads(vs_path.read_text(encoding="utf-8"))
                paragraph = " ".join([t.get("text", "") for t in (vs.get("line_timings") or [])])
            meta = generate_metadata(topic, paragraph, hook=hook_text)
            title = meta["title"]
            description = meta["description"]
            tags = meta["tags"]
            category_id = meta["category_id"]
        else:
            description = f"{topic}\n\n#shorts"
            tags = [topic[:20], "shorts"]
            category_id = DEFAULT_CATEGORY_ID

        # 일일 cap·간격 check
        allowed, reason = can_upload_now()
        if not allowed:
            print(f"⏸ 업로드 보류: {reason}")
            sys.exit(2)

        result = upload_video(
            video_path,
            title=title,
            description=description,
            tags=tags,
            category_id=category_id,
            privacy=args.privacy,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    ap.print_help()


if __name__ == "__main__":
    main()
