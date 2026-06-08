# -*- coding: utf-8 -*-
"""TodayDDM 공통 유틸 (순환 import 방지용)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast


def _homebrew_tool_dirs() -> List[str]:
    """macOS GUI/agent 환경에서 Homebrew bin이 PATH에서 빠지는 경우를 보강합니다."""
    dirs: List[str] = []
    for raw in ("/opt/homebrew/bin", "/usr/local/bin"):
        p = Path(raw)
        if p.is_dir():
            dirs.append(str(p))
    return dirs


def _env_with_homebrew_path(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    merged = dict(os.environ if env is None else env)
    current = merged.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    for d in reversed(_homebrew_tool_dirs()):
        if d not in parts:
            parts.insert(0, d)
    merged["PATH"] = os.pathsep.join(parts)
    return merged


def _resolve_media_tool(name: str) -> str:
    """Resolve ffmpeg/ffprobe from PATH or common Homebrew locations."""
    if name not in {"ffmpeg", "ffprobe"}:
        return name
    found = shutil.which(name, path=_env_with_homebrew_path().get("PATH", ""))
    return found or name


def run_subprocess(cmd: List[Any], *, subprocess_log_tag: Optional[str] = None, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """Windows Python PathLike 문제를 피하기 위해 모든 cmd 요소를 str로 변환합니다.

    subprocess_log_tag가 주어지면 ffmpeg/yt-dlp 등 **장시간** 외부 프로세스의 시작·종료를 한 줄씩 남깁니다.
    """
    import time

    safe_cmd = [str(x) for x in cmd]
    if safe_cmd:
        safe_cmd[0] = _resolve_media_tool(safe_cmd[0])
    kwargs["env"] = _env_with_homebrew_path(cast(Optional[Dict[str, str]], kwargs.get("env")))
    t0 = time.monotonic()
    if subprocess_log_tag:
        head = safe_cmd[0] if safe_cmd else "?"
        rest = " ".join(safe_cmd[1:8])
        preview = f"{head} {rest}".strip()
        if len(preview) > 220:
            preview = preview[:217] + "..."
        print(f"[{subprocess_log_tag}] start :: {preview}", flush=True)
    proc = subprocess.run(safe_cmd, **kwargs)
    if subprocess_log_tag:
        dt = time.monotonic() - t0
        print(f"[{subprocess_log_tag}] end rc={proc.returncode} wall={dt:.1f}s", flush=True)
    return proc


def clean_text(text: Optional[str]) -> str:
    value = re.sub(r"\s+", " ", text or "").strip()
    return re.sub(r"[\u200b\xa0]", " ", value).strip()


def clean_subtitle_text(text: Optional[str]) -> str:
    """자막용: 줄 내부 공백만 정리하고 문단(\\n) 구분은 유지."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [clean_text(line) for line in raw.split("\n")]
    return "\n".join(line for line in lines if line)


def slugify(text: Optional[str], max_len: int = 44) -> str:
    value = re.sub(r"[^\w가-힣一-龥ぁ-んァ-ン]+", "_", text or "asset").strip("_")
    return value[:max_len] or "asset"


def save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if path.exists():
            return cast(Dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        return None
    return None


def ffprobe_video_size(path: Path) -> Tuple[int, int]:
    """첫 번째 비디오 스트림의 width/height. 실패 시 (0, 0)."""
    try:
        proc = run_subprocess(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=p=0:s=x",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
        )
        if proc.returncode != 0:
            return (0, 0)
        raw = (proc.stdout or "").strip()
        if "x" in raw:
            w, h = raw.split("x", 1)
            return (int(w), int(h))
    except Exception:
        pass
    return (0, 0)


def ffprobe_duration(path: Path) -> float:
    """ffprobe로 mp4 duration을 읽습니다. 실패하면 RuntimeError."""
    proc = run_subprocess(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )

    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe 검증 실패: {path} / {(proc.stderr or '').strip()}")

    raw = (proc.stdout or "").strip()
    if not raw:
        raise RuntimeError(f"ffprobe duration 값 없음: {path}")

    try:
        return float(raw)
    except ValueError as exc:
        raise RuntimeError(f"ffprobe duration 파싱 실패: {path} / {raw}") from exc


def ffprobe_show_json(path: Path) -> Dict[str, Any]:
    proc = run_subprocess(
        [
            "ffprobe",
            "-v",
            "quiet",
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
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "ffprobe failed")[:400])
    return cast(Dict[str, Any], json.loads(proc.stdout or "{}"))


__all__ = [
    "run_subprocess",
    "clean_text",
    "slugify",
    "save_json",
    "load_json",
    "ffprobe_video_size",
    "ffprobe_duration",
    "ffprobe_show_json",
]
