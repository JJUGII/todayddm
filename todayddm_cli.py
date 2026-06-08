# -*- coding: utf-8 -*-
"""
TodayDDM Telegram/OpenClaw 제어용 CLI

역할:
1. collect: 오늘 트렌드 후보 수집 후 JSON 저장
2. make: 사용자가 선택한 번호만 영상 제작
3. collect-broll: Pexels 세로형 B-roll 수집 (todayddm_stock/collect_broll.py)

운영 Python: **3.11** (`venv311/`). 레거시 `venv/`(3.10)는 유지만 하며, 마이그레이션은 `migrate_to_venv311.sh` 참고.
YouTube B-roll(yt-dlp): `./venv311/bin/python -m pip install -U yt-dlp` 후 `./venv311/bin/python -m yt_dlp --version` 으로 확인.

원본 todayddm_trend_factory.py는 최대한 건드리지 않고 import해서 사용합니다.
"""

import argparse
import json
import os
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from todayddm_broll_precheck import format_precheck_human, run_broll_precheck_for_selection
from todayddm_broll_retag import run_broll_retag
from todayddm_scene_analyzer import analyze_scene_timeline, build_scene_broll_plan

from db import print_db_summary
from success_predictor import predict_topic_success
from pd_reviewer import PDReviewBlock

from comments_followup import run_followups_cli
from revenue_plan import print_revenue_plan_for_candidate
from saas_profiles import print_channel_profile_cli, switch_profile_cli
from todayddm_broll_selector import (
    get_last_pick_detail,
    pick_broll_for_scene,
    pick_random_broll as pick_random_broll_from_index,
    summarize_broll_items,
)

from job_queue import (
    cancel_queued_by_display_index,
    clear_job_history,
    clear_queued_and_cancelled,
    enqueue_make_job,
    format_queue_text,
    print_queue_cli,
    prioritize_queued_display_index,
    reset_running_jobs_to_failed,
    retry_failed_jobs,
    run_job_worker_with_process_lock,
)

from todayddm_topic_cluster import cluster_and_dedupe_candidates, format_clusters_debug

from todayddm_trend_factory import (
    TOTAL_RECOMMEND_TOPICS,
    attach_monetization_to_topic,
    collect_today_trends,
    recommend_hot_topics,
    normalize_topic_candidate,
    enrich_topic_candidates_youtube_metrics,
    filter_viral_topics,
    run_one_video,
    save_json,
    load_json,
    enrich_candidate_for_storage,
    save_latest_candidates_file,
    print_candidates_summary,
    print_candidate_detail,
    print_monetization_for_candidate,
    print_success_prediction_for_candidate,
    print_pd_review_for_candidate,
    print_packaging_for_candidate,
    print_channel_upload_plan_cli,
    get_preflight_for_topic,
    should_skip_for_preflight,
    save_latest_make_result,
    retry_failed,
    run_preflight_persist_candidate,
    print_recent_videos_cli,
    run_popular_shorts_analysis,
    snapshot_success_historical_data,
    split_to_subtitles,
    LATEST_CANDIDATES_JSON,
)

BASE_DIR = Path(__file__).resolve().parent
TELEGRAM_SAFE_MAX_LEN = 3500

STATE_DIR = BASE_DIR / "state"
STATE_DIR.mkdir(parents=True, exist_ok=True)

CANDIDATES_PATH = STATE_DIR / "todayddm_candidates.json"
LAST_RESULT_PATH = STATE_DIR / "todayddm_last_result.json"
STATUS_PATH = STATE_DIR / "current_status.txt"


class SelectionOutOfRangeError(RuntimeError):
    """make_selected selection CSV가 현재 후보 JSON 범위와 맞지 않을 때."""


def log(message: str = "") -> None:
    print(message, flush=True)


def write_status(message: str) -> None:
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(message, encoding="utf-8")


