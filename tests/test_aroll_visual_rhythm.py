from __future__ import annotations

import unittest

from visual_rhythm import (
    HOOK_SCENE_MAX_DURATION,
    asset_clip_identity,
    choose_rhythm_scene_segment,
    is_same_clip_repeat,
    resolve_clip_role,
    score_hook_visual_asset,
    summarize_visual_rhythm,
    target_clip_duration_for_role,
)


class ArollVisualRhythmTests(unittest.TestCase):
    def test_same_youtube_source_different_scene_clip_allowed(self) -> None:
        prev = asset_clip_identity({"path": "/a.mp4", "start": 0.0, "end": 2.0, "clip_id": "c1"})
        item = {"path": "/a.mp4", "start": 2.5, "end": 4.5, "clip_id": "c2"}
        self.assertFalse(is_same_clip_repeat(prev, item))

    def test_same_clip_repeat_blocked(self) -> None:
        item = {"path": "/a.mp4", "start": 1.0, "end": 3.0, "clip_id": "c1"}
        ident = asset_clip_identity(item)
        self.assertTrue(is_same_clip_repeat(ident, item))

    def test_hook_role_resolves_for_early_line(self) -> None:
        role = resolve_clip_role(line_index=1, scene_start=1.2, total_lines=12, is_cta_line=False)
        self.assertEqual(role, "hook")

    def test_hook_trim_max_duration(self) -> None:
        start, end, reason = choose_rhythm_scene_segment(
            10.0,
            target_duration=2.5,
            clip_role="hook",
        )
        self.assertLessEqual(end - start, HOOK_SCENE_MAX_DURATION + 0.01)
        self.assertIn("hook", reason)

    def test_body_target_duration(self) -> None:
        self.assertGreater(target_clip_duration_for_role("body"), target_clip_duration_for_role("hook"))

    def test_hook_visual_score_from_tags(self) -> None:
        asset = {"visual_tags": ["face", "reaction", "high_motion"], "motion_tags": ["camera_motion"]}
        row = score_hook_visual_asset(asset)
        self.assertGreater(float(row["hook_visual_score"]), 0.0)

    def test_split_hook_long_line_into_segments(self) -> None:
        from visual_rhythm import split_hook_visual_durations

        segs = split_hook_visual_durations(4.803, line_start=0.0, hook_changes_so_far=0)
        self.assertGreaterEqual(len(segs), 3)
        self.assertAlmostEqual(sum(segs), 4.803, places=2)
        self.assertLessEqual(max(segs), 1.81)
        self.assertGreaterEqual(min(segs), 0.95)

    def test_dark_asset_penalized_in_hook_score(self) -> None:
        from visual_rhythm import is_dark_visual_asset, score_hook_visual_asset

        dark = {"visual_tags": ["dark_footage", "low_brightness"], "brightness_profile": {"black_screen_risk": True, "dark_penalty": 50}}
        bright = {"visual_tags": ["face", "reaction", "high_motion"]}
        self.assertTrue(is_dark_visual_asset(dark))
        self.assertGreater(
            score_hook_visual_asset(bright)["hook_visual_score"],
            score_hook_visual_asset(dark)["hook_visual_score"],
        )

    def test_summarize_visual_rhythm_hook_change_count(self) -> None:
        rows = [
            {
                "clip_role": "hook",
                "start": 0.0,
                "duration": 1.4,
                "actual_clip_duration": 1.4,
                "clip_identity": "a|0|2|c1",
                "hook_visual_score": 40,
            },
            {
                "clip_role": "hook",
                "start": 1.4,
                "duration": 1.5,
                "actual_clip_duration": 1.5,
                "clip_identity": "a|2|4|c2",
                "hook_visual_score": 35,
            },
            {
                "clip_role": "hook",
                "start": 2.9,
                "duration": 1.6,
                "actual_clip_duration": 1.6,
                "clip_identity": "b|0|2|c3",
                "hook_visual_score": 30,
            },
            {
                "clip_role": "body",
                "start": 6.0,
                "duration": 2.2,
                "actual_clip_duration": 2.2,
                "clip_identity": "c|0|2|c4",
            },
        ]
        summary = summarize_visual_rhythm(rows)
        self.assertGreaterEqual(summary["hook_visual_change_count"], 2)
        self.assertGreater(summary["avg_clip_duration"], 0.0)
        self.assertIn("viral_visual_score", summary)


if __name__ == "__main__":
    unittest.main()
