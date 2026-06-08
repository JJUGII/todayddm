# -*- coding: utf-8 -*-
"""
TodayDDM 운영용 SQLite 보조 저장소 (JSON이 primary).

DB 경로: {RESOURCE_DIR}/todayddm.db (기본 todayddm_resources/todayddm.db)
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from monetization import resolve_canonical_total_score


def resource_dir() -> Path:
    p = Path(os.getenv("RESOURCE_DIR", "todayddm_resources")).resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return resource_dir() / "todayddm.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path()))
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_saved_at TEXT,
            keyword TEXT,
            original_index INTEGER,
            topic TEXT,
            original_score INTEGER,
            monetization_score INTEGER,
            final_total_score INTEGER,
            asset_ready_score INTEGER,
            inserted_at TEXT
        );
        CREATE TABLE IF NOT EXISTS videos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT,
            original_index INTEGER,
            topic TEXT,
            video_path TEXT,
            quality_status TEXT,
            quality_score REAL,
            total_score INTEGER,
            youtube_id TEXT,
            license_report_path TEXT
        );
        CREATE TABLE IF NOT EXISTS performance_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            youtube_video_id TEXT,
            topic TEXT,
            title TEXT,
            view_count INTEGER,
            like_count INTEGER,
            comment_count INTEGER,
            views_per_hour REAL,
            performance_level TEXT,
            checked_at TEXT,
            payload_json TEXT
        );
        CREATE TABLE IF NOT EXISTS source_licenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT,
            topic TEXT,
            video_path TEXT,
            report_path TEXT,
            summary_json TEXT
        );
        CREATE TABLE IF NOT EXISTS channel_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT,
            limit_n INTEGER,
            plan_json TEXT
        );
        """
    )
    conn.commit()


