from __future__ import annotations

import unittest

from script_sentence_completion import finalize_shorts_script, is_incomplete_script_line


class ScriptEndingContractTests(unittest.TestCase):
    def test_detect_incomplete_trailing_particle(self) -> None:
        self.assertTrue(is_incomplete_script_line("그래서 핵심은"))
        self.assertFalse(is_incomplete_script_line("댓글로 남겨주세요"))

    def test_no_forced_fallback_cta_on_bad_ending(self) -> None:
        data = finalize_shorts_script(
            {
                "script_lines": [
                    "왜 이렇게 난리일까요",
                    "사람들이 멈춘 이유",
                    "근데 진짜 반전은",
                    "여기서 갈렸",
                ]
            },
            ask_json_fn=None,
        )
        self.assertNotIn("added CTA line", str(data.get("script_ending_warning") or ""))
        self.assertGreaterEqual(int(data.get("script_sentence_incomplete_count") or 0), 1)

    def test_clear_ending_when_conclusion_and_cta_present(self) -> None:
        data = finalize_shorts_script(
            {
                "script_lines": [
                    "왜 난리일까요",
                    "문제는 여기서",
                    "반응이 갈렸습니다",
                    "결국 핵심은 이겁니다",
                    "여러분은 어떻게 보셨나요?",
                ]
            },
            ask_json_fn=None,
        )
        self.assertTrue(data.get("script_has_clear_conclusion"))
        self.assertEqual(data.get("script_sentence_incomplete_count"), 0)


if __name__ == "__main__":
    unittest.main()
