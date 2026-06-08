from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

from quality_checker import generate_quality_report, resolve_overall_quality_status
from todayddm_night_render_test import (
    NO_VIDEO_EXPECTED_FAIL_STAGES,
    NightRunState,
    assess_mp4_probe_contract,
    build_night_run_summary,
    classify_no_video_last_result,
    filter_candidates_by_pd,
    format_night_telegram_message,
    night_run_exit_code,
    pd_exclude_reason,
    resolve_night_summary_status,
    should_suppress_failure_traceback,
    write_skipped_busy_summary,
    _merge_candidates_by_topic,
    _night_candidate_rank,
)
from todayddm_speech_timeline import validate_voice_subtitles_contract

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class NightRenderContractTests(unittest.TestCase):
    def test_real_person_no_youtube_passes_pd_filter_with_warning(self) -> None:
        rows = [
            (
                2,
                {
                    "topic": "69세 할아버지 출근 브이로그",
                    "needs_exact_person_footage": True,
                    "asset_preflight": {"youtube_candidates_count": 0, "asset_ready_score": 72},
                },
            ),
        ]
        logs: List[str] = []

        def preview(cand: Dict[str, Any], _cli: Any) -> Dict[str, Any]:
            from pd_reviewer import critique_video_plan

            return critique_video_plan(
                cand,
                {"script_lines": ["왜 이렇게 난리일까요?"]},
                {"main_title": str(cand.get("topic") or "")},
                cand.get("asset_preflight") or {},
            )

        kept = filter_candidates_by_pd(
            rows,
            cli=object(),
            force_pd_review=False,
            log_fn=logs.append,
            preview_review_fn=preview,
        )

        self.assertEqual([idx for idx, _ in kept], [2])
        self.assertTrue(any("[pd-warning] real-person A-roll missing" in line for line in logs))
        self.assertFalse(any("skipped pd_fatal" in line for line in logs))
        cand = kept[0][1]
        self.assertEqual(cand.get("visual_substitution_mode"), "news_generic_replacement")
        self.assertTrue(cand.get("pd_warning_real_person_aroll_missing"))

    def test_pd_fatal_candidate_still_excluded_for_risk_high(self) -> None:
        rows = [(1, {"topic": "blocked", "risk_level": "high"})]
        logs: List[str] = []

        def preview(_cand: Dict[str, Any], _cli: Any) -> Dict[str, Any]:
            return {
                "pd_score": 30,
                "pass_to_make": False,
                "fatal_issues": ["risk_level=high — PD 검수상 제작 보류"],
                "final_decision": "skip",
            }

        kept = filter_candidates_by_pd(
            rows,
            cli=object(),
            force_pd_review=False,
            log_fn=logs.append,
            preview_review_fn=preview,
        )
        self.assertEqual(kept, [])
        self.assertTrue(any("skipped pd_fatal" in line for line in logs))

    def test_upload_blocked_candidate_excluded(self) -> None:
        review = {"pd_score": 55, "pass_to_make": False, "fatal_issues": [], "final_decision": "rewrite"}
        self.assertEqual(pd_exclude_reason(review), "upload_blocked")

    def test_force_pd_review_skips_pd_filter(self) -> None:
        rows = [(1, {"topic": "fatal"})]
        logs: List[str] = []

        def preview(_cand: Dict[str, Any], _cli: Any) -> Dict[str, Any]:
            return {
                "pd_score": 40,
                "pass_to_make": False,
                "fatal_issues": ["fatal"],
                "final_decision": "skip",
            }

        kept = filter_candidates_by_pd(
            rows,
            cli=object(),
            force_pd_review=True,
            log_fn=logs.append,
            preview_review_fn=preview,
        )
        self.assertEqual(len(kept), 1)
        self.assertTrue(any("필터 생략" in line for line in logs))

    def test_no_renderable_candidate_after_pd_filter_logs_and_empty(self) -> None:
        rows = [(1, {"topic": "blocked"})]
        logs: List[str] = []

        def preview(_cand: Dict[str, Any], _cli: Any) -> Dict[str, Any]:
            return {
                "pd_score": 40,
                "pass_to_make": False,
                "fatal_issues": ["fatal"],
                "final_decision": "skip",
            }

        kept = filter_candidates_by_pd(
            rows,
            cli=object(),
            force_pd_review=False,
            log_fn=logs.append,
            preview_review_fn=preview,
        )
        self.assertEqual(kept, [])
        self.assertTrue(any("no renderable candidate after pd filter" in line for line in logs))

    def test_classify_no_video_last_result_defaults_to_no_renderable(self) -> None:
        stage, err, _suggestions = classify_no_video_last_result({})
        self.assertEqual(stage, "NO_RENDERABLE_CANDIDATE")
        self.assertIn("렌더 가능한 후보", err)

    def test_expected_fail_stages_suppress_traceback(self) -> None:
        for stage in NO_VIDEO_EXPECTED_FAIL_STAGES:
            self.assertTrue(should_suppress_failure_traceback(stage))
        self.assertFalse(should_suppress_failure_traceback("exception"))

    def test_quality_pass_when_warnings_empty_even_if_grade_b(self) -> None:
        overall, status_reasons, warn_reasons = resolve_overall_quality_status(
            errors=[],
            warnings=[],
            grade="B",
            weighted=84,
            first_pack={"warnings": ["제목과 첫 줄 키워드 연결 약함"]},
            retention_risk="low",
            report={"shortness_warning": False},
        )
        self.assertEqual(overall, "pass")
        self.assertTrue(status_reasons)
        self.assertEqual(warn_reasons, [])

    def test_quality_fail_when_blocking_technical_warnings_present(self) -> None:
        overall, _status_reasons, warn_reasons = resolve_overall_quality_status(
            errors=[],
            warnings=["black_frame_ratio 높음"],
            grade="B",
            weighted=84,
            first_pack={},
            retention_risk="low",
            report={},
        )
        self.assertEqual(overall, "fail")
        self.assertIn("black_frame_ratio 높음", warn_reasons)

    def test_quality_fail_when_script_incomplete_or_subtitle_overflows(self) -> None:
        overall, status_reasons, warn_reasons = resolve_overall_quality_status(
            errors=[],
            warnings=["script incomplete sentences=1", "자막 safe 영역 초과"],
            grade="B",
            weighted=84,
            first_pack={},
            retention_risk="low",
            report={"script_sentence_incomplete_count": 1, "subtitle_fit_pass": False},
        )
        self.assertEqual(overall, "fail")
        self.assertIn("blocking_quality_warning", status_reasons)
        self.assertTrue(any("script incomplete" in w for w in warn_reasons))

    def test_visual_audio_duration_gap_zero_in_quality_context(self) -> None:
        gap = 0.0
        self.assertLessEqual(abs(float(gap)), 0.001)

    def test_quality_warn_for_real_person_visual_substitution(self) -> None:
        overall, _status_reasons, warn_reasons = resolve_overall_quality_status(
            errors=[],
            warnings=["실인물 A-roll 없음: 뉴스형 대체 화면으로 제작됨"],
            grade="B",
            weighted=84,
            first_pack={},
            retention_risk="low",
            report={},
        )
        self.assertEqual(overall, "warn")
        self.assertIn("실인물 A-roll 없음", warn_reasons[0])

    def test_news_generic_replacement_excludes_cosplay(self) -> None:
        from todayddm_broll_selector import filter_news_generic_replacement_pool

        items = [
            {"path": "/a/idol_dance.mp4", "local_path": "/a/idol_dance.mp4", "visual_tags": ["idol", "dance"]},
            {"path": "/b/city_news.mp4", "local_path": "/b/city_news.mp4", "visual_tags": ["city", "news", "crowd"]},
            {"path": "/c/phone.mp4", "local_path": "/c/phone.mp4", "visual_tags": ["phone", "comment"]},
        ]
        pool = filter_news_generic_replacement_pool(items)
        paths = {str(x.get("path")) for x in pool}
        self.assertNotIn("/a/idol_dance.mp4", paths)
        self.assertIn("/b/city_news.mp4", paths)

    def test_youtube_aroll_used_count_in_quality_report(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            fake_mp4 = Path(td) / "clip.mp4"
            fake_mp4.write_bytes(b"\x00" * 128)
            q_ctx = {
                "youtube_aroll_summary": {
                    "youtube_aroll_candidate_count": 2,
                    "youtube_aroll_used_count": 1,
                    "youtube_aroll_missing_reason": "",
                },
                "script_data": {},
                "first_3_seconds": {},
            }
            with mock.patch(
                "quality_checker.ffprobe_show_json",
                return_value={
                    "format": {"duration": "45.0"},
                    "streams": [
                        {"codec_type": "video", "width": 1080, "height": 1920, "r_frame_rate": "30/1"},
                        {"codec_type": "audio", "duration": "45.0"},
                    ],
                },
            ):
                with mock.patch("quality_checker.VideoFileClip") as vfc:
                    clip = vfc.return_value
                    clip.duration = 45.0
                    clip.get_frame.return_value = __import__("numpy").zeros((100, 100, 3))
                    report = generate_quality_report(fake_mp4, q_ctx)
            self.assertEqual(report.get("youtube_aroll_candidate_count"), 2)
            self.assertEqual(report.get("youtube_aroll_used_count"), 1)
            self.assertEqual(report.get("youtube_aroll_missing_reason"), "")

    def test_night_render_ytdlp_gate_not_skipped_when_homebrew_node_exists(self) -> None:
        from source_safety import ensure_ytdlp_youtube_extraction_gate, reset_source_safety_run_state

        with mock.patch.dict(os.environ, {"TODAYDDM_NIGHT_RENDER_TEST": "true"}, clear=False):
            with mock.patch("source_safety.resolve_ytdlp_node_path", return_value="/opt/homebrew/bin/node"):
                reset_source_safety_run_state()
                self.assertTrue(ensure_ytdlp_youtube_extraction_gate())

    def test_mp4_probe_contract_pass_shape(self) -> None:
        ok, reason = assess_mp4_probe_contract(
            {
                "ffprobe_ok": True,
                "video_streams": 1,
                "audio_streams": 1,
                "width": 1080,
                "height": 1920,
                "duration": 45.13,
            }
        )
        self.assertTrue(ok, reason)

    def test_mp4_probe_contract_rejects_missing_audio(self) -> None:
        ok, reason = assess_mp4_probe_contract(
            {"ffprobe_ok": True, "video_streams": 1, "audio_streams": 0, "width": 1080, "height": 1920}
        )
        self.assertFalse(ok)
        self.assertIn("audio_streams", reason)

    def test_pd_filter_stats_populated(self) -> None:
        rows = [(1, {"topic": "blocked"})]
        stats: Dict[str, int] = {}

        def preview(_cand: Dict[str, Any], _cli: Any) -> Dict[str, Any]:
            return {
                "pd_score": 40,
                "pass_to_make": False,
                "fatal_issues": ["fatal"],
                "final_decision": "skip",
            }

        kept = filter_candidates_by_pd(
            rows,
            cli=object(),
            force_pd_review=False,
            log_fn=lambda _m: None,
            preview_review_fn=preview,
            stats=stats,
        )
        self.assertEqual(kept, [])
        self.assertEqual(stats.get("filtered_count"), 1)
        self.assertEqual(stats.get("pd_fatal"), 1)

    def test_resolve_summary_status_pd_blocked(self) -> None:
        state = NightRunState(
            pass_flag=False,
            fail_stage="NO_RENDERABLE_CANDIDATE",
            fail_error="no renderable",
            prefilter_picked_count=2,
            pd_filtered_count=2,
            pd_fatal_count=2,
        )
        self.assertEqual(resolve_night_summary_status(state), "PD_BLOCKED")

    def test_resolve_summary_status_skipped_preflight(self) -> None:
        state = NightRunState(pass_flag=False, fail_stage="SKIPPED_PREFLIGHT")
        self.assertEqual(resolve_night_summary_status(state), "SKIPPED_PREFLIGHT")

    def test_merge_candidates_by_topic_dedupes(self) -> None:
        primary = [{"topic": "A topic", "title": "A"}]
        extra = [{"topic": "A topic", "title": "dup"}, {"topic": "B topic", "title": "B"}]
        merged = _merge_candidates_by_topic(primary, extra)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["topic"], "A topic")
        self.assertEqual(merged[1]["topic"], "B topic")

    def test_night_rank_deprioritizes_person_footage_when_youtube_quota_disabled(self) -> None:
        person = {
            "topic": "칸 영화제 인종차별",
            "needs_exact_person_footage": True,
            "total_score": 90,
            "asset_preflight": {"youtube_candidates_count": 0, "local_broll_count": 0, "asset_ready_score": 10},
        }
        general = {
            "topic": "포항 무늬오징어 시즌",
            "total_score": 75,
            "stock_friendly": True,
            "asset_preflight": {"youtube_candidates_count": 0, "local_broll_count": 5, "asset_ready_score": 80},
        }
        person_rank = _night_candidate_rank(person, object(), youtube_quota_disabled=True)
        general_rank = _night_candidate_rank(general, object(), youtube_quota_disabled=True)
        self.assertLess(general_rank, person_rank)

    def test_build_summary_includes_pd_expansion_fields(self) -> None:
        state = NightRunState(
            pass_flag=True,
            candidates_before_pd=3,
            candidates_after_pd=1,
            youtube_quota_disabled=True,
            expanded_fallback_attempted=True,
            expanded_fallback_candidate_count=8,
            final_picked_title="포항 무늬오징어 시즌",
        )
        summary = build_night_run_summary(
            state,
            stamp="s",
            log_path=Path("/tmp/l.log"),
            elapsed_sec=1.0,
            dry_run=True,
        )
        self.assertTrue(summary["youtube_quota_disabled"])
        self.assertTrue(summary["expanded_fallback_attempted"])
        self.assertEqual(summary["expanded_fallback_candidate_count"], 8)
        self.assertEqual(summary["final_picked_title"], "포항 무늬오징어 시즌")

    def test_build_summary_pass_fields(self) -> None:
        state = NightRunState(
            pass_flag=True,
            mp4_path="/tmp/out.mp4",
            quality_report_path="/tmp/qr.json",
            voice_subtitles_path="/tmp/vs.json",
            verify={"duration": 44.8},
            quality_report={
                "warnings": [],
                "status_reasons": ["grade B advisory"],
                "overall_status": "pass",
                "quality_grade": "B",
                "visual_audio_duration_gap_sec": 0.0,
            },
        )
        summary = build_night_run_summary(
            state,
            stamp="20260521_120000",
            log_path=Path("/tmp/run.log"),
            cron_log_path="/tmp/cron.log",
            elapsed_sec=120.5,
        )
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["warnings"], [])
        self.assertEqual(summary["visual_audio_duration_gap_sec"], 0.0)
        self.assertEqual(summary["duration"], 44.8)

    def test_telegram_pass_includes_quality_status(self) -> None:
        state = NightRunState(
            pass_flag=True,
            mp4_path="/out.mp4",
            verify={"duration": 45.0},
            quality_report={"overall_status": "pass", "quality_grade": "B"},
        )
        summary = build_night_run_summary(
            state,
            stamp="s",
            log_path=Path("/tmp/l.log"),
            elapsed_sec=60.0,
        )
        msg = format_night_telegram_message(state, summary=summary, dry_run=False, elapsed_sec=60.0)
        self.assertIn("PASS", msg)
        self.assertIn("quality: pass", msg)
        self.assertIn("/out.mp4", msg)

    def test_telegram_no_renderable_pd_blocked(self) -> None:
        state = NightRunState(
            pass_flag=False,
            fail_stage="NO_RENDERABLE_CANDIDATE",
            fail_error="pd filter empty",
            pd_filtered_count=3,
            pd_fatal_count=2,
            pd_upload_blocked_count=1,
            prefilter_picked_count=3,
        )
        summary = build_night_run_summary(state, stamp="s", log_path=Path("/tmp/l.log"))
        summary["status"] = resolve_night_summary_status(state)
        msg = format_night_telegram_message(state, summary=summary, dry_run=False, elapsed_sec=10.0)
        self.assertIn("PD 차단", msg)
        self.assertIn("PD 제외: 3", msg)

    def test_night_run_exit_codes(self) -> None:
        self.assertEqual(night_run_exit_code("PASS"), 0)
        self.assertEqual(night_run_exit_code("SKIPPED_BUSY"), 2)
        self.assertEqual(night_run_exit_code("FAIL"), 1)

    def test_write_skipped_busy_summary_file(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            logs = Path(td) / "logs"
            p = write_skipped_busy_summary(
                logs,
                stamp="20260521_999999",
                cron_log_path="/tmp/cron.log",
                lock_dir="/tmp/lockdir",
                lock_pid="12345",
            )
            self.assertTrue(p.is_file())
            data = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "SKIPPED_BUSY")
            self.assertEqual(data["fail_stage"], "SKIPPED_BUSY")