def try_record_candidates_payload(payload: Dict[str, Any]) -> None:
    if not isinstance(payload, dict):
        return
    cands = list(payload.get("candidates") or [])
    if not cands:
        return
    batch_at = str(payload.get("saved_at") or "")
    keyword = str(payload.get("keyword") or "")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = _connect()
    try:
        _ensure_schema(conn)
        for c in cands:
            if not isinstance(c, dict):
                continue
            final = resolve_canonical_total_score(c)
            mon = c.get("monetization") if isinstance(c.get("monetization"), dict) else {}
            mscore = int(mon.get("monetization_score", 0) or 0)
            orig = c.get("original_total_score")
            if orig is None:
                original_score = final
            else:
                try:
                    original_score = int(orig)
                except (TypeError, ValueError):
                    original_score = final
            pf = c.get("asset_preflight") if isinstance(c.get("asset_preflight"), dict) else {}
            try:
                ar = int(pf.get("asset_ready_score", 0) or 0)
            except (TypeError, ValueError):
                ar = 0
            try:
                oi = int(c.get("original_index", 0) or 0)
            except (TypeError, ValueError):
                oi = 0
            topic = str(c.get("topic", ""))[:500]
            conn.execute(
                """
                INSERT INTO topics (
                    batch_saved_at, keyword, original_index, topic,
                    original_score, monetization_score, final_total_score,
                    asset_ready_score, inserted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (batch_at, keyword, oi, topic, original_score, mscore, final, ar, now),
            )
        conn.commit()
    finally:
        conn.close()


def try_record_video(entry: Dict[str, Any]) -> None:
    if not isinstance(entry, dict):
        return
    conn = _connect()
    try:
        _ensure_schema(conn)
        try:
            oi = int(entry.get("original_index", 0) or 0)
        except (TypeError, ValueError):
            oi = 0
        qs = entry.get("quality_score")
        try:
            qsf = float(qs) if qs is not None else None
        except (TypeError, ValueError):
            qsf = None
        try:
            ts = int(entry.get("total_score", 0) or 0)
        except (TypeError, ValueError):
            ts = 0
        conn.execute(
            """
            INSERT INTO videos (
                created_at, original_index, topic, video_path, quality_status,
                quality_score, total_score, youtube_id, license_report_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(entry.get("created_at") or ""),
                oi,
                str(entry.get("topic", ""))[:500],
                str(entry.get("video_path", ""))[:2000],
                str(entry.get("quality_status", ""))[:64],
                qsf,
                ts,
                str(entry.get("youtube_id") or "") or None,
                str(entry.get("license_report_path") or "") or None,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def try_record_performance_snapshot(row: Dict[str, Any]) -> None:
    if not isinstance(row, dict):
        return
    vid = str(row.get("uploaded_video_id", "") or "").strip()
    if not vid:
        return
    conn = _connect()
    try:
        _ensure_schema(conn)
        payload = json.dumps(row, ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO performance_metrics (
                youtube_video_id, topic, title, view_count, like_count, comment_count,
                views_per_hour, performance_level, checked_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                vid,
                str(row.get("topic", "") or "")[:500],
                str(row.get("title", "") or "")[:500],
                int(row.get("view_count", 0) or 0),
                int(row.get("like_count", 0) or 0),
                int(row.get("comment_count", 0) or 0),
                float(row.get("views_per_hour", 0) or 0),
                str(row.get("performance_level", "") or "")[:32],
                str(row.get("checked_at", "") or ""),
                payload,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def try_record_source_license(
    topic: str,
    video_path: str,
    report_path: str,
    summary: Optional[Dict[str, Any]] = None,
) -> None:
    conn = _connect()
    try:
        _ensure_schema(conn)
        summary_json = json.dumps(summary or {}, ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO source_licenses (created_at, topic, video_path, report_path, summary_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                topic[:500],
                video_path[:2000],
                report_path[:2000],
                summary_json,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def try_record_channel_plan(plan: List[Dict[str, Any]], *, limit: int = 5) -> None:
    if not plan:
        return
    conn = _connect()
    try:
        _ensure_schema(conn)
        conn.execute(
            "INSERT INTO channel_plans (created_at, limit_n, plan_json) VALUES (?, ?, ?)",
            (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                int(limit),
                json.dumps(plan, ensure_ascii=False),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def fetch_similar_topic_success_signal(topic_text: str) -> Dict[str, Any]:
    """
    performance_metrics.topic 과의 부분 일치로 유사 과거 성과를 조회합니다.
    success_predictor 전용 — DB 없거나 오류 시 빈 결과.
    """
    import re

    empty: Dict[str, Any] = {"hits": 0, "max_views": 0, "avg_views": 0.0, "max_vph": 0.0}
    if not (topic_text or "").strip():
        return dict(empty)
    parts = [p for p in re.split(r"[^\w가-힣]+", topic_text) if len(p) >= 2][:4]
    if not parts:
        return dict(empty)
    path = db_path()
    if not path.exists():
        return dict(empty)
    conn = _connect()
    try:
        _ensure_schema(conn)
        views: List[int] = []
        vphs: List[float] = []
        seen: set[tuple[Any, ...]] = set()
        for tok in parts[:3]:
            like = f"%{tok}%"
            cur = conn.execute(
                """
                SELECT topic, view_count, views_per_hour
                FROM performance_metrics
                WHERE topic LIKE ?
                ORDER BY id DESC
                LIMIT 12
                """,
                (like,),
            )
            for row in cur.fetchall():
                key = (str(row["topic"] or ""), int(row["view_count"] or 0))
                if key in seen:
                    continue
                seen.add(key)
                views.append(int(row["view_count"] or 0))
                vphs.append(float(row["views_per_hour"] or 0))
        max_views = max(views) if views else 0
        avg_views = sum(views) / len(views) if views else 0.0
        max_vph = max(vphs) if vphs else 0.0
        return {
            "hits": len(views),
            "max_views": max_views,
            "avg_views": round(avg_views, 2),
            "max_vph": round(max_vph, 3),
        }
    except Exception:
        return dict(empty)
    finally:
        conn.close()


def _latest_candidates_json_count() -> int:
    p = resource_dir() / "candidates" / "latest_candidates.json"
    if not p.exists():
        return 0
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return 0
    return len(list(data.get("candidates") or []))


def print_db_summary() -> None:
    print("\n" + "=" * 72)
    print("📊 TodayDDM SQLite 요약 (db-summary)")
    print("=" * 72)
    path = db_path()
    json_n = _latest_candidates_json_count()
    print(f"DB 파일: {path}")
    print(f"총 후보 수 (latest_candidates.json): {json_n}")

    if not path.exists():
        print("(DB 파일 없음 — collect/make 후 자동 생성됩니다.)")
        print("=" * 72 + "\n")
        return

    conn = _connect()
    try:
        _ensure_schema(conn)
        cur = conn.execute("SELECT COUNT(*) AS c FROM topics")
        topics_n = int(cur.fetchone()[0])
        cur = conn.execute("SELECT COUNT(*) AS c FROM videos")
        videos_n = int(cur.fetchone()[0])

        print(f"SQLite topics 누적 행 수: {topics_n}")
        print(f"제작 영상 수 (SQLite videos 누적): {videos_n}")

        cur = conn.execute(
            "SELECT topic, video_path, quality_status, quality_score, created_at "
            "FROM videos ORDER BY id DESC LIMIT 1"
        )
        row = cur.fetchone()
        if row:
            print("\n최근 제작 영상(DB):")
            print(f"  주제: {row['topic'][:80]}")
            print(f"  경로: {row['video_path']}")
            print(f"  품질: {row['quality_status']} / score: {row['quality_score']}")
            print(f"  시각: {row['created_at']}")
        else:
            print("\n최근 제작 영상(DB): (없음)")

        cur = conn.execute(
            "SELECT AVG(quality_score) AS a FROM videos WHERE quality_score IS NOT NULL AND quality_score > 0"
        )
        avg_q = cur.fetchone()[0]
        if avg_q is not None:
            print(f"\n평균 quality_score (DB videos): {float(avg_q):.2f}")
        else:
            print("\n평균 quality_score (DB videos): (데이터 없음)")

        cur = conn.execute(
            """
            SELECT youtube_video_id, topic, title, view_count, views_per_hour, performance_level, checked_at
            FROM performance_metrics
            ORDER BY COALESCE(view_count, 0) DESC, id DESC
            LIMIT 15
            """
        )
        seen: set[str] = set()
        top_perf: List[sqlite3.Row] = []
        for r in cur.fetchall():
            k = str(r["youtube_video_id"] or "")
            if not k or k in seen:
                continue
            seen.add(k)
            top_perf.append(r)
            if len(top_perf) >= 5:
                break
        print("\n성과 좋은 영상 TOP 5 (DB performance_metrics, 조회수 기준)")
        if not top_perf:
            print("  (업로드·성과 추적 데이터 없음)")
        else:
            for i, r in enumerate(top_perf, 1):
                print(
                    f"  {i}) {r['youtube_video_id']} | vph {r['views_per_hour']} | "
                    f"views {r['view_count']} | {str(r['topic'] or '')[:40]}"
                )

        cur = conn.execute(
            """
            SELECT original_index, topic, monetization_score, final_total_score, original_score, inserted_at
            FROM topics
            ORDER BY monetization_score DESC, id DESC
            LIMIT 25
            """
        )
        seen_t: set[str] = set()
        top_mon: List[sqlite3.Row] = []
        for r in cur.fetchall():
            key = f"{r['original_index']}:{r['topic']}"
            if key in seen_t:
                continue
            seen_t.add(key)
            top_mon.append(r)
            if len(top_mon) >= 5:
                break
        print("\n수익화 점수 높은 후보 TOP 5 (DB topics)")
        if not top_mon:
            print("  (topics 행 없음)")
        else:
            for i, r in enumerate(top_mon, 1):
                print(
                    f"  {i}) #{r['original_index']} mon {r['monetization_score']} "
                    f"종합(final) {r['final_total_score']} (원본 {r['original_score']}) "
                    f"{str(r['topic'] or '')[:44]}"
                )
    finally:
        conn.close()

    print("=" * 72 + "\n")