def _topic_from_raw_source(src: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Patch #9: trend_pack.sources 한 항목을 raw topic candidate로 변환.

    GPT recommend_hot_topics가 너무 보수적으로 골라서 부족할 때, 사용자가
    raw signals(90개 sources)를 직접 보고 판단할 수 있도록 후보로 노출.
    """
    if not isinstance(src, dict):
        return None
    title = (src.get("title") or "").strip()
    if not title or len(title) < 4:
        return None
    summary = (src.get("summary") or "").strip()
    query = (src.get("query") or "").strip()
    source_type = (src.get("source_type") or "raw").strip() or "raw"
    try:
        src_score = int(src.get("source_score") or 0)
    except (TypeError, ValueError):
        src_score = 0
    # 점수 정규화: source_score는 0~?, 사용자에게 보일 점수는 0~100 범위
    base = max(10, min(60, src_score * 6 + 20))
    return {
        "topic": title[:80],
        "hook": (summary[:60] if summary else title[:60]),
        "why_hot": summary[:200] if summary else "트렌드 raw 신호 (GPT 추천 외)",
        "freshness_reason": f"trend_pack source ({source_type})",
        "platform_signal": source_type,
        "content_type": "raw신호",
        "viewer_click_reason": "",
        "retention_device": "",
        "comment_trigger": "",
        "safe_angle": "",
        "article_search_queries": [query] if query else [],
        "real_scene_search_queries": [title[:40]] + ([query] if query else []),
        "visual_search_queries": [title[:40]],
        "pexels_queries": [],
        "must_extract": [],
        "must_avoid": [],
        "risk_level": "medium",
        "needs_exact_person_footage": False,
        "stock_friendly": True,
        "freshness_score": base,
        "platform_score": base,
        "viral_score": base,
        "ctr_score": base,
        "resource_score": base,
        "youtube_view_score": 0,
        "youtube_comment_score": 0,
        "youtube_recency_score": 0,
        "youtube_velocity_score": 0,
        "youtube_metric_score": 0,
        "total_score": base,
        "is_raw_source": True,  # collect-all 보충 candidate 표시
    }


def _safe_int_list(raw: str) -> List[int]:
    nums: List[int] = []

    for part in raw.replace("번", "").replace(" ", "").split(","):
        if part.isdigit():
            n = int(part)
            if n > 0 and n not in nums:
                nums.append(n)

    return nums


def collect_candidates(
    keyword: str | None = None,
    refresh: bool = False,
    include_below_threshold: bool = False,
) -> Dict[str, Any]:
    """트렌드 수집 + 핫토픽 추천 + 후보 가공.

    include_below_threshold=True 면 filter_viral_topics(점수/위험 임계) 우회하여 raw 후보 전체를
    점수와 함께 그대로 보여줍니다. 사용자가 직접 점수 보고 판단하는 매일 아침 운영에 사용.
    """
    write_status("🔥 TodayDDM 트렌드 수집 중")

    trend_pack = collect_today_trends(keyword, force_refresh=refresh)

    write_status("🧠 TodayDDM 핫토픽 추천 중")

    topic_pack = recommend_hot_topics(trend_pack)

    candidates = [
        normalize_topic_candidate(x)
        for x in topic_pack.get("topic_candidates", [])
    ]

    candidates = enrich_topic_candidates_youtube_metrics(candidates)
    candidates = [attach_monetization_to_topic(c) for c in candidates]
    if not include_below_threshold:
        candidates = filter_viral_topics(candidates)

    # Patch #9: collect-all 모드에서 GPT recommend가 너무 보수적이라
    # 결과가 target의 절반 미만이면 trend_pack.sources에서 raw 후보 보충
    if include_below_threshold and len(candidates) < max(10, TOTAL_RECOMMEND_TOPICS // 2):
        sources = trend_pack.get("sources") or []
        raw_topics_built: List[Dict[str, Any]] = []
        seen = {(c.get("topic") or "").strip().lower() for c in candidates}
        for src in sources:
            built = _topic_from_raw_source(src)
            if not built:
                continue
            key = (built.get("topic") or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            raw_topics_built.append(built)
        if raw_topics_built:
            raw_normalized = [normalize_topic_candidate(t) for t in raw_topics_built]
            # is_raw_source 플래그 유지 (normalize가 떨어뜨릴 수 있으니 재주입)
            for built, norm in zip(raw_topics_built, raw_normalized):
                norm["is_raw_source"] = True
                norm.setdefault("total_score", built.get("total_score", 0))
            candidates = candidates + raw_normalized
            log(f"[collect-all] raw_source 보충: GPT {len(candidates) - len(raw_normalized)}개 + raw {len(raw_normalized)}개 → 총 {len(candidates)}개")

    cluster_stats: Optional[Dict[str, Any]] = None

    if not candidates:
        raw = [
            normalize_topic_candidate(x)
            for x in topic_pack.get("topic_candidates", [])
        ]
        raw = enrich_topic_candidates_youtube_metrics(raw)
        raw = [attach_monetization_to_topic(c) for c in raw]
        raw.sort(key=lambda x: int(x.get("total_score", 0)), reverse=True)
        pool = raw[: max(TOTAL_RECOMMEND_TOPICS * 4, 48)] if raw else []
        if pool:
            candidates, cluster_stats = cluster_and_dedupe_candidates(
                pool,
                target_count=TOTAL_RECOMMEND_TOPICS,
            )
        else:
            candidates = []

    else:
        candidates.sort(key=lambda x: int(x.get("total_score", 0)), reverse=True)
        candidates, cluster_stats = cluster_and_dedupe_candidates(
            candidates,
            target_count=TOTAL_RECOMMEND_TOPICS,
        )

    save_latest_candidates_file(
        trend_pack,
        candidates,
        keyword=keyword or "",
        cluster_stats=cluster_stats,
    )
    _hist_c = snapshot_success_historical_data()
    enriched = [enrich_candidate_for_storage(c, i + 1, historical_data=_hist_c) for i, c in enumerate(candidates)]

    payload = {
        "keyword": keyword or "",
        "count": len(enriched),
        "trend_pack": trend_pack,
        "candidates": enriched,
        "cluster_stats": cluster_stats or {},
    }

    save_json(CANDIDATES_PATH, payload)

    write_status(f"✅ 트렌드 후보 수집 완료 / 총 {len(enriched)}개")

    return payload


def print_candidates_for_telegram(payload: Dict[str, Any]) -> None:
    candidates = payload.get("candidates", [])
    cs = payload.get("cluster_stats") or {}

    log("✅ 오늘 트렌드 후보 수집 완료")
    log("")
    if cs.get("before"):
        log(
            f"중복 제거: {cs.get('merged', 0)}건 병합 "
            f"(입력 {cs.get('before')}건 → 클러스터 {cs.get('clusters')}개 → 최종 {len(candidates)}건)"
        )
        log("")
    log(f"실제 최종 후보: {len(candidates)}개입니다.")
    log("만들 번호를 골라주세요. 예: 1,3,7")
    log("")

    for i, item in enumerate(candidates, 1):
        topic = item.get("topic", "")
        hook = item.get("hook", "")
        score = item.get("total_score", 0)
        risk = item.get("risk_level", "")
        pf_row = item.get("asset_preflight") or get_preflight_for_topic(item)
        ar = int(pf_row.get("asset_ready_score", 0) or 0)

        log(f"{i}. {topic}")

        if hook:
            log(f"   - 훅: {hook}")

        lv = str(pf_row.get("asset_ready_level") or "")
        cm = pf_row.get("can_make", True)
        mon = item.get("monetization") if isinstance(item.get("monetization"), dict) else {}
        ms = int(mon.get("monetization_score", 0) or (item.get("scores") or {}).get("monetization_score", 0) or 0)
        sp = item.get("success_prediction") if isinstance(item.get("success_prediction"), dict) else {}
        if not sp:
            tmp = dict(item)
            tmp["asset_preflight"] = pf_row
            sp = predict_topic_success(tmp, historical_data=snapshot_success_historical_data())
        try:
            sp_pct = int(round(float(sp.get("success_probability", 0)) * 100))
        except (TypeError, ValueError):
            sp_pct = 0
        pvr = str(sp.get("predicted_views_range", "?"))
        log(f"   - 종합 {score} / 소스 {ar} {lv} / 수익 {ms} / 위험 {risk} / 제작 {cm}")
        log(f"   - 승률 ~{sp_pct}% · 예상조회 {pvr}")


def night_render_candidate_snapshot_path(stamp: str) -> Path:
    return STATE_DIR / f"night_render_selected_candidate_{stamp}.json"


def save_night_render_candidate_snapshot(
    path: Path,
    *,
    picked: List[tuple[int, Dict[str, Any]]],
    trend_pack: Dict[str, Any],
    stamp: str,
) -> Path:
    """night-render-test: 선택 후보 객체를 번호 재매칭 없이 렌더하기 위한 스냅샷."""
    payload = {
        "version": 1,
        "stamp": stamp,
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "night-render-test",
        "trend_pack": trend_pack if isinstance(trend_pack, dict) else {},
        "selected": [
            {"original_index": int(idx), "topic": dict(cand)}
            for idx, cand in picked
            if isinstance(cand, dict)
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    save_json(path, payload)
    return path


def load_night_render_candidate_snapshot(path: Path) -> Dict[str, Any]:
    data = load_json(path)
    if not isinstance(data, dict):
        raise RuntimeError(f"invalid candidate snapshot: {path}")
    rows = data.get("selected")
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"empty candidate snapshot: {path}")
    return data


def _try_send_video_to_telegram(result: Dict[str, Any], topic_name: str = "") -> None:
    """make 결과 영상을 텔레그램으로 자동 전송. 실패해도 영상 제작 흐름은 막지 않음.
    night-render-test와 동일한 sendVideo 함수를 lazy import로 재사용.
    """
    try:
        vp = str(result.get("video_path") or "").strip()
        if not vp:
            return
        from pathlib import Path as _Path
        p = _Path(vp)
        if not p.exists():
            return
        # quality_report에서 duration·grade·weighted_score 추출
        duration, grade, weighted = 0.0, "", None
        qr_path = str(result.get("quality_report_path") or "").strip()
        if qr_path and _Path(qr_path).exists():
            try:
                qr = json.loads(_Path(qr_path).read_text(encoding="utf-8"))
                duration = float(qr.get("duration_sec") or qr.get("duration") or 0)
                grade = str(qr.get("quality_grade") or "")
                weighted = qr.get("weighted_score")
            except Exception:
                pass
        # caption 조립
        parts = []
        if duration > 0:
            parts.append(f"⏱️ {duration:.1f}초")
        if grade:
            parts.append(f"🎯 Grade {grade}")
        if weighted is not None:
            parts.append(f"📊 {weighted}점")
        caption_lines = [f"🎬 {topic_name}" if topic_name else "🎬 새 영상"]
        if parts:
            caption_lines.append("  |  ".join(parts))
        caption_lines.append(f"📦 {p.name}")
        caption = "\n".join(caption_lines)
        # Patch #43: 영상에 [✅ Public / 🔒 Unlisted / ❌ 취소] 업로드 버튼 부착
        # stamp 추출 (todayddm_layered_20260604_192729.mp4 → 20260604_192729)
        stamp = p.stem.replace("todayddm_layered_", "")
        reply_markup = {
            "inline_keyboard": [
                [
                    {"text": "✅ Public 업로드", "callback_data": f"yt_upload_pub:{stamp}"},
                    {"text": "🔒 Unlisted", "callback_data": f"yt_upload_unl:{stamp}"},
                ],
                [
                    {"text": "❌ 업로드 안 함", "callback_data": f"yt_upload_skip:{stamp}"},
                ],
            ]
        }
        # lazy import — night_render_test 모듈에서 함수 재사용
        from todayddm_night_render_test import _send_telegram_video
        ok, note = _send_telegram_video(vp, caption, reply_markup=reply_markup)
        log(f"[telegram] 영상 자동 전송 send={ok} note={note}")
    except Exception as exc:
        log(f"[telegram] 영상 자동 전송 예외(무시): {exc}")


def _make_selected_items(
    selected: List[tuple[int, Dict[str, Any]]],
    trend_pack: Dict[str, Any],
    *,
    selection_label: str,
    force_preflight: bool = False,
    force_pd_review: bool = False,
) -> Dict[str, Any]:
    if not selected:
        raise RuntimeError("선택한 후보가 없습니다.")

    results = []
    total = len(selected)

    write_status(
        f"🎬 영상 제작 시작\n"
        f"선택: {selection_label}\n"
        f"총 제작 개수: {total}"
    )

    make_history_items: List[Dict[str, Any]] = []

    for order, item in enumerate(selected, 1):
        original_no, topic = item
        topic_name = topic.get("topic", "")

        skip, reason, pf = should_skip_for_preflight(topic, force=force_preflight)
        if skip:
            write_status(
                f"⏭️ preflight 차단\n"
                f"선택 번호: {original_no}\n"
                f"주제: {topic_name}\n"
                f"{reason}"
            )
            log(f"⚠️ preflight 차단: {original_no}번 {topic_name} / {reason}")
            skip_row = {
                "original_index": original_no,
                "topic": topic_name,
                "selected_no": original_no,
                "ok": False,
                "status": "skipped_preflight",
                "asset_ready_score": pf.get("asset_ready_score"),
                "asset_preflight": pf,
                "skip_reason": reason,
            }
            results.append(skip_row)
            make_history_items.append(skip_row)
            continue

        write_status(
            f"🎬 영상 제작 중\n"
            f"현재: {order}/{total}\n"
            f"선택 번호: {original_no}\n"
            f"주제: {topic_name}"
        )

        log("=" * 70)
        log(f"🎬 {original_no}번 영상 제작 시작: {topic_name}")
        log(f"진행: {order}/{total}")

        pipeline_topic = {k: v for k, v in topic.items() if k not in {"scores", "search_queries", "asset_preflight"}}

        try:
            result = run_one_video(
                original_no,
                pipeline_topic,
                trend_pack,
                force_pd_review=bool(force_pd_review),
            )
            result["selected_no"] = original_no
            result["ok"] = True
            results.append(result)
            # make-queue·job-worker 경로에서도 영상 완성 즉시 텔레그램 자동 전송
            _try_send_video_to_telegram(result, topic_name=topic_name)
            make_history_items.append({
                "original_index": original_no,
                "topic": topic_name,
                "status": "success",
                "selected_no": original_no,
                "video_path": result.get("video_path"),
                "quality_report_path": result.get("quality_report_path"),
                "quality_status": result.get("quality_status"),
                "made_at": result.get("made_at"),
                "pd_score": result.get("pd_score"),
                "pd_decision": result.get("pd_decision"),
                "result": result,
            })

            write_status(
                f"✅ 영상 1개 제작 완료\n"
                f"완료: {order}/{total}\n"
                f"선택 번호: {original_no}\n"
                f"주제: {topic_name}"
            )

            log(f"✅ {original_no}번 영상 제작 완료: {topic_name}")

        except PDReviewBlock as e:
            rev = e.review
            write_status(
                f"⏭️ PD 검수 스킵\n"
                f"선택 번호: {original_no}\n"
                f"주제: {topic_name}\n"
                f"PD {rev.get('pd_score')} / {rev.get('final_decision')}"
            )
            log(f"⏭️ PD 검수 스킵: {original_no}번 {topic_name}")
            pd_row = {
                "original_index": original_no,
                "topic": topic_name,
                "selected_no": original_no,
                "ok": False,
                "status": "skipped_pd_review",
                "pd_score": rev.get("pd_score"),
                "pd_decision": rev.get("final_decision"),
                "pd_review": rev,
                "skip_reason": rev.get("block_reason"),
            }
            results.append(pd_row)
            make_history_items.append(pd_row)
        except Exception as exc:
            error_text = traceback.format_exc()

            write_status(
                f"❌ 영상 제작 실패\n"
                f"진행: {order}/{total}\n"
                f"선택 번호: {original_no}\n"
                f"주제: {topic_name}\n"
                f"오류: {exc}"
            )

            log(f"❌ {original_no}번 영상 제작 실패: {topic_name}")
            log(str(exc))
            log(error_text)

            fail_row = {
                "selected_no": original_no,
                "topic": topic_name,
                "ok": False,
                "error": str(exc),
                "original_index": original_no,
                "status": "failed",
                "failed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            results.append(fail_row)
            make_history_items.append(fail_row)

    final = {
        "selection": selection_label,
        "results": results,
    }

    save_json(LAST_RESULT_PATH, final)

    save_latest_make_result({
        "batch_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "make",
        "selection": selection_label,
        "items": make_history_items,
        "failed_for_retry": [
            {
                "original_index": x.get("original_index"),
                "topic": x.get("topic", ""),
                "error": x.get("error", ""),
                "failed_at": x.get("failed_at", ""),
            }
            for x in make_history_items
            if x.get("status") == "failed"
        ],
    })

    success_count = len([x for x in results if x.get("ok") is True])
    skipped_pf = len([x for x in results if x.get("status") == "skipped_preflight"])
    skipped_pd = len([x for x in results if x.get("status") == "skipped_pd_review"])
    failed_count = len([
        x for x in results
        if x.get("status") == "failed"
        or (x.get("ok") is False and x.get("status") not in ("skipped_preflight", "skipped_pd_review") and x.get("error"))
    ])

    if failed_count > 0:
        write_status(
            f"⚠️ 영상 제작 완료 - 일부 실패\n"
            f"성공: {success_count}개\n"
            f"실패: {failed_count}개\n"
            f"preflight 스킵: {skipped_pf}개\n"
            f"PD 스킵: {skipped_pd}개"
        )
    elif skipped_pf > 0 or skipped_pd > 0:
        write_status(
            f"✅ 배치 종료\n"
            f"성공: {success_count}개\n"
            f"preflight 스킵: {skipped_pf}개\n"
            f"PD 스킵: {skipped_pd}개"
        )
    else:
        write_status(f"✅ 모든 영상 제작 완료\n성공: {success_count}개")

    log("")
    log("✅ 선택 영상 제작 완료")
    log(json.dumps(final, ensure_ascii=False, indent=2))

    return final


def make_selected_from_candidates(
    candidates: List[Dict[str, Any]],
    trend_pack: Dict[str, Any],
    *,
    original_indexes: Optional[List[int]] = None,
    selection_label: str = "snapshot",
    force_preflight: bool = False,
    force_pd_review: bool = False,
) -> Dict[str, Any]:
    """후보 객체 목록을 직접 렌더 (night-render snapshot 등)."""
    selected: List[tuple[int, Dict[str, Any]]] = []
    for i, cand in enumerate(candidates):
        if not isinstance(cand, dict):
            continue
        if original_indexes and i < len(original_indexes):
            orig = int(original_indexes[i])
        else:
            orig = i + 1
        selected.append((orig, cand))
    if not selected:
        raise RuntimeError("선택한 후보가 없습니다.")
    return _make_selected_items(
        selected,
        trend_pack if isinstance(trend_pack, dict) else {},
        selection_label=selection_label,
        force_preflight=force_preflight,
        force_pd_review=force_pd_review,
    )


def make_selected_from_snapshot(
    snapshot_path: Path | str,
    *,
    force_preflight: bool = False,
    force_pd_review: bool = False,
) -> Dict[str, Any]:
    """night-render-test 스냅샷 JSON 기준 렌더 (collect 후보 번호 재조회 없음)."""
    path = Path(snapshot_path)
    data = load_night_render_candidate_snapshot(path)
    trend_pack = data.get("trend_pack") if isinstance(data.get("trend_pack"), dict) else {}
    selected: List[tuple[int, Dict[str, Any]]] = []
    for row in data.get("selected") or []:
        if not isinstance(row, dict):
            continue
        topic = row.get("topic")
        if not isinstance(topic, dict):
            continue
        try:
            orig = int(row.get("original_index") or 0)
        except (TypeError, ValueError):
            orig = 0
        selected.append((orig if orig > 0 else len(selected) + 1, topic))
    if not selected:
        raise RuntimeError(f"empty candidate snapshot: {path}")
    label = f"snapshot:{path.name}"
    return _make_selected_items(
        selected,
        trend_pack,
        selection_label=label,
        force_preflight=force_preflight,
        force_pd_review=force_pd_review,
    )


def make_selected(selection: str, *, force_preflight: bool = False, force_pd_review: bool = False) -> Dict[str, Any]:
    if not CANDIDATES_PATH.exists():
        raise RuntimeError("후보 파일이 없습니다. 먼저 트렌드 수집을 실행하세요.")

    payload = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))

    candidates = payload.get("candidates", [])
    trend_pack = payload.get("trend_pack", {})

    indexes = _safe_int_list(selection)

    if not indexes:
        raise RuntimeError("선택 번호가 없습니다. 예: 1,3,7")

    selected: List[tuple[int, Dict[str, Any]]] = []

    for n in indexes:
        idx = n - 1

        if 0 <= idx < len(candidates):
            selected.append((n, candidates[idx]))

    if not selected:
        raise SelectionOutOfRangeError("선택한 번호가 후보 범위 밖입니다.")

    return _make_selected_items(
        selected,
        trend_pack if isinstance(trend_pack, dict) else {},
        selection_label=selection,
        force_preflight=force_preflight,
        force_pd_review=force_pd_review,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=[
            "collect", "collect-all", "make", "candidates", "detail", "retry-failed",
            "preflight", "recent-videos", "analyze-shorts", "followups",
            "monetization", "revenue-plan", "channel-plan", "db-summary", "predict", "pd-review", "packaging",
            "make-queue", "job-queue", "job-worker", "job-reset-running", "job-cancel", "job-prioritize",
            "job-retry-failed", "job-clear", "job-clear-history",
            "channel-profile", "switch-profile",
            "collect-broll",
            "broll-summary", "broll-pick-test",
            "broll-retag",
            "rebuild-broll-category-index",
            "scene-test",
            "broll-precheck",
            "candidate-clusters",
            "night-render-test",
        ],
        required=True,
    )
    parser.add_argument("--keyword", type=str, default=None)
    parser.add_argument("--query", type=str, default=None, help="analyze-shorts: 검색어")
    parser.add_argument("--limit", type=int, default=10, help="analyze-shorts: 후보 수")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="collect / night-render-test: 트렌드 캐시 무시하고 후보 새로 수집(force_refresh)",
    )
    parser.add_argument("--select", type=str, default="")
    parser.add_argument(
        "--detail-index",
        type=int,
        default=0,
        help="detail/preflight/predict/pd-review/packaging/revenue-plan: 후보 번호(1~)",
    )
    parser.add_argument("--force-preflight", action="store_true", help="preflight 차단 무시하고 제작")
    parser.add_argument("--force-pd-review", action="store_true", help="PD 검수(점수·치명 이슈) 무시하고 제작")
    parser.add_argument("--video-id", type=str, default="", help="followups: YouTube video ID")
    parser.add_argument(
        "--followups-recent",
        action="store_true",
        help="followups: 최근 업로드/기록에서 video_id 자동 선택",
    )
    parser.add_argument(
        "--job-index",
        type=int,
        default=0,
        help="job-cancel/job-prioritize: 대기열 화면의 대기 #N (1~)",
    )
    parser.add_argument(
        "--channel",
        type=str,
        default="",
        help="switch-profile: channel_profiles.json 에 등록된 channel_id",
    )
    parser.add_argument(
        "--broll-limit",
        type=int,
        default=0,
        help="collect-broll: 키워드당 최대 저장 클립 수(0이면 BROLL_COLLECT_PER_KEYWORD 또는 스크립트 기본값)",
    )
    parser.add_argument(
        "--broll-min-quality",
        type=int,
        default=0,
        help="collect-broll: quality_score 미만이면 rejected(0이면 BROLL_COLLECT_MIN_QUALITY 또는 스크립트 기본값)",
    )
    parser.add_argument("--emotion", type=str, default="", help="broll-pick-test: 감정 태그")
    parser.add_argument("--tag", type=str, default="", help="broll-pick-test: 단일 태그")
    parser.add_argument(
        "--json",
        action="store_true",
        help="broll-precheck: 결과만 JSON으로 출력",
    )
    parser.add_argument(
        "--all-history",
        action="store_true",
        help="job-queue: success/failed/cancelled 이력 전체 표시",
    )
    parser.add_argument(
        "--history-limit",
        type=int,
        default=10,
        metavar="N",
        help="job-queue: 이력 최근 N개만 (기본 10, 1~500; --all-history 이면 무시)",
    )
    parser.add_argument(
        "--max-count",
        type=int,
        default=1,
        help="night-render-test: 렌더할 후보 최대 개수(기본 1, 상한 10)",
    )
    parser.add_argument(
        "--min-score",
        type=int,
        default=60,
        help="night-render-test: total_score 최소값(기본 60)",
    )
    parser.add_argument(
        "--allow-medium-risk",
        type=str,
        choices=("true", "false"),
        default="false",
        help="night-render-test: risk_level medium 허용 여부(기본 false)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="night-render-test: make-queue/렌더 생략(계획·로그만)",
    )
    parser.add_argument(
        "--send-telegram",
        type=str,
        choices=("true", "false"),
        default="true",
        help="night-render-test: 요약 Telegram 전송(기본 true)",
    )
    parser.add_argument(
        "--strict-filter",
        type=str,
        choices=("true", "false"),
        default="false",
        help="night-render-test: true면 후보 0건 시 즉시 FAIL. false면 파이프 검증용 fallback 1건(기본)",
    )
    parser.add_argument(
        "--force-retag",
        action="store_true",
        help="broll-retag: 증분 스킵 없이 전체 재태깅",
    )
    parser.add_argument(
        "--retag-all",
        action="store_true",
        help="broll-retag: --force-retag 와 동일(전체 재처리)",
    )

    args = parser.parse_args()

    try:
        if args.mode == "collect":
            payload = collect_candidates(
                keyword=args.keyword,
                refresh=args.refresh,
            )
            print_candidates_for_telegram(payload)
            return

        if args.mode == "collect-all":
            # 점수 임계 미달 후보도 점수와 함께 표시. 매일 아침 운영용.
            payload = collect_candidates(
                keyword=args.keyword,
                refresh=args.refresh,
                include_below_threshold=True,
            )
            # 점수 미달 안내 헤더 한 줄 추가 후 일반 출력
            log("📋 점수 미달 후보 포함 — 점수·소스·위험을 보고 직접 판단하세요.")
            log("")
            print_candidates_for_telegram(payload)
            return

        if args.mode == "night-render-test":
            from todayddm_night_render_test import run_night_render_test

            run_night_render_test(args, log_fn=log)
            return

        if args.mode == "collect-broll":
            from todayddm_stock.collect_broll import run_collect_broll

            raw_kw = (args.keyword or "").strip()
            kws = [x.strip() for x in raw_kw.split(",") if x.strip()] if raw_kw else []
            lim = int(args.broll_limit) if int(args.broll_limit or 0) > 0 else None
            min_q = int(args.broll_min_quality) if int(args.broll_min_quality or 0) > 0 else None
            try:
                out = run_collect_broll(kws, per_keyword=lim, min_quality=min_q)
                log(json.dumps(out, ensure_ascii=False, indent=2))
            except KeyboardInterrupt:
                log("⚠️ collect-broll 사용자 중단(Ctrl+C)")
                raise
            return

        if args.mode == "broll-precheck":
            raw_sel = (args.select or "").strip()
            if not raw_sel:
                raise RuntimeError("broll-precheck는 --select 1 또는 --select 1,3 형식이 필요합니다.")
            nums = [int(x.strip()) for x in raw_sel.split(",") if x.strip().isdigit()]
            if not nums:
                raise RuntimeError("broll-precheck: 선택 번호를 파싱할 수 없습니다.")
            cand_path = LATEST_CANDIDATES_JSON if LATEST_CANDIDATES_JSON.exists() else CANDIDATES_PATH
            payload = load_json(cand_path) or {}
            candidates = payload.get("candidates") or []
            if not isinstance(candidates, list) or not candidates:
                raise RuntimeError("후보 파일이 없습니다. 먼저 collect를 실행하세요.")
            out = run_broll_precheck_for_selection(candidates, nums)
            if args.json:
                log(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                log(format_precheck_human(out))
            return

        if args.mode == "candidate-clusters":
            cand_path = LATEST_CANDIDATES_JSON if LATEST_CANDIDATES_JSON.exists() else CANDIDATES_PATH
            payload = load_json(cand_path) or {}
            cands = list(payload.get("candidates") or [])
            if not cands:
                raise RuntimeError("후보 파일이 없습니다. 먼저 collect 를 실행하세요.")
            log(format_clusters_debug(cands))
            return

        if args.mode == "broll-summary":
            summary = summarize_broll_items()
            log("📦 B-roll index summary")
            log(f"- total: {summary.get('count', 0)}")
            log(f"- vertical: {summary.get('vertical_count', 0)}")
            log(f"- shorts_primary: {summary.get('shorts_primary_count', 0)}")
            log("")
            log("emotion_tags_count:")
            log(json.dumps(summary.get("emotion_tags_count", {}), ensure_ascii=False, indent=2))
            log("visual_tags_count:")
            log(json.dumps(summary.get("visual_tags_count", {}), ensure_ascii=False, indent=2))
            log("motion_tags_count:")
            log(json.dumps(summary.get("motion_tags_count", {}), ensure_ascii=False, indent=2))
            log("recommended_use_count:")
            log(json.dumps(summary.get("recommended_use_count", {}), ensure_ascii=False, indent=2))
            return

        if args.mode == "broll-pick-test":
            scene = {
                "emotion": str(args.emotion or "").strip().lower(),
                "keywords": [str(args.keyword).strip().lower()] if str(args.keyword or "").strip() else [],
                "visual_tags": [str(args.tag).strip().lower()] if str(args.tag or "").strip() else [],
                "duration": 5.0,
            }
            item = None
            try:
                has_scene_signal = bool(scene["emotion"] or scene["keywords"] or scene["visual_tags"])
                if has_scene_signal:
                    item = pick_broll_for_scene(scene, used_paths=set())
                if not item:
                    item = pick_random_broll_from_index(
                        tag=(scene["visual_tags"][0] if scene["visual_tags"] else None),
                        emotion=(scene["emotion"] or None),
                        keyword=(scene["keywords"][0] if scene["keywords"] else None),
                        min_quality=int(args.broll_min_quality or 0),
                    )
            except Exception as exc:
                log(f"⚠️ broll-pick-test fallback: {exc}")
                item = pick_random_broll_from_index()

            if not item:
                log("⚠️ 선택 가능한 B-roll이 없습니다.")
                return

            detail = get_last_pick_detail()
            local_path = str(item.get("local_path") or item.get("path") or "")
            log(f"selected local_path: {local_path}")
            log(f"score: {detail.get('score')}")
            log(f"matched tags: {detail.get('matched', [])}")
            log(f"emotion_tags: {detail.get('emotion_tags', item.get('emotion_tags', item.get('broll_emotion_tags', [])))}")
            log(f"visual_tags: {detail.get('visual_tags', item.get('visual_tags', item.get('broll_visual_tags', [])))}")
            log(f"motion_tags: {detail.get('motion_tags', item.get('motion_tags', item.get('broll_motion_tags', [])))}")
            log(f"recommended_use: {detail.get('recommended_use', item.get('recommended_use', []))}")
            return

        if args.mode == "broll-retag":
            force = bool(getattr(args, "force_retag", False) or getattr(args, "retag_all", False))
            out = run_broll_retag(incremental=True, force_retag=force)
            log("✅ broll-retag 완료")
            log(json.dumps(out, ensure_ascii=False, indent=2))
            return

        if args.mode == "rebuild-broll-category-index":
            from broll_category_index import rebuild_broll_category_index

            out = rebuild_broll_category_index()
            log("✅ rebuild-broll-category-index 완료")
            log(json.dumps(out, ensure_ascii=False, indent=2))
            return

        if args.mode == "scene-test":
            if not str(args.select or "").strip():
                raise RuntimeError("scene-test는 --select 1 처럼 후보 번호가 필요합니다.")
            picks = _safe_int_list(str(args.select))
            if not picks:
                raise RuntimeError("scene-test 선택 번호 파싱 실패. 예: --select 1")
            selected_no = int(picks[0])
            payload = load_json(LATEST_CANDIDATES_JSON) or load_json(CANDIDATES_PATH)
            candidates = payload.get("candidates", []) if isinstance(payload, dict) else []
            if not isinstance(candidates, list) or not candidates:
                raise RuntimeError("후보 파일이 없습니다. 먼저 collect를 실행하세요.")
            if selected_no < 1 or selected_no > len(candidates):
                raise RuntimeError(f"scene-test 선택 번호 범위 오류: 1~{len(candidates)}")
            cand = dict(candidates[selected_no - 1])
            hook = str(cand.get("hook") or "").strip()
            topic = str(cand.get("topic") or "").strip()
            detail = str(cand.get("topic_detail") or "").strip()
            fallback_lines = [x for x in [hook, topic, detail] if x]
            if not fallback_lines:
                fallback_lines = [topic or "오늘 이슈 요약", "핵심 반응을 빠르게 정리합니다.", "결론만 짧게 확인하세요."]
            script_data = {
                "script_lines": fallback_lines,
                "full_text": " ".join(fallback_lines),
            }
            duration = 22.0
            subtitles = split_to_subtitles(list(script_data["script_lines"]), duration)
            subtitle_segments = [{"text": ch.text, "start": ch.start, "end": ch.end} for ch in subtitles]
            scenes = analyze_scene_timeline(
                script_data=script_data,
                subtitle_segments=subtitle_segments,
                total_duration=duration,
            )
            broll_plan = build_scene_broll_plan(scenes, used_paths=set())
            scene_plan_path = STATE_DIR / f"scene_broll_plan_select_{selected_no}.json"
            save_json(
                scene_plan_path,
                {
                    "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "selected_no": selected_no,
                    "scenes": scenes,
                    "scene_broll_plan": broll_plan,
                },
            )
            log("🎬 scene timeline")
            for row in scenes:
                log(
                    f"[scene {row.get('scene_index')}] "
                    f"{row.get('start'):.2f}~{row.get('end'):.2f}s "
                    f"emotion={row.get('emotion')} intensity={row.get('intensity')} "
                    f"keywords={row.get('keywords')} visual_tags={row.get('visual_tags')}"
                )
            log("")
            log("📼 selected broll plan")
            for row in broll_plan:
                log(
                    f"[scene {row.get('scene_index')}] "
                    f"path={row.get('broll_path')} "
                    f"emotion={row.get('emotion')} "
                    f"cut_duration={row.get('cut_duration')} "
                    f"transition={row.get('transition')} "
                    f"matched={row.get('scene_pick_matched', [])}"
                )
            log("")
            log(f"scene plan saved: {scene_plan_path}")
            return

        if args.mode == "candidates":
            payload = load_json(LATEST_CANDIDATES_JSON)
            if not payload:
                payload = load_json(CANDIDATES_PATH)
            if not payload or not payload.get("candidates"):
                raise RuntimeError("후보 요약을 불러올 수 없습니다. 먼저 collect를 실행하세요.")
            print_candidates_summary(list(payload.get("candidates") or []))
            return

        if args.mode == "detail":
            if args.detail_index <= 0:
                raise RuntimeError("detail 모드는 --detail-index 1 처럼 번호를 지정하세요.")
            detail_path = LATEST_CANDIDATES_JSON if LATEST_CANDIDATES_JSON.exists() else CANDIDATES_PATH
            print_candidate_detail(args.detail_index, path=detail_path)
            return

        if args.mode == "retry-failed":
            retry_failed()
            return

        if args.mode == "preflight":
            if args.detail_index <= 0:
                raise RuntimeError("preflight 모드는 --detail-index 가 필요합니다.")
            cand_path = LATEST_CANDIDATES_JSON if LATEST_CANDIDATES_JSON.exists() else CANDIDATES_PATH
            pf = run_preflight_persist_candidate(args.detail_index, candidates_path=cand_path)
            log(f"topic: {pf.get('topic', '')}")
            log(f"asset_ready_score: {pf.get('asset_ready_score')}")
            log(f"asset_ready_level: {pf.get('asset_ready_level')}")
            log(f"can_make: {pf.get('can_make')}")
            log(f"youtube_candidates_count: {pf.get('youtube_candidates_count')}")
            log(f"pexels_video_count: {pf.get('pexels_video_count')}")
            log(f"pexels_photo_count: {pf.get('pexels_photo_count')}")
            log(f"local_broll_count: {pf.get('local_broll_count')}")
            log(f"web_image_count: {pf.get('web_image_count')}")
            log(f"reasons: {pf.get('reasons')}")
            log(f"warnings: {pf.get('warnings')}")
            log(json.dumps(pf, ensure_ascii=False, indent=2)[:TELEGRAM_SAFE_MAX_LEN])
            return

        if args.mode == "recent-videos":
            print_recent_videos_cli()
            return

        if args.mode == "analyze-shorts":
            q = (args.query or args.keyword or "").strip()
            if not q:
                raise RuntimeError("analyze-shorts는 --query 또는 --keyword 가 필요합니다.")
            run_popular_shorts_analysis(q, limit=int(args.limit or 10))
            return

        if args.mode == "followups":
            run_followups_cli(
                video_id=str(args.video_id or "").strip(),
                use_recent=bool(args.followups_recent),
            )
            return

        if args.mode == "monetization":
            if args.detail_index <= 0:
                raise RuntimeError("monetization 모드는 --detail-index 가 필요합니다.")
            cand_path = LATEST_CANDIDATES_JSON if LATEST_CANDIDATES_JSON.exists() else CANDIDATES_PATH
            print_monetization_for_candidate(args.detail_index, path=cand_path)
            return

        if args.mode == "revenue-plan":
            if args.detail_index <= 0:
                raise RuntimeError("revenue-plan 모드는 --detail-index 가 필요합니다.")
            cand_path = LATEST_CANDIDATES_JSON if LATEST_CANDIDATES_JSON.exists() else CANDIDATES_PATH
            print_revenue_plan_for_candidate(args.detail_index, path=cand_path)
            return

        if args.mode == "predict":
            if args.detail_index <= 0:
                raise RuntimeError("predict 모드는 --detail-index 가 필요합니다.")
            cand_path = LATEST_CANDIDATES_JSON if LATEST_CANDIDATES_JSON.exists() else CANDIDATES_PATH
            print_success_prediction_for_candidate(args.detail_index, path=cand_path)
            return

        if args.mode == "pd-review":
            if args.detail_index <= 0:
                raise RuntimeError("pd-review 모드는 --detail-index 가 필요합니다.")
            cand_path = LATEST_CANDIDATES_JSON if LATEST_CANDIDATES_JSON.exists() else CANDIDATES_PATH
            print_pd_review_for_candidate(args.detail_index, path=cand_path)
            return

        if args.mode == "packaging":
            if args.detail_index <= 0:
                raise RuntimeError("packaging 모드는 --detail-index 가 필요합니다.")
            cand_path = LATEST_CANDIDATES_JSON if LATEST_CANDIDATES_JSON.exists() else CANDIDATES_PATH
            print_packaging_for_candidate(args.detail_index, path=cand_path)
            return

        if args.mode == "channel-plan":
            print_channel_upload_plan_cli(limit=5)
            return

        if args.mode == "db-summary":
            print_db_summary()
            return

        if args.mode == "make":
            make_selected(
                args.select,
                force_preflight=bool(args.force_preflight),
                force_pd_review=bool(args.force_pd_review),
            )
            return

        if args.mode == "make-queue":
            sel = (args.select or "").strip()
            if not sel:
                raise RuntimeError("make-queue는 --select 1,3 처럼 선택 번호가 필요합니다.")
            job = enqueue_make_job(
                sel,
                force_preflight=bool(args.force_preflight),
                force_pd_review=bool(args.force_pd_review),
            )
            log(f"✅ 큐에 등록: {job.get('selection')} (id={str(job.get('id', ''))[:8]}…)")
            log("")
            log(format_queue_text())
            return

        if args.mode == "job-queue":
            print_queue_cli(
                all_history=bool(args.all_history),
                history_limit=max(1, min(int(args.history_limit), 500)),
            )
            return

        if args.mode == "job-worker":
            # 오래된 running 정리(크론 1분 간격 등에서 고착 방지). 분 단위, 기본 90.
            stale = int(os.getenv("JOB_WORKER_STALE_MINUTES", "90") or "90")
            log(
                f"job-worker: stale_running reclaim if started_at older than {stale}m "
                f"(override: JOB_WORKER_STALE_MINUTES)"
            )
            msg = run_job_worker_with_process_lock(
                make_selected,
                log_fn=log,
                max_age_minutes=stale,
            )
            log(msg)
            return

        if args.mode == "job-reset-running":
            n = reset_running_jobs_to_failed()
            log(f"running → failed 변경: {n}건")
            log("")
            log(format_queue_text())
            return

        if args.mode == "job-cancel":
            if args.job_index <= 0:
                raise RuntimeError("job-cancel은 --job-index 1 처럼 대기 #번호가 필요합니다.")
            ok, out = cancel_queued_by_display_index(args.job_index)
            log(out if ok else f"⚠️ {out}")
            log("")
            log(format_queue_text())
            return

        if args.mode == "job-prioritize":
            if args.job_index <= 0:
                raise RuntimeError("job-prioritize는 --job-index N (대기 #N)이 필요합니다.")
            ok, out = prioritize_queued_display_index(args.job_index)
            log(out if ok else f"⚠️ {out}")
            log("")
            log(format_queue_text())
            return

        if args.mode == "job-retry-failed":
            n, out = retry_failed_jobs()
            log(out)
            log("")
            log(format_queue_text())
            return

        if args.mode == "job-clear":
            n, out = clear_queued_and_cancelled()
            log(out)
            log("")
            log(
                "참고: job-clear는 대기(queued)·취소(cancelled)만 삭제합니다. "
                "success/failed 등 이력은 그대로이며, 이력 비우기는 --mode job-clear-history 입니다. "
                "running 고착 시에는 --mode job-reset-running 후 job-retry-failed 등을 사용하세요."
            )
            log("")
            log(format_queue_text())
            return

        if args.mode == "job-clear-history":
            n, out = clear_job_history()
            log(out)
            log("")
            log(
                "참고: job-clear-history는 success/failed/cancelled 이만 삭제합니다. "
                "queued/running 은 유지됩니다. 대기·취소만 비우려면 --mode job-clear 입니다."
            )
            log("")
            log(format_queue_text())
            return

        if args.mode == "channel-profile":
            print_channel_profile_cli(log)
            return

        if args.mode == "switch-profile":
            ch = (args.channel or "").strip()
            if not ch:
                raise RuntimeError("switch-profile 은 --channel todayddm 처럼 channel_id 가 필요합니다.")
            switch_profile_cli(ch, log)
            return

    except Exception as exc:
        error_text = traceback.format_exc()

        write_status(
            f"❌ TodayDDM CLI 오류\n"
            f"{exc}"
        )

        log("❌ TodayDDM CLI 오류")
        log(str(exc))
        log(error_text)

        raise


if __name__ == "__main__":
    main()