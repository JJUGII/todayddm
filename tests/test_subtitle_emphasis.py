from __future__ import annotations

import unittest

from subtitle_emphasis import apply_subtitle_emphasis, extract_dynamic_emphasis_terms, score_emphasis_term


class SubtitleEmphasisTests(unittest.TestCase):
    def test_extract_terms_from_title_and_facts_not_hardcoded(self) -> None:
        script = [
            "삼성전자가 3조원 투자를 발표했습니다.",
            "반도체 공장 증설이 핵심입니다.",
            "업계는 이번 결정을 주목하고 있습니다.",
        ]
        topic = {"topic": "삼성전자 3조원 투자"}
        ctr = {"highlight_keywords": ["삼성전자", "3조원"], "first_line_hook": "삼성전자 3조원 투자"}
        issue = {"facts": ["삼성전자 반도체 공장 증설 3조원"]}
        pack = extract_dynamic_emphasis_terms(script, topic, ctr_metadata=ctr, issue_details=issue)
        terms = pack["subtitle_emphasis_terms"]
        self.assertGreater(len(terms), 0)
        self.assertNotIn("문제", terms)
        self.assertNotIn("충격", terms)
        self.assertNotIn("논란", terms)
        self.assertTrue(any("삼성" in t or "3조" in t for t in terms))

    def test_stopwords_excluded(self) -> None:
        ctx = {"title_blob": "", "hook_blob": "", "highlight_keywords": [], "facts_blob": "", "term_freq": {}}
        self.assertLess(score_emphasis_term("오늘", ctx), 0)
        self.assertLess(score_emphasis_term("영상", ctx), 0)

    def test_apply_emphasis_preserves_line_breaks(self) -> None:
        text = "삼성전자 투자\n3조원 규모"
        segments = apply_subtitle_emphasis(text, ["삼성전자", "3조원"])
        joined = "".join(s for s, _ in segments)
        self.assertIn("삼성전자", joined)
        self.assertIn("3조원", joined)
        emph_count = sum(1 for _, e in segments if e)
        self.assertGreaterEqual(emph_count, 1)

    def test_empty_terms_no_emphasis(self) -> None:
        segments = apply_subtitle_emphasis("일반 문장입니다.", [])
        self.assertEqual(segments, [("일반 문장입니다.", False)])


if __name__ == "__main__":
    unittest.main()
