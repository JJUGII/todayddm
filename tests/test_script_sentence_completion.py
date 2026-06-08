from __future__ import annotations

import os
import unittest
from unittest import mock
from typing import Any, Dict

from script_sentence_completion import (
    analyze_sentence_flow,
    build_article_fallback_ending,
    compute_conversational_style_score,
    compute_explanation_style_ratio,
    dedupe_adjacent_and_tail_phrases,
    finalize_shorts_script,
    has_clear_conclusion,
    line_ends_hanging,
    line_needs_merge_with_next,
    line_uses_informal_speech,
    merge_hanging_line_pairs,
    merge_tts_speech_fragments,
    regenerate_script_ending,
    script_uses_informal_speech,
    tail_has_duplicate_phrases,
)


class ScriptSentenceCompletionTests(unittest.TestCase):
    def test_informal_speech_detected(self) -> None:
        self.assertTrue(line_uses_informal_speech("아일릿이 지금 화제야."))
        self.assertFalse(line_uses_informal_speech("아일릿이 지금 화제예요."))
        self.assertTrue(script_uses_informal_speech(["보셨나요?", "봤어?"]))

    def test_merge_tts_speech_fragments(self) -> None:
        merged = merge_tts_speech_fragments(
            ["여러분도 이 열풍에 동참해", "보세요!", "댓글로 남겨주세요"]
        )
        self.assertEqual(merged[0], "여러분도 이 열풍에 동참해보세요!")
        self.assertEqual(len(merged), 2)

    def test_particle_ending_detected(self) -> None:
        self.assertTrue(line_ends_hanging("근데 진짜 문제는"))
        self.assertFalse(line_ends_hanging("여기서 반응이 갈렸습니다"))
        self.assertTrue(line_ends_hanging("근데 진짜 문제는"))
        self.assertFalse(line_ends_hanging("여기서 반응이 갈렸습니다"))

    def test_connector_ending_detected(self) -> None:
        self.assertTrue(line_ends_hanging("그래서"))
        self.assertFalse(line_ends_hanging("이게 문제인데"))

    def test_multiline_flow_incomplete_without_next(self) -> None:
        flow = analyze_sentence_flow(["왜 난리일까요", "근데 진짜 문제는"])
        self.assertGreaterEqual(flow["script_sentence_incomplete_count"], 1)
        self.assertIn("근데 진짜 문제는", flow["script_sentence_incomplete_lines"])

    def test_multiline_flow_complete_with_next_line(self) -> None:
        flow = analyze_sentence_flow(["근데 진짜 문제는", "여기서 반응이 갈렸습니다"])
        self.assertEqual(flow["script_sentence_incomplete_count"], 0)

    def test_cta_without_conclusion_flagged(self) -> None:
        lines = [
            "왜 난리일까요",
            "사람들이 멈췄습니다",
            "반응이 갈렸습니다",
            "현재 이러한 논란이 발생하고 있습니다",
            "보도에 따르면 후속 논의가 이어지고 있습니다",
            "댓글로 남겨주세요",
        ]
        flow = analyze_sentence_flow(lines)
        self.assertEqual(flow["script_sentence_incomplete_count"], 0)
        self.assertGreaterEqual(flow["script_ending_structure_issue_count"], 1)
        self.assertFalse(has_clear_conclusion(lines))

    def test_go_itda_complete_sentence_not_incomplete(self) -> None:
        line = "공공시설의 사용에 대한 개선 요구가 커지고 있다."
        self.assertFalse(line_ends_hanging(line))
        self.assertFalse(line_needs_merge_with_next(line))
        lines = [
            "첫 문장입니다.",
            "두 번째 문장입니다.",
            "세 번째입니다.",
            line,
            "댓글로 의견 남겨주세요!",
        ]
        flow = analyze_sentence_flow(lines)
        self.assertEqual(flow["script_sentence_incomplete_count"], 0)
        self.assertTrue(has_clear_conclusion(lines))

    def test_article_fallback_ending(self) -> None:
        ending = build_article_fallback_ending(
            {
                "topic": "공공시설 개선",
                "issue_details": {
                    "takeaway_message": "공공시설 이용 규칙이 바뀌고 있습니다",
                    "facts": ["서울시가 새 이용 가이드를 발표했습니다"],
                },
            }
        )
        self.assertGreaterEqual(len(ending), 3)
        self.assertTrue(any("결국" in ln or "핵심" in ln for ln in ending))
        self.assertTrue("댓글" in ending[-1] or "어떻게" in ending[-1])

    def test_finalize_applies_article_fallback_when_gpt_unavailable(self) -> None:
        body = [f"본문 {i}번째 줄입니다" for i in range(1, 12)]
        bad_tail = [
            "현재 이러한 논란이 발생하고 있습니다",
            "상황을 설명하면 복잡합니다",
            "댓글로 남겨주세요",
        ]
        data = finalize_shorts_script(
            {"script_lines": body + bad_tail},
            context={
                "topic": "공공시설",
                "issue_details": {
                    "takeaway_message": "공공시설 이용 규칙이 바뀌고 있습니다",
                    "facts": ["서울시가 새 가이드를 발표했습니다"],
                },
            },
            ask_json_fn=None,
        )
        self.assertIn("ending_applied_article_fallback", str(data.get("script_ending_warning") or ""))
        self.assertTrue(data.get("script_has_clear_conclusion"))
        self.assertEqual(data.get("script_sentence_incomplete_count"), 0)

    def test_explanation_style_ratio(self) -> None:
        ratio = compute_explanation_style_ratio(
            ["지금 반응이 갈립니다", "현재 이러한 논란이 발생하고 있습니다"]
        )
        self.assertGreaterEqual(ratio, 0.5)
        conv = compute_conversational_style_score(
            ["지금 반응이 갈립니다", "근데 여기서 다 틀립니다"]
        )
        self.assertGreater(conv, 50)

    def test_ending_regeneration_replaces_tail(self) -> None:
        body = [f"본문 {i}번째 줄입니다" for i in range(1, 12)]
        bad_tail = ["근데 진짜 문제는", "그래서", "댓글"]
        lines = body + bad_tail

        def mock_ask(_role: str, _prompt: str, **kwargs: Any) -> Dict[str, Any]:
            return {
                "ending_lines": [
                    "결국 핵심은 이겁니다",
                    "여기서 반응이 갈렸어요",
                    "여러분은 어떻게 보셨나요?",
                ],
                "conclusion": "결국 핵심은 이겁니다",
                "cta": "여러분은 어떻게 보셨나요?",
            }

        with mock.patch.dict(os.environ, {"ENABLE_ENDING_REWRITE": "true"}, clear=False):
            merged, ok, method = regenerate_script_ending(lines, {"topic": "테스트"}, mock_ask)
        self.assertTrue(ok)
        self.assertEqual(method, "gpt")
        self.assertGreater(len(merged), len(body))
        self.assertTrue(has_clear_conclusion(merged))

    def test_finalize_does_not_inject_fallback_cta(self) -> None:
        data = finalize_shorts_script(
            {
                "script_lines": [
                    "왜 이렇게 난리일까요",
                    "사람들이 멈췄습니다",
                    "근데 진짜 문제는",
                ]
            },
            context={"topic": "test"},
            ask_json_fn=None,
        )
        joined = " ".join(data.get("script_lines") or [])
        self.assertNotIn("added CTA line", str(data.get("script_ending_warning") or ""))
        self.assertNotIn("added conclusion line", str(data.get("script_ending_warning") or ""))
        self.assertFalse(joined.endswith("댓글로 남겨주세요"))
        self.assertGreaterEqual(int(data.get("script_sentence_incomplete_count") or 0), 1)

    def test_finalize_with_mock_regeneration(self) -> None:
        lines = [f"줄{i} 내용입니다" for i in range(1, 11)] + ["근데 진짜 문제는", "그래서"]

        def mock_ask(_role: str, _prompt: str, **kwargs: Any) -> Dict[str, Any]:
            return {
                "ending_lines": [
                    "결국 핵심은 이겁니다",
                    "여기서 반응이 갈렸어요",
                    "여러분은 어떻게 보셨나요?",
                ],
            }

        data = finalize_shorts_script(
            {"script_lines": lines},
            context={"topic": "test"},
            ask_json_fn=mock_ask,
        )
        self.assertTrue(data.get("ending_regenerated"))
        self.assertTrue(data.get("script_has_clear_conclusion"))

    def test_merge_hanging_line_pairs(self) -> None:
        merged = merge_hanging_line_pairs(["노인 후원 문화가 확산되고", "있어요."])
        self.assertEqual(len(merged), 1)
        self.assertIn("있어요", merged[0])
        self.assertEqual(analyze_sentence_flow(merged)["script_sentence_incomplete_count"], 0)

    def test_dedupe_tail_phrases(self) -> None:
        lines = [
            "여러분은 어떻게 보셨나요?",
            "결국 핵심은 이겁니다",
            "여러분 생각은 어떠신가요?",
            "결국 핵심은 이겁니다",
            "여러분 생각은 어떠신가요?",
        ]
        self.assertTrue(tail_has_duplicate_phrases(lines))
        deduped = dedupe_adjacent_and_tail_phrases(lines)
        norms = [x.lower() for x in deduped]
        self.assertEqual(norms.count("결국 핵심은 이겁니다"), 1)


if __name__ == "__main__":
    unittest.main()
