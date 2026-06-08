# -*- coding: utf-8 -*-
"""
Per-line Edge TTS + pause + audio-offset subtitles (M0 rhythm patch).

USE_PER_UNIT_TTS=true 일 때 run_one_video STEP 7에서 사용합니다.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import edge_tts
from moviepy.editor import AudioFileClip, concatenate_audioclips

from common import clean_text, save_json

_TWIST_PAUSE_MARKERS = (
    "근데",
    "하지만",
    "그런데",
    "진짜",
    "반전",
    "문제는",
    "충격",
    "더 충격",
    "소름",
    "알고보니",
)


def env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "y", "on"}


def env_float(name: str, default: str) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


def use_per_unit_tts() -> bool:
    return env_bool("USE_PER_UNIT_TTS", "false")


def default_pause_sec() -> float:
    return max(0.0, env_float("RHYTHM_DEFAULT_PAUSE_SEC", "0.25"))


def twist_pause_sec() -> float:
    return max(0.0, env_float("RHYTHM_TWIST_PAUSE_SEC", "0.45"))


def pause_after_for_line(text: str, *, is_last: bool) -> float:
    """줄 뒤 침묵 길이(초). 마지막 줄은 0.2초 이하."""
    if is_last:
        return min(0.2, default_pause_sec())
    low = clean_text(text)
    if any(marker in low for marker in _TWIST_PAUSE_MARKERS):
        return twist_pause_sec()
    return default_pause_sec()


def _silence_clip(duration: float, fps: int = 44100):
    from moviepy.audio.AudioClip import AudioClip

    dur = max(0.0, float(duration))
    if dur <= 1e-6:
        return None

    def _frame(t: float):
        return 0.0

    return AudioClip(_frame, duration=dur, fps=fps)


async def _edge_tts_save_line(text: str, audio_path: Path, *, voice: str, rate: str) -> None:
    # Edge TTS WebSocket 503/handshake 에러 시 최대 3회 재시도 + 백오프
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    last_exc = None
    for attempt in range(1, 4):
        try:
            communicate = edge_tts.Communicate(text, voice, rate=rate)
            await communicate.save(str(audio_path))
            return
        except Exception as exc:
            last_exc = exc
            if attempt < 3:
                wait = 1.5 * attempt
                print(
                    f"⚠️ Edge TTS (per-line) 시도 {attempt}/3 실패 "
                    f"({type(exc).__name__}): {str(exc)[:120]}. {wait:.1f}s 후 재시도",
                    flush=True,
                )
                await asyncio.sleep(wait)
                continue
    raise last_exc


@dataclass
class LineTiming:
    index: int
    text: str
    audio_start: float
    audio_end: float
    speech_duration: float
    pause_after_sec: float


def render_per_line_tts_timeline(
    script_lines: Sequence[str],
    audio_path: Path,
    subtitles_path: Path,
    *,
    voice: str,
    rate: str,
) -> Dict[str, Any]:
    """
    script_lines 각 줄 TTS → pause → concat → SubtitleChunk 타이밍(오디오 누적).
    """
    lines = [clean_text(str(x)) for x in script_lines if clean_text(str(x))]
    if not lines:
        lines = ["지금 뜨는 이슈 정리"]

    print("[rhythm] per-line tts enabled", flush=True)
    audio_path.parent.mkdir(parents=True, exist_ok=True)

    tmp_root = Path(tempfile.mkdtemp(prefix="todayddm_rhythm_tts_"))
    audio_clips: List[Any] = []
    timings: List[LineTiming] = []
    cursor = 0.0
    n = len(lines)

    try:
        for i, line in enumerate(lines):
            is_last = i >= n - 1
            pause_after = pause_after_for_line(line, is_last=is_last)
            seg_path = tmp_root / f"line_{i:03d}.mp3"

            asyncio.run(_edge_tts_save_line(line, seg_path, voice=voice, rate=rate))
            seg = AudioFileClip(str(seg_path))
            speech_dur = max(0.05, float(seg.duration or 0.05))
            start = cursor
            end = start + speech_dur

            print(
                f'[rhythm] line {i + 1}/{n} text="{line[:72]}{"…" if len(line) > 72 else ""}" '
                f"dur={speech_dur:.2f}s",
                flush=True,
            )
            print(f"[rhythm] pause_after={pause_after:.2f}s", flush=True)

            timings.append(
                LineTiming(
                    index=i,
                    text=line,
                    audio_start=start,
                    audio_end=end,
                    speech_duration=speech_dur,
                    pause_after_sec=pause_after,
                )
            )
            audio_clips.append(seg)
            cursor = end

            if pause_after > 1e-6:
                sil = _silence_clip(pause_after)
                if sil is not None:
                    audio_clips.append(sil)
                    cursor += pause_after

        # Patch #56: 영상 최소 길이 보장 (짧은 대본일 때 끝에 무음 padding)
        # B-roll은 별도 repeat_video_clip(...)이 자동 loop함. 영상 길이를 늘림.
        try:
            import os as _os
            min_dur = float(_os.getenv("VIDEO_MIN_DURATION_SEC", "30"))
            max_pad = float(_os.getenv("VIDEO_MAX_PADDING_SEC", "30"))  # 안전 상한
        except Exception:
            min_dur = 30.0
            max_pad = 30.0
        if cursor < min_dur:
            padding_needed = min(min_dur - cursor, max_pad)
            if padding_needed > 0.1:
                sil = _silence_clip(padding_needed)
                if sil is not None:
                    audio_clips.append(sil)
                    print(
                        f"[rhythm] Patch #56: 영상 padding +{padding_needed:.1f}s "
                        f"(speech={cursor:.1f}s < min={min_dur:.0f}s) — B-roll loop으로 채워짐",
                        flush=True,
                    )
                    cursor += padding_needed

        if not audio_clips:
            raise RuntimeError("per-line TTS: 생성된 오디오 클립 없음")

        combined = concatenate_audioclips(audio_clips)
        combined.write_audiofile(
            str(audio_path),
            fps=44100,
            nbytes=2,
            codec="libmp3lame",
            verbose=False,
            logger=None,
        )
        combined.close()
        for c in audio_clips:
            try:
                c.close()
            except Exception:
                pass

        with AudioFileClip(str(audio_path)) as measured:
            total_duration = float(measured.duration or cursor)

        subtitle_payloads: List[Dict[str, Any]] = [
            {
                "text": t.text,
                "start": round(t.audio_start, 4),
                "end": round(t.audio_end, 4),
                "pause_after_sec": t.pause_after_sec,
                "speech_duration": round(t.speech_duration, 4),
            }
            for t in timings
        ]

        save_json(
            subtitles_path,
            {
                "mode": "per_line_audio_offsets",
                "voice": voice,
                "rate": rate,
                "line_timings": subtitle_payloads,
                "total_duration": round(total_duration, 4),
                "word_timestamps": [],
            },
        )

        print(f"[rhythm] subtitles_from_audio_offsets count={len(subtitle_payloads)}", flush=True)
        print(f"[rhythm] total_audio_duration={total_duration:.2f}s", flush=True)

        return {
            "path": str(audio_path),
            "total_duration": total_duration,
            "line_timings": timings,
            "subtitle_payloads": subtitle_payloads,
            "word_timestamps": [],
        }
    finally:
        for p in tmp_root.glob("*.mp3"):
            try:
                p.unlink()
            except OSError:
                pass
        try:
            tmp_root.rmdir()
        except OSError:
            pass


def line_timings_to_subtitle_chunks(
    timings: Sequence[LineTiming],
) -> List[Tuple[str, float, float]]:
    """(text, start, end) — trend_factory.SubtitleChunk 생성용."""
    return [(t.text, float(t.audio_start), float(t.audio_end)) for t in timings]


def validate_voice_subtitles_contract(payload: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """rhythm 모드 voice_subtitles JSON 계약 검증."""
    issues: List[str] = []
    if str(payload.get("mode") or "") != "per_line_audio_offsets":
        issues.append(f"mode must be per_line_audio_offsets (got {payload.get('mode')!r})")
    timings = payload.get("line_timings")
    if not isinstance(timings, list) or not timings:
        issues.append("line_timings must be a non-empty list")
        return False, issues

    total_duration = float(payload.get("total_duration") or 0.0)
    prev_end = -1.0
    for i, row in enumerate(timings):
        if not isinstance(row, dict):
            issues.append(f"line_timings[{i}] must be object")
            continue
        for key in ("text", "start", "end"):
            if key not in row:
                issues.append(f"line_timings[{i}] missing {key}")
        try:
            start = float(row.get("start", -1))
            end = float(row.get("end", -1))
        except (TypeError, ValueError):
            issues.append(f"line_timings[{i}] start/end must be numeric")
            continue
        if end < start:
            issues.append(f"line_timings[{i}] end < start")
        if start < prev_end - 0.001:
            issues.append(f"line_timings[{i}] overlaps previous line")
        prev_end = end

    if total_duration > 0 and timings:
        last = timings[-1]
        if isinstance(last, dict):
            try:
                last_end = float(last.get("end", 0.0))
                if last_end > total_duration + 0.05:
                    issues.append("last line end exceeds total_duration")
            except (TypeError, ValueError):
                issues.append("line_timings[-1].end invalid")
    return not issues, issues


def resolve_rhythm_render_duration(
    *,
    raw_audio_duration: float,
    subtitle_end: float = 0.0,
    explicit_total_duration: Optional[float] = None,
) -> float:
    """
    Pick the render duration for per-line rhythm mode.

    Some MP3 readers under-report concatenated per-line audio. The timeline JSON
    is the source of truth, so render must cover that duration to avoid a black
    visual tail after the background sequence ends.
    """
    candidates = [float(raw_audio_duration or 0.0), float(subtitle_end or 0.0)]
    if explicit_total_duration is not None:
        candidates.append(float(explicit_total_duration or 0.0))
    return max(0.1, max(candidates))
