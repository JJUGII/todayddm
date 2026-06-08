# -*- coding: utf-8 -*-
"""채널 업로드 우선순위·일일 업로드 캘린더 (todayddm_trend_factory에서 분리)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from monetization import classify_monetization_potential, resolve_canonical_total_score


def _resource_dir() -> Path:
    return Path(os.getenv("RESOURCE_DIR", "todayddm_resources")).resolve()


def _safe_load(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _scored_candidate_rows(
    cands: List[Dict[str, Any]],
    recent_items: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """후보 전부에 복합 점수 부여 후 내림차순 정렬."""
    scored: List[Dict[str, Any]] = []
    for c in cands:
        scores = c.get("scores") if isinstance(c.get("scores"), dict) else {}
        total = resolve_canonical_total_score(c)
        mon = c.get("monetization") if isinstance(c.get("monetization"), dict) else {}
        if not mon or mon.get("monetization_score") is None:
            core = {k: v for k, v in c.items() if k not in {"scores", "search_queries", "asset_preflight"}}
            mon = classify_monetization_potential(core)
        mscore = int(mon.get("monetization_score", 0) or scores.get("monetization_score", 0) or 0)
        pf = c.get("asset_preflight") if isinstance(c.get("asset_preflight"), dict) else {}
        ar = int(pf.get("asset_ready_score", 0) or 0)
        sp = c.get("success_prediction") if isinstance(c.get("success_prediction"), dict) else {}
        try:
            prob = float(sp.get("success_probability", 0.5) or 0.0)
        except (TypeError, ValueError):
            prob = 0.5
        prob = max(0.0, min(1.0, prob))
        composite = total * 0.40 + mscore * 0.23 + ar * 0.25 + prob * 100 * 0.12
        scored.append({
            "original_index": int(c.get("original_index", 0) or 0),
            "topic": str(c.get("topic", ""))[:80],
            "composite": round(composite, 2),
            "total_score": total,
            "monetization_score": mscore,
            "asset_ready_score": ar,
            "success_probability": prob,
            "can_make": pf.get("can_make", True),
        })
    scored.sort(key=lambda x: x["composite"], reverse=True)
    return scored


def _filter_plan_rows(scored: List[Dict[str, Any]], recent_items: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    recent_topics = {str(x.get("topic", "")).strip() for x in recent_items[-30:] if x.get("topic")}
    out: List[Dict[str, Any]] = []
    used_idx = set()
    for row in scored:
        if len(out) >= limit:
            break
        if row["topic"] in recent_topics:
            continue
        if row.get("can_make") is False:
            continue
        oi = int(row.get("original_index", 0) or 0)
        used_idx.add(oi)
        out.append(row)
    if len(out) < limit:
        for row in scored:
            if len(out) >= limit:
                break
            oi = int(row.get("original_index", 0) or 0)
            if oi in used_idx:
                continue
            used_idx.add(oi)
            out.append(row)
    return out[:limit]


def build_channel_upload_plan(
    *,
    candidates_json: Path,
    recent_videos_json: Path,
    limit: int = 5,
) -> List[Dict[str, Any]]:
    cand_payload = _safe_load(candidates_json)
    recent = _safe_load(recent_videos_json)
    cands = list(cand_payload.get("candidates") or [])
    recent_items = list(recent.get("items") or [])
    scored = _scored_candidate_rows(cands, recent_items)
    return _filter_plan_rows(scored, recent_items, limit)


_KST = timezone(timedelta(hours=9))

_SLOT_DEFS: Tuple[Tuple[str, str, Tuple[str, ...], str], ...] = (
    ("08:30", "생활정보", ("생활", "건강", "날씨", "금융", "경제", "세금", "정보", "tip", "복지", "주거"), "조회수/댓글/수익화"),
    ("12:00", "점심 이슈", ("이슈", "정치", "논란", "속보", "화제", "실검", "핫", "긴급", "발표"), "조회수·이슈 확산"),
    ("18:00", "퇴근길 이슈", ("주식", "마감", "시장", "기업", "환율", "정책", "국제", "코스피", "코스닥", "실적"), "조회수·퇴근 시청"),
    ("22:00", "댓글유도/감정형", ("사연", "공감", "연애", "가족", "실화", "논쟁", "투표", "의견", "댓글", "감정"), "댓글·수익화"),
)


def _norm_perf(performance_context: Any) -> List[Dict[str, Any]]:
    if isinstance(performance_context, list):
        return [x for x in performance_context if isinstance(x, dict)]
    return []


def _perf_hint(topic: str, perf_rows: List[Dict[str, Any]]) -> str:
    if not topic or not perf_rows:
        return ""
    t_compact = topic.replace(" ", "")
    for p in perf_rows[:16]:
        pt = str(p.get("topic", "") or "").strip()
        if len(pt) < 2:
            continue
        pt_c = pt.replace(" ", "")
        if len(pt_c) >= 3 and (pt_c[:4] in t_compact or t_compact[:4] in pt_c):
            return "과거 고성과 기록과 톤이 겹침·"
    return ""


def _slot_keyword_bonus(topic: str, keywords: Sequence[str]) -> float:
    low = topic.lower()
    return float(sum(8.0 for k in keywords if k.lower() in low))


def _pick_row_for_slot(
    scored: List[Dict[str, Any]],
    keywords: Tuple[str, ...],
    used_topics: set[str],
) -> Optional[Dict[str, Any]]:
    best: Dict[str, Any] | None = None
    best_key = -1e9
    for r in scored:
        t = str(r.get("topic", "") or "").strip()
        if not t or t in used_topics:
            continue
        key = float(r.get("composite", 0) or 0) + _slot_keyword_bonus(t, keywords)
        if key > best_key:
            best_key = key
            best = r
    if best is not None:
        return best
    for r in scored:
        t = str(r.get("topic", "") or "").strip()
        if t and t not in used_topics:
            return r
    return None


def _reason_for_slot(
    slot_type: str,
    row: Dict[str, Any] | None,
    perf_rows: List[Dict[str, Any]],
) -> str:
    if row is None:
        return "배정 가능한 후보가 없습니다. collect 후 후보를 채워 주세요."
    topic = str(row.get("topic", "") or "")
    head = _perf_hint(topic, perf_rows)
    idx = int(row.get("original_index", 0) or 0)
    comp = row.get("composite", 0)
    if slot_type == "생활정보":
        tail = f"아침·출근 전 생활·실속 정보에 맞춤 (#{idx}, 종합점수 가중 {comp})."
    elif slot_type == "점심 이슈":
        tail = f"점심대 이슈·화제성 노출에 맞춤 (#{idx}, 종합점수 가중 {comp})."
    elif slot_type == "퇴근길 이슈":
        tail = f"퇴근 시간 시사·마켓 관심 흐름에 맞춤 (#{idx}, 종합점수 가중 {comp})."
    else:
        tail = f"야간 체류·댓글·감정 반응을 노린 슬롯 (#{idx}, 종합점수 가중 {comp})."
    return head + tail


def build_daily_upload_plan(
    candidates: List[Dict[str, Any]],
    recent_videos: List[Dict[str, Any]],
    performance_context: Any,
) -> Dict[str, Any]:
    """
    오늘(KST) 기준 4슬롯 업로드 캘린더. 후보·최근 제작·성과 맥락을 반영해 topic/reason을 채웁니다.
    """
    now_kst = datetime.now(_KST)
    date_str = now_kst.strftime("%Y-%m-%d")
    perf_rows = _norm_perf(performance_context)

    scored = _scored_candidate_rows(list(candidates or []), list(recent_videos or []))
    used_topics: set[str] = set()
    slots: List[Dict[str, Any]] = []

    for time_s, slot_type, keywords, goal in _SLOT_DEFS:
        row = _pick_row_for_slot(scored, keywords, used_topics)
        topic = ""
        if row and str(row.get("topic", "") or "").strip():
            topic = str(row.get("topic", "") or "").strip()
            used_topics.add(topic)
        slots.append({
            "time": time_s,
            "slot_type": slot_type,
            "topic": topic,
            "reason": _reason_for_slot(slot_type, row, perf_rows),
            "expected_goal": goal,
        })

    return {"date": date_str, "slots": slots}


def save_channel_calendar_upload_plan(plan: Dict[str, Any]) -> Path:
    """todayddm_resources/channel_calendar/upload_plan.json 에 저장."""
    d = _resource_dir() / "channel_calendar"
    d.mkdir(parents=True, exist_ok=True)
    path = d / "upload_plan.json"
    envelope = {
        "updated_at": datetime.now(_KST).strftime("%Y-%m-%d %H:%M:%S"),
        "date": plan.get("date", ""),
        "slots": plan.get("slots") or [],
    }
    path.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def print_channel_upload_plan(
    candidates_json: Path,
    recent_videos_json: Path,
    *,
    limit: int = 5,
) -> None:
    """오늘 업로드 계획: 일일 캘린더 JSON 저장 + 콘솔 요약."""
    from youtube_metrics import build_performance_learning_context

    cand_payload = _safe_load(candidates_json)
    recent = _safe_load(recent_videos_json)
    cands = list(cand_payload.get("candidates") or [])
    recent_items = list(recent.get("items") or [])
    perf_ctx = build_performance_learning_context(max_records=24)

    daily = build_daily_upload_plan(cands, recent_items, perf_ctx)
    try:
        saved = save_channel_calendar_upload_plan(daily)
    except Exception as exc:
        saved = None
        print(f"⚠️ upload_plan.json 저장 실패: {exc}")

    print("오늘 업로드 계획")
    print(f"날짜(KST): {daily.get('date', '')}")
    for s in daily.get("slots") or []:
        if not isinstance(s, dict):
            continue
        t = str(s.get("topic", "") or "").strip() or "(미정)"
        print(
            f"- {s.get('time', '')} [{s.get('slot_type', '')}] {t[:56]}"
            + ("…" if len(str(s.get("topic", ""))) > 56 else "")
        )
        print(f"  목표: {s.get('expected_goal', '')}")
        print(f"  이유: {s.get('reason', '')}")
    if saved:
        print(f"\n저장: {saved}")

    ranked = _filter_plan_rows(_scored_candidate_rows(cands, recent_items), recent_items, limit)
    if ranked:
        print(f"\n참고: 상위 후보 {len(ranked)}개 (점수순)")
        for i, row in enumerate(ranked, 1):
            sp_pct = int(round(float(row.get("success_probability", 0) or 0) * 100))
            print(
                f"  {i}) #{row.get('original_index')} {str(row.get('topic', ''))[:48]} | "
                f"종합{row.get('total_score')} 수익{row.get('monetization_score')} 소스{row.get('asset_ready_score')} "
                f"승~{sp_pct}%"
            )
    else:
        print("\n(점수 기반 후보 요약 없음 — collect 또는 후보 파일 확인)")

    try:
        from db import try_record_channel_plan

        try_record_channel_plan(list(daily.get("slots") or []), limit=len(daily.get("slots") or []))
    except Exception:
        pass
