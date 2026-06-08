from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from googleapiclient.errors import HttpError

import source_safety
import youtube_metrics
from source_safety import (
    build_ytdlp_command,
    build_ytdlp_extraction_args,
    build_ytdlp_js_runtime_args,
    disable_youtube_api_for_run,
    ensure_ytdlp_youtube_extraction_gate,
    is_blocked_source_url,
    is_youtube_api_rate_limit_error,
    js_runtime_available,
    reset_source_safety_run_state,
    resolve_ytdlp_node_path,
    should_skip_youtube_api_call,
    should_skip_ytdlp_youtube_extraction,
    should_suppress_external_source_traceback,
)
from todayddm_night_render_test import should_suppress_failure_traceback


class SourceSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_source_safety_run_state()

    def tearDown(self) -> None:
        reset_source_safety_run_state()

    def test_unsafe_domain_blocked_before_request(self) -> None:
        blocked, matched = is_blocked_source_url("https://www.yasyadong.example/video/1")
        self.assertTrue(blocked)
        self.assertEqual(matched, "yasyadong")

        blocked2, matched2 = is_blocked_source_url("https://news.example.com/story")
        self.assertFalse(blocked2)

        for domain in ("ydparty.net", "mingky.site", "jav.example"):
            b, _m = is_blocked_source_url(f"https://{domain}/x")
            self.assertTrue(b, domain)

    def test_naver_domains_not_blocked_by_av_substring(self) -> None:
        allowed = (
            "https://www.naver.com/",
            "https://blog.naver.com/user123",
            "https://m.blog.naver.com/post/1",
            "https://news.naver.com/main/read.naver",
        )
        for url in allowed:
            blocked, matched = is_blocked_source_url(url)
            self.assertFalse(blocked, f"expected allow: {url} got match={matched!r}")

    def test_unsafe_domain_regression_cases(self) -> None:
        cases_block = (
            ("https://yasyadong01.tv/video/1", "yasyadong"),
            ("https://www.ydparty06.net/page", "ydparty"),
            ("https://adult.example.com/x", "adult"),
            ("https://www.pornhub.example/watch", "porn"),
            ("https://jav.example.net/a", "jav"),
            ("https://av.example.com/video", "av"),
            ("https://example.com/av/clip", "av"),
            ("https://example.com/tag/av", "av"),
            ("https://av-site.example.org/x", "av"),
        )
        for url, expected in cases_block:
            blocked, matched = is_blocked_source_url(url)
            self.assertTrue(blocked, url)
            self.assertEqual(matched, expected, url)

        blocked_save, matched_save = is_blocked_source_url("https://example.com/save/item")
        self.assertFalse(blocked_save, matched_save)

    def test_log_blocked_unsafe_domain_includes_match_reason(self) -> None:
        with mock.patch("builtins.print") as print_mock:
            source_safety.log_blocked_unsafe_domain("https://yasyadong01.tv/x", matched="yasyadong")
        printed = " ".join(str(c.args[0]) for c in print_mock.call_args_list)
        self.assertIn("[source-filter] blocked unsafe domain:", printed)
        self.assertIn("match=yasyadong", printed)

    def test_youtube_429_disables_remaining_api_calls(self) -> None:
        self.assertFalse(should_skip_youtube_api_call())
        disable_youtube_api_for_run("quota/rate-limit")
        self.assertTrue(should_skip_youtube_api_call())

    def test_youtube_429_returns_empty_not_fatal(self) -> None:
        resp = mock.Mock(status=429)

        def fake_execute():
            raise HttpError(resp, b"rateLimitExceeded")

        with mock.patch.dict(os.environ, {"YOUTUBE_API_KEY": "test-key"}, clear=False):
            with mock.patch("youtube_metrics.build") as build_mock:
                yt = build_mock.return_value
                yt.search.return_value.list.return_value.execute.side_effect = fake_execute
                rows = youtube_metrics.fetch_youtube_video_metrics("삼성 파업", max_results=3)
        self.assertEqual(rows, [])
        self.assertTrue(should_skip_youtube_api_call())

    def test_is_youtube_api_rate_limit_error(self) -> None:
        self.assertTrue(is_youtube_api_rate_limit_error(Exception("HttpError 429 rateLimitExceeded")))
        self.assertTrue(is_youtube_api_rate_limit_error(Exception("quotaExceeded for quota metric")))

    def test_night_render_external_source_traceback_suppressed(self) -> None:
        exc = Exception("HttpError 429 rateLimitExceeded on youtube data api")
        self.assertTrue(should_suppress_external_source_traceback(exc, night_mode=True))
        self.assertFalse(should_suppress_external_source_traceback(exc, night_mode=False))
        self.assertTrue(should_suppress_failure_traceback("NO_RENDERABLE_CANDIDATE"))

    def test_resolve_ytdlp_node_path_priority(self) -> None:
        with mock.patch.dict(os.environ, {"YTDLP_NODE_PATH": "/custom/node"}, clear=False):
            with mock.patch("source_safety.Path") as path_cls:
                inst = path_cls.return_value
                inst.is_file.return_value = True
                inst.resolve.return_value = "/custom/node"
                with mock.patch("source_safety.os.access", return_value=True):
                    self.assertEqual(resolve_ytdlp_node_path(), "/custom/node")

    def test_resolve_ytdlp_node_path_homebrew_when_path_not_in_env(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("source_safety.shutil.which", return_value=None):

                def _fake_path(raw: str) -> Path:
                    p = Path(raw)
                    if str(raw) in {"/opt/homebrew/bin/node", "/usr/local/bin/node"}:
                        return mock.Mock(
                            spec=Path,
                            is_file=mock.Mock(return_value=True),
                            resolve=mock.Mock(return_value=Path(raw)),
                        )
                    return mock.Mock(spec=Path, is_file=mock.Mock(return_value=False))

                with mock.patch("source_safety.Path", side_effect=_fake_path):
                    with mock.patch("source_safety.os.access", return_value=True):
                        got = resolve_ytdlp_node_path()
                        self.assertEqual(got, "/opt/homebrew/bin/node")

    def test_build_ytdlp_command_includes_js_remote_format(self) -> None:
        with mock.patch("source_safety.resolve_ytdlp_node_path", return_value="/opt/homebrew/bin/node"):
            args = build_ytdlp_extraction_args(include_format=True)
            self.assertIn("--js-runtimes", args)
            self.assertIn("node:/opt/homebrew/bin/node", args)
            self.assertIn("--remote-components", args)
            self.assertIn("ejs:github", args)
            self.assertIn("-f", args)
            fmt = args[args.index("-f") + 1]
            self.assertTrue(fmt)
            self.assertIn("/b", fmt)
            cmd = build_ytdlp_command(["/venv/bin/python", "-m", "yt_dlp"], "https://youtube.com/watch?v=abc")
            self.assertEqual(cmd[:3], ["/venv/bin/python", "-m", "yt_dlp"])
            self.assertEqual(cmd[-1], "https://youtube.com/watch?v=abc")

    def test_youtube_extraction_gate_allows_when_node_present(self) -> None:
        with mock.patch("source_safety.resolve_ytdlp_node_path", return_value="/opt/homebrew/bin/node"):
            reset_source_safety_run_state()
            self.assertTrue(js_runtime_available())
            self.assertTrue(ensure_ytdlp_youtube_extraction_gate())
            self.assertFalse(should_skip_ytdlp_youtube_extraction())

    def test_youtube_extraction_gate_skips_only_without_node(self) -> None:
        with mock.patch.dict(os.environ, {"TODAYDDM_NIGHT_RENDER_TEST": "true"}, clear=False):
            with mock.patch("source_safety.resolve_ytdlp_node_path", return_value=None):
                with mock.patch("source_safety.shutil.which", return_value=None):
                    reset_source_safety_run_state()
                    self.assertFalse(js_runtime_available())
                    self.assertFalse(ensure_ytdlp_youtube_extraction_gate())
                    self.assertTrue(should_skip_ytdlp_youtube_extraction())


if __name__ == "__main__":
    unittest.main()
