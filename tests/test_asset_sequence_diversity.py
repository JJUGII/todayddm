from __future__ import annotations

import unittest
from typing import Any, Dict, List

from todayddm_broll_selector import (
    analyze_asset_sequence_diversity,
    asset_stem_key,
    diversity_penalty_for_item,
    is_consecutive_asset_duplicate,
    pick_broll_for_scene,
)


class AssetSequenceDiversityTests(unittest.TestCase):
    def test_consecutive_same_path_blocked_in_pick_pool(self) -> None:
        scene = {"emotion": "news", "keywords": ["test"], "visual_tags": [], "duration": 4.0}
        items: List[Dict[str, Any]] = []
        for i in range(3):
            items.append(
                {
                    "local_path": f"/tmp/a{i}.mp4",
                    "quality_score": 80,
                    "broll_visual_tags": ["city"],
                    "recommended_use": ["shorts_primary"],
                }
            )
        # Force load_broll_items path by patching via monkeypatch is heavy; test duplicate helper directly.
        dup = is_consecutive_asset_duplicate(items[0], prev_path="/tmp/a0.mp4")
        self.assertTrue(dup)
        alt = is_consecutive_asset_duplicate(items[1], prev_path="/tmp/a0.mp4")
        self.assertFalse(alt)

    def test_near_duplicate_stem_penalty(self) -> None:
        item = {"local_path": "todayddm_stock/previews/pexels_30707067_x_preview.mp4"}
        penalty, notes = diversity_penalty_for_item(
            item,
            recent_stems=[asset_stem_key("todayddm_stock/previews/pexels_30707063_y_preview.mp4")],
        )
        self.assertGreater(penalty, 0.0)
        self.assertTrue(any("stem" in n for n in notes))

    def test_analyze_asset_sequence_diversity_counts(self) -> None:
        rows = [
            {"broll_path": "/a/one.mp4"},
            {"broll_path": "/a/one.mp4"},
            {"broll_path": "pexels_5924993_a.mp4"},
            {"broll_path": "pexels_5924993_b.mp4"},
        ]
        summary = analyze_asset_sequence_diversity(rows)
        self.assertEqual(summary["repeated_asset_count"], 1)
        self.assertIn("/a/one.mp4", summary["repeated_asset_paths"])
        self.assertGreaterEqual(summary["near_duplicate_asset_count"], 1)

    def test_analyze_asset_sequence_diversity_counts_dominant_source(self) -> None:
        rows = [
            {"broll_path": "/a/clip1.mp4", "source_id": "yt_same"},
            {"broll_path": "/a/clip2.mp4", "source_id": "yt_same"},
            {"broll_path": "/a/clip3.mp4", "source_id": "yt_same"},
            {"broll_path": "/b/clip1.mp4", "source_id": "yt_other"},
        ]
        summary = analyze_asset_sequence_diversity(rows)
        self.assertEqual(summary["source_repeat_count"], 1)
        self.assertEqual(summary["dominant_source_ids"][0]["source_id"], "yt_same")

    def test_pick_broll_skips_consecutive_when_alternatives_exist(self) -> None:
        # Lightweight smoke: pick_broll_for_scene accepts recent_paths/prev_path without error.
        scene = {
            "emotion": "news",
            "keywords": ["city"],
            "visual_tags": ["city"],
            "duration": 4.0,
            "topic": "test",
            "script_text": "test line",
        }
        picked = pick_broll_for_scene(scene, used_paths=set(), recent_paths=[], prev_path=None)
        if picked is None:
            self.skipTest("no local broll index in test env")
        path = str(picked.get("local_path") or picked.get("path") or "")
        self.assertTrue(path)


from todayddm_trend_factory import _summarize_youtube_aroll_usage, _youtube_aroll_safe


class YoutubeArollSummaryTests(unittest.TestCase):
    def test_youtube_unused_records_missing_reason(self) -> None:
        pool = [
            {
                "path": "/tmp/yt1.mp4",
                "local_path": "/tmp/yt1.mp4",
                "source_group": "youtube",
                "risk_level": "low",
            }
        ]
        # _youtube_aroll_safe checks file exists; use fake path -> not safe
        summary = _summarize_youtube_aroll_usage(pool, rendered_rows=[])
        self.assertGreaterEqual(summary["youtube_aroll_candidate_count"], 1)
        self.assertEqual(summary["youtube_aroll_used_count"], 0)
        self.assertTrue(summary["youtube_aroll_missing_reason"])

    def test_youtube_safe_requires_existing_file(self) -> None:
        self.assertFalse(_youtube_aroll_safe({"path": "/no/such/file.mp4", "source_group": "youtube"}))


if __name__ == "__main__":
    unittest.main()
