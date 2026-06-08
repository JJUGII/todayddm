# -*- coding: utf-8 -*-
"""렌더 결과 품질 리포트 (todayddm_trend_factory에서 분리)."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, cast

import numpy as np
from moviepy.editor import VideoFileClip

from common import ffprobe_show_json
from pipeline_progress import heartbeat_while, pline, progress_span, set_pipeline_stage


def _collect_quality_status_reasons(
    *,
    grade: str,
    weighted: int,
    first_pack: Dict[str, Any],
    retention_risk: str,
    report: Dict[str, Any],
) -> List[str]:
    """overall_status 판정과 별도로 남기는 참고/권고 사유(technical warnings 제외)."""
    reasons: List[str] = []
    if grade and grade != "A":
        reasons.append(f"quality_grade={grade} (weighted_score={weighted})")
    f3_warnings = first_pack.get("warnings")
    if isinstance(f3_warnings, list):
        for item in f3_warnings:
            text = str(item).strip()
            if text:
                reasons.append(f"first_3_seconds: {text}")
    if retention_risk in ("medium", "high"):
        reasons.append(f"retention_risk={retention_risk}")
    if report.get("shortness_warning"):
        reasons.append("duration < 30s (shortness_warning)")
    return reasons


def _classify_quality_warnings(warnings: List[str], status_reasons: List[str], errors: List[str]) -> Dict[str, List[str]]:
    blocking: List[str] = []
    quality: List[str] = []
    advisory: List[str] = []
    blocking_tokens = (
        "no video", "no audio", "file_missing", "decode", "duration_gap",
        "black_frame_ratio 높음", "template missing",
    )
    quality_tokens = (
        "B-roll", "script ", "subtitle", "retention", "first_3_seconds",
        "generic fallback", "dark", "near-duplicate", "repeated",
    )
    for err in errors:
        text = str(err).strip()
        if text:
            blocking.append(text)
    for warning in warnings:
        text = str(warning).strip()
        if not text:
            continue
        low = text.lower()
        if any(tok.lower() in low for tok in blocking_tokens):
            blocking.append(text)
        elif any(tok.lower() in low for tok in quality_tokens):
            quality.append(text)
        else:
            advisory.append(text)
    for reason in status_reasons:
        text = str(reason).strip()
        if text:
            advisory.append(text)
    return {
        "blocking_warnings": list(dict.fromkeys(blocking)),
        "quality_warnings": list(dict.fromkeys(quality)),
        "advisory_warnings": list(dict.fromkeys(advisory)),
    }


def _blocking_warning_present(warnings: List[str], report: Dict[str, Any]) -> bool:
    classified = _classify_quality_warnings(warnings, [], [])
    if classified["blocking_warnings"]:
        return True
    if int(report.get("forbidden_broll_count") or 0) > 0 and float(report.get("forbidden_broll_ratio") or 0.0) >= 0.25:
        return True
    if int(report.get("script_sentence_incomplete_count") or 0) > 0:
        return True
    if "subtitle_fit_pass" in report and bool(report.get("subtitle_fit_pass")) is False:
        return True
    if int(report.get("youtube_aroll_candidate_count") or 0) > 0 and int(report.get("youtube_aroll_used_count") or 0) < 1:
        return True
    return False


def _resolve_overall_quality_status(
    *,
    errors: List[str],
    warnings: List[str],
    grade: str,
    weighted: int,
    first_pack: Dict[str, Any],
    retention_risk: str,
    report: Dict[str, Any],
) -> tuple[str, List[str], List[str]]:
    """
    overall_status:
    - fail: errors 또는 quality_grade=F
    - warn: technical warnings 존재
    - pass: errors/warnings 없음 (quality_grade B/C는 status_reasons에만 기록)
    """
    status_reasons = _collect_quality_status_reasons(
        grade=grade,
        weighted=weighted,
        first_pack=first_pack,
        retention_risk=retention_risk,
        report=report,
    )
    if errors:
        for err in errors:
            status_reasons.insert(0, f"error: {err}")
    if grade == "F":
        status_reasons.insert(0, "quality_grade=F")

    has_blocking_warning = _blocking_warning_present(warnings, report)
    if has_blocking_warning:
        status_reasons.insert(0, "blocking_quality_warning")

    if errors or grade == "F" or has_blocking_warning:
        overall = "fail"
        warn_reasons = list(dict.fromkeys(list(warnings) + status_reasons))
        return overall, status_reasons, warn_reasons
    if warnings:
        overall = "warn"
        warn_reasons = list(dict.fromkeys(list(warnings) + status_reasons))
        return overall, status_reasons, warn_reasons

    overall = "pass"
    return overall, status_reasons, []


def _print_quality_status_summary(overall: str, status_reasons: List[str], warn_reasons: List[str]) -> None:
    if overall == "pass":
        if status_reasons:
            preview = "; ".join(status_reasons[:6])
            print(f"🧪 quality_report 생성 완료: pass — advisory: {preview}")
        else:
            print("🧪 quality_report 생성 완료: pass")
        return
    if overall == "warn":
        preview = "; ".join((warn_reasons or status_reasons)[:8])
        print(f"⚠️ quality_report 생성 완료: warn — {preview}")
        return
    preview = "; ".join((warn_reasons or status_reasons)[:8])
    print(f"❌ quality_report 생성: fail — {preview}")


def generate_quality_report(video_path: Path, context: Dict[str, Any]) -> Dict[str, Any]:
    """최종 mp4 품질 요약(JSON). 렌더링 후 호출."""
    errors: List[str] = []
    warnings: List[str] = []
    report: Dict[str, Any] = {
        "video_path": str(video_path),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    set_pipeline_stage("quality_report", str(video_path.name))
    _span = progress_span("quality", str(video_path.name))
    _span.__enter__()
    try:
        exists = video_path.exists()
        report["exists"] = exists
        if not exists:
            errors.append("file_missing")
            status_reasons = ["error: file_missing"]
            report["overall_status"] = "fail"
            report["errors"] = errors
            report["warnings"] = warnings
            report["status_reasons"] = status_reasons
            report["warn_reasons"] = status_reasons
            report["quality_score"] = 0
            report["hook_quality"] = 0
            report["first_3_seconds"] = context.get("first_3_seconds") if isinstance(context.get("first_3_seconds"), dict) else {}
            report["retention_risk"] = "high"
            pline("quality", "generate_quality_report early_exit file_missing")
            return report

        size_b = video_path.stat().st_size
        report["file_size_mb"] = round(size_b / (1024 * 1024), 3)
        data = ffprobe_show_json(video_path)
        fmt = data.get("format") or {}
        streams = data.get("streams") or []
        dur = float(fmt.get("duration") or 0.0)
        report["duration_sec"] = round(dur, 3)

        vw = vh = 0
        fps = 0.0
        has_video = False
        has_audio = False
        audio_dur = 0.0
        for s in streams:
            if s.get("codec_type") == "video" and not has_video:
                has_video = True
                vw = int(s.get("width") or 0)
                vh = int(s.get("height") or 0)
                fr = str(s.get("r_frame_rate") or "0/1")
                if "/" in fr:
                    a, b = fr.split("/", 1)
                    try:
                        fps = float(a) / max(1.0, float(b))
                    except ValueError:
                        fps = 0.0
            if s.get("codec_type") == "audio":
                has_audio = True
                try:
                    audio_dur = max(audio_dur, float(s.get("duration") or fmt.get("duration") or 0.0))
                except (TypeError, ValueError):
                    pass

        report["width"] = vw
        report["height"] = vh
        report["fps"] = round(fps, 3) if fps else 0.0
        report["has_video"] = has_video
        report["has_audio"] = has_audio
        report["audio_duration_sec"] = round(float(audio_dur or dur), 3)

        report["is_duration_ok"] = 25.0 <= dur <= 58.0
        if not report["is_duration_ok"]:
            warnings.append(f"duration {dur:.1f}s not in 25~58s")
        report["shortness_warning"] = bool(dur < 30.0)
        if dur < 25.0:
            warnings.append("25초 미만: short_warning")

        min_ok_bytes = int(os.getenv("RENDER_VALIDATE_MIN_BYTES", str(500 * 1024)))
        report["is_size_ok"] = size_b >= min_ok_bytes
        if not report["is_size_ok"]:
            warnings.append(f"file smaller than {min_ok_bytes // 1024}KB")

        black_ratio = 0.0
        center_black_ratio = 0.0
        sample_luminance: List[Dict[str, float]] = []
        if has_video and dur > 0.5:
            try:
                set_pipeline_stage("quality_report", "black_frame_sample")
                with heartbeat_while(8.0, tag="heartbeat"):
                    clip = VideoFileClip(str(video_path))
                    d = float(clip.duration or dur)
                    # Avoid sampling the final fade/black tail as representative content.
                    sample_ts = [max(0.1, min(d - 0.2, d * f)) for f in (0.12, 0.24, 0.36, 0.48, 0.60, 0.72, 0.84)]
                    dark = 0
                    center_dark = 0
                    for ti in sample_ts:
                        try:
                            fr = clip.get_frame(ti)
                            rgb = fr[..., :3].astype(np.float64)
                            weights = np.array([0.299, 0.587, 0.114], dtype=np.float64)
                            lum = float(np.mean(rgb * weights))
                            h = int(rgb.shape[0])
                            center = rgb[int(h * 0.2): int(h * 0.8), :, :]
                            center_lum = float(np.mean(center * weights)) if center.size else lum
                            top = rgb[: int(h * 0.15), :, :]
                            bottom = rgb[int(h * 0.85):, :, :]
                            top_lum = float(np.mean(top * weights)) if top.size else 0.0
                            bottom_lum = float(np.mean(bottom * weights)) if bottom.size else 0.0
                            sample_luminance.append({
                                "t": round(float(ti), 3),
                                "full": round(lum, 3),
                                "center": round(center_lum, 3),
                                "top": round(top_lum, 3),
                                "bottom": round(bottom_lum, 3),
                            })
                            if lum < 18.0:
                                dark += 1
                            if center_lum < 18.0:
                                center_dark += 1
                        except Exception:
                            continue
                    clip.close()
                    black_ratio = dark / max(1, len(sample_ts))
                    center_black_ratio = center_dark / max(1, len(sample_ts))
            except Exception as exc:
                warnings.append(f"black_frame_sample_failed: {exc}")
        report["black_frame_ratio"] = round(black_ratio, 3)
        report["center_black_frame_ratio"] = round(center_black_ratio, 3)
        report["black_frame_sample_luminance"] = sample_luminance
        report["black_frame_sample_policy"] = "content_area_samples_12_to_84_percent"
        tpl_for_black = bool(context.get("template_applied"))
        report["is_center_black_screen_ok"] = center_black_ratio < 0.60
        report["is_black_screen_ok"] = report["is_center_black_screen_ok"] if tpl_for_black else (black_ratio < 0.60 and center_black_ratio < 0.60)
        if not report["is_black_screen_ok"]:
            if center_black_ratio >= 0.60:
                warnings.append("black_frame_ratio 높음(중앙 영상 자체가 어두운 프레임 다수)")
            else:
                warnings.append("black_frame_ratio 높음(상하단 검정 여백 영향 가능)")

        if not has_audio:
            errors.append("no_audio_stream")
        elif audio_dur and dur and audio_dur < dur * 0.85:
            warnings.append("audio duration shorter than video")

        sub_chunks = int(context.get("subtitle_chunk_count") or 0)
        report["subtitle_files_count"] = int(context.get("subtitle_image_count") or 0)
        report["has_subtitles"] = sub_chunks > 0
        if not report["has_subtitles"]:
            warnings.append("subtitle chunks 없음")

        tpl = bool(context.get("template_applied"))
        report["template_applied"] = tpl
        report["repeated_asset_warning"] = bool(context.get("repeated_asset_warning"))
        diversity = context.get("asset_diversity_summary") if isinstance(context.get("asset_diversity_summary"), dict) else {}
        report["repeated_asset_count"] = int(diversity.get("repeated_asset_count") or 0)
        report["repeated_asset_paths"] = list(diversity.get("repeated_asset_paths") or [])
        report["near_duplicate_asset_count"] = int(diversity.get("near_duplicate_asset_count") or 0)
        report["near_duplicate_asset_paths"] = list(diversity.get("near_duplicate_asset_paths") or [])
        report["source_repeat_count"] = int(diversity.get("source_repeat_count") or 0)
        report["dominant_source_ids"] = list(diversity.get("dominant_source_ids") or [])
        if report["repeated_asset_count"] > 0:
            report["repeated_asset_warning"] = True
            warnings.append(
                f"B-roll consecutive repeat count={report['repeated_asset_count']}"
            )
        if report["near_duplicate_asset_count"] > 0:
            warnings.append(
                f"B-roll near-duplicate stem repeat count={report['near_duplicate_asset_count']}"
            )
        if report["source_repeat_count"] > 0:
            warnings.append(
                f"B-roll source repeat count={report['source_repeat_count']}"
            )
        elif report["repeated_asset_warning"]:
            warnings.append("동일 에셋 경로 반복 사용 의심")

        yt_summary = context.get("youtube_aroll_summary") if isinstance(context.get("youtube_aroll_summary"), dict) else {}
        ab_summary = context.get("aroll_broll_summary") if isinstance(context.get("aroll_broll_summary"), dict) else {}
        if not ab_summary and yt_summary:
            ab_summary = yt_summary
        report["youtube_aroll_candidate_count"] = int(ab_summary.get("youtube_aroll_candidate_count") or yt_summary.get("youtube_aroll_candidate_count") or 0)
        report["youtube_aroll_used_count"] = int(ab_summary.get("youtube_aroll_used_count") or ab_summary.get("aroll_used_count") or 0)
        report["youtube_aroll_missing_reason"] = str(ab_summary.get("youtube_aroll_missing_reason") or yt_summary.get("youtube_aroll_missing_reason") or "")
        report["aroll_used_count"] = int(ab_summary.get("aroll_used_count") or report["youtube_aroll_used_count"])
        report["broll_used_count"] = int(ab_summary.get("broll_used_count") or 0)
        report["aroll_coverage_ratio"] = float(ab_summary.get("aroll_coverage_ratio") or 0.0)
        report["broll_used_reason"] = str(ab_summary.get("broll_used_reason") or "")
        safe_aroll = int(ab_summary.get("safe_aroll_candidate_count") or yt_summary.get("youtube_aroll_safe_candidate_count") or 0)
        report["aroll_candidate_count"] = int(ab_summary.get("aroll_candidate_count") or report["youtube_aroll_candidate_count"])
        report["safe_aroll_candidate_count"] = safe_aroll
        report["aroll_first_mode"] = bool(ab_summary.get("aroll_first_mode"))
        if safe_aroll >= 5 and report["aroll_used_count"] <= 1:
            warnings.append("A-roll 후보 충분하지만 실제 사용률 낮음")
        if safe_aroll >= 3 and report["broll_used_count"] > report["aroll_used_count"]:
            warnings.append("B-roll 비중 과다")
        if bool(ab_summary.get("aroll_first_mode")) and float(report.get("aroll_coverage_ratio") or 0.0) < 0.5:
            warnings.append("A-roll first mode지만 A-roll coverage 낮음")
        if (
            int(yt_summary.get("youtube_aroll_safe_candidate_count") or safe_aroll) > 0
            and report["youtube_aroll_used_count"] < 1
        ):
            warnings.append(
                f"YouTube A-roll unused despite safe candidates "
                f"(reason={report['youtube_aroll_missing_reason'] or 'unknown'})"
            )

        sub_meta = context.get("subtitle_render_meta") if isinstance(context.get("subtitle_render_meta"), dict) else {}
        report["subtitle_max_lines_used"] = int(sub_meta.get("subtitle_max_lines_used") or 0)
        report["subtitle_fit_pass"] = bool(sub_meta.get("subtitle_fit_pass", True))
        if not report["subtitle_fit_pass"]:
            warnings.append("자막 safe 영역 초과")

        vr = context.get("visual_rhythm_summary") if isinstance(context.get("visual_rhythm_summary"), dict) else {}
        report["avg_clip_duration"] = float(vr.get("avg_clip_duration") or 0.0)
        report["hook_visual_change_count"] = int(vr.get("hook_visual_change_count") or 0)
        report["hook_avg_clip_duration"] = float(vr.get("hook_avg_clip_duration") or 0.0)
        report["hook_motion_score"] = int(vr.get("hook_motion_score") or 0)
        report["hook_impact_score"] = int(vr.get("hook_impact_score") or 0)
        report["viral_visual_score"] = int(vr.get("viral_visual_score") or 0)
        report["static_clip_ratio"] = float(vr.get("static_clip_ratio") or 0.0)
        if report["hook_visual_change_count"] <= 2:
            warnings.append("Hook 구간 화면 변화 부족")
        if report["hook_avg_clip_duration"] > 2.3:
            warnings.append("Hook 컷 길이 과다")
        if float(report.get("static_clip_ratio") or 0.0) >= 0.45:
            warnings.append("정적인 화면 비율 과다")

        emph = context.get("subtitle_emphasis_pack") if isinstance(context.get("subtitle_emphasis_pack"), dict) else {}
        if not emph and isinstance(sub_meta, dict) and sub_meta.get("subtitle_emphasis_terms"):
            emph = sub_meta
        report["subtitle_emphasis_terms"] = list(emph.get("subtitle_emphasis_terms") or sub_meta.get("subtitle_emphasis_terms") or [])
        report["subtitle_emphasis_count"] = int(emph.get("subtitle_emphasis_count") or sub_meta.get("subtitle_emphasis_count") or len(report["subtitle_emphasis_terms"]))
        report["subtitle_emphasis_source"] = dict(emph.get("subtitle_emphasis_source") or sub_meta.get("subtitle_emphasis_source") or {})

        script_data_ctx = context.get("script_data") if isinstance(context.get("script_data"), dict) else {}
        report["script_has_clear_ending"] = bool(script_data_ctx.get("script_has_clear_ending"))
        report["script_has_clear_conclusion"] = bool(script_data_ctx.get("script_has_clear_conclusion"))
        report["script_ending_warning"] = str(script_data_ctx.get("script_ending_warning") or "")
        report["final_lines"] = list(script_data_ctx.get("final_lines") or [])
        report["script_sentence_incomplete_count"] = int(script_data_ctx.get("script_sentence_incomplete_count") or 0)
        report["script_sentence_incomplete_lines"] = list(script_data_ctx.get("script_sentence_incomplete_lines") or [])
        report["script_ending_structure_issue_count"] = int(
            script_data_ctx.get("script_ending_structure_issue_count") or 0
        )
        report["script_ending_structure_issues"] = list(script_data_ctx.get("script_ending_structure_issues") or [])
        report["ending_regenerated"] = bool(script_data_ctx.get("ending_regenerated"))
        report["explanation_style_ratio"] = float(script_data_ctx.get("explanation_style_ratio") or 0.0)
        report["conversational_style_score"] = int(script_data_ctx.get("conversational_style_score") or 0)

        if report["script_sentence_incomplete_count"] > 0:
            warnings.append(
                f"script incomplete sentences={report['script_sentence_incomplete_count']}"
            )
        if report["script_ending_structure_issue_count"] > 0:
            warnings.append(
                f"script ending structure issues={report['script_ending_structure_issue_count']}"
            )
        if not report["script_has_clear_conclusion"]:
            warnings.append("script lacks clear conclusion before CTA")
        if report["script_ending_warning"]:
            warnings.append(f"script ending: {report['script_ending_warning'][:120]}")
        if script_data_ctx and script_data_ctx.get("script_has_clear_ending") is False:
            warnings.append("script ending lacks clear conclusion/CTA flow")
        if float(report.get("explanation_style_ratio") or 0.0) >= 0.35:
            warnings.append(
                f"explanation_style_ratio high ({report['explanation_style_ratio']:.2f})"
            )
        script_expl_pen = 10 if float(report.get("explanation_style_ratio") or 0.0) >= 0.35 else 0

        cat_summary = context.get("broll_category_summary") if isinstance(context.get("broll_category_summary"), dict) else {}
        report["topic_primary_category"] = str(cat_summary.get("topic_primary_category") or "")
        report["topic_secondary_categories"] = list(cat_summary.get("topic_secondary_categories") or [])
        report["selected_asset_category_counts"] = dict(cat_summary.get("selected_asset_category_counts") or {})
        report["category_mismatch_count"] = int(cat_summary.get("category_mismatch_count") or 0)
        report["generic_fallback_ratio"] = float(cat_summary.get("generic_fallback_ratio") or 0.0)
        report["aroll_selected_count"] = int(cat_summary.get("aroll_selected_count") or 0)
        report["broll_selected_count"] = int(cat_summary.get("broll_selected_count") or 0)
        if report["category_mismatch_count"] > 0:
            warnings.append(f"B-roll category mismatch count={report['category_mismatch_count']}")
        if float(report.get("generic_fallback_ratio") or 0.0) >= 0.5 and int(report.get("broll_selected_count") or 0) > 0:
            warnings.append(
                f"B-roll generic fallback ratio high ({report['generic_fallback_ratio']:.2f})"
            )
        topic_cat = str(report.get("topic_primary_category") or "")
        if topic_cat and topic_cat != "generic" and float(report.get("generic_fallback_ratio") or 0.0) >= 0.8 and int(report.get("broll_selected_count") or 0) > 0:
            warnings.append(
                f"B-roll mostly generic despite topic={topic_cat} "
                f"(ratio={report['generic_fallback_ratio']:.2f})"
            )
        cat_pen = 0
        if report["category_mismatch_count"] > 0:
            cat_pen += min(25, 8 * report["category_mismatch_count"])
        if float(report.get("generic_fallback_ratio") or 0.0) >= 0.5 and int(report.get("broll_selected_count") or 0) > 0:
            cat_pen += 10
        if topic_cat and topic_cat != "generic" and float(report.get("generic_fallback_ratio") or 0.0) >= 0.8 and int(report.get("broll_selected_count") or 0) > 0:
            cat_pen += 15
        script_expl_pen += cat_pen

        report["real_person_required"] = bool(context.get("real_person_required"))
        report["youtube_aroll_available"] = bool(context.get("youtube_aroll_available"))
        report["visual_substitution_mode"] = str(context.get("visual_substitution_mode") or "none")
        report["pd_warning_real_person_aroll_missing"] = bool(context.get("pd_warning_real_person_aroll_missing"))
        report["real_person_visual_warning"] = ""
        if report["pd_warning_real_person_aroll_missing"]:
            report["real_person_visual_warning"] = "실인물 A-roll 없음: 뉴스형 대체 화면으로 제작됨"
            warnings.append(report["real_person_visual_warning"])

        dark_summary = context.get("broll_darkness_summary") if isinstance(context.get("broll_darkness_summary"), dict) else {}
        report["dark_asset_count"] = int(dark_summary.get("dark_asset_count") or 0)
        report["black_risk_asset_count"] = int(dark_summary.get("black_risk_asset_count") or 0)
        report["bright_asset_count"] = int(dark_summary.get("bright_asset_count") or 0)
        report["dark_asset_ratio"] = round(float(dark_summary.get("dark_asset_ratio") or 0.0), 3)

        semantic_summary = context.get("broll_semantic_summary") if isinstance(context.get("broll_semantic_summary"), dict) else {}
        forbidden_broll_count = int(semantic_summary.get("forbidden_broll_count") or 0)
        semantic_mismatch_count = int(semantic_summary.get("semantic_mismatch_count") or 0)
        forbidden_broll_ratio = round(float(semantic_summary.get("forbidden_broll_ratio") or 0.0), 3)
        semantic_relevance_warnings = list(semantic_summary.get("semantic_relevance_warnings") or [])
        report["semantic_mismatch_count"] = semantic_mismatch_count
        report["forbidden_broll_count"] = forbidden_broll_count
        report["forbidden_broll_ratio"] = forbidden_broll_ratio
        report["semantic_relevance_warnings"] = semantic_relevance_warnings[:20]
        if forbidden_broll_count > 0:
            warnings.append(
                f"semantic B-roll mismatch: forbidden picks={forbidden_broll_count} "
                f"(ratio={forbidden_broll_ratio:.2f})"
            )
        if forbidden_broll_ratio >= 0.25 and forbidden_broll_count > 0:
            warnings.append(f"forbidden_broll_ratio high ({forbidden_broll_ratio:.2f})")
        for item in semantic_relevance_warnings[:5]:
            text = str(item).strip()
            if text:
                warnings.append(f"semantic: {text}")

        first_pack = context.get("first_3_seconds") if isinstance(context.get("first_3_seconds"), dict) else {}
        hook_quality = int(first_pack.get("hook_strength", 0) or 0)
        f3_score = int(first_pack.get("first_3_seconds_score", 0) or 0)
        if not first_pack:
            hook_quality = max(hook_quality, 52)
            f3_score = max(f3_score, 52)
        report["first_3_seconds"] = first_pack

        chunks = sub_chunks
        if chunks >= 10:
            subtitle_readability_score = 82
        elif chunks >= 6:
            subtitle_readability_score = 68
        elif chunks >= 3:
            subtitle_readability_score = 52
        else:
            subtitle_readability_score = 35

        vis_pen = 0
        if report.get("repeated_asset_warning"):
            vis_pen += 18
        if int(report.get("near_duplicate_asset_count") or 0) > 0:
            vis_pen += 12
        if black_ratio > 0.45:
            vis_pen += 15
        if forbidden_broll_count > 0:
            vis_pen += min(40, 12 * forbidden_broll_count)
        if forbidden_broll_ratio >= 0.25:
            vis_pen += 15
        elif forbidden_broll_ratio >= 0.12:
            vis_pen += 8
        vis_pen += script_expl_pen
        visual_relevance_score = int(max(0, 88 - vis_pen))

        if not has_audio:
            audio_quality_score = 0
        elif audio_dur and dur and audio_dur >= dur * 0.92:
            audio_quality_score = 88
        elif audio_dur and dur and audio_dur >= dur * 0.8:
            audio_quality_score = 68
        else:
            audio_quality_score = 52

        if 35.0 <= dur <= 50.0:
            pacing_score = 84
        elif 30.0 <= dur <= 58.0:
            pacing_score = 70
        else:
            pacing_score = 52

        retention_risk = "low"
        if f3_score < 45 or hook_quality < 40:
            retention_risk = "high"
        elif f3_score < 62 or hook_quality < 55:
            retention_risk = "medium"

        quality_score = int(round(
            hook_quality * 0.22
            + f3_score * 0.18
            + subtitle_readability_score * 0.16
            + visual_relevance_score * 0.14
            + audio_quality_score * 0.14
            + pacing_score * 0.16
        ))
        quality_score = max(0, min(100, quality_score))

        report["quality_score"] = quality_score
        report["hook_quality"] = hook_quality
        report["subtitle_readability_score"] = subtitle_readability_score
        report["visual_relevance_score"] = visual_relevance_score
        report["audio_quality_score"] = audio_quality_score
        report["pacing_score"] = pacing_score
        report["retention_risk"] = retention_risk
        script_data = context.get("script_data") if isinstance(context.get("script_data"), dict) else {}
        scene_plan = context.get("scene_plan") if isinstance(context.get("scene_plan"), list) else []
        retention_hooks = context.get("retention_hooks") if isinstance(context.get("retention_hooks"), list) else []
        beat_count = len([x for x in (script_data.get("beats") or []) if str(x).strip()])
        if beat_count <= 0:
            beat_count = max(0, len([x for x in (script_data.get("script_lines") or []) if str(x).strip()]) - 2)
        scene_count = len(scene_plan) if scene_plan else int(context.get("subtitle_chunk_count") or 0)
        avg_scene = (dur / max(1, scene_count)) if scene_count else dur
        cta_text = str(context.get("cta_text") or script_data.get("cta") or "")
        cta_exists = bool(cta_text.strip())
        emotional_variation_score = min(100, 45 + int(min(6, beat_count) * 8))
        retention_pattern_score = min(100, 48 + int(min(5, len(retention_hooks)) * 10))
        narrative_flow_score = min(100, 40 + int(min(8, beat_count) * 7))
        estimated_tts = float(context.get("estimated_tts_duration") or report.get("audio_duration_sec") or dur)
        estimated_retention = int(max(20, min(95, (quality_score * 0.65) + (retention_pattern_score * 0.35))))
        estimated_watchtime = round(estimated_tts * (estimated_retention / 100.0), 2)
        gap_vis = context.get("visual_audio_duration_gap_sec")
        if gap_vis is not None:
            try:
                gap_f = float(gap_vis)
                report["visual_audio_duration_gap_sec"] = round(gap_f, 3)
                if gap_f > 0.25:
                    warnings.append(f"visual timeline shorter than audio by {gap_f:.2f}s")
            except (TypeError, ValueError):
                pass
        asset_seq = context.get("asset_sequence_duration_sec")
        if asset_seq is not None:
            try:
                report["asset_sequence_duration_sec"] = round(float(asset_seq), 3)
            except (TypeError, ValueError):
                pass

        report["beat_count"] = beat_count
        report["scene_count"] = scene_count
        report["average_scene_duration"] = round(avg_scene, 3)
        report["estimated_tts_duration"] = round(estimated_tts, 3)
        report["cta_exists"] = cta_exists
        report["emotional_variation_score"] = emotional_variation_score
        report["retention_pattern_score"] = retention_pattern_score
        report["narrative_flow_score"] = narrative_flow_score
        report["estimated_retention"] = estimated_retention
        report["estimated_watchtime"] = estimated_watchtime

        weighted = int(round(
            quality_score * 0.58
            + emotional_variation_score * 0.10
            + retention_pattern_score * 0.14
            + narrative_flow_score * 0.12
            + (85 if cta_exists else 40) * 0.06
        ))
        grade = "F"
        if weighted >= 86 and not errors:
            grade = "A"
        elif weighted >= 74 and not errors:
            grade = "B"
        elif weighted >= 62 and not errors:
            grade = "C"
        report["quality_grade"] = grade
        report["weighted_score"] = weighted

        overall, status_reasons, warn_reasons = _resolve_overall_quality_status(
            errors=errors,
            warnings=warnings,
            grade=grade,
            weighted=weighted,
            first_pack=first_pack,
            retention_risk=retention_risk,
            report=report,
        )
        report["overall_status"] = overall
        report["warnings"] = warnings
        report["errors"] = errors
        report["status_reasons"] = status_reasons
        report["warn_reasons"] = warn_reasons
        report.update(_classify_quality_warnings(warnings, status_reasons, errors))
        _print_quality_status_summary(overall, status_reasons, warn_reasons)
        pline(
            "quality",
            f"generate_quality_report done overall={overall} "
            f"warnings={len(warnings)} status_reasons={len(status_reasons)}",
        )
        return report
    except Exception as exc:
        print(f"⚠️ quality_report 생성 실패: {exc}")
        pline("quality", f"generate_quality_report exception err={exc!r}")
        return {
            "video_path": str(video_path),
            "overall_status": "fail",
            "errors": [str(exc)],
            "warnings": warnings,
            "status_reasons": [f"exception: {exc}"],
            "warn_reasons": [f"exception: {exc}"],
            "exists": video_path.exists(),
            "quality_score": 0,
            "hook_quality": 0,
            "first_3_seconds": context.get("first_3_seconds") if isinstance(context.get("first_3_seconds"), dict) else {},
        }
    finally:
        _span.__exit__(None, None, None)


# unittest/regression contract
resolve_overall_quality_status = _resolve_overall_quality_status
