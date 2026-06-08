from __future__ import annotations

import unittest
from pathlib import Path

from todayddm_trend_factory import _is_aroll_item


class ArollPriorityTests(unittest.TestCase):
    def test_scene_clip_counts_as_aroll(self) -> None:
        item = {
            "source": "scene_clip:youtube",
            "path": "/tmp/scene_001.mp4",
            "local_path": "/tmp/scene_001.mp4",
        }
        self.assertTrue(_is_aroll_item(item))

    def test_pexels_not_aroll(self) -> None:
        self.assertFalse(_is_aroll_item({"source": "pexels:stock", "path": "/tmp/x.mp4"}))


if __name__ == "__main__":
    unittest.main()
