# -*- coding: utf-8 -*-
"""TodayDDM 파이프라인 진행 로그（plain text, flush=True, 저비용）."""

from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Optional

_pipeline_start = time.monotonic()
_pipeline_start_wall = time.time()  # wall-clock 시작 (외부 reader가 elapsed 계산용)
_current_stage = "init"
_current_detail = ""
_lock = threading.Lock()

# Patch #50: 외부(웹 대시보드)가 RUNNING job 진행 상황 표시하기 위한 stage 파일
_STAGE_FILE = Path(os.getenv("PIPELINE_STAGE_FILE", "state/pipeline_stage.json"))


def _write_stage_to_file(stage: str, detail: str) -> None:
    """stage 변경 시 atomic write — 외부에서 RUNNING job 진행 상황 표시용."""
    try:
        _STAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "stage": stage,
            "detail": detail,
            "elapsed": time.monotonic() - _pipeline_start,
            "started_ts": _pipeline_start_wall,
            "updated_ts": time.time(),
            "pid": os.getpid(),
        }
        tmp = _STAGE_FILE.with_name(_STAGE_FILE.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _STAGE_FILE)
    except Exception:
        pass  # 진행률 표시 실패는 무시 (메인 작업에 영향 X)


def reset_pipeline_clock(*, silent: bool = False) -> None:
    """run_one_video·야간 테스트 등 파이프라인 시작 시 호출."""
    global _pipeline_start, _pipeline_start_wall, _current_stage, _current_detail
    with _lock:
        _pipeline_start = time.monotonic()
        _pipeline_start_wall = time.time()
        _current_stage = "init"
        _current_detail = ""
    _write_stage_to_file("init", "")  # Patch #50: stage 파일도 초기화
    if not silent:
        print("[pipeline] clock_reset elapsed=0.0s", flush=True)


def elapsed_pipeline_s() -> float:
    return time.monotonic() - _pipeline_start


def set_pipeline_stage(stage: str, detail: str = "") -> None:
    global _current_stage, _current_detail
    with _lock:
        _current_stage = stage
        _current_detail = detail
    _write_stage_to_file(stage, detail)  # Patch #50: 외부 reader용 stage 파일 갱신
    msg = f"[pipeline] stage={stage}"
    if detail:
        msg += f" {detail}"
    msg += f" elapsed={elapsed_pipeline_s():.1f}s"
    print(msg, flush=True)


def current_pipeline_stage() -> str:
    with _lock:
        return _current_stage


def pline(tag: str, msg: str) -> None:
    print(f"[{tag}] {msg} elapsed={elapsed_pipeline_s():.1f}s", flush=True)


def log_pipeline_step(step: int, total: int, title: str, extra: str = "") -> None:
    slug = title.replace(" ", "_")[:48]
    set_pipeline_stage(f"step{step}_{slug}", title)
    tail = f" {extra}" if extra else ""
    print(f"[pipeline] STEP {step}/{total} {title}{tail} elapsed={elapsed_pipeline_s():.1f}s", flush=True)


@contextmanager
def progress_span(tag: str, detail: str = "") -> Generator[None, None, None]:
    t0 = time.monotonic()
    d = f" {detail}" if detail else ""
    print(f"[{tag}] start{d} elapsed={elapsed_pipeline_s():.1f}s", flush=True)
    try:
        yield
    finally:
        dt = time.monotonic() - t0
        print(f"[{tag}] done wall={dt:.1f}s total_elapsed={elapsed_pipeline_s():.1f}s{d}", flush=True)


@contextmanager
def heartbeat_while(interval_s: float = 8.0, tag: str = "heartbeat") -> Generator[None, None, None]:
    """장시간 블록용: interval_s마다 stage·경과 시간 출력."""
    stop = threading.Event()

    def _loop() -> None:
        while not stop.wait(max(2.0, float(interval_s))):
            st = current_pipeline_stage()
            print(
                f"[{tag}] still working current_stage={st} elapsed={elapsed_pipeline_s():.1f}s",
                flush=True,
            )

    th = threading.Thread(target=_loop, daemon=True, name="todayddm-pipeline-heartbeat")
    th.start()
    try:
        yield
    finally:
        stop.set()
        th.join(timeout=2.0)


__all__ = [
    "reset_pipeline_clock",
    "elapsed_pipeline_s",
    "set_pipeline_stage",
    "current_pipeline_stage",
    "pline",
    "log_pipeline_step",
    "progress_span",
    "heartbeat_while",
]
