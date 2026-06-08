# -*- coding: utf-8 -*-
"""
Telegram / OpenClaw용 make 작업 큐 (TodayDDM 14차).

- job_queue.json: queued / running / success / failed / cancelled
- worker는 한 번에 하나의 running만 유지합니다.
- job-worker: 시작 시 stale running 정리(reclaim) + fcntl 단일 잠금 + PID lock 으로
  크론 중복 실행에 대비합니다. 크론에서는 추가로 flock(1) 사용을 권장합니다(todayddm/README.md).
"""

from __future__ import annotations

import contextlib
import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # Windows 등
    fcntl = None  # type: ignore[assignment]

JOB_STATUSES = frozenset({"queued", "running", "success", "failed", "cancelled"})


def _resource_dir() -> Path:
    return Path(os.getenv("RESOURCE_DIR", "todayddm_resources")).resolve()


def job_queue_path() -> Path:
    d = _resource_dir() / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d / "job_queue.json"


def job_worker_lock_path() -> Path:
    d = _resource_dir() / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d / "job_worker.lock"


def job_worker_flock_path() -> Path:
    """크론·중복 worker 방지용 fcntl 대상 파일 (내용 무시, fd 단위 잠금)."""
    d = _resource_dir() / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d / "job_worker_singleton.flock"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_queue() -> Dict[str, Any]:
    p = job_queue_path()
    if not p.exists():
        return {"version": 1, "updated_at": _now(), "jobs": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "updated_at": _now(), "jobs": []}
    if not isinstance(data, dict):
        return {"version": 1, "updated_at": _now(), "jobs": []}
    jobs = data.get("jobs")
    if not isinstance(jobs, list):
        jobs = []
    data["jobs"] = jobs
    data.setdefault("version", 1)
    return data


