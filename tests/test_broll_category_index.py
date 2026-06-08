import unittest

from broll_category_index import (
    allowed_categories_for_topic,
    category_pool_for_topic,
    classify_asset_category,
    resolve_topic_categories,
    summarize_broll_category_selection,
)


def _item(path: str, **extra) -> dict:
    row = {"path": path, "local_path": path}
    row.update(extra)
    return row


class BrollCategoryIndexTests(unittest.TestCase):
    def test_economy_topic_excludes_idol(self):
        items = [
            _item("/stock/idol_dance.mp4", visual_tags=["idol", "dance"]),
            _item("/stock/factory_workers.mp4", visual_tags=["factory", "workers"]),
            _item("/stock/office_meeting.mp4", visual_tags=["office", "meeting"]),
            _item("/stock/city_skyline.mp4", visual_tags=["city", "skyline"]),
        ]
        pool, meta = category_pool_for_topic(items, "삼성전자 총파업", "노조 파업")
        paths = {str(x["path"]) for x in pool}
        self.assertNotIn("/stock/idol_dance.mp4", paths)
        self.assertIn("/stock/factory_workers.mp4", paths)
        self.assertEqual(meta["topic_primary_category"], "economy")
        self.assertGreater(meta["rejected_by_category_count"], 0)

    def test_sports_topic_excludes_factory(self):
        items = [
            _item("/stock/baseball_stadium.mp4", visual_tags=["baseball", "stadium"]),
            _item("/stock/factory_line.mp4", visual_tags=["factory", "semiconductor"]),
            _item("/stock/generic_crowd.mp4", visual_tags=["crowd", "city"]),
        ]
        pool, meta = category_pool_for_topic(items, "프로야구 벤치클리어링", "")
        paths = {str(x["path"]) for x in pool}
        self.assertIn("/stock/baseball_stadium.mp4", paths)
        self.assertNotIn("/stock/factory_line.mp4", paths)
        self.assertEqual(meta["topic_primary_category"], "sports")

    def test_entertainment_topic_excludes_office(self):
        items = [
            _item("/stock/kpop_concert.mp4", visual_tags=["kpop", "concert"]),
            _item("/stock/office_desk.mp4", visual_tags=["office", "business"]),
            _item("/stock/generic_news.mp4", visual_tags=["news", "general"]),
        ]
        pool, _meta = category_pool_for_topic(items, "칸 영화제 아이돌 컴백", "")
        paths = {str(x["path"]) for x in pool}
        self.assertIn("/stock/kpop_concert.mp4", paths)
        self.assertNotIn("/stock/office_desk.mp4", paths)

    def test_generic_fallback_when_primary_pool_small(self):
        items = [
            _item("/stock/factory_only.mp4", visual_tags=["factory"]),
            _item("/stock/cityscape.mp4", visual_tags=["city", "skyline"]),
            _item("/stock/idol.mp4", visual_tags=["idol"]),
        ]
        pool, meta = category_pool_for_topic(items, "기업 경제 실적", "회사 실적", min_candidates=3)
        paths = {str(x["path"]) for x in pool}
        self.assertIn("/stock/factory_only.mp4", paths)
        self.assertIn("/stock/cityscape.mp4", paths)
        self.assertNotIn("/stock/idol.mp4", paths)
        self.assertTrue(meta["used_generic_fallback"])

    def test_multi_category_topic_allowed_pools(self):
        primary, secondary = resolve_topic_categories("삼성전자 총파업", "노조 파업")
        allowed = allowed_categories_for_topic(primary, secondary)
        self.assertEqual(primary, "economy")
        self.assertIn("social", secondary)
        self.assertIn("economy", allowed)
        self.assertIn("social", allowed)
        self.assertNotIn("entertainment", allowed)

    def test_category_mismatch_count_in_summary(self):
        rows = [
            {
                "broll_path": "/stock/a.mp4",
                "asset_category": "economy",
                "matched_topic_category": "economy",
            },
            {
                "broll_path": "/stock/b.mp4",
                "asset_category": "entertainment",
                "matched_topic_category": "mismatch",
                "rejected_by_category": True,
            },
        ]
        summary = summarize_broll_category_selection(
            rows,
            {"topic_primary_category": "economy", "topic_secondary_categories": ["social"]},
        )
        self.assertEqual(summary["category_mismatch_count"], 1)
        self.assertEqual(summary["selected_asset_category_counts"]["economy"], 1)
        self.assertEqual(summary["topic_primary_category"], "economy")

    def test_aroll_only_rows_not_counted_as_generic_fallback(self):
        rows = [
            {
                "broll_path": "/yt/scene_a.mp4",
                "source_type": "scene_clip",
                "is_aroll": True,
            },
            {
                "broll_path": "/yt/scene_b.mp4",
                "source_type": "youtube",
                "is_aroll": True,
            },
        ]
        summary = summarize_broll_category_selection(
            rows,
            {"topic_primary_category": "entertainment", "topic_secondary_categories": []},
        )
        self.assertEqual(summary["aroll_selected_count"], 2)
        self.assertEqual(summary["broll_selected_count"], 0)
        self.assertEqual(summary["generic_fallback_ratio"], 0.0)
        self.assertEqual(summary["selected_asset_category_counts"].get("entertainment"), 2)

    def test_social_topic_uses_strict_primary_pool(self):
        items = [
            _item("/stock/crowd_a.mp4", visual_tags=["crowd", "city"]),
            _item("/stock/crowd_b.mp4", visual_tags=["crowd", "protest"]),
            _item("/stock/crowd_c.mp4", visual_tags=["crowd", "people"]),
            _item("/stock/generic_city.mp4", visual_tags=["abstract", "pattern"]),
            _item("/stock/idol.mp4", visual_tags=["idol", "dance"]),
        ]
        pool, meta = category_pool_for_topic(items, "공공시설 사회 논란", "시민 개선")
        paths = {str(x["path"]) for x in pool}
        self.assertEqual(meta["topic_primary_category"], "social")
        self.assertEqual(meta["category_pool_tier"], "strict_primary")
        self.assertFalse(meta["used_generic_fallback"])
        self.assertNotIn("/stock/generic_city.mp4", paths)
        self.assertNotIn("/stock/idol.mp4", paths)
        self.assertEqual(len(pool), 3)
        self.assertEqual(
            classify_asset_category(_item("/x/cosplay.mp4", visual_tags=["cosplay"])),
            "entertainment",
        )
        self.assertEqual(
            classify_asset_category(_item("/x/factory.mp4", visual_tags=["factory", "workers"])),
            "economy",
        )


if __name__ == "__main__":
    unittest.main()
