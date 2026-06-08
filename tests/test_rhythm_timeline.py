from __future__ import annotations

import os
import unittest

import json
from pathlib import Path

from todayddm_speech_timeline import (
    LineTiming,
    default_pause_sec,
    line_timings_to_subtitle_chunks,
    pause_after_for_line,
    resolve_rhythm_render_duration,
    use_per_unit_tts,
    validate_voice_subtitles_contract,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class RhythmTimelineTests(unittest.TestCase):
    def test_per_line_subtitle_timing_schema_excludes_pause(self) -> None:
        timings = [
            LineTiming(index=0, text="첫 줄", audio_start=0.0, audio_end=1.2, speech_duration=1.2, pause_after_sec=0.25),
            LineTiming(index=1, text="둘째 줄", audio_start=1.45, audio_end=2.4, speech_duration=0.95, pause_after_sec=0.0),
        ]

        chunks = line_timings_to_subtitle_chunks(timings)

        self.assertEqual(chunks, [("첫 줄", 0.0, 1.2), ("둘째 줄", 1.45, 2.4)])
        self.assertLessEqual(chunks[0][2], timings[1].audio_start)
        self.assertLessEqual(chunks[-1][2], 2.4)

    def test_pause_after_for_line_keeps_last_line_short(self) -> None:
        old_default = os.environ.get("RHYTHM_DEFAULT_PAUSE_SEC")
        old_twist = os.environ.get("RHYTHM_TWIST_PAUSE_SEC")
        try:
            os.environ["RHYTHM_DEFAULT_PAUSE_SEC"] = "0.35"
            os.environ["RHYTHM_TWIST_PAUSE_SEC"] = "0.6"

            self.assertEqual(pause_after_for_line("근데 이게 반전입니다", is_last=False), 0.6)
            self.assertLessEqual(pause_after_for_line("마지막 줄입니다", is_last=True), 0.2)
        finally:
            if old_default is None:
                os.environ.pop("RHYTHM_DEFAULT_PAUSE_SEC", None)
            else:
                os.environ["RHYTHM_DEFAULT_PAUSE_SEC"] = old_default
            if old_twist is None:
                os.environ.pop("RHYTHM_TWIST_PAUSE_SEC", None)
            else:
                os.environ["RHYTHM_TWIST_PAUSE_SEC"] = old_twist

    def test_legacy_per_unit_flag_default_off(self) -> None:
        old_value = os.environ.get("USE_PER_UNIT_TTS")
        try:
            os.environ.pop("USE_PER_UNIT_TTS", None)

            self.assertFalse(use_per_unit_tts())
            self.assertGreaterEqual(default_pause_sec(), 0.0)
        finally:
            if old_value is not None:
                os.environ["USE_PER_UNIT_TTS"] = old_value

    def test_rhythm_render_duration_covers_audio_and_subtitles(self) -> None:
        self.assertEqual(
            resolve_rhythm_render_duration(
                raw_audio_duration=10.0,
                subtitle_end=10.8,
                explicit_total_duration=10.4,
            ),
            10.8,
        )
        self.assertEqual(
            resolve_rhythm_render_duration(
                raw_audio_duration=12.2,
                subtitle_end=11.9,
                explicit_total_duration=12.0,
            ),
            12.2,
        )

    def test_voice_subtitles_json_contract_from_fixture(self) -> None:
        payload = json.loads((FIXTURES / "voice_subtitles_rhythm_contract.json").read_text(encoding="utf-8"))
        ok, issues = validate_voice_subtitles_contract(payload)
        self.assertTrue(ok, issues)
        self.assertEqual(payload["mode"], "per_line_audio_offsets")
        self.assertGreaterEqual(len(payload.get("line_timings") or []), 1)


if __name__ == "__main__":
    unittest.main()
