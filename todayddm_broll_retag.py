# -*- coding: utf-8 -*-
"""B-roll 인덱스 재태깅. 증분: raw 원본만 대상, preview 제외, asset_stat_sig + collect 병합 보존. 인덱스 경로는 stock 기준 상대로 해석·키 통일."""

from __future__ import annotations

import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Union

from broll_indexer import (
    LOCAL_BROLL_INDEX_PATH,
    LOCAL_STOCK_DIR,
    analyze_broll_visual_content,
    analyze_local_broll_frame_tags,
    infer_local_broll_tags,
    is_macos_metadata_file,
)
from common import load_json
from pipeline_progress import heartbeat_while, set_pipeline_stage

_VIDEO_IMAGE_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".jpg", ".jpeg", ".png", ".webp"}


def _posix_rel_under_stock(ap: Path, stock_dir: Path) -> Optional[str]:
    """Resolve된 경로를 stock_dir 기준 POSIX 상대경로로 (예: raw/foo.mp4)."""
    sd = stock_dir.resolve()
    try:
        rel = ap.resolve().relative_to(sd)
        return str(rel).replace("\\", "/")
    except ValueError:
        return None


def _resolve_index_media_path(lp: str, stock_dir: Path) -> Optional[Path]:
    """
    인덱스에 저장된 local_path/path 문자열을 stock_dir 아래 실경로로 해석.
    - 저장값이 `raw/...`(stock 기준 상대)이면 cwd가 아닌 stock_dir 기준으로 먼저 시도.
    - `todayddm_stock/raw/...` 형태는 cwd 기준으로 해석.
    """
    s = str(lp or "").strip().strip('"').strip("'")
    if not s:
        return None
    sd = stock_dir.resolve()
    norm = s.replace("\\", "/")

    def _under_sd(cand: Path) -> Optional[Path]:
        try:
            rp = cand.resolve()
            rp.relative_to(sd)
            return rp
        except (ValueError, OSError):
            return None

    p = Path(s)
    if p.is_absolute():
        return _under_sd(p)

    stock_name = sd.name
    candidates: List[Path] = []
    if norm.startswith(f"{stock_name}/"):
        inner = norm[len(stock_name) + 1 :].lstrip("/")
        if inner:
            candidates.append(sd / inner)
    if norm.startswith("raw/") or norm.startswith("previews/"):
        candidates.append(sd / norm)
    candidates.append(sd / norm)
    candidates.append(Path.cwd() / norm)
    candidates.append(Path.cwd() / p)

    seen: Set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        hit = _under_sd(cand)
        if hit is not None:
            return hit
    return None


def normalize_asset_key(path_or_lp: Union[Path, str], stock_dir: Path) -> str:
    """
    stock 기준 상대 POSIX 경로를 키로 사용 (인덱스·glob·cwd 간 일치).
    경로가 stock 밖이면 resolve 절대경로 POSIX 문자열로 폴백.
    """
    if isinstance(path_or_lp, Path):
        rel = _posix_rel_under_stock(path_or_lp, stock_dir)
        if rel is not None:
            return rel
        return str(path_or_lp.resolve()).replace("\\", "/")
    ap = _resolve_index_media_path(str(path_or_lp), stock_dir)
    if ap is not None:
        rel = _posix_rel_under_stock(ap, stock_dir)
        if rel is not None:
            return rel
    try:
        return str(Path(path_or_lp).expanduser().resolve()).replace("\\", "/")
    except OSError:
        return str(path_or_lp).replace("\\", "/")


def _is_under_raw(path: Path, stock_dir: Path) -> bool:
    try:
        rel = path.resolve().relative_to(stock_dir.resolve())
        return bool(rel.parts) and rel.parts[0] == "raw"
    except ValueError:
        return False


def _is_preview_path(path: Path, stock_dir: Path) -> bool:
    try:
        rel = path.resolve().relative_to(stock_dir.resolve())
        if rel.parts and rel.parts[0] == "previews":
            return True
    except ValueError:
        pass
    name = path.name.lower()
    return "_preview." in name or name.endswith("_preview.mp4")


def _rel_under_stock(p: Path, stock_dir: Path) -> str:
    rel = _posix_rel_under_stock(p, stock_dir)
    if rel is not None:
        return rel
    return str(p.resolve()).replace("\\", "/")