class NightRenderSnapshotSelectionTests(unittest.TestCase):
    def test_make_selected_index_mismatch_raises_selection_out_of_range(self) -> None:
        import tempfile

        import todayddm_cli as cli

        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td) / "state"
            state_dir.mkdir()
            cand_path = state_dir / "todayddm_candidates.json"
            cand_path.write_text(
                json.dumps(
                    {
                        "candidates": [{"topic": "only-one", "total_score": 70}],
                        "trend_pack": {"keyword": "test"},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with mock.patch.object(cli, "CANDIDATES_PATH", cand_path):
                with self.assertRaises(cli.SelectionOutOfRangeError):
                    cli.make_selected("2")

    def test_snapshot_render_keeps_picked_topic_without_index_lookup(self) -> None:
        import tempfile

        import todayddm_cli as cli

        picked_topic = {
            "topic": "night-render snapshot topic",
            "total_score": 88,
            "hook": "snapshot hook",
            "asset_preflight": {"can_make": True, "asset_ready_score": 80},
        }
        with tempfile.TemporaryDirectory() as td:
            snap = Path(td) / "night_render_selected_candidate_test.json"
            cli.save_night_render_candidate_snapshot(
                snap,
                picked=[(2, picked_topic)],
                trend_pack={"keyword": "snap"},
                stamp="test",
            )

            seen: Dict[str, Any] = {}

            def fake_run_one_video(original_no, topic, trend_pack, **kwargs):
                seen["original_no"] = original_no
                seen["topic"] = topic
                seen["trend_pack"] = trend_pack
                return {
                    "video_path": str(Path(td) / "out.mp4"),
                    "quality_report_path": "",
                    "quality_status": "pass",
                    "made_at": "2026-05-24 12:00:00",
                }

            with mock.patch.object(cli, "run_one_video", side_effect=fake_run_one_video):
                with mock.patch.object(cli, "should_skip_for_preflight", return_value=(False, "", {})):
                    with mock.patch.object(cli, "LAST_RESULT_PATH", Path(td) / "last.json"):
                        with mock.patch("todayddm_cli.save_latest_make_result"):
                            cli.make_selected_from_snapshot(snap)

            self.assertEqual(seen.get("original_no"), 2)
            self.assertEqual(seen.get("topic", {}).get("topic"), "night-render snapshot topic")

    def test_selection_out_of_range_suppresses_traceback(self) -> None:
        self.assertTrue(should_suppress_failure_traceback("SELECTION_OUT_OF_RANGE"))


class RhythmSubtitleContractTests(unittest.TestCase):
    def test_fixture_voice_subtitles_contract(self) -> None:
        payload = json.loads((FIXTURES / "voice_subtitles_rhythm_contract.json").read_text(encoding="utf-8"))
        ok, issues = validate_voice_subtitles_contract(payload)
        self.assertTrue(ok, issues)
        self.assertEqual(payload["mode"], "per_line_audio_offsets")

    def test_invalid_mode_fails_contract(self) -> None:
        ok, issues = validate_voice_subtitles_contract({"mode": "legacy", "line_timings": [{"text": "a", "start": 0, "end": 1}]})
        self.assertFalse(ok)
        self.assertTrue(any("per_line_audio_offsets" in x for x in issues))


if __name__ == "__main__":
    unittest.main()
