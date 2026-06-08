from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from todayddm_trend_factory import (
    append_recent_broll_paths,
    collect_broll_paths_from_visual_assets,
    load_cross_run_recent_broll_paths,
)


class CrossRunBrollTests(unittest.TestCase):
    def test_collect_broll_paths_from_visual_assets(self) -> None:
        paths = collect_broll_paths_from_visual_assets(
            {
                "line_level_placement_report": [
                    {"broll_path": "/a/one.mp4"},
                    {"selected_path": "/a/two.mp4"},
                ],
                "scene_broll_plan_rendered": [
                    {"broll_path": "/a/one.mp4"},
                ],
            }
        )
        self.assertEqual(paths, ["/a/one.mp4", "/a/two.mp4"])

    def test_append_and_load_cross_run_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path_file = Path(tmp) / "recent_broll_paths.json"
            with mock.patch("todayddm_trend_factory.RECENT_BROLL_PATHS_JSON", path_file):
                with mock.patch("todayddm_trend_factory.CROSS_RUN_BROLL_HISTORY_N", 5):
                    append_recent_broll_paths(["/stock/a.mp4", "/stock/b.mp4"])
                    append_recent_broll_paths(["/stock/c.mp4"])
                    loaded = load_cross_run_recent_broll_paths(limit=5)
                    self.assertEqual(loaded, ["/stock/a.mp4", "/stock/b.mp4", "/stock/c.mp4"])
                    payload = json.loads(path_file.read_text(encoding="utf-8"))
                    self.assertIn("paths", payload)


if __name__ == "__main__":
    unittest.main()
