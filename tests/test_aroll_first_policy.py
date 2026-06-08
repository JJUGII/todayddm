from __future__ import annotations

import unittest

from todayddm_trend_factory import (
    MIN_AROLL_SCENES_FOR_AROLL_ONLY,
    _aroll_blocks_consecutive,
    _effective_subtitle_safe_bounds,
    _scaled_subtitle_font,
    _summarize_youtube_aroll_usage,
)


class ArollFirstPolicyTests(unittest.TestCase):
    def test_aroll_allows_same_source_different_path(self) -> None:
        prev = "/tmp/scene_clip_a.mp4"
        item = {"path": "/tmp/scene_clip_b.mp4", "source": "scene_clip:youtube_abc", "video_id": "abc"}
        self.assertFalse(_aroll_blocks_consecutive(item, prev_selected_path=prev))

    def test_aroll_blocks_same_clip_identity(self) -> None:
        from visual_rhythm import asset_clip_identity

        item = {"path": "/tmp/scene_clip_a.mp4", "start": 1.0, "end": 3.0, "clip_id": "c1"}
        ident = asset_clip_identity(item)
        self.assertTrue(_aroll_blocks_consecutive(item, prev_selected_path="/tmp/scene_clip_a.mp4", prev_clip_identity=ident))

    def test_aroll_allows_same_path_different_segment(self) -> None:
        from visual_rhythm import asset_clip_identity

        prev_ident = asset_clip_identity({"path": "/tmp/a.mp4", "start": 0.0, "end": 2.0, "clip_id": "c1"})
        item = {"path": "/tmp/a.mp4", "start": 2.5, "end": 4.5, "clip_id": "c2"}
        self.assertFalse(_aroll_blocks_consecutive(item, prev_selected_path="/tmp/a.mp4", prev_clip_identity=prev_ident))

    def test_summarize_aroll_broll_counts(self) -> None:
        rows = [
            {"broll_path": "/a.mp4", "is_aroll": True, "source_type": "youtube"},
            {"broll_path": "/b.mp4", "is_aroll": True, "source_type": "scene_clip"},
            {"broll_path": "/local/stock.mp4", "is_aroll": False, "source_type": "local_broll", "selected_reason": "selector_pick"},
        ]
        summary = _summarize_youtube_aroll_usage([], rows)
        self.assertEqual(summary["aroll_used_count"], 2)
        self.assertEqual(summary["broll_used_count"], 1)
        self.assertAlmostEqual(summary["aroll_coverage_ratio"], 2 / 3, places=2)
        self.assertEqual(summary["broll_used_reason"], "aroll_gap_fill")

    def test_subtitle_safe_area_scale_expands_height(self) -> None:
        from todayddm_trend_factory import (
            SUBTITLE_BACKGROUND_PADDING_Y,
            SUBTITLE_SAFE_AREA_SCALE,
            TEMPLATE_SUBTITLE_SAFE_BOTTOM,
            TEMPLATE_SUBTITLE_SAFE_TOP,
        )

        base_h = (TEMPLATE_SUBTITLE_SAFE_BOTTOM - TEMPLATE_SUBTITLE_SAFE_TOP) - SUBTITLE_BACKGROUND_PADDING_Y * 2
        _, _, scaled_h = _effective_subtitle_safe_bounds()
        if SUBTITLE_SAFE_AREA_SCALE > 1.0:
            self.assertGreater(scaled_h, base_h)

    def test_scaled_subtitle_font(self) -> None:
        from todayddm_trend_factory import SUBTITLE_FONT_SCALE

        if SUBTITLE_FONT_SCALE > 1.0:
            self.assertGreater(_scaled_subtitle_font(84), 84)

    def test_min_aroll_scenes_default(self) -> None:
        self.assertGreaterEqual(MIN_AROLL_SCENES_FOR_AROLL_ONLY, 3)


if __name__ == "__main__":
    unittest.main()
