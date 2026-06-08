# -*- coding: utf-8 -*-
"""TodayDDM 로컬 웹 대시보드 (Phase 1 MVP).

목적: 텔레그램 봇의 제한된 UX(긴 메시지·스크롤 지옥)를 보완해
PC 브라우저에서 후보 비교·큐 추가·영상 미리보기·작업 액션을 한 화면에서.

운영:
    venv311/bin/python -m uvicorn todayddm_web.app:app --host 127.0.0.1 --port 8765

엔드포인트:
    GET  /                       대시보드 HTML
    GET  /api/candidates         오늘 후보 (state/todayddm_candidates.json)
    GET  /api/queue              작업 큐 (job_queue.load_queue)
    POST /api/queue/add          {"selection": "1,3"} → enqueue_make_job
    POST /api/queue/clear        clear_queued_and_cancelled
    POST /api/queue/retry        retry_failed_jobs
    GET  /api/videos             todayddm_output/*.mp4 메타 + quality_report
    GET  /videos/{name}          영상 stream (FileResponse)
    POST /api/actions/{name}     collect-all|night-test|stop-all

인증:
    localhost (127.0.0.1/::1) → 인증 우회
    그 외 → 401 (Phase 3에서 Telegram initData HMAC 추가 예정)
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl

# project root를 sys.path에 추가 — 절대 import로 트렌드 팩토리 함수 재사용
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse

# 봇·CLI와 같은 함수 재사용
from job_queue import (
    cancel_job_by_id,
    clear_queued_and_cancelled,
    enqueue_make_job,
    load_queue,
    retry_failed_jobs,
)

CANDIDATES_PATH = PROJECT_ROOT / "state" / "todayddm_candidates.json"
OUTPUT_DIR = PROJECT_ROOT / "todayddm_output"
LOGS_DIR = PROJECT_ROOT / "logs"
LOGS_DIR.mkdir(exist_ok=True)

LOCALHOST_IPS = {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"}

# 액션 비동기 트리거용 lock — 중복 방지
ACTION_LOCKS: Dict[str, asyncio.Lock] = {}

# Telegram WebApp 인증 — .env에서 토큰 로드
def _bot_token() -> str:
    # 봇과 동일 .env
    env_path = PROJECT_ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
                if v:
                    return v
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def _allowed_chat_id() -> str:
    env_path = PROJECT_ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("ALLOWED_CHAT_ID="):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
                if v:
                    return v
    return os.getenv("ALLOWED_CHAT_ID", "").strip()


_BOT_TOKEN_CACHE = {"v": None, "ts": 0.0}


def _cached_bot_token() -> str:
    now = time.time()
    if _BOT_TOKEN_CACHE["v"] and (now - _BOT_TOKEN_CACHE["ts"]) < 300:
        return _BOT_TOKEN_CACHE["v"]
    v = _bot_token()
    _BOT_TOKEN_CACHE["v"] = v
    _BOT_TOKEN_CACHE["ts"] = now
    return v


def _verify_telegram_init_data(init_data: str, max_age_sec: int = 24 * 3600) -> Optional[Dict[str, Any]]:
    """Telegram WebApp initData HMAC 검증.

    공식: secret_key = HMAC_SHA256("WebAppData", BOT_TOKEN)
          data_check_string = "\\n".join(sorted(f"{k}={v}" for k,v in params if k != "hash"))
          computed_hash = HMAC_SHA256(secret_key, data_check_string).hexdigest()
          computed_hash == params["hash"] 면 통과

    추가로 auth_date 신선도(24h) + ALLOWED_CHAT_ID 매칭.
    """
    if not init_data:
        return None
    token = _cached_bot_token()
    if not token:
        return None
    try:
        # initData는 query-string. parse_qsl로 보존(공백 +로 인코딩되어도 OK)
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        return None
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None
    items = sorted(parsed.items())
    data_check_string = "\n".join(f"{k}={v}" for k, v in items)
    secret_key = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    computed = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed, received_hash):
        return None
    # auth_date 신선도
    try:
        auth_date = int(parsed.get("auth_date") or 0)
    except (TypeError, ValueError):
        auth_date = 0
    if auth_date <= 0 or (time.time() - auth_date) > max_age_sec:
        return None
    # ALLOWED_CHAT_ID 매칭 (있다면)
    allowed = _allowed_chat_id()
    if allowed:
        try:
            import json as _json
            user = _json.loads(parsed.get("user") or "{}")
            if str(user.get("id") or "") != str(allowed):
                return None
        except Exception:
            return None
    return parsed


def _local(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    return host in LOCALHOST_IPS


def _derive_web_token() -> str:
    """봇·웹앱이 동일 token 도출 — BOT_TOKEN의 sha256 prefix.

    봇 토큰 모르면 만들 수 없으므로 안전. 봇이 menu_button URL에 ?token=... append,
    웹앱이 query/header에서 검증.
    """
    bt = _cached_bot_token()
    if not bt:
        return ""
    return hashlib.sha256(("todayddm-web-dashboard|" + bt).encode("utf-8")).hexdigest()[:32]


def _guard(request: Request) -> None:
    if _local(request):
        return
    # 1) Token (봇이 URL에 박은 ?token=... 또는 X-Web-Token 헤더)
    token = request.query_params.get("token") or request.headers.get("X-Web-Token") or ""
    expected = _derive_web_token()
    if expected and token and hmac.compare_digest(token, expected):
        return
    # 2) Telegram WebApp initData (헤더 우선, 쿼리 fallback)
    init_data = request.headers.get("X-Telegram-Init-Data") or ""
    if not init_data:
        init_data = request.query_params.get("tgWebAppData") or ""
    if not init_data:
        init_data = request.cookies.get("tgInitData") or ""
    if init_data and _verify_telegram_init_data(init_data):
        return
    raise HTTPException(status_code=401, detail="auth required")


app = FastAPI(title="TodayDDM Dashboard", docs_url=None, redoc_url=None)


# ────────────────────────────────────────────
# API
# ────────────────────────────────────────────

# Patch #75: 후보 자동 백업 — 호출 시 hash 비교 후 변경됐으면 history에 저장
CANDIDATES_HISTORY_DIR = PROJECT_ROOT / "state" / "candidates_history"


def _lazy_backup_candidates() -> None:
    """todayddm_candidates.json 내용 hash가 마지막 백업과 다르면 새로 백업."""
    try:
        import json as _json
        import hashlib
        from datetime import datetime as _dt
        if not CANDIDATES_PATH.exists():
            return
        raw = CANDIDATES_PATH.read_text(encoding="utf-8")
        h = hashlib.md5(raw.encode("utf-8")).hexdigest()[:10]
        CANDIDATES_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
        # 같은 hash 파일 이미 있으면 skip
        for p in CANDIDATES_HISTORY_DIR.glob(f"*_{h}.json"):
            return
        # 후보 0개면 백업 skip
        try:
            d = _json.loads(raw)
            if not (d.get("candidates") or []):
                return
        except Exception:
            return
        # 새 백업
        stamp = _dt.now().strftime("%Y%m%d_%H%M%S")
        out = CANDIDATES_HISTORY_DIR / f"candidates_{stamp}_{h}.json"
        out.write_text(raw, encoding="utf-8")
    except Exception:
        pass


@app.get("/api/candidates")
def api_candidates(request: Request) -> JSONResponse:
    _guard(request)
    import json
    _lazy_backup_candidates()  # Patch #75: 호출 시 자동 백업
    if not CANDIDATES_PATH.exists():
        return JSONResponse({"candidates": [], "count": 0, "cluster_stats": {}})
    try:
        data = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(500, f"candidates parse error: {exc}")
    cands = data.get("candidates") or []
    # UI에 필요한 필드만 추리고 정리
    simplified = []
    for i, c in enumerate(cands, 1):
        if not isinstance(c, dict):
            continue
        simplified.append({
            "index": i,
            "topic": (c.get("topic") or "").strip(),
            "hook": (c.get("hook") or "")[:140],
            "why_hot": (c.get("why_hot") or "")[:200],
            "content_type": c.get("content_type") or "",
            "platform_signal": c.get("platform_signal") or "",
            "risk_level": c.get("risk_level") or "",
            "total_score": int(c.get("total_score") or 0),
            "viral_score": int(c.get("viral_score") or 0),
            "is_raw_source": bool(c.get("is_raw_source")),
        })
    return JSONResponse({
        "candidates": simplified,
        "count": len(simplified),
        "fetched_at": (data.get("trend_pack") or {}).get("collected_at"),
        "cluster_stats": data.get("cluster_stats") or {},
    })


# Patch #75: 지난 트렌드 후보 이력 — 백업된 candidates 목록
@app.get("/api/candidates/history")
def api_candidates_history(request: Request) -> JSONResponse:
    """백업된 candidates 파일 목록 (stamp + 후보 수 + 첫 토픽 미리보기)."""
    _guard(request)
    import json as _json
    if not CANDIDATES_HISTORY_DIR.exists():
        return JSONResponse({"history": []})
    out = []
    for p in sorted(CANDIDATES_HISTORY_DIR.glob("candidates_*.json"),
                    key=lambda x: x.stat().st_mtime, reverse=True)[:30]:
        try:
            d = _json.loads(p.read_text(encoding="utf-8"))
            cands = d.get("candidates") or []
            stamp = p.stem.replace("candidates_", "").rsplit("_", 1)[0]
            preview = (cands[0].get("topic") if cands else "")[:50]
            out.append({
                "stamp": stamp,
                "file": p.name,
                "mtime": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                "count": len(cands),
                "preview": preview,
            })
        except Exception:
            continue
    return JSONResponse({"history": out})


@app.get("/api/candidates/history/{stamp}")
def api_candidates_history_detail(request: Request, stamp: str) -> JSONResponse:
    """특정 백업의 후보 전체 목록 (현재 /api/candidates 와 동일 구조)."""
    _guard(request)
    import json as _json
    # 안전 검증
    if "/" in stamp or ".." in stamp:
        raise HTTPException(400, "invalid stamp")
    matches = list(CANDIDATES_HISTORY_DIR.glob(f"candidates_{stamp}_*.json"))
    if not matches:
        raise HTTPException(404, "history not found")
    try:
        data = _json.loads(matches[0].read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(500, f"parse error: {exc}")
    cands = data.get("candidates") or []
    simplified = []
    for i, c in enumerate(cands, 1):
        if not isinstance(c, dict):
            continue
        simplified.append({
            "index": i,
            "topic": (c.get("topic") or "").strip(),
            "hook": (c.get("hook") or "")[:140],
            "why_hot": (c.get("why_hot") or "")[:200],
            "content_type": c.get("content_type") or "",
            "risk_level": c.get("risk_level") or "",
            "total_score": c.get("total_score") or 0,
            "viral_score": c.get("viral_score") or 0,
            "is_raw_source": c.get("is_raw_source", False),
        })
    return JSONResponse({"candidates": simplified, "count": len(simplified), "stamp": stamp})


# Patch #75-B: 지난 후보를 큐에 추가 (즉시 영상 제작)
@app.post("/api/candidates/history/{stamp}/make")
async def api_candidates_history_make(request: Request, stamp: str) -> JSONResponse:
    """백업된 candidates_*.json을 candidates 위치에 복원 후 큐에 작업 추가.
    body: {selection: "1" or "1,3,5"}
    """
    _guard(request)
    import json as _json
    body = await request.json()
    selection = str(body.get("selection") or "").strip()
    if not selection:
        raise HTTPException(400, "selection required")
    if "/" in stamp or ".." in stamp:
        raise HTTPException(400, "invalid stamp")
    matches = list(CANDIDATES_HISTORY_DIR.glob(f"candidates_{stamp}_*.json"))
    if not matches:
        raise HTTPException(404, "history not found")
    # 1) 현재 candidates 백업 보존 (lazy_backup 한 번 호출)
    _lazy_backup_candidates()
    # 2) 선택된 history → state/todayddm_candidates.json에 복원
    try:
        raw = matches[0].read_text(encoding="utf-8")
        CANDIDATES_PATH.write_text(raw, encoding="utf-8")
    except Exception as exc:
        raise HTTPException(500, f"restore failed: {exc}")
    # 3) 큐에 작업 추가
    try:
        result = enqueue_make_job(selection, force_pd_review=False)
    except Exception as exc:
        raise HTTPException(500, f"enqueue failed: {exc}")
    return JSONResponse({"ok": True, "result": result, "restored_stamp": stamp})


@app.get("/api/candidates/{idx}")
def api_candidate_detail(request: Request, idx: int) -> JSONResponse:
    """Patch #17: 한 후보의 전체 raw 데이터 (search queries, scores, why_hot 등)."""
    _guard(request)
    import json
    if not CANDIDATES_PATH.exists():
        raise HTTPException(404, "no candidates file")
    try:
        data = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(500, f"parse error: {exc}")
    cands = data.get("candidates") or []
    if idx < 1 or idx > len(cands):
        raise HTTPException(404, f"index out of range (1~{len(cands)})")
    c = cands[idx - 1]
    if not isinstance(c, dict):
        raise HTTPException(500, "invalid candidate")
    # 노이즈 필드 제거 + 정렬된 형태로
    def _norm(v: Any) -> Any:
        if isinstance(v, (list, tuple)):
            return [x for x in v if x not in (None, "", [])]
        return v
    cleaned: Dict[str, Any] = {}
    for k in [
        "topic", "hook", "why_hot", "freshness_reason", "platform_signal",
        "content_type", "viewer_click_reason", "retention_device",
        "comment_trigger", "safe_angle", "risk_level",
        "article_search_queries", "real_scene_search_queries",
        "visual_search_queries", "pexels_queries",
        "must_extract", "must_avoid",
        "total_score", "viral_score", "freshness_score", "platform_score",
        "ctr_score", "resource_score", "youtube_view_score",
        "youtube_comment_score", "youtube_recency_score",
        "youtube_velocity_score", "youtube_metric_score",
        "stock_friendly", "needs_exact_person_footage",
        "is_raw_source",
    ]:
        if k in c:
            cleaned[k] = _norm(c[k])
    cleaned["index"] = idx
    return JSONResponse(cleaned)