def _fallback_tags_from_item(item: Dict[str, Any], path: Path) -> Dict[str, List[str]]:
    keyword = str(item.get("keyword") or "").strip().lower()
    query_text = " ".join(
        [
            keyword,
            str(item.get("query") or "").lower(),
            str(item.get("title") or "").lower(),
            path.stem.lower(),
        ]
    )
    visual_tags = ["city", "urban"] if "city" in query_text else ["city"]
    return {
        "visual_tags": visual_tags,
        "emotion_tags": ["calm"],
        "motion_tags": ["medium"],
        "recommended_use": ["shorts_primary"],
    }


def _stat_sig_from_path(p: Path) -> Optional[Dict[str, int]]:
    try:
        st = p.stat()
        mns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000)))
        return {"size": int(st.st_size), "mtime_ns": mns}
    except OSError:
        return None


def _stat_sig_from_row(row: Dict[str, Any]) -> Optional[Dict[str, int]]:
    raw = row.get("asset_stat_sig")
    if not isinstance(raw, dict):
        return None
    try:
        sz = int(raw.get("size", -1))
        mns = int(raw.get("mtime_ns", -1))
        if sz < 0 or mns < 0:
            return None
        return {"size": sz, "mtime_ns": mns}
    except (TypeError, ValueError):
        return None


def _sig_match_disk(row: Dict[str, Any], p: Path) -> bool:
    cur = _stat_sig_from_path(p)
    prev = _stat_sig_from_row(row)
    if not cur or not prev:
        return False
    return cur["size"] == prev["size"] and cur["mtime_ns"] == prev["mtime_ns"]


def _legacy_signature_as_sig(row: Dict[str, Any]) -> Optional[Dict[str, int]]:
    raw = row.get("signature")
    if not isinstance(raw, dict):
        return None
    try:
        sz = int(raw.get("size", -1))
        mt = float(raw.get("mtime", -1.0))
        if sz < 0 or mt < 0:
            return None
        mns = int(mt * 1_000_000_000)
        return {"size": sz, "mtime_ns": mns}
    except (TypeError, ValueError):
        return None


def _row_has_minimal_tags(row: Dict[str, Any]) -> bool:
    vt = row.get("visual_tags") or row.get("broll_visual_tags")
    if isinstance(vt, list) and len(vt) > 0:
        return True
    bvc = row.get("broll_visual_content")
    if isinstance(bvc, dict):
        inner = bvc.get("visual_tags")
        if isinstance(inner, list) and len(inner) > 0:
            return True
    return False


def _incremental_raw_skip(row: Dict[str, Any], p: Path) -> bool:
    """asset_stat_sig 일치 또는 legacy signature(size+mtime 근접) + 태그 존재."""
    if not _row_has_minimal_tags(row):
        return False
    cur = _stat_sig_from_path(p)
    if not cur:
        return False
    prev_ast = _stat_sig_from_row(row)
    if prev_ast and prev_ast == cur:
        return True
    leg = row.get("signature")
    if isinstance(leg, dict):
        try:
            sz = int(leg.get("size", -1))
            mt = float(leg.get("mtime", -1.0))
            if sz == cur["size"] and mt >= 0:
                cur_sec = cur["mtime_ns"] / 1_000_000_000.0
                if abs(cur_sec - mt) <= 2.0:
                    return True
        except (TypeError, ValueError):
            pass
    return False


def _migrate_row_stat_sig(row: Dict[str, Any], p: Path) -> None:
    """디스크와 호환되도록 asset_stat_sig 보강(저장 전 in-place)."""
    if _stat_sig_from_row(row):
        return
    cur = _stat_sig_from_path(p)
    if not cur:
        return
    leg = row.get("signature")
    if isinstance(leg, dict):
        try:
            if int(leg.get("size", -1)) == cur["size"]:
                row["asset_stat_sig"] = dict(cur)
                return
        except (TypeError, ValueError):
            pass