def save_queue(data: Dict[str, Any]) -> None:
    p = job_queue_path()
    data["updated_at"] = _now()
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _sorted_queued(jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    q = [j for j in jobs if isinstance(j, dict) and str(j.get("status", "")).lower() == "queued"]
    return sorted(
        q,
        key=lambda j: (int(j.get("priority", 10_000) or 10_000), str(j.get("created_at", ""))),
    )


def reclaim_stale_running_jobs(data: Dict[str, Any], *, max_age_minutes: int = 240) -> int:
    """오래된 running을 failed로 정리(워커 크래시 복구)."""
    jobs: List[Dict[str, Any]] = list(data.get("jobs") or [])
    if not jobs:
        return 0
    cutoff = datetime.now() - timedelta(minutes=max_age_minutes)
    n = 0
    for j in jobs:
        if str(j.get("status", "")).lower() != "running":
            continue
        st = str(j.get("started_at") or "")
        try:
            t = datetime.strptime(st, "%Y-%m-%d %H:%M:%S")
        except Exception:
            t = datetime.now() - timedelta(days=1)
        if t < cutoff:
            j["status"] = "failed"
            j["finished_at"] = _now()
            j["error"] = f"stale_running>{max_age_minutes}m (worker 복구)"
            n += 1
    if n:
        save_queue(data)
    return n


def reset_running_jobs_to_failed() -> int:
    """
    job_queue.json 에서 status == running 인 작업만 failed 로 변경합니다.
    reset_reason / reset_at / error 는 CLI 수동 리셋용 고정 문자열입니다.
    queued / success / failed / cancelled 은 변경하지 않습니다.
    """
    reset_reason = "manual_reset_from_cli"
    error_msg = "running job manually reset"
    data = load_queue()
    jobs: List[Dict[str, Any]] = list(data.get("jobs") or [])
    ts = _now()
    n = 0
    for j in jobs:
        if not isinstance(j, dict):
            continue
        if str(j.get("status", "")).lower() != "running":
            continue
        j["status"] = "failed"
        j["reset_at"] = ts
        j["reset_reason"] = reset_reason
        j["error"] = error_msg
        n += 1
    if n:
        save_queue(data)
    return n


def enqueue_make_job(
    selection: str,
    *,
    force_preflight: bool = False,
    force_pd_review: bool = False,
    candidate_snapshot_path: Optional[str] = None,
) -> Dict[str, Any]:
    """make 배치 1건을 큐에 넣습니다. 동시 렌더 방지를 위해 running은 워커만 설정."""
    sel = (selection or "").strip()
    snap = (candidate_snapshot_path or "").strip()
    if not sel and not snap:
        raise ValueError("selection 또는 candidate_snapshot_path 필요")
    data = load_queue()
    jobs: List[Dict[str, Any]] = list(data.get("jobs") or [])
    prios = [
        int(j.get("priority", 0) or 0)
        for j in jobs
        if isinstance(j, dict) and str(j.get("status", "")).lower() == "queued"
    ]
    next_p = (min(prios) - 1) if prios else 0
    job = {
        "id": str(uuid.uuid4()),
        "status": "queued",
        "type": "make",
        "selection": sel or f"snapshot:{Path(snap).name}",
        "force_preflight": bool(force_preflight),
        "force_pd_review": bool(force_pd_review),
        "candidate_snapshot_path": snap or None,
        "priority": next_p,
        "created_at": _now(),
        "started_at": None,
        "finished_at": None,
        "error": None,
    }
    jobs.append(job)
    data["jobs"] = jobs
    save_queue(data)
    return job


def clear_queued_and_cancelled() -> Tuple[int, str]:
    """
    queued + cancelled 제거 (running/success/failed 유지).
    success/failed 등 이력만 비우려면 job-clear-history 를 사용하세요.
    """
    data = load_queue()
    jobs: List[Dict[str, Any]] = list(data.get("jobs") or [])
    kept = [j for j in jobs if str(j.get("status", "")).lower() not in {"queued", "cancelled"}]
    removed = len(jobs) - len(kept)
    data["jobs"] = kept
    save_queue(data)
    return removed, f"{removed}건 삭제(대기·취소만)."


def clear_job_history() -> Tuple[int, str]:
    """success / failed / cancelled 이만 제거. queued / running 은 유지."""
    data = load_queue()
    jobs: List[Dict[str, Any]] = list(data.get("jobs") or [])
    hist = frozenset({"success", "failed", "cancelled"})
    kept = [j for j in jobs if str(j.get("status", "")).lower() not in hist]
    removed = len(jobs) - len(kept)
    data["jobs"] = kept
    save_queue(data)
    return removed, f"{removed}건 삭제(이력: success/failed/cancelled)."


def _job_ts_for_sort(j: Dict[str, Any]) -> datetime:
    for key in ("finished_at", "started_at", "created_at"):
        val = j.get(key)
        if not val:
            continue
        try:
            return datetime.strptime(str(val), "%Y-%m-%d %H:%M:%S")
        except Exception:
            continue
    return datetime.min


ACTIVE_STATUSES = frozenset({"queued", "running"})
HISTORY_STATUSES = frozenset({"success", "failed", "cancelled"})


def format_queue_text(
    data: Optional[Dict[str, Any]] = None,
    *,
    history_limit: int = 10,
    all_history: bool = False,
) -> str:
    """
    active(queued/running)와 이력(success/failed/cancelled)을 구분해 표시합니다.
    이력은 기본 최근 history_limit 건만 (all_history 이면 전부).
    """
    data = load_queue() if data is None else data
    reclaim_stale_running_jobs(data, max_age_minutes=240)
    data = load_queue()
    jobs = [j for j in (data.get("jobs") or []) if isinstance(j, dict)]

    active: List[Dict[str, Any]] = []
    history: List[Dict[str, Any]] = []
    for j in jobs:
        st = str(j.get("status", "")).lower()
        if st in ACTIVE_STATUSES:
            active.append(j)
        elif st in HISTORY_STATUSES:
            history.append(j)

    history.sort(key=_job_ts_for_sort, reverse=True)
    total_hist = len(history)
    if not all_history:
        lim = max(1, min(int(history_limit or 10), 500))
        shown_hist = history[:lim]
        hist_truncated = total_hist > len(shown_hist)
    else:
        shown_hist = history
        hist_truncated = False

    queued = _sorted_queued(jobs)
    running_jobs = [j for j in active if str(j.get("status", "")).lower() == "running"]
    active_ordered = running_jobs + queued

    lines: List[str] = []
    lines.append(f"작업 큐 — {data.get('updated_at', '')}")
    lines.append(f"현재 대기/실행 작업: {len(active)}건")
    lines.append(f"이력: {total_hist}건")
    lines.append("")
    lines.append("[현재 작업]")
    if not active:
        lines.append("처리할 작업 없음")
    else:
        qi = 0
        for j in active_ordered:
            st = str(j.get("status", "")).lower()
            sel = str(j.get("selection", ""))
            jid = str(j.get("id", ""))[:8]
            if st == "queued":
                qi += 1
                lines.append(f"  [대기 #{qi}] {sel} | id…{jid} | pri={j.get('priority')}")
            else:
                lines.append(f"  [{st}] {sel} | id…{jid}")
            if j.get("error"):
                lines.append(f"      err: {str(j.get('error'))[:120]}")

    lines.append("")
    if queued:
        lines.append(f"다음 실행 예정: {queued[0].get('selection')} (대기 {len(queued)}건)")
    else:
        lines.append("다음 실행 예정: 없음")

    lines.append("")
    lines.append("[이력]")
    if not shown_hist:
        lines.append("(없음)")
    else:
        if hist_truncated:
            lines.append(f"(최근 {len(shown_hist)}건만 표시, 전체 {total_hist}건 — --all-history 또는 --history-limit)")
        for j in shown_hist:
            st = str(j.get("status", "")).lower()
            sel = str(j.get("selection", ""))
            jid = str(j.get("id", ""))[:8]
            lines.append(f"  [{st}] {sel} | id…{jid}")
            if j.get("error"):
                lines.append(f"      err: {str(j.get('error'))[:120]}")

    if hist_truncated:
        lines.append("")
        lines.append("팁: 이력 전체 → --mode job-queue --all-history  |  개수 조절 → --history-limit 30")

    return "\n".join(lines)


def print_queue_cli(*, history_limit: int = 10, all_history: bool = False) -> None:
    print(format_queue_text(history_limit=history_limit, all_history=all_history))


def cancel_job_by_id(job_id: str) -> Tuple[bool, str]:
    """Patch #54: ID로 직접 취소 (queued + running 모두 지원).

    - queued: 단순 status → cancelled
    - running: subprocess 종료 시도 후 status → cancelled
    """
    import os as _os
    import signal as _signal
    import subprocess as _subprocess
    if not job_id:
        return False, "job_id 필요"
    data = load_queue()
    jobs: List[Dict[str, Any]] = list(data.get("jobs") or [])
    target = None
    for j in jobs:
        if str(j.get("id")) == str(job_id):
            target = j
            break
    if not target:
        return False, f"작업 ID {job_id[:8]} 없음"
    cur_status = str(target.get("status", "")).lower()
    if cur_status not in ("queued", "running"):
        return False, f"취소 불가 (현재 status: {cur_status})"
    # RUNNING이면 todayddm_cli.py --mode make 프로세스 KILL 시도
    kill_msg = ""
    if cur_status == "running":
        try:
            r = _subprocess.run(
                ["pgrep", "-f", "todayddm_cli.py --mode make"],
                capture_output=True, text=True, timeout=5,
            )
            pids = [p for p in r.stdout.strip().splitlines() if p.strip()]
            for pid in pids:
                try:
                    _os.kill(int(pid), _signal.SIGTERM)
                    kill_msg = f" (PID {pid} TERM)"
                except Exception:
                    pass
        except Exception:
            pass
    target["status"] = "cancelled"
    target["finished_at"] = _now()
    target["error"] = "사용자가 대시보드에서 취소"
    data["jobs"] = jobs
    save_queue(data)
    return True, f"취소 완료: {target.get('topic_name') or target.get('selection') or job_id[:8]}{kill_msg}"


def cancel_queued_by_display_index(display_index: int) -> Tuple[bool, str]:
    """
    대기(queued) 작업만 취소. display_index는 format_queue에서 보이는 [대기 #N] 번호.
    """
    if display_index < 1:
        return False, "번호는 1 이상"
    data = load_queue()
    jobs: List[Dict[str, Any]] = list(data.get("jobs") or [])
    queued = _sorted_queued(jobs)
    if display_index > len(queued):
        return False, f"대기 작업이 {len(queued)}건뿐입니다."
    target = queued[display_index - 1]
    tid = target.get("id")
    for j in jobs:
        if j.get("id") == tid:
            j["status"] = "cancelled"
            j["finished_at"] = _now()
            j["error"] = None
            break
    data["jobs"] = jobs
    save_queue(data)
    return True, f"취소 완료: {target.get('selection')}"


def prioritize_queued_display_index(display_index: int) -> Tuple[bool, str]:
    """대기 #N 작업을 가장 앞(priority 최소)으로 당깁니다."""
    if display_index < 1:
        return False, "번호는 1 이상"
    data = load_queue()
    jobs: List[Dict[str, Any]] = list(data.get("jobs") or [])
    queued = _sorted_queued(jobs)
    if display_index > len(queued):
        return False, f"대기 작업이 {len(queued)}건뿐입니다."
    target = queued[display_index - 1]
    prios = [int(j.get("priority", 0) or 0) for j in queued if j.get("id") != target.get("id")]
    new_p = (min(prios) - 1) if prios else -1
    for j in jobs:
        if j.get("id") == target.get("id"):
            j["priority"] = new_p
            break
    data["jobs"] = jobs
    save_queue(data)
    return True, f"우선순위 상향: {target.get('selection')}"


def retry_failed_jobs() -> Tuple[int, str]:
    """failed 상태를 다시 queued로 돌립니다."""
    data = load_queue()
    jobs: List[Dict[str, Any]] = list(data.get("jobs") or [])
    n = 0
    for j in jobs:
        if str(j.get("status", "")).lower() != "failed":
            continue
        j["status"] = "queued"
        j["error"] = None
        j["started_at"] = None
        j["finished_at"] = None
        j["created_at"] = _now()
        j["priority"] = int(j.get("priority", 0) or 0) - 10_000
        n += 1
    data["jobs"] = jobs
    save_queue(data)
    return n, f"{n}건을 다시 대기열에 넣었습니다."


def pick_next_queued_job(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    jobs = [j for j in (data.get("jobs") or []) if isinstance(j, dict)]
    if any(str(j.get("status", "")).lower() == "running" for j in jobs):
        return None
    queued = _sorted_queued(jobs)
    return queued[0] if queued else None


def mark_job(data: Dict[str, Any], job_id: str, **updates: Any) -> None:
    for j in data.get("jobs") or []:
        if not isinstance(j, dict):
            continue
        if str(j.get("id")) == str(job_id):
            j.update(updates)
            break
    save_queue(data)


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _maybe_remove_stale_worker_lock(path: Path, log_fn: Callable[..., Any]) -> str:
    """
    lock 파일이 있으면 PID를 읽어 생존 여부 판단.
    반환: removed | other_alive
    """
    try:
        raw = path.read_text(encoding="utf-8").strip()
        parts = raw.split()
        pid = int(parts[0])
    except Exception:
        log_fn("stale worker lock removed")
        path.unlink(missing_ok=True)
        return "removed"
    if _is_pid_alive(pid):
        return "other_alive"
    log_fn("stale worker lock removed")
    path.unlink(missing_ok=True)
    return "removed"


def try_acquire_worker_lock(log_fn: Callable[..., Any] = print) -> bool:
    """프로세스 단위 worker 락 획득. 실패 시 False (다른 worker 활성)."""
    path = job_worker_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(8):
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(str(os.getpid()))
            log_fn(f"acquired worker lock pid={os.getpid()}")
            return True
        except FileExistsError:
            state = _maybe_remove_stale_worker_lock(path, log_fn)
            if state == "other_alive":
                return False
    return False


def release_worker_lock(log_fn: Callable[..., Any] = print) -> None:
    """현재 PID가 기록된 lock 만 제거합니다."""
    path = job_worker_lock_path()
    try:
        if path.exists():
            raw = path.read_text(encoding="utf-8").strip().split()
            pid = int(raw[0]) if raw else -1
            if pid == os.getpid():
                path.unlink(missing_ok=True)
    except Exception:
        pass
    log_fn("worker lock released")


def run_worker_once(
    make_fn: Callable[..., Any],
    *,
    max_age_minutes: int = 240,
) -> str:
    """
    대기 1건을 running → make_fn 실행 → success/failed.
    make_fn: (selection, force_preflight=, force_pd_review=) -> Any
    """
    reclaim_stale_running_jobs(load_queue(), max_age_minutes=max_age_minutes)
    data = load_queue()
    if any(str(j.get("status", "")).lower() == "running" for j in (data.get("jobs") or [])):
        return "busy: 이미 running 작업이 있습니다."
    job = pick_next_queued_job(data)
    if not job:
        return "idle: 처리할 대기 작업 없음"
    jid = str(job.get("id"))
    mark_job(data, jid, status="running", started_at=_now())
    data = load_queue()
    job = next((j for j in (data.get("jobs") or []) if isinstance(j, dict) and str(j.get("id")) == jid), None)
    if not job:
        return "error: job 사라짐"
    try:
        snap = str(job.get("candidate_snapshot_path") or "").strip()
        if snap:
            from todayddm_cli import make_selected_from_snapshot

            make_selected_from_snapshot(
                snap,
                force_preflight=bool(job.get("force_preflight")),
                force_pd_review=bool(job.get("force_pd_review")),
            )
        else:
            make_fn(
                str(job.get("selection", "")),
                force_preflight=bool(job.get("force_preflight")),
                force_pd_review=bool(job.get("force_pd_review")),
            )
        # Patch #73/#77-A: latest_make_result.json에서 video_path 자동 추출
        # — items 중 video_path 있는 (실제 mp4 만들어진) item 우선 매칭
        vp, topic_name, real_status = "", "", "success"
        try:
            import json as _json
            from pathlib import Path as _Path
            rh = _Path("todayddm_resources/run_history/latest_make_result.json")
            if rh.exists():
                lmr = _json.loads(rh.read_text(encoding="utf-8"))
                items = lmr.get("items") or []
                sel = str(job.get("selection") or "").strip()
                sel_int = int(sel.split(",")[0]) if sel and sel.split(",")[0].isdigit() else None
                # Patch #77-A: 매칭 우선순위
                #   1. selection 번호 + video_path 있는 item
                #   2. video_path 있는 가장 최근 item (selection 무관)
                #   3. selection 번호 (실패 포함)
                #   4. 가장 최근 item (실패 포함)
                matched = None
                # 1순위: selection 매칭 + mp4 존재
                for it in items:
                    if sel_int and int(it.get("original_index") or 0) == sel_int:
                        ivp = str(it.get("video_path") or "").strip()
                        if ivp and _Path(ivp).exists():
                            matched = it
                            break
                # 2순위: mp4 있는 가장 최근 item
                if not matched:
                    for it in reversed(items):
                        ivp = str(it.get("video_path") or "").strip()
                        if ivp and _Path(ivp).exists():
                            matched = it
                            break
                # 3순위: selection 매칭 (실패도)
                if not matched:
                    for it in items:
                        if sel_int and int(it.get("original_index") or 0) == sel_int:
                            matched = it
                            break
                # 4순위: 가장 최근 (실패)
                if not matched and items:
                    matched = items[-1]
                if matched:
                    vp = str(matched.get("video_path") or "").strip()
                    topic_name = str(matched.get("topic") or "").strip()
                    item_status = str(matched.get("status") or "").lower()
                    if item_status in ("failed", "skipped_pd_review"):
                        real_status = "failed"
                if vp and not _Path(vp).exists():
                    vp = ""
                    real_status = "failed"
                if not vp:
                    real_status = "failed"
        except Exception:
            pass
        err_msg = None if real_status == "success" else "영상 파일 누락 또는 PD 차단"
        mark_job(
            load_queue(), jid,
            status=real_status,
            finished_at=_now(),
            error=err_msg,
            video_path=vp,
            topic_name=topic_name,
        )
        return f"{'ok' if real_status == 'success' else 'failed'}: {job.get('selection')}"
    except Exception as exc:
        mark_job(load_queue(), jid, status="failed", finished_at=_now(), error=str(exc)[:2000])
        return f"failed: {job.get('selection')} / {exc}"


@contextlib.contextmanager
def _job_worker_fcntl_exclusive(log_fn: Callable[..., Any]) -> Iterator[None]:
    """
    Linux/WSL: fcntl 비차단 배타 잠금. 다른 job-worker가 살아 있으면 BlockingIOError.
    fcntl 없음(Windows): no-op.
    """
    if fcntl is None:
        yield
        return
    path = job_worker_flock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fp = open(path, "a+b")
    try:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fp.close()
        raise
    try:
        log_fn(f"acquired job-worker fcntl lock pid={os.getpid()}")
        yield
    finally:
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            fp.close()
        except Exception:
            pass
        log_fn("job-worker fcntl lock released")


def run_job_worker_with_process_lock(
    make_fn: Callable[..., Any],
    *,
    log_fn: Callable[..., Any] = print,
    max_age_minutes: int = 240,
) -> str:
    """
    cron 등에서 동시에 worker 프로세스가 여러 개 뜨는 것을 막기 위한 방어:
    1) 시작 시 오래된 running → reclaim (max_age_minutes, 기본은 호출부에서 조정)
    2) fcntl 단일 잠금 (가능한 OS에서만)
    3) PID 기반 job_worker.lock (기존)

    락을 잡지 못하면 run_worker_once 를 호출하지 않습니다.
    """
    reclaim_stale_running_jobs(load_queue(), max_age_minutes=max_age_minutes)
    try:
        with _job_worker_fcntl_exclusive(log_fn):
            if not try_acquire_worker_lock(log_fn):
                return "lock: another worker is active"
            try:
                return run_worker_once(make_fn, max_age_minutes=max_age_minutes)
            finally:
                release_worker_lock(log_fn)
    except BlockingIOError:
        log_fn("lock: another job-worker holds fcntl flock (duplicate cron/worker skipped)")
        return "lock: another job-worker holds fcntl flock"