def _resolve_topic_from_selection(selection: str) -> str:
    """Patch #50-D: selection 번호 ("1" 또는 "1,3") → candidates.json에서 토픽 이름 추출.

    job_queue에는 selection 번호만 저장되므로 화면 표시용 토픽은 별도 매핑이 필요.
    """
    try:
        import json as _json
        from pathlib import Path as _Path
        sel = str(selection or "").strip()
        if not sel:
            return ""
        first_num = sel.split(",")[0].strip()
        if not first_num.isdigit():
            return ""
        idx = int(first_num) - 1  # 1-based → 0-based
        if idx < 0:
            return ""
        p = _Path("state/todayddm_candidates.json")
        if not p.exists():
            return ""
        d = _json.loads(p.read_text(encoding="utf-8"))
        cands = d.get("candidates") or d.get("items") or (d if isinstance(d, list) else [])
        if not isinstance(cands, list) or idx >= len(cands):
            return ""
        c = cands[idx]
        if not isinstance(c, dict):
            return ""
        topic = c.get("topic") or c.get("topic_name") or c.get("title") or ""
        return str(topic).strip()
    except Exception:
        return ""


def _load_pipeline_progress() -> Dict[str, Any]:
    """Patch #50: pipeline_stage.json 읽어서 RUNNING job 진행 상황 반환.

    stage 이름 → 한국어 label + 예상 진행률(0~100) 매핑.
    elapsed 너무 오래되면 stale로 간주.
    """
    try:
        import json as _json
        from pathlib import Path as _Path
        import time as _time
        p = _Path(os.getenv("PIPELINE_STAGE_FILE", "state/pipeline_stage.json"))
        if not p.exists():
            return {}
        data = _json.loads(p.read_text(encoding="utf-8"))
        updated_ts = float(data.get("updated_ts") or 0)
        # Patch #61: stale 검출 강화 — 영상 만들기 stage는 ~30초마다 갱신되므로
        # 3분 이상 갱신 없으면 stale로 간주 (이전 30분 너무 길어서 잔재 표시됨)
        if _time.time() - updated_ts > 180:
            return {}
        # stage가 명시적으로 "idle" 또는 "done"이면 표시 안 함
        stage_raw = str(data.get("stage") or "")
        if stage_raw in ("idle", "done", "finished", "complete"):
            return {}
        elapsed = float(data.get("elapsed") or 0)
        stage = str(data.get("stage") or "")
        detail = str(data.get("detail") or "")
        # stage → label + 진행률 추정 (영상 1편 평균 ~600s 기준)
        STAGE_MAP = {
            "init": ("초기화", 1),
            "openai": ("GPT 호출", 10),
            "step1": ("후보 수집", 15),
            "step2": ("PD 검수", 22),
            "step3": ("스크립트", 30),
            "step4": ("시각 자산", 40),
            "step5": ("B-roll select", 48),
            "step6": ("B-roll collect", 50),
            "step7": ("렌더 시작", 55),
            "scene_detect": ("컷 분리", 60),
            "youtube_aroll": ("YouTube 다운로드", 50),
            "render": ("렌더 합성", 70),
            "moviepy_encode": ("MP4 인코딩", 85),
            "validate_mp4": ("MP4 검증", 95),
            "quality_report": ("품질 보고서", 97),
            "telegram": ("텔레그램 전송", 99),
            "broll_retag": ("B-roll 재태깅", 30),
        }
        # 가장 구체적인 prefix 매칭
        label = ""
        pct_guess = 0
        for key, (lab, pct) in STAGE_MAP.items():
            if stage.startswith(key):
                label = lab
                pct_guess = pct
                break
        if not label:
            label = stage[:32]
            # elapsed 기반 fallback (10분 = 600s 기준)
            pct_guess = min(95, int(elapsed / 600 * 100))
        # 실제 진행률은 elapsed 기반과 stage 기반 중 큰 값 (단조 증가)
        elapsed_pct = min(95, int(elapsed / 600 * 100))
        pct = max(pct_guess, elapsed_pct)
        # ETA: 10분 기준 남은 시간 (대략)
        eta_sec = max(0, int(600 - elapsed))
        return {
            "stage": stage,
            "stage_label": label,
            "detail": detail[:80],
            "elapsed_sec": int(elapsed),
            "eta_sec": eta_sec,
            "progress_pct": pct,
            "updated_ts": updated_ts,
        }
    except Exception:
        return {}


@app.get("/api/queue")
def api_queue(request: Request) -> JSONResponse:
    _guard(request)
    q = load_queue()
    jobs = q.get("jobs") or []
    buckets: Dict[str, List[Dict[str, Any]]] = {
        "running": [], "queued": [], "success": [], "failed": [], "cancelled": []
    }
    # Patch #50: pipeline_stage.json 한번만 읽어서 RUNNING 카드에 attach
    pipeline_progress = _load_pipeline_progress()
    for j in jobs:
        if not isinstance(j, dict):
            continue
        st = str(j.get("status", "")).lower()
        if st not in buckets:
            continue
        topic_name = j.get("topic_name") or j.get("topic") or ""
        selection_val = j.get("selection") or ""
        # Patch #50-D: topic_name 비어있으면 selection 번호로 candidates.json에서 매핑
        if not topic_name and selection_val:
            topic_name = _resolve_topic_from_selection(selection_val)
        # Patch #71: phantom success 검출 — success인데 mp4 파일 없으면 failed로 표시
        if st == "success":
            vp = (j.get("video_path") or "").strip()
            if not vp or not Path(vp).exists():
                st = "failed"
                if not j.get("error"):
                    j["error"] = "영상 파일 누락 (phantom success — gpt-5.5 에러 후 fallback)"
        item = {
            "id": j.get("id"),
            "status": st,
            "topic_name": topic_name,
            "selection": selection_val,
            "created_at": j.get("created_at") or "",
            "started_at": j.get("started_at") or "",
            "finished_at": j.get("finished_at") or "",
            "video_path": j.get("video_path") or "",
            "error": (j.get("error") or "")[:200],
        }
        if st == "running" and pipeline_progress:
            item["progress"] = pipeline_progress  # Patch #50: stage/elapsed/eta/pct
        buckets[st].append(item)
    # Patch #74: mp4 파일 기반 success 보강 — job_queue 안 거친 영상도 success_recent에 표시
    try:
        import json as _json
        from datetime import datetime as _dt
        # 이미 success_recent에 있는 stamp set
        existing_stamps = set()
        for s in buckets["success"]:
            vp = (s.get("video_path") or "")
            if vp:
                fname = vp.split("/")[-1]
                stamp = fname.replace("todayddm_layered_", "").replace(".mp4", "")
                existing_stamps.add(stamp)
        # mp4 파일들 검사
        for p in OUTPUT_DIR.glob("todayddm_layered_*.mp4"):
            if p.name.startswith("._") or ".tmp" in p.name:
                continue
            stamp = p.stem.replace("todayddm_layered_", "")
            if stamp in existing_stamps:
                continue
            # 토픽 추출
            topic = ""
            rl_path = PROJECT_ROOT / "todayddm_resources" / f"result_layered_{stamp}.json"
            if rl_path.exists():
                try:
                    rl = _json.loads(rl_path.read_text(encoding="utf-8"))
                    topic = (rl.get("topic") or "").strip()
                except Exception:
                    pass
            if not topic:
                topic = "(독립 생성 영상)"
            # mtime 기반 finished_at
            ft = _dt.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            buckets["success"].append({
                "id": f"file-{stamp}",
                "status": "success",
                "topic_name": topic,
                "selection": "",
                "created_at": ft,
                "started_at": ft,
                "finished_at": ft,
                "video_path": str(p),
                "error": "",
            })
    except Exception:
        pass

    # 최근 success 10개만 노출
    buckets["success"] = sorted(buckets["success"], key=lambda x: x["finished_at"], reverse=True)[:10]
    buckets["failed"] = sorted(buckets["failed"], key=lambda x: x["finished_at"], reverse=True)[:10]
    return JSONResponse({
        "running": buckets["running"],
        "queued": buckets["queued"],
        "success_recent": buckets["success"],
        "failed_recent": buckets["failed"],
        "background_actions": _load_background_actions(),  # Patch #51: 수집·야간 진행률
        "updated_at": q.get("updated_at"),
    })


@app.post("/api/queue/add")
async def api_queue_add(request: Request) -> JSONResponse:
    _guard(request)
    body = await request.json()
    selection = str(body.get("selection") or "").strip()
    if not selection:
        raise HTTPException(400, "selection required (e.g. '1' or '1,3,5')")
    force_pd = bool(body.get("force_pd_review"))
    try:
        result = enqueue_make_job(selection, force_pd_review=force_pd)
    except Exception as exc:
        raise HTTPException(500, f"enqueue failed: {exc}")
    return JSONResponse({"ok": True, "result": result})


@app.post("/api/queue/clear")
def api_queue_clear(request: Request) -> JSONResponse:
    _guard(request)
    n, msg = clear_queued_and_cancelled()
    return JSONResponse({"ok": True, "cleared": n, "message": msg})


@app.post("/api/queue/retry")
def api_queue_retry(request: Request) -> JSONResponse:
    _guard(request)
    n, msg = retry_failed_jobs()
    return JSONResponse({"ok": True, "retried": n, "message": msg})


# Patch #54: 개별 작업 취소 (queued + running 모두 지원)
@app.post("/api/queue/cancel")
async def api_queue_cancel(request: Request) -> JSONResponse:
    _guard(request)
    body = await request.json()
    job_id = str(body.get("id") or "").strip()
    if not job_id:
        raise HTTPException(400, "id required")
    ok, msg = cancel_job_by_id(job_id)
    return JSONResponse({"ok": ok, "message": msg})


# Patch #66: YouTube 업로드 — 웹 대시보드에서 직접
_YT_UPLOAD_LOCK = asyncio.Lock()
_YT_UPLOAD_STATE: Dict[str, Dict[str, Any]] = {}  # stamp → {status, started_ts, result}


@app.post("/api/videos/upload")
async def api_videos_upload(request: Request) -> JSONResponse:
    """대시보드의 최근 영상 카드에서 직접 YouTube 업로드 시작.
    - body: {stamp: "20260605_174651", privacy: "public" | "unlisted"}
    - 백그라운드 task로 실행 (UI는 status 폴링)
    """
    _guard(request)
    body = await request.json()
    stamp = str(body.get("stamp") or "").strip()
    privacy = str(body.get("privacy") or "public").strip().lower()
    if not stamp:
        raise HTTPException(400, "stamp required")
    if privacy not in ("public", "unlisted", "private"):
        privacy = "public"
    video_path = PROJECT_ROOT / "todayddm_output" / f"todayddm_layered_{stamp}.mp4"
    if not video_path.exists():
        raise HTTPException(404, f"video not found: {video_path.name}")

    # cap 체크 — 실패 시 status에 박지 않고 즉시 reject
    try:
        from todayddm_youtube_uploader import can_upload_now as _cap
        allowed, reason = _cap()
    except Exception as exc:
        allowed, reason = False, f"uploader import 실패: {exc}"
    if not allowed:
        return JSONResponse({"ok": False, "blocked": True, "message": reason})

    # 이미 같은 stamp 업로드 중이면 거절
    cur = _YT_UPLOAD_STATE.get(stamp)
    if cur and cur.get("status") == "uploading":
        return JSONResponse({"ok": False, "message": f"이미 업로드 중: {stamp}"})

    _YT_UPLOAD_STATE[stamp] = {
        "status": "uploading",
        "privacy": privacy,
        "started_ts": time.time(),
        "video_path": str(video_path),
    }

    async def _bg_upload():
        try:
            loop = asyncio.get_running_loop()

            def _do():
                import json as _json
                from todayddm_youtube_uploader import generate_metadata, upload_video
                # Patch #58: result_layered에서 topic 자동 추출
                topic = ""
                hook = ""
                paragraph = ""
                rl_path = PROJECT_ROOT / "todayddm_resources" / f"result_layered_{stamp}.json"
                if rl_path.exists():
                    try:
                        rl = _json.loads(rl_path.read_text(encoding="utf-8"))
                        topic = str(rl.get("topic") or "").strip()
                        hook = str(rl.get("title") or rl.get("hook") or "").strip()
                    except Exception:
                        pass
                vs_path = PROJECT_ROOT / "todayddm_resources" / f"voice_subtitles_{stamp}.json"
                if vs_path.exists():
                    try:
                        vs = _json.loads(vs_path.read_text(encoding="utf-8"))
                        paragraph = " ".join(
                            [t.get("text", "") for t in (vs.get("line_timings") or [])]
                        )
                    except Exception:
                        pass
                if not topic:
                    topic = "TodayDDM"
                meta = generate_metadata(topic, paragraph, hook=hook)
                return upload_video(
                    video_path,
                    title=meta["title"],
                    description=meta["description"],
                    tags=meta["tags"],
                    category_id=meta["category_id"],
                    privacy=privacy,
                )

            result = await loop.run_in_executor(None, _do)
            _YT_UPLOAD_STATE[stamp] = {
                "status": "success" if result.get("ok") else "failed",
                "privacy": privacy,
                "started_ts": _YT_UPLOAD_STATE.get(stamp, {}).get("started_ts"),
                "finished_ts": time.time(),
                "result": result,
            }
        except Exception as exc:
            _YT_UPLOAD_STATE[stamp] = {
                "status": "failed",
                "privacy": privacy,
                "started_ts": _YT_UPLOAD_STATE.get(stamp, {}).get("started_ts"),
                "finished_ts": time.time(),
                "error": f"{type(exc).__name__}: {exc}",
            }

    asyncio.create_task(_bg_upload())
    return JSONResponse({"ok": True, "status": "uploading", "stamp": stamp})


