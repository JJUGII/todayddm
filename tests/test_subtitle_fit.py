from __future__ import annotations

import unittest

from common import clean_subtitle_text
from todayddm_trend_factory import (
    SubtitleChunk,
    estimate_wrapped_text_height,
    _effective_subtitle_safe_bounds,
    _lines_from_sentence_units,
    group_subtitle_chunks_by_paragraph,
    resolve_subtitle_font_and_wrap,
)


class SubtitleFitTests(unittest.TestCase):
    def test_sentence_units_no_char_split(self) -> None:
        line = "여러분도 이 열풍에 동참해보세요!"
        parts = _lines_from_sentence_units(line)
        self.assertEqual(parts, [line])

    def test_resolve_subtitle_font_shrinks_for_long_text(self) -> None:
        short_fs, _, _ = resolve_subtitle_font_and_wrap(
            "짧은 문장입니다.",
            max_pixel_width=900,
            stroke_width=7,
            highlight=False,
        )
        long_fs, _, _ = resolve_subtitle_font_and_wrap(
            "여러분도 이 열풍에 동참해보세요! 지금 바로 챌린지에 참여해 보세요!",
            max_pixel_width=900,
            stroke_width=7,
            highlight=False,
        )
        self.assertGreaterEqual(short_fs, long_fs)

    def test_paragraph_subtitle_groups_lines(self) -> None:
        chunks = [
            SubtitleChunk("첫 번째 문장입니다.", 0.0, 3.0),
            SubtitleChunk("두 번째 문장입니다.", 3.2, 6.0),
            SubtitleChunk("세 번째 문장입니다.", 6.2, 9.0),
        ]
        grouped = group_subtitle_chunks_by_paragraph(chunks, 2)
        self.assertEqual(len(grouped), 2)
        self.assertIn("\n", grouped[0].text)
        self.assertEqual(grouped[0].start, 0.0)
        self.assertEqual(grouped[0].end, 6.0)
        self.assertEqual(grouped[1].text, "세 번째 문장입니다.")

    def test_paragraph_subtitle_multiline_wrap(self) -> None:
        text = "한국 U-16 축구대표팀이 중국과의 경기에서 2-4로 패배했어요.\n한국은 경기 시작 36초 만에 첫 골을 허용하며 수비가 흔들렸습니다."
        fs, wrapped, _ = resolve_subtitle_font_and_wrap(
            text,
            max_pixel_width=900,
            stroke_width=7,
            highlight=False,
        )
        self.assertGreaterEqual(fs, 28)
        self.assertIn("\n", wrapped)

    def test_clean_subtitle_text_preserves_paragraph_break(self) -> None:
        raw = "첫 문장입니다.\n두 번째 문장입니다."
        cleaned = clean_subtitle_text(raw)
        self.assertIn("\n", cleaned)
        self.assertIn("첫 문장", cleaned)
        self.assertIn("두 번째", cleaned)

    def test_paragraph_subtitle_fits_safe_height(self) -> None:
        text = (
            "틱톡에서 인기 폭발 중인 랜덤 댄스 챌린지!\n"
            "틱톡은 Z세대에게 가장 영향력 있는 채널이에요."
        )
        max_h = _effective_subtitle_safe_bounds()[2]
        fs, wrapped, _ = resolve_subtitle_font_and_wrap(
            text,
            max_pixel_width=980,
            stroke_width=7,
            highlight=False,
            max_pixel_height=max_h,
        )
        height = estimate_wrapped_text_height(wrapped, fs, 7)
        self.assertLessEqual(height, max_h)
        self.assertIn("Z세대", wrapped)
        self.assertIn("랜덤 댄스", wrapped)

    def test_long_last_card_not_truncated(self) -> None:
        text = "여러분은 어떤 댄스 챌린지를 생각하고 계신가요? 댓글로 알려주세요."
        max_h = _effective_subtitle_safe_bounds()[2]
        _, wrapped, _ = resolve_subtitle_font_and_wrap(
            text,
            max_pixel_width=980,
            stroke_width=7,
            highlight=False,
            max_pixel_height=max_h,
        )
        self.assertIn("댓글로", wrapped)
        self.assertIn("알려주세요", wrapped)


if __name__ == "__main__":
    unittest.main()
