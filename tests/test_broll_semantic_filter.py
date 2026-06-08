from __future__ import annotations

import unittest
from typing import Any, Dict, List

from quality_checker import resolve_overall_quality_status
from todayddm_broll_selector import (
    TOPIC_PROFILE_LABOR_ECONOMY_SOCIAL,
    detect_topic_visual_profile,
    evaluate_semantic_relevance,
    labor_economy_social_profile_active,
    pick_broll_for_scene,
    semantic_tag_hits_for_item,
    summarize_broll_semantic_selection,
)


def _item(path: str, tags: List[str] | None = None) -> Dict[str, Any]:
    return {
        "local_path": path,
        "path": path,
        "quality_score": 80,
        "visual_tags": tags or [],
        "broll_visual_tags": tags or [],
        "title": path,
    }


class BrollSemanticFilterTests(unittest.TestCase):
    def test_detect_labor_topic_profile(self) -> None:
        profile = detect_topic_visual_profile("삼성전자 총파업 선언")
        self.assertEqual(profile, TOPIC_PROFILE_LABOR_ECONOMY_SOCIAL)
        self.assertFalse(labor_economy_social_profile_active(detect_topic_visual_profile("에이핑크 신곡 컴백")))

    def test_forbidden_cosplay_dance_wedding_starbucks_on_labor_topic(self) -> None:
        scene = {"topic": "삼성전자 총파업 선언", "script_text": "노조가 총파업을 선언했습니다"}
        profile = detect_topic_visual_profile(scene["topic"], scene["script_text"])
        for path, expected in (
            ("todayddm_stock/raw/cosplay_dance_01.mp4", "cosplay"),
            ("todayddm_stock/raw/kpop_dance_cover.mp4", "dance"),
            ("todayddm_stock/raw/wedding_hall_clip.mp4", "wedding"),
            ("todayddm_stock/raw/starbucks_cup_promo.mp4", "starbucks"),
            ("todayddm_stock/raw/연예인_인터뷰.mp4", "연예"),
        ):
            hits = semantic_tag_hits_for_item(_item(path), profile=profile)
            self.assertTrue(hits["forbidden_hard"], path)
            joined = " ".join(hits["forbidden_tag_hits"])
            self.assertIn(expected, joined, path)

    def test_allowed_factory_protest_workers_on_labor_topic(self) -> None:
        scene = {"topic": "삼성전자 총파업", "script_text": "공장과 노조"}
        profile = detect_topic_visual_profile(scene["topic"], scene["script_text"])
        for path in (
            "todayddm_stock/raw/factory_workers_protest.mp4",
            "todayddm_stock/raw/company_meeting_room.mp4",
            "todayddm_stock/raw/반도체_공장_야간.mp4",
        ):
            hits = semantic_tag_hits_for_item(_item(path, ["factory", "workers"]), profile=profile)
            self.assertFalse(hits["forbidden_hard"], path)
            self.assertTrue(hits["allowed_tag_hits"], path)

    def test_pick_broll_rejects_forbidden_when_alternatives_exist(self) -> None:
        scene = {
            "topic": "삼성전자 총파업 선언",
            "script_text": "노조 파업",
            "emotion": "news",
            "keywords": ["strike", "factory"],
            "visual_tags": ["news", "factory"],
            "motion_tags": ["medium"],
            "duration": 4.0,
        }
        items = [
            _item("todayddm_stock/raw/cosplay_party.mp4", ["cosplay", "dance"]),
            _item("todayddm_stock/raw/starbucks_latte.mp4", ["starbucks"]),
            _item("todayddm_stock/raw/factory_workers_line.mp4", ["factory", "workers"]),
            _item("todayddm_stock/raw/company_board_meeting.mp4", ["meeting", "business"]),
            _item("todayddm_stock/raw/city_news_briefing.mp4", ["news", "city"]),
        ]

        import todayddm_broll_selector as sel

        original = sel.load_broll_items
        try:
            sel.load_broll_items = lambda index_path=None: list(items)  # type: ignore[assignment]
            picked = pick_broll_for_scene(scene, used_paths=set())
        finally:
            sel.load_broll_items = original  # type: ignore[assignment]

        self.assertIsNotNone(picked)
        assert picked is not None
        path = str(picked.get("local_path") or "")
        self.assertNotIn("cosplay", path)
        self.assertNotIn("starbucks", path)
        self.assertTrue(
            any(x in path for x in ("factory", "company", "city", "workers", "meeting")),
            path,
        )
        self.assertEqual(picked.get("scene_pick_semantic_relevance_level"), "high")

    def test_quality_fail_when_forbidden_broll_ratio_high(self) -> None:
        overall, _status_reasons, warn_reasons = resolve_overall_quality_status(
            errors=[],
            warnings=["semantic B-roll mismatch: forbidden picks=2 (ratio=0.50)"],
            grade="B",
            weighted=84,
            first_pack={},
            retention_risk="low",
            report={"forbidden_broll_count": 2, "forbidden_broll_ratio": 0.5},
        )
        self.assertEqual(overall, "fail")
        self.assertTrue(any("semantic" in w for w in warn_reasons))

    def test_summarize_semantic_selection_warnings(self) -> None:
        rows = [
            {
                "selected_path": "todayddm_stock/raw/cosplay.mp4",
                "semantic_relevance_level": "low",
                "forbidden_tag_hits": ["cosplay"],
            },
            {
                "selected_path": "todayddm_stock/raw/factory.mp4",
                "semantic_relevance_level": "high",
                "forbidden_tag_hits": [],
            },
        ]
        summary = summarize_broll_semantic_selection(rows)
        self.assertEqual(summary["forbidden_broll_count"], 1)
        self.assertGreater(summary["forbidden_broll_ratio"], 0.0)
        self.assertTrue(summary["semantic_relevance_warnings"])


if __name__ == "__main__":
    unittest.main()