@app.get("/api/videos/upload/status")
def api_videos_upload_status(request: Request) -> JSONResponse:
    """현재 진행 중·최근 완료된 업로드 상태 반환."""
    _guard(request)
    # 1시간 이상 묵은 항목은 제거 (메모리 정리)
    now = time.time()
    stale = [k for k, v in _YT_UPLOAD_STATE.items()
             if (v.get("finished_ts") or v.get("started_ts") or 0) < now - 3600]
    for k in stale:
        _YT_UPLOAD_STATE.pop(k, None)
    return JSONResponse({"states": _YT_UPLOAD_STATE})


@app.get("/api/videos")
def api_videos(request: Request) -> JSONResponse:
    _guard(request)
    import json as _json
    videos = []
    if not OUTPUT_DIR.exists():
        return JSONResponse({"videos": []})
    for p in sorted(OUTPUT_DIR.glob("*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True)[:12]:
        if p.name.startswith("._"):
            continue
        qreport_path = p.with_suffix("").with_name(p.stem + "_quality_report.json")
        grade = None
        weighted = None
        topic = None
        if qreport_path.exists():
            try:
                qr = _json.loads(qreport_path.read_text(encoding="utf-8"))
                grade = qr.get("grade") or qr.get("quality_grade")
                weighted = qr.get("weighted_score") or qr.get("score")
                topic = qr.get("topic") or qr.get("topic_name")
            except Exception:
                pass
        # Patch #69: topic 없으면 result_layered_*.json에서 추출 (파일명 fallback 방지)
        if not topic:
            stamp = p.stem.replace("todayddm_layered_", "")
            rl_path = PROJECT_ROOT / "todayddm_resources" / f"result_layered_{stamp}.json"
            if rl_path.exists():
                try:
                    rl = _json.loads(rl_path.read_text(encoding="utf-8"))
                    topic = (rl.get("topic") or rl.get("title") or "").strip() or None
                except Exception:
                    pass
        videos.append({
            "name": p.name,
            "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
            "mtime": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            "url": f"/videos/{p.name}",
            "topic": topic or "(제목 없음)",  # Patch #69: 파일명 표시 X
            "grade": grade,
            "weighted_score": weighted,
        })
    return JSONResponse({"videos": videos})


@app.get("/videos/{name}")
def stream_video(request: Request, name: str):
    _guard(request)
    # 경로 우회 방지
    if "/" in name or ".." in name:
        raise HTTPException(400, "invalid name")
    p = OUTPUT_DIR / name
    if not p.exists() or not p.is_file():
        raise HTTPException(404, "video not found")
    return FileResponse(str(p), media_type="video/mp4")


@app.post("/api/actions/{name}")
async def api_actions(request: Request, name: str) -> JSONResponse:
    _guard(request)
    name = name.lower().strip()
    valid = {"collect-all", "night-test", "stop-all"}
    if name not in valid:
        raise HTTPException(400, f"unknown action: {name}")
    lock = ACTION_LOCKS.setdefault(name, asyncio.Lock())
    if lock.locked():
        return JSONResponse({"ok": False, "message": f"{name} 이미 실행 중"})
    async def _runner():
        async with lock:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            log = LOGS_DIR / f"web_action_{name}_{ts}.log"
            # Patch #51: action status 파일에 시작 기록 (대시보드 진행률 표시용)
            _write_action_status(name, "running", str(log), ts)
            cmd: List[str]
            python = str(PROJECT_ROOT / "venv311" / "bin" / "python")
            cli = str(PROJECT_ROOT / "todayddm_cli.py")
            if name == "collect-all":
                cmd = [python, cli, "--mode", "collect-all"]
            elif name == "night-test":
                cmd = [
                    python, cli, "--mode", "night-render-test",
                    "--max-count", "1", "--min-score", "50",
                    "--allow-medium-risk", "true", "--refresh",
                ]
            else:  # stop-all
                cmd = [python, cli, "--mode", "kill-all"]
            try:
                with log.open("w", encoding="utf-8") as fh:
                    proc = await asyncio.create_subprocess_exec(
                        *cmd, stdout=fh, stderr=fh, cwd=str(PROJECT_ROOT)
                    )
                    rc = await proc.wait()
                _write_action_status(name, "completed", str(log), ts, exit_code=rc)
            except Exception as exc:
                _write_action_status(name, "failed", str(log), ts, error=str(exc))
                raise
    asyncio.create_task(_runner())
    return JSONResponse({"ok": True, "message": f"{name} 시작됨 (백그라운드)"})


# Patch #51: action 상태 영구 기록 (web 재시작 시에도 유지)
def _write_action_status(name: str, status: str, log_path: str, ts: str,
                          exit_code: Optional[int] = None, error: str = "") -> None:
    try:
        import json as _json
        from pathlib import Path as _Path
        import time as _time
        p = _Path("state/web_actions.json")
        p.parent.mkdir(parents=True, exist_ok=True)
        cur = {}
        if p.exists():
            try:
                cur = _json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                cur = {}
        entry = {
            "status": status,
            "log_path": log_path,
            "started_ts": cur.get(name, {}).get("started_ts") if status != "running" else _time.time(),
            "updated_ts": _time.time(),
            "ts_label": ts,
        }
        if status == "running":
            entry["started_ts"] = _time.time()
        else:
            entry["finished_ts"] = _time.time()
            if exit_code is not None:
                entry["exit_code"] = exit_code
        if error:
            entry["error"] = error[:200]
        cur[name] = entry
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(_json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _load_background_actions() -> List[Dict[str, Any]]:
    """Patch #51: 백그라운드 action(collect-all 등) 진행 상태 반환."""
    try:
        import json as _json
        from pathlib import Path as _Path
        import time as _time
        p = _Path("state/web_actions.json")
        if not p.exists():
            return []
        data = _json.loads(p.read_text(encoding="utf-8"))
        out = []
        # action 라벨 매핑
        LABELS = {
            "collect-all": "🔥 트렌드 수집",
            "night-test": "🌙 야간 테스트",
            "stop-all": "🛑 중지",
        }
        for name, entry in (data or {}).items():
            if entry.get("status") != "running":
                continue
            started_ts = float(entry.get("started_ts") or 0)
            if not started_ts:
                continue
            elapsed = int(_time.time() - started_ts)
            # 1시간 넘으면 stale로 간주
            if elapsed > 3600:
                continue
            # 로그 파일 최근 line — 진행 detail
            log_path = entry.get("log_path") or ""
            detail = ""
            try:
                if log_path and _Path(log_path).exists():
                    # 가장 마지막 의미있는 line (stage 또는 진행 라인)
                    with open(log_path, "rb") as fh:
                        fh.seek(0, 2)
                        sz = fh.tell()
                        fh.seek(max(0, sz - 8192))
                        tail = fh.read().decode("utf-8", errors="ignore")
                    lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
                    # 의미있는 lines 우선 (이모지 + [stage])
                    for ln in reversed(lines[-30:]):
                        if any(tag in ln for tag in ("[", "🔥", "🤖", "📊", "🎬", "✅", "♻️", "stage=")):
                            detail = ln[:80]
                            break
                    if not detail and lines:
                        detail = lines[-1][:80]
            except Exception:
                pass
            # collect-all 예상 시간 ~120초, night-test ~600초
            eta_total = 120 if name == "collect-all" else 600
            eta_sec = max(0, eta_total - elapsed)
            pct = min(95, int(elapsed / eta_total * 100))
            out.append({
                "name": name,
                "label": LABELS.get(name, name),
                "status": "running",
                "started_ts": started_ts,
                "elapsed_sec": elapsed,
                "eta_sec": eta_sec,
                "progress_pct": pct,
                "detail": detail,
            })
        return out
    except Exception:
        return []


# ────────────────────────────────────────────
# 대시보드 HTML
# ────────────────────────────────────────────

INDEX_HTML = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>TodayDDM Dashboard</title>
<script src="https://cdn.tailwindcss.com"></script>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
/* Patch #67/#68/#79: 흑백 + 레드 액센트 (이모지 단색·강조만 빨강) */
:root, :root[data-theme] {
  --yt-bg:        #0f0f0f !important;
  --yt-surface:   #1a1a1a !important;   /* Patch #79: 더 어둡게 */
  --yt-elevated:  #2a1a1a !important;   /* Patch #79: 빨강 톤 살짝 */
  --yt-border:    #303030 !important;
  --yt-text:      #f1f1f1 !important;
  --yt-text-dim:  #999999 !important;
  --yt-accent:    #ff3333 !important;   /* Patch #79: 파랑 → 빨강 */
  --yt-red:       #cc0000 !important;
  --yt-red-bright: #ff0000 !important;
  --yt-red-soft:  rgba(204,0,0,0.15) !important;
  /* Telegram WebApp이 자동 주입하는 변수 override */
  --tg-theme-bg-color: #0f0f0f !important;
  --tg-theme-text-color: #f1f1f1 !important;
  --tg-theme-hint-color: #aaaaaa !important;
  --tg-theme-secondary-bg-color: #212121 !important;
  color-scheme: dark !important;
}
html, body {
  background: #0f0f0f !important;
  color: #f1f1f1 !important;
  font-family: 'Roboto', -apple-system, BlinkMacSystemFont, 'Pretendard', 'Segoe UI', system-ui, sans-serif;
}
.yt-surface  { background: var(--yt-surface); }
.yt-elevated { background: var(--yt-elevated); }
.yt-border   { border-color: var(--yt-border); }
.yt-text-dim { color: var(--yt-text-dim); }
.yt-row { transition: background 0.12s; }
.yt-row:hover { background: var(--yt-elevated); }
/* Patch #79: 강조사항만 레드, 나머지 흑백 */
.yt-btn-primary { background: #cc0000; color: #fff; font-weight: 500; }
.yt-btn-primary:hover { background: #ff0000; }
.yt-btn-secondary { background: #1a1a1a; color: #f1f1f1; border: 1px solid #303030; }
.yt-btn-secondary:hover { background: #2a1a1a; border-color: #cc0000; }
.yt-btn-red { background: #cc0000; color: #fff; font-weight: 500; }
.yt-btn-red:hover { background: #ff0000; }
.yt-btn-ghost { background: transparent; color: #f1f1f1; border: 1px solid #303030; }
.yt-btn-ghost:hover { background: #1a1a1a; }
.yt-chip { background: #1a1a1a; color: #aaa; font-size: 11px; padding: 2px 8px; border-radius: 9999px; border: 1px solid #303030; }
.yt-chip-red { background: var(--yt-red-soft); color: #ff6666; font-size: 11px; padding: 2px 8px; border-radius: 9999px; border: 1px solid #cc0000; }
.yt-chip-success { background: #1a1a1a; color: #aaa; }
.yt-chip-warn    { background: #1a1a1a; color: #aaa; }
.yt-chip-error   { background: var(--yt-red-soft); color: #ff6666; }
.yt-link { color: #ff3333; text-decoration: underline; }
.yt-link:hover { color: #ff6666; }
.yt-divider { border-color: #303030; }
/* Patch #79: 강조 좌측 보더 (실패 + 진행 카드 통일) */
.yt-row-accent { border-left: 3px solid #cc0000; padding-left: 8px; }
/* Patch #79: 단색 이모지 (색깔 제거, 흰색만) */
.icon-mono { filter: grayscale(1) brightness(2); display: inline-block; }
/* 강조 텍스트 빨강 */
.accent-red { color: #ff3333; font-weight: 500; }
.accent-bright { color: #fff; font-weight: 600; }

/* Patch #69: 모든 tailwind 색상 클래스 → 흑백 통일 (overwrite) */
.bg-emerald-700, .bg-emerald-600, .bg-emerald-500,
.bg-emerald-700\/40, .bg-emerald-700\/70, .bg-emerald-900\/30,
.bg-blue-700, .bg-blue-700\/70, .bg-blue-600, .bg-blue-500\/15,
.bg-amber-700, .bg-amber-700\/40, .bg-amber-900\/20, .bg-amber-900\/30,
.bg-orange-900\/30, .bg-orange-500,
.bg-zinc-700, .bg-zinc-600 { background-color: #272727 !important; color: #f1f1f1 !important; }
.bg-zinc-700:hover, .bg-zinc-600:hover, .hover\:bg-zinc-600:hover, .hover\:bg-emerald-600:hover { background-color: #3f3f3f !important; }
.bg-zinc-800, .bg-zinc-800\/60, .bg-zinc-900, .bg-zinc-950\/60, .bg-zinc-950\/80 { background-color: #212121 !important; }
.bg-black\/60, .bg-black\/80 { background-color: #0f0f0f !important; }
.text-emerald-300, .text-emerald-400, .text-emerald-500, .text-emerald-200,
.text-amber-300, .text-amber-400, .text-amber-200,
.text-orange-300, .text-orange-400,
.text-blue-300, .text-blue-400,
.text-zinc-300, .text-zinc-200, .text-zinc-100 { color: #f1f1f1 !important; }
.text-zinc-400, .text-zinc-500 { color: #aaaaaa !important; }
.border-emerald-500, .border-emerald-700\/40 { border-color: #f1f1f1 !important; }
.border-orange-700\/40, .border-zinc-800, .border-zinc-700 { border-color: #303030 !important; }
/* 빨강은 위험 액션(중지·취소·실패)만 유지 */
.bg-red-700, .bg-red-700\/40, .bg-red-700\/70 { background-color: #cc0000 !important; color: #fff !important; }
.bg-red-700:hover, .hover\:bg-red-700:hover, .hover\:bg-red-700\/70:hover { background-color: #ff0000 !important; }
.text-red-100, .text-red-200 { color: #fff !important; }
.text-red-400 { color: #ff6b6b !important; }
.bg-red-900\/30 { background-color: #2a0a0a !important; }
.scroll-x { overflow-x: auto; scrollbar-width: thin; }
.scroll-x::-webkit-scrollbar { height: 6px; }
.scroll-x::-webkit-scrollbar-thumb { background: #303030; border-radius: 3px; }
.card-hover { transition: transform 0.15s, box-shadow 0.15s, background 0.12s; }
.card-hover:hover { background: var(--yt-elevated); }
.spin { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
/* 영상 thumb 9:16 — Patch #68 모바일 더 작게 + 토픽 공간 확보 */
.thumb-9-16 {
  aspect-ratio: 9/16;
  width: 56px;
  background: #000;
  border-radius: 4px;
  overflow: hidden;
  flex-shrink: 0;
  position: relative;
}
@media (min-width: 640px) {
  .thumb-9-16 { width: 90px; }
}
.thumb-9-16 video { width: 100%; height: 100%; object-fit: cover; pointer-events: none; }
.thumb-9-16 .thumb-overlay {
  position: absolute; bottom: 2px; right: 2px;
  background: rgba(0,0,0,0.8); color: #fff;
  font-size: 10px; padding: 0 3px; border-radius: 2px;
}
.thumb-9-16::after {
  content: '▶';
  position: absolute; top: 50%; left: 50%;
  transform: translate(-50%, -50%);
  color: rgba(255,255,255,0.85);
  font-size: 20px;
  pointer-events: none;
  text-shadow: 0 1px 4px rgba(0,0,0,0.7);
}
/* 토픽 줄바꿈 (모바일에서 truncate 대신 2줄) */
.topic-clamp {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: keep-all;
  line-height: 1.35;
}
/* 영상 모달 — 모바일 fullscreen + controls */
#vid-modal { background: rgba(0,0,0,0.95) !important; }
#vid-player {
  background: #000;
  max-width: 100vw;
  max-height: 80vh;
  width: auto;
  height: 70vh;
}
</style>
</head>
<body class="min-h-screen" style="background: var(--yt-bg); color: var(--yt-text);">

<!-- 디버그 banner (안 동작하면 즉시 원인 파악) -->
<div id="diag-banner" class="bg-amber-700 text-white text-xs px-3 py-1 hidden">
  <span id="diag-banner-text">진단 중...</span>
  <button onclick="$('diag-banner').classList.add('hidden')" class="float-right">✕</button>
</div>

<header class="border-b yt-border yt-surface sticky top-0 z-20">
  <div class="max-w-7xl mx-auto px-4 py-3 flex items-center justify-between flex-wrap gap-2">
    <div class="flex items-center gap-3">
      <div class="text-xl font-semibold flex items-center gap-1.5">
        <span style="color: var(--yt-red-bright); font-size: 1.4em;">▶</span>
        <span>TodayDDM Studio</span>
      </div>
      <span id="status-badge" class="yt-chip">대기</span>
    </div>
    <div class="flex gap-2 text-sm flex-wrap">
      <button onclick="trigger('collect-all', '트렌드 수집')" class="px-3 py-1.5 rounded yt-btn-secondary">수집</button>
      <button onclick="trigger('night-test', '야간 테스트')" class="px-3 py-1.5 rounded yt-btn-secondary">야간</button>
      <button onclick="trigger('stop-all', '중지', true)" class="px-3 py-1.5 rounded yt-btn-ghost">중지</button>
      <button onclick="refreshAll()" class="px-3 py-1.5 rounded yt-btn-primary">새로고침</button>
    </div>
  </div>
  <nav class="border-t yt-border yt-surface">
    <div class="max-w-7xl mx-auto px-4 flex gap-1 overflow-x-auto scroll-x">
      <button data-tab-btn="dashboard" class="tab-btn px-4 py-2 text-sm border-b-2 whitespace-nowrap" style="border-color: var(--yt-red-bright); color: var(--yt-red-bright);">대시보드</button>
      <button data-tab-btn="analytics" class="tab-btn px-4 py-2 text-sm border-b-2 border-transparent text-zinc-400 hover:text-white whitespace-nowrap">분석</button>
      <button data-tab-btn="studio" class="tab-btn px-4 py-2 text-sm border-b-2 border-transparent text-zinc-400 hover:text-white whitespace-nowrap">제작 도구</button>
      <button data-tab-btn="system" class="tab-btn px-4 py-2 text-sm border-b-2 border-transparent text-zinc-400 hover:text-white whitespace-nowrap">시스템</button>
    </div>
  </nav>
</header>

<main class="max-w-7xl mx-auto px-4 py-6 space-y-8" data-tab="dashboard">

  <!-- 후보 섹션 -->
  <section>
    <div class="flex items-baseline justify-between mb-3">
      <h2 class="text-lg font-semibold"><span class="accent-red">●</span> 오늘 후보 <span id="cand-count" class="text-zinc-400 text-sm font-normal"></span></h2>
      <div class="flex items-center gap-2">
        <button onclick="openHistory()" class="text-xs px-2 py-1 rounded yt-btn-secondary">📋 지난 후보</button>
        <span id="cand-time" class="text-xs text-zinc-500"></span>
      </div>
    </div>
    <div id="cand-grid" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
      <div class="text-zinc-500 col-span-full text-center py-8">로딩 중...</div>
    </div>
  </section>

  <!-- Patch #75: 지난 후보 모달 -->
  <div id="hist-modal" class="hidden fixed inset-0 z-30 flex items-center justify-center p-4" style="background: rgba(0,0,0,0.85);" onclick="closeHistory(event)">
    <div class="w-full max-w-3xl rounded p-4 max-h-[85vh] overflow-y-auto" style="background: var(--yt-surface); border: 1px solid var(--yt-border);" onclick="event.stopPropagation()">
      <div class="flex items-center justify-between mb-3">
        <h3 class="text-lg font-semibold">📋 지난 트렌드 후보</h3>
        <button onclick="closeHistory()" class="px-3 py-1 rounded yt-btn-secondary text-sm">✕ 닫기</button>
      </div>
      <div id="hist-list" class="space-y-2 mb-3">
        <div class="text-zinc-500 text-center py-4">로딩 중...</div>
      </div>
      <div id="hist-detail" class="hidden">
        <div class="flex items-center justify-between mb-2 pt-2 border-t yt-border">
          <h4 class="text-sm font-semibold" id="hist-detail-title">후보 목록</h4>
          <button onclick="closeDetail()" class="text-xs yt-text-dim">↩ 목록으로</button>
        </div>
        <div id="hist-detail-cands" class="space-y-2"></div>
      </div>
    </div>
  </div>

  <!-- 큐 섹션 -->
  <section>
    <div class="flex items-baseline justify-between mb-3">
      <h2 class="text-lg font-semibold"><span class="accent-red">●</span> 작업 큐</h2>
      <div class="flex gap-2 text-xs">
        <button onclick="queueClear()" class="px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">대기 비우기</button>
        <button onclick="queueRetry()" class="px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">실패 재시도</button>
      </div>
    </div>
    <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
      <div class="bg-zinc-800/60 rounded p-3">
        <div class="text-xs uppercase accent-red mb-2"><span style="font-size:14px;">▶</span> 진행 중 <span id="run-count"></span></div>
        <div id="run-list" class="space-y-1 text-sm">—</div>
      </div>
      <div class="bg-zinc-800/60 rounded p-3">
        <div class="text-xs uppercase yt-text-dim mb-2">○ 대기 <span id="q-count"></span></div>
        <div id="q-list" class="space-y-1 text-sm">—</div>
      </div>
      <div class="bg-zinc-800/60 rounded p-3">
        <div class="text-xs uppercase yt-text-dim mb-2">✓ 최근 성공</div>
        <div id="ok-list" class="space-y-1 text-sm">—</div>
      </div>
      <div class="bg-zinc-800/60 rounded p-3">
        <div class="text-xs uppercase accent-red mb-2">× 최근 실패</div>
        <div id="fail-list" class="space-y-1 text-sm">—</div>
      </div>
    </div>
  </section>

  <!-- 영상 섹션 -->
  <section>
    <h2 class="text-lg font-semibold mb-3"><span class="accent-red">●</span> 최근 영상</h2>
    <!-- Patch #67: YT Studio 콘텐츠 페이지 스타일 — 행 단위 리스트 -->
    <div id="vid-grid" class="flex flex-col gap-0 rounded overflow-hidden yt-border border">
      <div class="text-zinc-500 col-span-full text-center py-8">로딩 중...</div>
    </div>
  </section>

  <!-- 실시간 로그 (Patch #18) -->
  <section>
    <details class="bg-zinc-800/40 rounded">
      <summary class="cursor-pointer px-3 py-2 select-none flex items-center justify-between">
        <span class="font-semibold">📜 실시간 로그</span>
        <span id="log-status" class="text-xs text-zinc-500">중지됨</span>
      </summary>
      <div class="p-3 border-t border-zinc-700">
        <div class="flex gap-2 items-center mb-2">
          <select id="log-source" class="bg-zinc-900 border border-zinc-700 rounded px-2 py-1 text-sm">
            <option value="worker">worker (job-worker)</option>
            <option value="bot">bot (텔레그램)</option>
            <option value="cloudflared">cloudflared (터널)</option>
            <option value="web">web (FastAPI)</option>
          </select>
          <button onclick="startLog()" class="px-3 py-1 rounded bg-emerald-700 hover:bg-emerald-600 text-sm">▶ 시작</button>
          <button onclick="stopLog()" class="px-3 py-1 rounded bg-zinc-700 hover:bg-zinc-600 text-sm">■ 중지</button>
          <button onclick="clearLog()" class="px-3 py-1 rounded bg-zinc-700 hover:bg-zinc-600 text-sm">🧹</button>
        </div>
        <pre id="log-panel" class="bg-black/80 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight" style="min-height: 80px"></pre>
      </div>
    </details>
  </section>

  <!-- 모달: 후보 상세 (Patch #17) -->
  <div id="cand-modal" class="hidden fixed inset-0 z-30 bg-black/80 flex items-center justify-center p-4" onclick="closeCand(event)">
    <div class="bg-zinc-900 rounded-lg max-w-xl w-full max-h-[90vh] overflow-y-auto p-6" onclick="event.stopPropagation()">
      <div class="flex items-start justify-between mb-3">
        <h3 id="cand-title" class="text-xl font-bold flex-1"></h3>
        <button onclick="closeCand()" class="text-zinc-400 hover:text-white text-2xl leading-none ml-2">×</button>
      </div>
      <div id="cand-body" class="space-y-3 text-sm"></div>
      <div class="mt-4 flex gap-2">
        <button id="cand-make-btn" class="flex-1 px-3 py-2 rounded bg-emerald-700 hover:bg-emerald-600">🎬 큐에 추가</button>
        <button onclick="closeCand()" class="px-3 py-2 rounded bg-zinc-700 hover:bg-zinc-600">닫기</button>
      </div>
    </div>
  </div>

  <!-- 모달: 영상 재생 -->
  <div id="vid-modal" class="hidden fixed inset-0 z-30 bg-black/80 flex items-center justify-center p-4" onclick="closeVid(event)">
    <div class="max-w-md w-full" onclick="event.stopPropagation()">
      <video id="vid-player" controls autoplay class="w-full rounded shadow-2xl bg-black"></video>
      <button onclick="closeVid()" class="mt-3 w-full px-3 py-2 rounded bg-zinc-700 hover:bg-zinc-600">닫기</button>
    </div>
  </div>

  <!-- 토스트 -->
  <div id="toast" class="hidden fixed bottom-4 right-4 z-40 px-4 py-3 rounded shadow-xl text-sm"></div>

</main>

<!-- 분석 탭 -->
<main class="max-w-7xl mx-auto px-4 py-6 space-y-6 hidden" data-tab="analytics">
  <h2 class="text-lg font-semibold">분석 / 리포트</h2>
  <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🏆 품질 리포트</span>
        <button onclick="fetchAnalytics('quality_report', 'an-quality')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="an-quality" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">📊 일일 운영 요약</span>
        <button onclick="fetchAnalytics('daily_summary', 'an-daily')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="an-daily" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🎙️ TTS 분석</span>
        <button onclick="fetchAnalytics('tts_analysis', 'an-tts')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="an-tts" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🧠 Retention 분석</span>
        <button onclick="fetchAnalytics('retention', 'an-ret')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="an-ret" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">💬 CTA 분석</span>
        <button onclick="fetchAnalytics('cta', 'an-cta')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="an-cta" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🔥 쇼츠 전략 추천</span>
        <button onclick="fetchAnalytics('strategy', 'an-strat')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="an-strat" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
  </div>
</main>

<!-- 제작 도구 탭 -->
<main class="max-w-7xl mx-auto px-4 py-6 space-y-6 hidden" data-tab="studio">
  <h2 class="text-lg font-semibold">제작 도구</h2>
  <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🎬 Scene 테스트</span>
        <div class="flex gap-1">
          <input id="st-idx" type="number" min="1" placeholder="후보 #" class="bg-zinc-900 border border-zinc-700 rounded px-2 py-1 text-xs w-20">
          <button onclick="studioRun('scene_test', 'st-result', $('st-idx').value)" class="text-xs px-2 py-1 rounded bg-emerald-700 hover:bg-emerald-600">실행</button>
        </div>
      </div>
      <pre id="st-result" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(후보 # 입력 후 실행)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🎞️ Scene 계획 (최근)</span>
        <button onclick="studioRun('scene_plan', 'st-plan')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="st-plan" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🎞️ B-roll 현황</span>
        <button onclick="studioRun('broll_summary', 'st-broll')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="st-broll" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🎯 B-roll 선택 테스트</span>
        <div class="flex gap-1">
          <input id="bp-q" type="text" placeholder="쿼리" class="bg-zinc-900 border border-zinc-700 rounded px-2 py-1 text-xs w-32">
          <button onclick="studioRun('broll_pick_test', 'st-pick', $('bp-q').value)" class="text-xs px-2 py-1 rounded bg-emerald-700 hover:bg-emerald-600">실행</button>
        </div>
      </div>
      <pre id="st-pick" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(쿼리 입력 후 실행)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🧠 B-roll 재태깅</span>
        <button onclick="studioRun('broll_retag', 'st-retag')" class="text-xs px-2 py-1 rounded bg-amber-700 hover:bg-amber-600">실행 (오래 걸림)</button>
      </div>
      <pre id="st-retag" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(실행 시 백그라운드)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">📈 Stock 준비 상태</span>
        <button onclick="studioRun('stock_status', 'st-stock')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="st-stock" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
  </div>
</main>

<!-- 시스템 탭 -->
<main class="max-w-7xl mx-auto px-4 py-6 space-y-6 hidden" data-tab="system">
  <h2 class="text-lg font-semibold">시스템</h2>

  <div class="bg-zinc-800/60 rounded-lg p-4">
    <div class="flex items-center justify-between mb-2">
      <span class="font-semibold">🔋 가동 상태 (LaunchAgent)</span>
      <button onclick="loadSysAgents()" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">↻</button>
    </div>
    <div id="sys-agents" class="grid grid-cols-1 md:grid-cols-2 gap-2 text-sm">(로딩)</div>
  </div>

  <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">📊 DB 요약</span>
        <button onclick="sysRun('db_summary', 'sys-db')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="sys-db" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">🧬 채널 프로필</span>
        <button onclick="sysRun('channel_profile', 'sys-ch')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="sys-ch" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">📅 업로드 계획</span>
        <button onclick="sysRun('channel_plan', 'sys-plan')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="sys-plan" class="bg-black/60 text-emerald-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
    <div class="bg-zinc-800/60 rounded-lg p-4">
      <div class="flex items-center justify-between mb-2">
        <span class="font-semibold">⚠️ 최근 실패 로그</span>
        <button onclick="sysRun('failure_log', 'sys-fail')" class="text-xs px-2 py-1 rounded bg-zinc-700 hover:bg-zinc-600">불러오기</button>
      </div>
      <pre id="sys-fail" class="bg-black/60 text-red-200 text-xs p-2 rounded max-h-72 overflow-auto font-mono leading-tight">(불러오기 클릭)</pre>
    </div>
  </div>
</main>

<script>
const $ = (id) => document.getElementById(id);

function toast(msg, type='info') {
  // Patch #70: YouTube 스타일 토스트 — 화면 상단·중앙, 검정 박스, 흰 텍스트, 좌측 아이콘
  const t = $('toast');
  const icon = type === 'error' ? '⚠' : type === 'ok' ? '✓' : 'ℹ';
  const iconColor = type === 'error' ? '#ff6b6b' : '#f1f1f1';
  t.className = 'fixed top-20 left-1/2 z-50 px-5 py-3 rounded shadow-2xl text-sm font-medium flex items-center gap-3';
  t.style.cssText = `transform: translateX(-50%); background: #272727; color: #f1f1f1; border: 1px solid #303030; min-width: 280px; max-width: 90vw;`;
  t.innerHTML = `<span style="color:${iconColor}; font-size: 18px;">${icon}</span><span>${msg}</span>`;
  t.classList.remove('hidden');
  // 진행 표시 (error는 더 길게)
  const ms = type === 'error' ? 6000 : 3500;
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => t.classList.add('hidden'), ms);
}

// Telegram WebApp 컨텍스트 감지 + token (봇이 URL에 박음) 추출
const TG = window.Telegram?.WebApp;
if (TG) {
  try {
    TG.expand(); TG.ready();
    // Patch #68: 텔레그램 미니앱 헤더·배경 색을 YouTube Studio 검정으로 강제
    try { TG.setHeaderColor('#0f0f0f'); } catch(_) {}
    try { TG.setBackgroundColor('#0f0f0f'); } catch(_) {}
    try { TG.setBottomBarColor && TG.setBottomBarColor('#0f0f0f'); } catch(_) {}
  } catch(_) {}
}
const TG_INIT = TG?.initData || '';
// 서버가 HTML 응답 시 인증 통과한 클라이언트면 인라인으로 박아둠
const INLINE_TOKEN = "__INLINE_TOKEN__";
const URL_TOKEN = (INLINE_TOKEN && !INLINE_TOKEN.startsWith("__")) ? INLINE_TOKEN
                  : (new URLSearchParams(location.search).get('token') || '');

async function api(method, url, body) {
  const opt = { method, headers: { 'Content-Type': 'application/json' } };
  if (URL_TOKEN) opt.headers['X-Web-Token'] = URL_TOKEN;
  if (TG_INIT) opt.headers['X-Telegram-Init-Data'] = TG_INIT;
  if (body) opt.body = JSON.stringify(body);
  const r = await fetch(url, opt);
  if (r.status === 401) throw new Error('인증 실패 (token/Telegram WebApp/localhost 중 하나 필요)');
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

function gradeColor(g) {
  // Patch #69: YouTube 흑백 톤 — 모든 Grade 동일한 회색 chip
  return 'yt-chip';
}

function scoreBadge(s) {
  const n = Number(s) || 0;
  if (n >= 70) return 'bg-emerald-600';
  if (n >= 55) return 'bg-blue-600';
  if (n >= 40) return 'bg-amber-600';
  return 'bg-zinc-600';
}

async function loadCandidates() {
  try {
    const d = await api('GET', '/api/candidates');
    $('cand-count').textContent = d.count ? `· ${d.count}개` : '';
    $('cand-time').textContent = d.fetched_at ? `수집: ${d.fetched_at}` : '';
    const grid = $('cand-grid');
    if (!d.candidates.length) {
      grid.innerHTML = '<div class="text-zinc-500 col-span-full text-center py-8">후보 없음. <button onclick="trigger(\\'collect-all\\', \\'🔥 트렌드 수집\\')" class="underline">지금 수집</button></div>';
      return;
    }
    grid.innerHTML = d.candidates.map(c => `
      <div class="card-hover bg-zinc-800 rounded-lg p-4 flex flex-col">
        <div class="flex items-start justify-between gap-2 mb-2">
          <span class="text-xs px-2 py-0.5 rounded ${c.is_raw_source ? 'bg-zinc-600' : 'yt-chip'}">${c.is_raw_source ? 'RAW' : 'GPT'}</span>
          <span class="text-xs px-2 py-0.5 rounded text-white ${scoreBadge(c.total_score)}">${c.total_score}점</span>
        </div>
        <div class="font-semibold mb-1">#${c.index} ${escapeHtml(c.topic.slice(0,60))}</div>
        <div class="text-sm text-zinc-400 mb-2 line-clamp-2">${escapeHtml(c.hook || c.why_hot.slice(0,80))}</div>
        <div class="flex gap-1.5 text-xs text-zinc-500 mb-3">
          ${c.content_type ? `<span>${escapeHtml(c.content_type)}</span>` : ''}
          ${c.risk_level ? `<span>· ${escapeHtml(c.risk_level)}</span>` : ''}
        </div>
        <div class="flex gap-2 mt-auto">
          <button onclick="queueAdd(${c.index})" class="flex-1 px-3 py-1.5 rounded bg-emerald-700 hover:bg-emerald-600 text-sm">▶ 제작</button>
          <button onclick="showDetail(${c.index})" class="px-2 py-1.5 rounded bg-zinc-700 hover:bg-zinc-600 text-sm">상세</button>
        </div>
      </div>
    `).join('');
  } catch (e) { toast('후보 로드 실패: '+e.message, 'error'); }
}

async function loadQueue() {
  try {
    const d = await api('GET', '/api/queue');
    $('run-count').textContent = d.running.length ? `(${d.running.length})` : '';
    $('q-count').textContent = d.queued.length ? `(${d.queued.length})` : '';

    // Patch #51: 백그라운드 action (수집·야간 등) 카드 — RUNNING 영역에 같이 표시
    const bgActions = (d.background_actions || []).map(a => {
      const pct = Math.max(0, Math.min(100, a.progress_pct || 0));
      const elMin = Math.floor((a.elapsed_sec||0) / 60);
      const elSec = (a.elapsed_sec||0) % 60;
      const etaMin = Math.floor((a.eta_sec||0) / 60);
      const detail = a.detail ? escapeHtml(a.detail) : '';
      return `<div class="bg-orange-900/30 border border-orange-700/40 px-3 py-2 rounded mb-2">
        <div class="flex items-center justify-between">
          <div class="text-orange-300 font-medium">${escapeHtml(a.label || a.name)}</div>
          <div class="text-xs text-orange-400 font-semibold">${pct}%</div>
        </div>
        ${detail ? `<div class="text-xs text-zinc-300 mt-1 truncate" title="${detail}">${detail}</div>` : ''}
        <div class="w-full bg-zinc-800 rounded-full h-1.5 mt-1.5 overflow-hidden">
          <div class="bg-orange-500 h-1.5 rounded-full" style="width:${pct}%; transition: width 0.5s ease"></div>
        </div>
        <div class="text-xs text-zinc-400 mt-1">⏱ ${elMin}분 ${elSec}초 경과 · ETA ~${etaMin}분</div>
      </div>`;
    }).join('');
    const totalRunning = d.running.length + (d.background_actions || []).length;
    $('run-count').textContent = totalRunning ? `(${totalRunning})` : '';
    const runJobsHTML = d.running.map(j => {
      const p = j.progress || null;
      const titleTxt = escapeHtml(j.topic_name || j.selection || (j.id||'').slice(0,8));
      const _safeTitle = JSON.stringify(j.topic_name || j.selection || '');
      const cancelBtn = `<button onclick='cancelJob(${JSON.stringify(j.id)}, ${_safeTitle})' class="text-xs px-2 py-0.5 rounded bg-red-700/40 hover:bg-red-700/70 text-red-100" title="작업 중단">✕ 중단</button>`;
      if (!p) {
        return `<div class="bg-emerald-900/30 px-2 py-1 rounded">
          <div class="flex items-center justify-between gap-2">
            <div class="flex-1 min-w-0">▶ <span class="accent-red">${titleTxt}</span></div>
            ${cancelBtn}
          </div>
          <div class="text-xs text-zinc-500">${j.started_at}</div>
        </div>`;
      }
      const pct = Math.max(0, Math.min(100, p.progress_pct || 0));
      const elMin = Math.floor((p.elapsed_sec||0) / 60);
      const elSec = (p.elapsed_sec||0) % 60;
      const etaMin = Math.floor((p.eta_sec||0) / 60);
      const stageLabel = escapeHtml(p.stage_label || p.stage || '');
      const detail = p.detail ? `· ${escapeHtml(p.detail)}` : '';
      return `<div class="bg-emerald-900/30 px-3 py-2 rounded">
        <div class="flex items-center justify-between gap-2">
          <div class="flex-1 min-w-0">▶ <span class="accent-red">${titleTxt}</span></div>
          <div class="flex items-center gap-2 flex-shrink-0">
            <div class="text-xs text-emerald-400 font-semibold">${pct}%</div>
            ${cancelBtn}
          </div>
        </div>
        <div class="text-xs text-emerald-200 mt-1">${stageLabel} ${detail}</div>
        <div class="w-full bg-zinc-800 rounded-full h-1.5 mt-1.5 overflow-hidden">
          <div class="bg-emerald-500 h-1.5 rounded-full" style="width:${pct}%; transition: width 0.5s ease"></div>
        </div>
        <div class="text-xs text-zinc-400 mt-1">⏱ ${elMin}분 ${elSec}초 경과 · ETA ~${etaMin}분 · 시작 ${j.started_at}</div>
      </div>`;
    }).join('');
    $('run-list').innerHTML = totalRunning
      ? (bgActions + runJobsHTML)
      : '<div class="text-zinc-500">없음</div>';
    $('q-list').innerHTML = d.queued.length
      ? d.queued.map(j => {
          const titleTxt = escapeHtml(j.topic_name || j.selection || (j.id||'').slice(0,8));
          const _qSafeTitle = JSON.stringify(j.topic_name || j.selection || '');
          const cancelBtn = `<button onclick='cancelJob(${JSON.stringify(j.id)}, ${_qSafeTitle})' class="text-xs px-2 py-0.5 rounded bg-red-700/40 hover:bg-red-700/70 text-red-100" title="대기 취소">✕</button>`;
          return `<div class="bg-amber-900/20 px-2 py-1 rounded">
            <div class="flex items-center justify-between gap-2">
              <div class="flex-1 min-w-0">⏳ ${titleTxt}</div>
              ${cancelBtn}
            </div>
            <div class="text-xs text-zinc-500">${j.created_at}</div>
          </div>`;
        }).join('')
      : '<div class="text-zinc-500">없음</div>';
    $('ok-list').innerHTML = d.success_recent.length
      ? d.success_recent.slice(0,5).map(j => `<div class="text-zinc-300 text-xs">✓ ${escapeHtml((j.topic_name || j.selection).slice(0,50))} <span class="text-zinc-500">${j.finished_at}</span></div>`).join('')
      : '<div class="text-zinc-500">없음</div>';
    // Patch #79: 실패 원인 카테고리 — 단색 심볼 (이모지 X)
    function classifyError(err) {
      const e = String(err || '').toLowerCase();
      if (!e) return { icon: '?', label: '원인 불명', detail: '에러 메시지 없음' };
      if (e.includes('phantom') || e.includes('temperature') || e.includes('gpt-5.5 에러')) {
        return { icon: '×', label: 'GPT API 에러', detail: 'gpt-5.5 + temperature 호환 문제 (Patch #46-B 적용 전)' };
      }
      if (e.includes('pd 차단') || e.includes('pd_block') || e.includes('pd_score')) {
        return { icon: '×', label: 'PD 검수 차단', detail: '품질 점수 미달 (pd_score < 60)' };
      }
      if (e.includes('영상 파일 누락')) {
        return { icon: '×', label: '영상 파일 없음', detail: '대본 생성 실패로 영상 미생성' };
      }
      if (e.includes('fallback')) {
        return { icon: '×', label: 'GPT fallback', detail: 'GPT 응답 실패 → 빈 대본 → 영상 미생성' };
      }
      if (e.includes('cancelled') || e.includes('취소') || e.includes('killed')) {
        return { icon: '–', label: '사용자 취소', detail: '수동 중단' };
      }
      if (e.includes('timeout')) {
        return { icon: '×', label: '타임아웃', detail: '제한 시간 초과' };
      }
      if (e.includes('traceback') || e.includes('exception') || e.includes('error:')) {
        return { icon: '×', label: '코드 에러', detail: '내부 예외 (개발자 확인 필요)' };
      }
      return { icon: '×', label: '기타', detail: err.slice(0, 80) };
    }
    $('fail-list').innerHTML = d.failed_recent.length
      ? d.failed_recent.slice(0,5).map(j => {
          const cls = classifyError(j.error);
          const title = escapeHtml((j.topic_name || j.selection || '').slice(0,42));
          const time = (j.finished_at || '').slice(11, 16);  // HH:MM
          return `<div class="rounded p-2 mb-1.5" style="background: var(--yt-elevated); border-left: 2px solid #ff6b6b;">
            <div class="flex items-start justify-between gap-2 mb-0.5">
              <div class="text-xs font-medium truncate flex-1">${title}</div>
              <div class="text-xs yt-text-dim flex-shrink-0">${time}</div>
            </div>
            <div class="text-xs flex items-center gap-1.5" style="color:#ff9999;" title="${escapeHtml(j.error || '')}">
              <span>${cls.icon}</span>
              <span class="font-medium">${cls.label}</span>
              <span class="yt-text-dim truncate">— ${escapeHtml(cls.detail)}</span>
            </div>
          </div>`;
        }).join('')
      : '<div class="text-zinc-500">없음</div>';

    const busy = d.running.length + d.queued.length;
    const badge = $('status-badge');
    if (busy > 0) {
      badge.className = 'text-xs px-2 py-1 rounded-full bg-amber-700/40 text-amber-300';
      badge.textContent = `⚙️ ${d.running.length} 실행 / ${d.queued.length} 대기`;
    } else {
      badge.className = 'text-xs px-2 py-1 rounded-full bg-emerald-700/40 text-emerald-300';
      badge.textContent = '✓ idle';
    }
  } catch (e) { toast('큐 로드 실패: '+e.message, 'error'); }
}

async function loadVideos() {
  try {
    const d = await api('GET', '/api/videos');
    // Patch #66: 업로드 진행 상태 같이 불러옴
    let upStates = {};
    try {
      const us = await api('GET', '/api/videos/upload/status');
      upStates = us.states || {};
    } catch(_) {}
    const grid = $('vid-grid');
    if (!d.videos.length) {
      grid.innerHTML = '<div class="text-zinc-500 col-span-full text-center py-8">완성된 영상 없음</div>';
      return;
    }
    // Patch #67: YouTube Studio 콘텐츠 페이지 스타일 — 행 단위 리스트
    grid.innerHTML = d.videos.map((v, idx) => {
      const fname = (v.url||'').split('/').pop() || '';
      const stamp = fname.replace(/^todayddm_layered_/, '').replace(/\.mp4$/, '');
      const upState = upStates[stamp];
      // Patch #79: 가시성 — 단색 심볼 + 텍스트만 (이모지 X)
      let visibility = '<span class="yt-text-dim">— 미게시</span>';
      if (upState && upState.status === 'success') {
        const priv = upState.privacy || 'public';
        if (priv === 'public') { visibility = '<span class="accent-red">● 공개</span>'; }
        else if (priv === 'unlisted') { visibility = '<span>○ 일부 공개</span>'; }
      } else if (upState && upState.status === 'uploading') {
        const el = Math.floor((Date.now()/1000 - upState.started_ts) || 0);
        visibility = `<span class="accent-red">↑ 업로드 중 ${el}s</span>`;
      } else if (upState && upState.status === 'failed') {
        visibility = `<span class="yt-chip-error">업로드 실패</span>`;
      }
      const ytUrl = upState && upState.status === 'success'
        ? ((upState.result || {}).shorts_url || (upState.result || {}).url || '')
        : '';
      // 액션 (게시 = 레드 primary, Unlisted = 보더 ghost)
      const actionsHTML = upState && upState.status === 'uploading'
        ? `<div class="text-xs yt-text-dim">처리 중…</div>`
        : (ytUrl
            ? `<a href="${ytUrl}" target="_blank" class="px-3 py-1.5 rounded yt-btn-primary text-xs">YouTube</a>`
            : `<button onclick="uploadVideo('${stamp}', 'public')" class="px-3 py-1.5 rounded yt-btn-primary text-xs">게시</button>
               <button onclick="uploadVideo('${stamp}', 'unlisted')" class="px-2 py-1.5 rounded yt-btn-ghost text-xs">비공개</button>`
          );
      const isLast = idx === d.videos.length - 1;
      return `
      <div class="yt-row flex items-center gap-3 px-3 py-3 ${isLast ? '' : 'border-b yt-border'}">
        <!-- 9:16 thumbnail (videoclip) -->
        <div class="thumb-9-16" onclick="playVid('${v.url}')" style="cursor:pointer;">
          <video src="${v.url}" muted preload="metadata" playsinline></video>
          <div class="thumb-overlay">${v.size_mb}MB</div>
        </div>
        <!-- 토픽 + 메타 — Patch #68: truncate → 2줄 clamp -->
        <div class="flex-1 min-w-0">
          <div class="text-sm font-medium topic-clamp" title="${escapeHtml(v.topic)}">${escapeHtml(v.topic)}</div>
          <div class="text-xs yt-text-dim mt-0.5 flex flex-wrap items-center gap-2">
            <!-- Patch #82 (2026-06-07): visIcon 변수 정의 누락으로 ReferenceError -> loadVideos 통째 catch.
                 사용자에게 "영상 로드 실패" 토스트만 계속 표시되던 버그. Patch #79 이모지 simplification 시
                 정의 삭제했는데 참조는 남긴 잔재. visibility에 이미 텍스트가 들어있어 제거.
                 NOTE: JS template literal 안 HTML 주석에서도 \${...} 평가되므로 달러 제거 필수. -->
            <span>${visibility}</span>
            <span>·</span>
            <span>${v.mtime}</span>
            ${v.grade ? `<span>·</span><span class="px-1.5 py-0.5 rounded text-xs ${gradeColor(v.grade)}">${escapeHtml(v.grade)}</span>` : ''}
            ${v.weighted_score ? `<span>·</span><span>점수 ${v.weighted_score}</span>` : ''}
          </div>
        </div>
        <!-- 액션 -->
        <div class="flex gap-1 flex-shrink-0">
          ${actionsHTML}
          <a href="${v.url}" download class="px-2 py-1.5 rounded text-xs" style="background: var(--yt-elevated); color: var(--yt-text);" title="다운로드">⬇</a>
        </div>
      </div>`;
    }).join('');
  } catch (e) { toast('영상 로드 실패: '+e.message, 'error'); }
}

// Patch #66: 영상 카드의 ✅ Public / 🔒 Unlisted 버튼 핸들러
async function uploadVideo(stamp, privacy) {
  if (!stamp) return;
  const label = privacy === 'public' ? '공개(Public)' : '비공개 링크(Unlisted)';
  if (!confirm(`${stamp} 영상을 ${label}로 YouTube에 업로드할까요?`)) return;
  try {
    const r = await api('POST', '/api/videos/upload', { stamp, privacy });
    if (r.blocked) {
      toast(`⏰ ${r.message}`, 'error');
      return;
    }
    toast(`📤 업로드 시작: ${stamp} (${privacy})`, 'ok');
    // 3초마다 상태 갱신
    const poll = setInterval(async () => {
      try {
        const us = await api('GET', '/api/videos/upload/status');
        const st = (us.states || {})[stamp];
        if (st && st.status !== 'uploading') {
          clearInterval(poll);
          if (st.status === 'success') {
            const url = (st.result || {}).shorts_url || (st.result || {}).url || '';
            toast(`✅ 업로드 완료${url ? ' · ' + url : ''}`, 'ok');
          } else {
            toast(`⚠️ 업로드 실패: ${st.error || '?'}`, 'error');
          }
          loadVideos();  // 카드 갱신
        } else {
          loadVideos();  // 진행 표시 갱신
        }
      } catch(_) {}
    }, 3000);
    // 30분 후 자동 종료
    setTimeout(() => clearInterval(poll), 30 * 60 * 1000);
  } catch (e) { toast('업로드 요청 실패: '+e.message, 'error'); }
}

// Patch #75: 지난 후보 모달 핸들러
async function openHistory() {
  $('hist-modal').classList.remove('hidden');
  $('hist-detail').classList.add('hidden');
  $('hist-list').classList.remove('hidden');
  $('hist-list').innerHTML = '<div class="text-zinc-500 text-center py-4">로딩 중...</div>';
  try {
    const r = await api('GET', '/api/candidates/history');
    const list = r.history || [];
    if (!list.length) {
      $('hist-list').innerHTML = '<div class="text-zinc-500 text-center py-4">백업된 지난 후보가 없습니다.<br><span class="text-xs">트렌드 수집을 하면 자동으로 백업됩니다.</span></div>';
      return;
    }
    $('hist-list').innerHTML = list.map(h => `
      <button onclick="openHistoryDetail('${h.stamp}', ${JSON.stringify(h.preview).replace(/"/g, '&quot;')})" class="w-full text-left rounded p-3 yt-elevated hover:opacity-80 transition">
        <div class="flex items-center justify-between">
          <span class="text-sm font-medium">${h.mtime}</span>
          <span class="text-xs yt-chip">${h.count}개 후보</span>
        </div>
        <div class="text-xs yt-text-dim mt-1 truncate">${escapeHtml(h.preview || '(미리보기 없음)')}</div>
      </button>
    `).join('');
  } catch (e) { toast('이력 로드 실패: '+e.message, 'error'); }
}
function closeHistory(e) {
  if (e && e.target.id !== 'hist-modal') return;
  $('hist-modal').classList.add('hidden');
}
function closeDetail() {
  $('hist-detail').classList.add('hidden');
  $('hist-list').classList.remove('hidden');
}
async function openHistoryDetail(stamp, preview) {
  $('hist-list').classList.add('hidden');
  $('hist-detail').classList.remove('hidden');
  $('hist-detail-title').textContent = stamp;
  $('hist-detail-cands').innerHTML = '<div class="text-zinc-500 text-center py-4">로딩 중...</div>';
  try {
    const r = await api('GET', '/api/candidates/history/'+stamp);
    const cands = r.candidates || [];
    if (!cands.length) {
      $('hist-detail-cands').innerHTML = '<div class="text-zinc-500">후보 없음</div>';
      return;
    }
    $('hist-detail-cands').innerHTML = cands.map(c => `
      <div class="rounded p-3 yt-elevated">
        <div class="flex items-start justify-between gap-2 mb-1">
          <div class="text-sm font-medium flex-1">#${c.index} ${escapeHtml(c.topic)}</div>
          <span class="yt-chip">${c.total_score}점</span>
        </div>
        <div class="text-xs yt-text-dim mb-2 line-clamp-2">${escapeHtml(c.hook)}</div>
        <button onclick="makeFromHistory('${stamp}', '${c.index}', ${JSON.stringify(c.topic).replace(/"/g, '&quot;')})" class="w-full px-3 py-1.5 rounded yt-btn-primary text-xs">🎬 이 후보로 영상 제작</button>
      </div>
    `).join('');
  } catch (e) {
    $('hist-detail-cands').innerHTML = '<div class="text-red-300">에러: '+e.message+'</div>';
  }
}
async function makeFromHistory(stamp, idx, topic) {
  if (!confirm(`"${topic.slice(0,40)}" 영상을 큐에 추가할까요?\n\n⚠️ 현재 오늘 후보가 이 지난 후보로 교체됩니다.`)) return;
  try {
    const r = await api('POST', `/api/candidates/history/${stamp}/make`, { selection: String(idx) });
    if (r.ok) {
      toast(`🎬 큐에 추가됨: #${idx}`, 'ok');
      closeHistory();
      loadCandidates();
      loadQueue();
    } else {
      toast('추가 실패', 'error');
    }
  } catch (e) { toast('실패: '+e.message, 'error'); }
}

function playVid(url) {
  // Patch #68: 텔레그램 미니앱에서 video 자동재생 + 토큰 인증
  const player = $('vid-player');
  const modal = $('vid-modal');
  if (!url) return;
  // URL에 token 붙임 (텔레그램 미니앱 인증 통과)
  const sep = url.includes('?') ? '&' : '?';
  const urlWithAuth = URL_TOKEN ? `${url}${sep}token=${URL_TOKEN}` : url;
  player.muted = false;
  player.src = urlWithAuth;
  player.removeAttribute('poster');
  modal.classList.remove('hidden');
  // play() promise 처리 — 자동재생 차단 시 muted 후 재시도
  const pp = player.play();
  if (pp && pp.catch) {
    pp.catch(() => {
      player.muted = true;
      player.play().catch(() => {});
    });
  }
}
function closeVid(e) {
  if (e && e.target.id !== 'vid-modal') return;
  $('vid-modal').classList.add('hidden');
  $('vid-player').pause();
  $('vid-player').src = '';
}

// Patch #17: 후보 상세
async function showDetail(idx) {
  try {
    const d = await api('GET', `/api/candidates/${idx}`);
    $('cand-title').textContent = `#${idx} ${d.topic || ''}`;
    const SCORE_KEYS = [
      ['total_score', '종합'],
      ['viral_score', '바이럴'],
      ['freshness_score', '신선도'],
      ['platform_score', '플랫폼'],
      ['ctr_score', 'CTR'],
      ['resource_score', '자료'],
      ['youtube_view_score', 'YT 조회'],
      ['youtube_comment_score', 'YT 댓글'],
      ['youtube_recency_score', 'YT 최근성'],
      ['youtube_velocity_score', 'YT 속도'],
    ];
    const scoresHtml = SCORE_KEYS
      .filter(([k]) => d[k] !== undefined && d[k] !== 0)
      .map(([k, label]) => `<span class="inline-block bg-zinc-700 rounded px-2 py-0.5 text-xs mr-1 mb-1">${label} ${d[k]}</span>`)
      .join('');
    const listHtml = (label, arr, color = 'zinc') => {
      if (!arr || !arr.length) return '';
      const tag = arr.map(x => `<span class="inline-block bg-${color}-700/40 text-${color}-200 rounded px-2 py-0.5 text-xs mr-1 mb-1">${escapeHtml(String(x).slice(0,40))}</span>`).join('');
      return `<div><div class="text-xs text-zinc-400 mb-1">${label}</div>${tag}</div>`;
    };
    const flag = d.is_raw_source ? '<span class="text-xs px-2 py-0.5 rounded bg-zinc-600">RAW</span>' : '<span class="text-xs px-2 py-0.5 rounded yt-chip">GPT</span>';
    const risk = d.risk_level ? `<span class="text-xs px-2 py-0.5 rounded bg-${d.risk_level==='high'?'red':d.risk_level==='medium'?'amber':'emerald'}-700">위험: ${d.risk_level}</span>` : '';
    $('cand-body').innerHTML = `
      <div class="flex gap-1 flex-wrap">${flag} ${risk}
        ${d.content_type ? `<span class="text-xs px-2 py-0.5 rounded bg-blue-700">${escapeHtml(d.content_type)}</span>` : ''}
        ${d.platform_signal ? `<span class="text-xs px-2 py-0.5 rounded bg-zinc-700">${escapeHtml(d.platform_signal)}</span>` : ''}
      </div>
      ${d.hook ? `<div><div class="text-xs text-zinc-400 mb-1">훅</div><div class="bg-zinc-800 rounded p-2">${escapeHtml(d.hook)}</div></div>` : ''}
      ${d.why_hot ? `<div><div class="text-xs text-zinc-400 mb-1">왜 뜨는지</div><div class="bg-zinc-800 rounded p-2">${escapeHtml(d.why_hot)}</div></div>` : ''}
      ${d.freshness_reason ? `<div><div class="text-xs text-zinc-400 mb-1">신선도 근거</div><div class="bg-zinc-800 rounded p-2 text-xs">${escapeHtml(d.freshness_reason)}</div></div>` : ''}
      ${d.viewer_click_reason ? `<div><div class="text-xs text-zinc-400 mb-1">클릭 이유</div><div class="bg-zinc-800 rounded p-2 text-xs">${escapeHtml(d.viewer_click_reason)}</div></div>` : ''}
      ${d.retention_device ? `<div><div class="text-xs text-zinc-400 mb-1">retention 장치</div><div class="bg-zinc-800 rounded p-2 text-xs">${escapeHtml(d.retention_device)}</div></div>` : ''}
      ${d.comment_trigger ? `<div><div class="text-xs text-zinc-400 mb-1">댓글 유도</div><div class="bg-zinc-800 rounded p-2 text-xs">${escapeHtml(d.comment_trigger)}</div></div>` : ''}
      ${d.safe_angle ? `<div><div class="text-xs text-zinc-400 mb-1">안전 관점</div><div class="bg-zinc-800 rounded p-2 text-xs">${escapeHtml(d.safe_angle)}</div></div>` : ''}
      <div><div class="text-xs text-zinc-400 mb-1">점수</div>${scoresHtml || '<span class="text-zinc-500 text-xs">없음</span>'}</div>
      ${listHtml('실제 현장 검색어', d.real_scene_search_queries, 'emerald')}
      ${listHtml('영상/사진 검색어', d.visual_search_queries, 'blue')}
      ${listHtml('기사 검색어', d.article_search_queries, 'zinc')}
      ${listHtml('Pexels 검색어', d.pexels_queries, 'zinc')}
      ${listHtml('확인 필요', d.must_extract, 'amber')}
      ${listHtml('피해야 할 표현', d.must_avoid, 'red')}
    `;
    $('cand-make-btn').onclick = () => { queueAdd(idx); closeCand(); };
    $('cand-modal').classList.remove('hidden');
  } catch(e) { toast('상세 로드 실패: '+e.message, 'error'); }
}
function closeCand(e) {
  if (e && e.target.id !== 'cand-modal') return;
  $('cand-modal').classList.add('hidden');
}

async function queueAdd(index) {
  try {
    await api('POST', '/api/queue/add', { selection: String(index) });
    toast(`#${index} 큐에 추가됨`, 'ok');
    loadQueue();
  } catch (e) { toast('큐 추가 실패: '+e.message, 'error'); }
}
async function queueClear() {
  if (!confirm('대기·취소 작업을 모두 비웁니다. 계속?')) return;
  try {
    const r = await api('POST', '/api/queue/clear');
    toast(`${r.cleared}개 비움`, 'ok');
    loadQueue();
  } catch (e) { toast('비우기 실패: '+e.message, 'error'); }
}
async function queueRetry() {
  try {
    const r = await api('POST', '/api/queue/retry');
    toast(`${r.retried}개 재대기`, 'ok');
    loadQueue();
  } catch (e) { toast('재시도 실패: '+e.message, 'error'); }
}
async function trigger(action, label, confirmFirst) {
  if (confirmFirst && !confirm(`${label} 실행할까요?`)) return;
  try {
    const r = await api('POST', '/api/actions/'+action);
    // Patch #70: 명확한 토스트 (작업 시작 알림)
    toast(`${label} 시작됨`, 'ok');
    // 즉시 + 짧은 간격으로 폴링 — 진행 카드 빠르게 갱신
    let polls = 0;
    const fastPoll = setInterval(() => {
      loadQueue();
      polls++;
      if (polls >= 20) clearInterval(fastPoll);  // 20회 (2초 × 20 = 40초)
    }, 2000);
    setTimeout(() => loadCandidates(), 3000);
  } catch (e) { toast('실행 실패: '+e.message, 'error'); }
}

// Patch #54: 개별 작업 취소 (RUNNING + QUEUED)
async function cancelJob(jobId, title) {
  if (!jobId) return;
  const label = title ? `"${title.slice(0,40)}"` : `작업 ${jobId.slice(0,8)}`;
  if (!confirm(`${label} 을(를) 중단할까요?`)) return;
  try {
    const r = await api('POST', '/api/queue/cancel', { id: jobId });
    toast(r.message || '취소됨', r.ok ? 'ok' : 'error');
    setTimeout(loadQueue, 800);
  } catch (e) { toast('취소 실패: '+e.message, 'error'); }
}

function refreshAll() { loadCandidates(); loadQueue(); loadVideos(); }

// Patch #18: SSE 실시간 로그
let logEvent = null;
function startLog() {
  stopLog();
  const src = $('log-source').value || 'worker';
  const url = new URL('/api/log/stream', location.origin);
  url.searchParams.set('source', src);
  if (URL_TOKEN) url.searchParams.set('token', URL_TOKEN);
  if (TG_INIT) url.searchParams.set('tgWebAppData', TG_INIT);
  logEvent = new EventSource(url.toString());
  $('log-status').textContent = `▶ ${src} 스트리밍...`;
  logEvent.onmessage = (e) => appendLog(e.data);
  logEvent.addEventListener('meta', (e) => appendLog('[meta] ' + e.data));
  logEvent.onerror = () => {
    $('log-status').textContent = '⚠ 끊김';
    if (logEvent) { logEvent.close(); logEvent = null; }
  };
}
function stopLog() {
  if (logEvent) { logEvent.close(); logEvent = null; }
  $('log-status').textContent = '중지됨';
}
function clearLog() { $('log-panel').textContent = ''; }
function appendLog(line) {
  const p = $('log-panel');
  const NL = String.fromCharCode(10);
  if (p.childNodes.length === 0 || p.lastChild.nodeType !== Node.TEXT_NODE) {
    p.appendChild(document.createTextNode(line + NL));
  } else {
    p.lastChild.nodeValue += line + NL;
  }
  // 너무 길어지면 앞 자르기
  if (p.textContent.length > 100000) {
    p.textContent = p.textContent.slice(-50000);
  }
  p.scrollTop = p.scrollHeight;
}

function escapeHtml(s) {
  return String(s||'').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
}

// Patch #20: 4탭 SPA
function switchTab(name) {
  document.querySelectorAll('[data-tab]').forEach(m => m.classList.add('hidden'));
  document.querySelectorAll('[data-tab-btn]').forEach(b => {
    b.classList.remove('border-emerald-500', 'text-emerald-300');
    b.classList.add('border-transparent', 'text-zinc-400');
  });
  const m = document.querySelector(`[data-tab="${name}"]`);
  if (m) m.classList.remove('hidden');
  const b = document.querySelector(`[data-tab-btn="${name}"]`);
  if (b) { b.classList.add('border-emerald-500', 'text-emerald-300'); b.classList.remove('border-transparent', 'text-zinc-400'); }
  location.hash = name;
  if (name === 'system') loadSysAgents();
}
document.querySelectorAll('[data-tab-btn]').forEach(b => {
  b.addEventListener('click', () => switchTab(b.dataset.tabBtn));
});

// Patch #21/#22/#23: 공용 호출
async function fetchAnalytics(action, targetId) {
  const t = $(targetId);
  t.textContent = '...';
  try {
    const r = await api('GET', `/api/analytics/${action}`);
    t.textContent = r.text || '(빈 응답)';
  } catch(e) { t.textContent = '에러: ' + e.message; }
}
async function studioRun(action, targetId, arg) {
  const t = $(targetId);
  t.textContent = '...';
  try {
    const url = `/api/studio/${action}` + (arg ? `?arg=${encodeURIComponent(arg)}` : '');
    const r = await api('GET', url);
    t.textContent = r.text || '(빈 응답)';
  } catch(e) { t.textContent = '에러: ' + e.message; }
}
async function sysRun(action, targetId) {
  const t = $(targetId);
  t.textContent = '...';
  try {
    const r = await api('GET', `/api/system/${action}`);
    t.textContent = r.text || '(빈 응답)';
  } catch(e) { t.textContent = '에러: ' + e.message; }
}
async function loadSysAgents() {
  const t = $('sys-agents');
  try {
    const r = await api('GET', '/api/system/agents');
    const items = r.agents || [];
    t.innerHTML = items.map(a => `
      <div class="bg-zinc-900/60 rounded p-2 flex items-center justify-between">
        <div>
          <span class="${a.alive ? 'text-emerald-400' : 'text-red-400'}">${a.alive ? '🟢' : '🔴'}</span>
          <span class="font-mono text-xs ml-2">${escapeHtml(a.label)}</span>
        </div>
        <div class="text-xs text-zinc-400">
          ${a.pid !== '-' && a.pid ? `PID ${a.pid}` : 'standby'} · exit ${a.exit_code}
        </div>
      </div>
    `).join('');
  } catch(e) { t.innerHTML = '<div class="text-red-400">에러: '+e.message+'</div>'; }
}

// 진단: 페이지 로드 즉시 whoami 호출 → 인증 통과 여부 표시
async function runDiag() {
  try {
    const r = await fetch('/api/diag/whoami', {
      headers: TG_INIT ? { 'X-Telegram-Init-Data': TG_INIT } : {},
    });
    const d = await r.json();
    const b = $('diag-banner');
    const t = $('diag-banner-text');
    if (d.would_pass_guard) {
      b.classList.add('hidden');
      console.log('[diag] auth OK', d);
      return;
    }
    // 인증 실패 — banner 표시
    b.classList.remove('hidden', 'bg-amber-700');
    b.classList.add('bg-red-700');
    let msg = `⚠ 인증 실패. `;
    msg += `client=${d.client_host} | init_data=${d.init_data_source}(${d.init_data_length}자) `;
    msg += `verified=${d.init_data_verified ? 'Y' : 'N'} | XFF=${d.x_forwarded_for || '-'}`;
    t.textContent = msg;
    console.warn('[diag] auth FAIL', d);
  } catch(e) {
    const b = $('diag-banner');
    b.classList.remove('hidden');
    $('diag-banner-text').textContent = '⚠ /api/diag/whoami 실패: ' + e.message + ' (origin=' + location.origin + ' tg_init=' + (TG_INIT ? 'present' : 'missing') + ')';
  }
}

// 초기 + 폴링
runDiag();
refreshAll();
setInterval(loadQueue, 5000);
setInterval(loadCandidates, 60000);

// URL hash로 초기 탭
const initTab = (location.hash || '#dashboard').slice(1);
if (['dashboard','analytics','studio','system'].includes(initTab)) switchTab(initTab);
</script>
</body>
</html>
"""


# ────────────────────────────────────────────
# Patch #21/#22/#23: 분석 · 제작 도구 · 시스템 API (CLI subprocess 기반)
# ────────────────────────────────────────────

VENV_PY = PROJECT_ROOT / "venv311" / "bin" / "python"
CLI_PATH = PROJECT_ROOT / "todayddm_cli.py"


async def _run_cli(args: List[str], timeout: int = 120) -> str:
    """venv311 python todayddm_cli.py <args> 실행 → stdout 반환."""
    try:
        proc = await asyncio.create_subprocess_exec(
            str(VENV_PY), str(CLI_PATH), *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(PROJECT_ROOT),
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return f"[timeout {timeout}s]"
        text = out.decode("utf-8", errors="replace")
        return text or "(빈 출력)"
    except FileNotFoundError as exc:
        return f"[FileNotFoundError] {exc}"
    except Exception as exc:
        return f"[runtime error] {exc}"


# ── 분석 API ──
def _latest_quality_report_text() -> str:
    candidates: List[Path] = []
    if OUTPUT_DIR.exists():
        for video in OUTPUT_DIR.glob("todayddm_layered_*.mp4"):
            qr = video.with_suffix("").with_name(video.stem + "_quality_report.json")
            if qr.exists():
                candidates.append(qr)
    run_hist = PROJECT_ROOT / "todayddm_resources" / "run_history"
    if run_hist.exists():
        candidates.extend(run_hist.glob("quality_report_*.json"))
    if not candidates:
        return "quality_report JSON을 찾지 못했습니다."

    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    try:
        data = json.loads(latest.read_text(encoding="utf-8"))
    except Exception as exc:
        return f"{latest}\n\n[read error] {exc}"

    summary = {
        "report_path": str(latest),
        "overall_status": data.get("overall_status"),
        "quality_grade": data.get("quality_grade") or data.get("grade"),
        "quality_score": data.get("quality_score"),
        "weighted_score": data.get("weighted_score") or data.get("score"),
        "warnings": data.get("warnings") or [],
        "errors": data.get("errors") or [],
        "status_reasons": data.get("status_reasons") or [],
        "first_3_seconds": data.get("first_3_seconds") or {},
        "near_duplicate_asset_count": data.get("near_duplicate_asset_count"),
        "repeated_asset_count": data.get("repeated_asset_count"),
        "script_has_clear_conclusion": data.get("script_has_clear_conclusion"),
        "script_ending_warning": data.get("script_ending_warning"),
    }
    return json.dumps(summary, ensure_ascii=False, indent=2)


ANALYTICS_MAP = {
    "daily_summary": (["--mode", "recent-videos"], 60),
    "tts_analysis": (["--mode", "analyze-shorts"], 60),  # 동일하게 fallback
    "retention": (["--mode", "analyze-shorts"], 60),
    "cta": (["--mode", "followups"], 60),
    "strategy": (["--mode", "predict"], 60),
}


@app.get("/api/analytics/{action}")
async def api_analytics(request: Request, action: str) -> JSONResponse:
    _guard(request)
    if action == "quality_report":
        return JSONResponse({"action": action, "text": _latest_quality_report_text()})
    if action not in ANALYTICS_MAP:
        raise HTTPException(400, f"unknown analytics action: {action}")
    args, timeout = ANALYTICS_MAP[action]
    text = await _run_cli(args, timeout=timeout)
    return JSONResponse({"action": action, "text": text})


# ── 제작 도구 API ──
@app.get("/api/studio/{action}")
async def api_studio(request: Request, action: str, arg: Optional[str] = None) -> JSONResponse:
    _guard(request)
    if action == "scene_test":
        if not arg or not arg.isdigit():
            raise HTTPException(400, "arg=후보 번호(정수) 필요")
        text = await _run_cli(["--mode", "scene-test", "--detail-index", arg], timeout=180)
    elif action == "scene_plan":
        text = await _run_cli(["--mode", "scene-test"], timeout=60)
    elif action == "broll_summary":
        text = await _run_cli(["--mode", "broll-summary"], timeout=60)
    elif action == "broll_pick_test":
        if not arg:
            raise HTTPException(400, "arg=쿼리 필요")
        text = await _run_cli(["--mode", "broll-pick-test", "--keyword", arg], timeout=60)
    elif action == "broll_retag":
        # 오래 걸리므로 백그라운드 + 작업 시작 메시지만
        async def _bg():
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            log = LOGS_DIR / f"web_studio_retag_{ts}.log"
            with log.open("w", encoding="utf-8") as fh:
                proc = await asyncio.create_subprocess_exec(
                    str(VENV_PY), str(CLI_PATH), "--mode", "broll-retag",
                    stdout=fh, stderr=fh, cwd=str(PROJECT_ROOT),
                )
                await proc.wait()
        asyncio.create_task(_bg())
        text = "[백그라운드 시작] B-roll 재태깅 — logs/web_studio_retag_*.log 에서 진행 확인"
    elif action == "stock_status":
        text = await _run_cli(["--mode", "broll-summary"], timeout=60)
    else:
        raise HTTPException(400, f"unknown studio action: {action}")
    return JSONResponse({"action": action, "text": text})


# ── 시스템 API ──
@app.get("/api/system/agents")
def api_system_agents(request: Request) -> JSONResponse:
    _guard(request)
    # launchctl list 출력 파싱
    try:
        r = subprocess.run(
            ["launchctl", "list"], capture_output=True, text=True, timeout=5,
        )
    except Exception as exc:
        raise HTTPException(500, f"launchctl error: {exc}")
    agents = []
    targets = {"com.todayddm.telegram_bot", "com.todayddm.web", "com.todayddm.cloudflared", "com.todayddm.job_worker"}
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        pid, exit_code, label = parts[0], parts[1], parts[2]
        if label not in targets:
            continue
        # job_worker는 매분 spawn → standby가 정상
        alive = (pid != "-" and pid.isdigit()) or (label == "com.todayddm.job_worker" and exit_code == "0")
        agents.append({
            "label": label,
            "pid": pid,
            "exit_code": exit_code,
            "alive": alive,
        })
    return JSONResponse({"agents": agents})


@app.get("/api/system/{action}")
async def api_system(request: Request, action: str) -> JSONResponse:
    _guard(request)
    if action == "db_summary":
        text = await _run_cli(["--mode", "db-summary"], timeout=60)
    elif action == "channel_profile":
        text = await _run_cli(["--mode", "channel-profile"], timeout=60)
    elif action == "channel_plan":
        text = await _run_cli(["--mode", "channel-plan"], timeout=60)
    elif action == "failure_log":
        # 최근 실패 로그 — 로그 파일에서 tail
        import re as _re
        lines: List[str] = []
        for src in [LOGS_DIR, Path.home() / "Library/Logs/todayddm"]:
            if not src.exists():
                continue
            for p in sorted(src.glob("*.log"), key=lambda x: x.stat().st_mtime, reverse=True)[:6]:
                try:
                    size = p.stat().st_size
                    with p.open("rb") as fh:
                        fh.seek(max(0, size - 32 * 1024))
                        chunk = fh.read().decode("utf-8", errors="ignore")
                    for ln in chunk.splitlines():
                        if _re.search(r"(?i)error|fail|traceback|exception|❌|⚠", ln):
                            lines.append(f"[{p.name}] {ln}")
                except Exception:
                    pass
        text = "\n".join(lines[-200:]) if lines else "(최근 에러 라인 없음)"
    else:
        raise HTTPException(400, f"unknown system action: {action}")
    return JSONResponse({"action": action, "text": text})


# Patch #18: SSE 실시간 로그 tail
LOG_SOURCES: Dict[str, Path] = {
    "worker": Path.home() / "Library/Logs/todayddm/launchctl_job_worker.log",
    "bot": Path.home() / "Library/Logs/todayddm/launchctl_telegram_bot.log",
    "cloudflared": Path.home() / "Library/Logs/todayddm/cloudflared.log",
    "web": Path.home() / "Library/Logs/todayddm/launchctl_web.log",
}


async def _tail_to_queue(path: Path, q: asyncio.Queue) -> None:
    """파일 tail → queue. 초기 last 80줄 + 이후 새 line."""
    # 초기 chunk
    try:
        if path.exists():
            size = path.stat().st_size
            offset = max(0, size - 8192)
            with path.open("rb") as fh:
                fh.seek(offset)
                data = fh.read().decode("utf-8", errors="ignore")
            lines = data.splitlines()
            for ln in lines[-80:]:
                try:
                    q.put_nowait(ln)
                except asyncio.QueueFull:
                    break
    except Exception as exc:
        try:
            q.put_nowait(f"[tail init error] {exc}")
        except asyncio.QueueFull:
            pass
    pos = path.stat().st_size if path.exists() else 0
    while True:
        await asyncio.sleep(0.5)
        try:
            if not path.exists():
                continue
            cur = path.stat().st_size
            if cur < pos:
                pos = 0
            if cur > pos:
                with path.open("rb") as fh:
                    fh.seek(pos)
                    chunk = fh.read(cur - pos).decode("utf-8", errors="ignore")
                pos = cur
                for ln in chunk.splitlines():
                    try:
                        q.put_nowait(ln)
                    except asyncio.QueueFull:
                        # drop oldest by getting one out
                        try:
                            q.get_nowait()
                            q.put_nowait(ln)
                        except Exception:
                            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            continue


@app.get("/api/log/stream")
async def api_log_stream(request: Request, source: str = "worker") -> StreamingResponse:
    """SSE: 로그 파일 실시간 tail. EventSource로 사용."""
    _guard(request)
    if source not in LOG_SOURCES:
        raise HTTPException(400, f"invalid source. one of {list(LOG_SOURCES.keys())}")
    path = LOG_SOURCES[source]

    async def gen():
        q: asyncio.Queue = asyncio.Queue(maxsize=400)
        task = asyncio.create_task(_tail_to_queue(path, q))
        yield f"event: meta\ndata: source={source} path={path}\n\n"
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    line = await asyncio.wait_for(q.get(), timeout=15.0)
                    # SSE: data 줄에 \n 들어가면 안 됨 — 단일 line 단위
                    safe = line.replace("\r", "")
                    yield f"data: {safe}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            task.cancel()
            try:
                await task
            except Exception:
                pass

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    """페이지 응답. 인증된 클라이언트(localhost/token/initData)면 HTML 안에 token 인라인 inject.

    이렇게 하면 미니앱이 token 없는 옛 URL로 접근해도, 페이지 안의 token으로 모든 API 통과.
    (BOT_TOKEN 모르면 token 도출 불가 — 외부 attacker가 페이지 자체를 받아도 token 모르면 무용.)
    """
    # 인증 체크: token / initData / localhost 중 하나 통과면 token inject
    has_auth = False
    if _local(request):
        has_auth = True
    else:
        token = request.query_params.get("token") or request.headers.get("X-Web-Token") or ""
        expected = _derive_web_token()
        if expected and token and hmac.compare_digest(token, expected):
            has_auth = True
        else:
            init_data = (
                request.headers.get("X-Telegram-Init-Data") or
                request.query_params.get("tgWebAppData") or ""
            )
            if init_data and _verify_telegram_init_data(init_data):
                has_auth = True
    inline_token = _derive_web_token() if has_auth else ""
    html = INDEX_HTML.replace("__INLINE_TOKEN__", inline_token)
    return HTMLResponse(html)


@app.get("/healthz")
def healthz() -> Dict[str, Any]:
    return {"ok": True, "ts": time.time()}


@app.get("/api/diag/whoami")
def api_diag_whoami(request: Request) -> JSONResponse:
    """진단: 인증 통과 여부 + 클라이언트 IP + 헤더 + initData 검증 결과 (인증 우회)."""
    client_host = (request.client.host if request.client else "") or ""
    init_data_header = request.headers.get("X-Telegram-Init-Data") or ""
    init_data_query = request.query_params.get("tgWebAppData") or ""
    init_data = init_data_header or init_data_query
    init_verified = bool(_verify_telegram_init_data(init_data)) if init_data else False
    return JSONResponse({
        "client_host": client_host,
        "is_local": client_host in LOCALHOST_IPS,
        "would_pass_guard": (client_host in LOCALHOST_IPS) or init_verified,
        "init_data_source": "header" if init_data_header else ("query" if init_data_query else "none"),
        "init_data_length": len(init_data),
        "init_data_verified": init_verified,
        "headers_keys": sorted(request.headers.keys()),
        "x_forwarded_for": request.headers.get("x-forwarded-for"),
        "x_real_ip": request.headers.get("x-real-ip"),
        "host_header": request.headers.get("host"),
        "user_agent": (request.headers.get("user-agent") or "")[:120],
    })


# Phase 2: cloudflared 로그에서 외부 URL 추출 (캐시 + 30초 TTL)
_TUNNEL_URL_CACHE: Dict[str, Any] = {"url": None, "ts": 0.0}

def _read_tunnel_url() -> Optional[str]:
    import re
    now = time.time()
    if _TUNNEL_URL_CACHE["url"] and (now - _TUNNEL_URL_CACHE["ts"]) < 30:
        return _TUNNEL_URL_CACHE["url"]
    log_path = Path(os.path.expanduser("~/Library/Logs/todayddm/cloudflared.log"))
    if not log_path.exists():
        return None
    try:
        # 마지막 200KB만 (재시작 시 새 URL 빠르게)
        size = log_path.stat().st_size
        offset = max(0, size - 200 * 1024)
        with log_path.open("rb") as fh:
            fh.seek(offset)
            tail = fh.read().decode("utf-8", errors="ignore")
    except Exception:
        return None
    matches = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", tail)
    if not matches:
        return None
    url = matches[-1]  # 가장 최근
    _TUNNEL_URL_CACHE["url"] = url
    _TUNNEL_URL_CACHE["ts"] = now
    return url


@app.get("/api/tunnel-url")
def api_tunnel_url(request: Request) -> JSONResponse:
    _guard(request)
    url = _read_tunnel_url()
    return JSONResponse({"url": url, "ready": bool(url)})