def _retag_debug_enabled() -> bool:
    return os.getenv("BROLL_RETAG_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}


def _retag_debug_max_lines() -> int:
    try:
        return max(0, int(os.getenv("BROLL_RETAG_DEBUG_MAX", "48")))
    except ValueError:
        return 48


def _attach_stat_sig(merged: Dict[str, Any], p: Path) -> None:
    sig = _stat_sig_from_path(p)
    if sig:
        merged["asset_stat_sig"] = sig


def _save_index_atomic(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if path.exists():
        try:
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
        except OSError:
            pass
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(text)
            fp.flush()
            os.fsync(fp.fileno())
    except Exception:
        try:
            Path(tmp).unlink(missing_ok=True)
        except OSError:
            pass
        raise
    os.replace(tmp, path)


def run_broll_retag(
    *,
    incremental: bool = True,
    force_retag: bool = False,
) -> Dict[str, Any]:
    """
    raw/**/* 실파일만 재태깅. preview·비-raw 인덱스 행은 pass-through.
    incremental: asset_stat_sig 또는 legacy signature + 태그로 스킵.
    """
    t_run0 = time.monotonic()
    index_path = Path(str(LOCAL_BROLL_INDEX_PATH))
    stock_dir = Path(str(LOCAL_STOCK_DIR))
    stock_dir.mkdir(parents=True, exist_ok=True)
    sd_res = stock_dir.resolve()

    effective_incremental = bool(incremental) and not bool(force_retag)

    def _elapsed() -> float:
        return time.monotonic() - t_run0

    def _log(msg: str) -> None:
        print(f"[broll-retag] {msg} elapsed={_elapsed():.1f}s", flush=True)

    old_env = load_json(index_path) if index_path.exists() else {}
    old_items = old_env.get("items") if isinstance(old_env, dict) else []
    old_items = old_items if isinstance(old_items, list) else []

    raw_paths_sorted: List[Path] = []
    skipped_appledouble_files = 0
    for p in sorted(stock_dir.glob("raw/**/*")):
        if p.is_file() and p.suffix.lower() in _VIDEO_IMAGE_EXTS:
            if is_macos_metadata_file(p):
                skipped_appledouble_files += 1
                continue
            raw_paths_sorted.append(p.resolve())

    raw_keys: Set[str] = {normalize_asset_key(p, stock_dir) for p in raw_paths_sorted}

    existing_raw_by_key: Dict[str, Dict[str, Any]] = {}
    for row in old_items:
        if not isinstance(row, dict):
            continue
        lp = str(row.get("local_path") or row.get("path") or "").strip()
        if not lp:
            continue
        ap = _resolve_index_media_path(lp, stock_dir)
        if ap is None:
            continue
        if _is_preview_path(ap, stock_dir):
            continue
        if is_macos_metadata_file(ap):
            continue
        if not _is_under_raw(ap, stock_dir):
            continue
        key = normalize_asset_key(ap, stock_dir)
        cp = dict(row)
        _migrate_row_stat_sig(cp, ap)
        existing_raw_by_key[key] = cp

    # pass-through: preview·비-raw만. raw 원본 행은 retag 루프·orphan으로만 유지(중복 방지).
    pass_through: List[Dict[str, Any]] = []
    orphan_raw_rows: List[Dict[str, Any]] = []
    skipped_appledouble_rows = 0
    for row in old_items:
        if not isinstance(row, dict):
            continue
        lp = str(row.get("local_path") or row.get("path") or "").strip()
        if not lp:
            pass_through.append(dict(row))
            continue
        ap = _resolve_index_media_path(lp, stock_dir)
        if ap is None:
            pass_through.append(dict(row))
            continue
        if is_macos_metadata_file(ap):
            skipped_appledouble_rows += 1
            continue
        if _is_under_raw(ap, stock_dir) and not _is_preview_path(ap, stock_dir):
            rkey = normalize_asset_key(ap, stock_dir)
            if rkey not in raw_keys:
                orphan_raw_rows.append(dict(row))
            continue
        pass_through.append(dict(row))

    n_total = len(raw_paths_sorted)
    n_passthrough = len(pass_through)
    n_orphan_raw = len(orphan_raw_rows)
    _log(
        f"start raw_targets={n_total} pass_through_rows={n_passthrough} orphan_raw_rows={n_orphan_raw} "
        f"skipped_appledouble_files={skipped_appledouble_files} skipped_appledouble_rows={skipped_appledouble_rows} "
        f"force={bool(force_retag)} incremental={effective_incremental} index={index_path.name}"
    )
    n_ast = sum(1 for r in old_items if isinstance(r, dict) and isinstance(r.get("asset_stat_sig"), dict))
    n_legacy = sum(1 for r in old_items if isinstance(r, dict) and isinstance(r.get("signature"), dict))
    _log(
        f"index_loaded rows={len(old_items)} asset_stat_sig_rows={n_ast} legacy_signature_rows={n_legacy} "
        f"index_abs={index_path.resolve()} stock_dir={sd_res}"
    )

    kept_fields = (
        "local_path",
        "path",
        "provider",
        "keyword",
        "quality_score",
        "duration",
        "preview_path",
        "created_at",
        "id",
        "tags",
        "width",
        "height",
        "orientation",
        "quality_breakdown",
    )

    retagged_raw: List[Dict[str, Any]] = []
    removed_missing = 0
    failed = 0
    analyzed = 0
    skipped_existing = 0
    processed_new = 0
    processed_changed = 0
    _debug_lines_left = _retag_debug_max_lines() if _retag_debug_enabled() else 0

    for idx, p in enumerate(raw_paths_sorted, 1):
        key = normalize_asset_key(p, stock_dir)
        old = dict(existing_raw_by_key.get(key, {}))
        kw = str(old.get("keyword") or "").strip() or "-"
        if not p.exists():
            removed_missing += 1
            _log(f"{idx}/{n_total} skip missing_file keyword={kw!r} path={p.name}")
            continue

        if _debug_lines_left > 0:
            _debug_lines_left -= 1
            row_lp = str(old.get("local_path") or old.get("path") or "").strip() if old else ""
            row_key_dbg = normalize_asset_key(row_lp, stock_dir) if row_lp else ""
            raw_path_str = str(p.resolve()).replace("\\", "/")
            old_found = bool(old)
            print(f"[broll-retag-debug] row_path={row_lp!r}", flush=True)
            print(f"[broll-retag-debug] row_key={row_key_dbg!r}", flush=True)
            print(f"[broll-retag-debug] raw_path={raw_path_str!r}", flush=True)
            print(f"[broll-retag-debug] raw_key={key!r}", flush=True)
            print(f"[broll-retag-debug] old_found={old_found}", flush=True)
            cur = _stat_sig_from_path(p)
            prev_ast = _stat_sig_from_row(old)
            match_ast = _sig_match_disk(old, p)
            inc_skip = _incremental_raw_skip(old, p) if effective_incremental else False
            tc = _row_has_minimal_tags(old) if old else False
            gate = bool(effective_incremental and old and inc_skip)
            why: List[str] = []
            if not effective_incremental:
                why.append("incremental_off_or_force")
            if not old:
                why.append("no_index_row_raw_key")
            elif not tc:
                why.append("no_visual_tags_or_broll_visual_content")
            elif not inc_skip:
                if prev_ast is None and (not isinstance(old.get("signature"), dict)):
                    why.append("no_asset_stat_sig_no_signature")
                elif prev_ast is None:
                    why.append("signature_mtime_size_mismatch_disk")
                else:
                    why.append("asset_stat_sig_mismatch")
            reason_dbg = "match_ok_incremental_skip_eligible" if gate else ("+".join(why) if why else "reprocess_else")
            print(
                f"[broll-retag-debug] extra idx={idx}/{n_total} saved_sig={prev_ast!r} current_sig={cur!r} "
                f"strict_sig_match={match_ast} inc_skip={inc_skip} minimal_tags={tc} skip_gate={gate} reason={reason_dbg!r}",
                flush=True,
            )

        skip_ok = (
            effective_incremental
            and old
            and _incremental_raw_skip(old, p)
        )
        if skip_ok:
            skipped_existing += 1
            kept = dict(old)
            kept["local_path"] = _rel_under_stock(p, stock_dir)
            kept["path"] = kept["local_path"]
            _attach_stat_sig(kept, p)
            retagged_raw.append(kept)
            _log(f"{idx}/{n_total} skip already_indexed asset={p.name} keyword={kw!r}")
            continue

        had_index_row = bool(old)
        if not had_index_row:
            reason = "new_file"
        elif not _row_has_minimal_tags(old):
            reason = "incomplete_tags_or_visual_content"
        elif not _incremental_raw_skip(old, p):
            reason = "size_or_mtime_or_signature_mismatch"
        else:
            reason = "reprocess"

        set_pipeline_stage("broll_retag", p.name)
        t_asset0 = time.monotonic()

        def _sublog(msg: str) -> None:
            _log(f"{idx}/{n_total} asset={p.name} keyword={kw!r} | {msg}")

        plog: Callable[[str], None] = _sublog

        _log(f"{idx}/{n_total} process {reason} asset={p.name} keyword={kw!r}")
        try:
            with heartbeat_while(8.0, tag="broll-retag"):
                ext = p.suffix.lower()
                asset_type = "video" if ext in {".mp4", ".mov", ".mkv", ".webm"} else "image"
                plog("metadata_scan analyze_local_broll_frame_tags start")
                t_meta = time.monotonic()
                frame_tags = analyze_local_broll_frame_tags(p, progress_log=plog)
                plog(f"metadata_scan analyze_local_broll_frame_tags done elapsed={time.monotonic() - t_meta:.2f}s")
                bvc = dict(frame_tags.get("broll_visual_content") or {})
                if not bvc:
                    plog("metadata_scan analyze_broll_visual_content fallback start")
                    t_fb = time.monotonic()
                    bvc = analyze_broll_visual_content(p, progress_log=plog)
                    plog(
                        "metadata_scan analyze_broll_visual_content fallback done "
                        f"elapsed={time.monotonic() - t_fb:.2f}s"
                    )

                basic_analysis = dict(old.get("basic_analysis") or {})
                if asset_type == "video":
                    legacy_motion = {"high": "fast", "medium": "medium", "low": "slow"}.get(
                        str(bvc.get("motion_level") or ""), "medium"
                    )
                    basic_analysis["duration"] = float(old.get("duration") or frame_tags.get("duration_sec") or 0.0)
                    basic_analysis["brightness"] = str(bvc.get("brightness_level") or basic_analysis.get("brightness") or "unknown")
                    basic_analysis["motion"] = str(basic_analysis.get("motion") or legacy_motion)
                else:
                    basic_analysis["duration"] = 0.0
                    basic_analysis["brightness"] = str(bvc.get("brightness_level") or basic_analysis.get("brightness") or "unknown")
                    basic_analysis["motion"] = str(basic_analysis.get("motion") or "slow")
                basic_analysis["analysis_ok"] = bool(bvc.get("visual_tags"))

                t_tag = time.monotonic()
                tags = infer_local_broll_tags(
                    p,
                    asset_type,
                    basic=basic_analysis,
                    visual_content=bvc,
                    progress_log=plog,
                )
                plog(f"infer_tags block wall={time.monotonic() - t_tag:.2f}s")
                recommended_use = bvc.get("recommended_use") if isinstance(bvc.get("recommended_use"), list) else []
                scene_motion = (
                    (tags.get("broll_motion_tags") or [None])[0]
                    or basic_analysis.get("motion")
                    or "medium"
                )
                scene_brightness = str(tags.get("broll_brightness") or basic_analysis.get("brightness") or "unknown")

                merged = dict(old)
                for f in kept_fields:
                    if f in old:
                        merged[f] = old[f]
                merged["local_path"] = _rel_under_stock(p, stock_dir)
                merged["path"] = merged["local_path"]
                merged["asset_type"] = asset_type
                merged["source"] = str(merged.get("source") or "local_broll_tagged")
                merged["source_group"] = str(merged.get("source_group") or "local_stock")

                merged["broll_frame_tags"] = frame_tags
                merged["broll_visual_content"] = bvc
                merged["basic_analysis"] = basic_analysis

                merged["broll_visual_tags"] = list(tags.get("broll_visual_tags") or [])
                merged["broll_emotion_tags"] = list(tags.get("broll_emotion_tags") or [])
                merged["broll_motion_tags"] = list(tags.get("broll_motion_tags") or [])

                merged["visual_tags"] = list(tags.get("broll_visual_tags") or [])
                merged["emotion_tags"] = list(tags.get("broll_emotion_tags") or [])
                merged["motion_tags"] = list(tags.get("broll_motion_tags") or [])
                merged["recommended_use"] = list(recommended_use)
                merged["scene_motion"] = str(scene_motion)
                merged["scene_brightness"] = scene_brightness

                if (
                    not merged["visual_tags"]
                    or not merged["emotion_tags"]
                    or not merged["motion_tags"]
                    or not merged["recommended_use"]
                ):
                    fb = _fallback_tags_from_item(merged, p)
                    plog("tag_fallback applied (empty tag slots)")
                    merged["visual_tags"] = list(merged["visual_tags"] or fb["visual_tags"])
                    merged["emotion_tags"] = list(merged["emotion_tags"] or fb["emotion_tags"])
                    merged["motion_tags"] = list(merged["motion_tags"] or fb["motion_tags"])
                    merged["recommended_use"] = list(merged["recommended_use"] or fb["recommended_use"])

                _attach_stat_sig(merged, p)
                merged["retagged_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                retagged_raw.append(merged)
                analyzed += 1
                if not had_index_row:
                    processed_new += 1
                else:
                    processed_changed += 1
                _log(
                    f"{idx}/{n_total} asset={p.name} keyword={kw!r} asset_complete "
                    f"elapsed={time.monotonic() - t_asset0:.2f}s"
                )
        except Exception as exc:
            failed += 1
            _log(
                f"{idx}/{n_total} asset={p.name} keyword={kw!r} ERROR {type(exc).__name__}: {exc!r} "
                f"elapsed={time.monotonic() - t_asset0:.2f}s"
            )
            fallback = dict(old) if old else {}
            fallback["local_path"] = _rel_under_stock(p, stock_dir)
            fallback["path"] = fallback["local_path"]
            fb = _fallback_tags_from_item(fallback, p)
            fallback["visual_tags"] = list(fallback.get("visual_tags") or fb["visual_tags"])
            fallback["emotion_tags"] = list(fallback.get("emotion_tags") or fb["emotion_tags"])
            fallback["motion_tags"] = list(fallback.get("motion_tags") or fb["motion_tags"])
            fallback["recommended_use"] = list(fallback.get("recommended_use") or fb["recommended_use"])
            fallback["broll_visual_tags"] = list(fallback.get("broll_visual_tags") or fallback["visual_tags"])
            fallback["broll_emotion_tags"] = list(fallback.get("broll_emotion_tags") or fallback["emotion_tags"])
            fallback["broll_motion_tags"] = list(fallback.get("broll_motion_tags") or fallback["motion_tags"])
            fallback["scene_motion"] = str(fallback.get("scene_motion") or fallback["motion_tags"][0])
            fallback["scene_brightness"] = str(fallback.get("scene_brightness") or "unknown")
            _attach_stat_sig(fallback, p)
            retagged_raw.append(fallback)

    all_items = retagged_raw + pass_through
    note = "broll-retag: raw/**/* 만 재분석·태그; preview·비-raw 행은 pass-through"
    if effective_incremental:
        note += " (incremental: asset_stat_sig 또는 legacy signature±2s + 태그)"
    if force_retag:
        note += " (force full raw retag)"

    payload = {
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC"),
        "local_stock_dir": str(stock_dir.resolve()),
        "items": all_items,
        "count": len(all_items),
        "note": note,
        "retag_stats": {
            "raw_targets": n_total,
            "pass_through_rows": n_passthrough,
            "orphan_raw_rows": n_orphan_raw,
            "skipped_appledouble_files": skipped_appledouble_files,
            "skipped_appledouble_rows": skipped_appledouble_rows,
            "skipped_existing": skipped_existing,
            "processed_new": processed_new,
            "processed_changed": processed_changed,
            "processed_ok": analyzed,
            "errors": failed,
            "removed_missing": removed_missing,
            "incremental": effective_incremental,
            "force_retag": bool(force_retag),
        },
    }
    _save_index_atomic(index_path, payload)
    _log(
        f"done items={len(all_items)} raw={n_total} pass_through={n_passthrough} orphan_raw={n_orphan_raw} "
        f"skipped_appledouble_files={skipped_appledouble_files} skipped_appledouble_rows={skipped_appledouble_rows} "
        f"skipped={skipped_existing} processed_ok={analyzed} (new={processed_new} changed={processed_changed}) "
        f"errors={failed} removed_missing={removed_missing} elapsed={_elapsed():.1f}s"
    )
    return {
        "index_path": str(index_path),
        "count": len(all_items),
        "analyzed": analyzed,
        "failed": failed,
        "removed_missing": removed_missing,
        "raw_targets": n_total,
        "pass_through_rows": n_passthrough,
        "orphan_raw_rows": n_orphan_raw,
        "skipped_appledouble_files": skipped_appledouble_files,
        "skipped_appledouble_rows": skipped_appledouble_rows,
        "skipped_existing": skipped_existing,
        "processed_new": processed_new,
        "processed_changed": processed_changed,
        "processed_ok": analyzed,
        "incremental": effective_incremental,
        "force_retag": bool(force_retag),
    }
