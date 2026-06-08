"""Cross-run hook visual diversity history."""
from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from common import load_json, save_json

RECENT_HOOK_VISUAL_HISTORY_N = max(3, int(os.getenv("RECENT_HOOK_VISUAL_HISTORY_N", "12")))


def default_hook_history_path(base_dir: Optional[Path] = None) -> Path:
    root = base_dir or Path(os.getenv("RESOURCE_DIR", "todayddm_resources").strip().strip('"').strip("'"))
    return root / "run_history" / "recent_hook_visuals.json"


def load_recent_hook_visuals(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    p = path or default_hook_history_path()
    data = load_json(p) or {}
    items = data.get("items") if isinstance(data, dict) else []
    if not isinstance(items, list):
        return []
    return [x for x in items if isinstance(x, dict)]


def hook_history_penalty(
    item: Dict[str, Any],
    *,
    hook_asset_keys: Sequence[str],
    hook_visual_tags: Sequence[str],
    hook_source_ids: Sequence[str],
) -> float:
    from visual_rhythm import asset_clip_identity

    penalty = 0.0
    identity = asset_clip_identity(item)
    source_id = str(item.get("video_id") or item.get("source_id") or "")
    tags = set(str(x).lower() for x in (item.get("visual_tags") or item.get("broll_visual_tags") or []) if str(x).strip())

    if identity and identity in hook_asset_keys:
        penalty += 35.0
    if source_id and source_id in hook_source_ids:
        penalty += 18.0
    overlap = tags & set(str(x).lower() for x in hook_visual_tags)
    if overlap:
        penalty += min(24.0, 8.0 * len(overlap))
    return penalty


def flatten_hook_history_keys(items: Sequence[Dict[str, Any]]) -> Dict[str, List[str]]:
    keys: List[str] = []
    tags: List[str] = []
    sources: List[str] = []
    for row in items[-RECENT_HOOK_VISUAL_HISTORY_N:]:
        keys.extend(str(x) for x in (row.get("hook_asset_keys") or []) if str(x).strip())
        tags.extend(str(x).lower() for x in (row.get("hook_visual_tags") or []) if str(x).strip())
        sources.extend(str(x) for x in (row.get("hook_source_ids") or []) if str(x).strip())
    return {
        "hook_asset_keys": keys,
        "hook_visual_tags": tags,
        "hook_source_ids": sources,
    }


def append_hook_visual_history(
    *,
    video_path: str,
    hook_rows: Sequence[Dict[str, Any]],
    path: Optional[Path] = None,
) -> None:
    from visual_rhythm import asset_clip_identity, _iter_tags

    p = path or default_hook_history_path()
    items = load_recent_hook_visuals(p)
    keys: List[str] = []
    tags: List[str] = []
    sources: List[str] = []
    for row in hook_rows:
        if str(row.get("clip_role") or "") != "hook" and float(row.get("start") or 99) >= 5.0:
            continue
        ident = str(row.get("clip_identity") or "")
        if not ident and row.get("broll_path"):
            ident = asset_clip_identity({"path": row.get("broll_path"), "start": row.get("scene_start"), "end": row.get("scene_end")})
        if ident:
            keys.append(ident)
        bp = str(row.get("broll_path") or "")
        if bp:
            tags.extend(sorted(_iter_tags({"path": bp, "visual_tags": row.get("selected_visual_tags") or []})))
        sid = str(row.get("source_id") or "")
        if sid:
            sources.append(sid)

    entry = {
        "video_path": video_path,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "epoch": time.time(),
        "hook_asset_keys": keys[:24],
        "hook_visual_tags": list(dict.fromkeys(tags))[:32],
        "hook_source_ids": list(dict.fromkeys(sources))[:16],
    }
    merged = [entry] + [x for x in items if x.get("video_path") != video_path]
    save_json(p, {"items": merged[: max(RECENT_HOOK_VISUAL_HISTORY_N * 3, 36)]})
