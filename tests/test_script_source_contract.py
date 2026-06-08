from __future__ import annotations

import unittest

from todayddm_trend_factory import (
    GENERIC_SCRIPT_TEMPLATE_PHRASES,
    _build_article_script_context,
    _build_fallback_lines_from_source,
    _has_source_leak_text,
    _lines_from_sentence_units,
    _postprocess_shorts_script_data,
    _sanitize_article_text_for_script,
    _title_match_score,
    script_qc,
    resolve_subtitle_font_and_wrap,
)


class ScriptSourceContractTests(unittest.TestCase):
    def test_build_article_context_includes_body(self) -> None:
        ctx = _build_article_script_context(
            {"topic": "영화 군체 100만", "why_hot": "최단 기록"},
            {"facts": ["개봉 4일 100만"], "core_summary": "기록 경신"},
            {
                "articles": [
                    {
                        "url": "https://example.com/a",
                        "title": "군체 100만",
                        "text": "영화 군체가 개봉 4일 만에 100만 관객을 돌파했다. "
                        "업계 관계자들은 최단 기록이라며 놀라움을 표했다. "
                        "관객들은 스토리와 연출을 높이 평가하고 있다.",
                    }
                ]
            },
        )
        self.assertEqual(ctx["topic"], "영화 군체 100만")
        self.assertEqual(len(ctx["articles"]), 1)
        self.assertIn("100만", ctx["articles"][0]["text"])

    def test_fallback_lines_from_facts_not_templates(self) -> None:
        lines = _build_fallback_lines_from_source(
            {"topic": "영화 군체", "hook": "4일 만에 100만"},
            {
                "facts": ["개봉 4일 100만 돌파", "최단 기록"],
                "takeaway_message": "기록이 핵심입니다",
            },
            {"first_line_hook": "4일 만에 100만"},
        )
        joined = " ".join(lines)
        self.assertIn("100만", joined)
        for phrase in GENERIC_SCRIPT_TEMPLATE_PHRASES:
            self.assertNotIn(phrase, lines)

    def test_postprocess_keeps_full_sentence(self) -> None:
        data = _postprocess_shorts_script_data(
            {
                "script_lines": ["여러분도 이 열풍에 동참해보세요!"],
                "hook": "여러분도 이 열풍에 동참해보세요!",
                "cta": "댓글로 남겨주세요!",
            },
            fallback_lines=[],
        )
        lines = data.get("script_lines") or []
        self.assertTrue(any("동참해보세요" in ln for ln in lines))
        self.assertFalse(any(ln.strip() == "보세요!" for ln in lines))

    def test_postprocess_does_not_inject_template_lines(self) -> None:
        data = _postprocess_shorts_script_data(
            {
                "script_lines": ["군체 4일 100만", "최단 기록입니다"],
                "hook": "군체 4일 100만",
                "cta": "어떻게 보셨나요?",
            },
            fallback_lines=["개봉 4일 100만 돌파"],
        )
        lines = data.get("script_lines") or []
        joined = " ".join(lines)
        for phrase in GENERIC_SCRIPT_TEMPLATE_PHRASES:
            self.assertNotIn(phrase, joined)
        self.assertNotEqual(lines[0], "왜 이렇게 난리일까요")

    def test_article_sanitizer_removes_code_like_lines(self) -> None:
        text = (
            "이번 신제품은 6월 공개됐습니다.\n"
            "function render(){ console.log('debug'); return true; }\n"
            "소비자 반응은 가격과 성능에 집중됐습니다."
        )
        cleaned = _sanitize_article_text_for_script(text)
        self.assertIn("이번 신제품", cleaned)
        self.assertIn("소비자 반응", cleaned)
        self.assertNotIn("console.log", cleaned)

    def test_script_qc_rejects_source_leak_text(self) -> None:
        self.assertTrue(_has_source_leak_text("function render(){ return true; }"))
        data = {
            "script_lines": [
                "알고 계셨나요? 이 제품은 오늘 공개됐습니다.",
                "가격과 성능을 비교하는 반응이 빠르게 늘고 있는데요.",
                "function render(){ return true; }",
                "공개 직후 커뮤니티에서는 실사용성이 핵심 쟁점으로 떠올랐습니다.",
                "특히 배터리와 무게를 함께 보는 의견이 많았습니다.",
                "이 흐름은 단순한 신제품 관심을 넘어 구매 판단으로 이어집니다.",
                "핵심은 스펙보다 실제 생활에서 얼마나 편한지입니다.",
                "앞으로 초기 사용자 평가가 분위기를 가를 가능성이 큽니다.",
            ]
        }
        ok, reason = script_qc(data)
        self.assertFalse(ok)
        self.assertIn("소스코드", reason)

    def test_article_sanitizer_removes_wiki_and_crawler_meta(self) -> None:
        text = (
            "유재석은 경복궁 거리뷰 촬영 현장에서 포착됐다는 반응이 나왔습니다.\n"
            "나무위키 CC BY-NC-SA 2.0 KR 목차 Toggle reCAPTCHA Verification required.\n"
            "방송 장면과 지도 화면이 맞물리며 온라인에서 확인 요청이 이어졌습니다."
        )
        cleaned = _sanitize_article_text_for_script(text)
        self.assertIn("거리뷰", cleaned)
        self.assertIn("온라인", cleaned)
        self.assertNotIn("나무위키", cleaned)
        self.assertNotIn("reCAPTCHA", cleaned)

    def test_script_qc_rejects_article_meta_phrasing(self) -> None:
        data = {
            "script_lines": [
                "알고 계셨나요? 이 사진 한 장이 온라인에서 빠르게 퍼지고 있습니다.",
                "제공된 근거 본문에는 정확한 촬영 시점이 확인되지 않습니다.",
                "하지만 공개된 장면을 두고 실제 상황인지 묻는 반응이 이어지고 있는데요.",
                "특히 인물의 복장과 장소가 맞물리며 관심이 커지고 있습니다.",
                "관련 게시물은 짧은 시간 안에 여러 커뮤니티로 확산됐습니다.",
                "핵심은 사진 자체보다 확인되지 않은 추측이 커지는 속도입니다.",
                "그래서 추가 확인 없이 단정하는 흐름은 조심할 필요가 있습니다.",
                "앞으로 공식 설명이나 후속 장면이 나오면 분위기가 달라질 수 있습니다.",
            ]
        }
        ok, reason = script_qc(data)
        self.assertFalse(ok)
        self.assertIn("메타", reason)

    def test_youtube_title_score_penalizes_weak_context(self) -> None:
        query = "아키텍트 진격의 거인 콜라보"
        exact = "[아키텍트] 진격의 거인 콜라보레이션 공식 영상"
        guide = "아키텍트 다계정육성 및 무한 방치사냥 하는방법"
        self.assertGreater(_title_match_score(query, exact), _title_match_score(query, guide))
        self.assertLess(_title_match_score(query, guide), 4)

    def test_youtube_title_score_penalizes_lifestyle_on_news_query(self) -> None:
        query = "창고형 약국 약사 반발 뉴스"
        news = "창고형 약국에 약사들 반발 뉴스"
        vlog = "트레이더스 장보기 창고형 약국 쇼핑리스트 브이로그"
        self.assertGreater(_title_match_score(query, news), _title_match_score(query, vlog))


if __name__ == "__main__":
    unittest.main()
