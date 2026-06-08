# -*- coding: utf-8 -*-
"""소스별 라이선스 가정 리포트 (todayddm_trend_factory에서 분리)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


def _classify_youtube_license_row(item: Dict[str, Any]) -> Dict[str, Any]:
    src = str(item.get("source", "")).lower()
    url = str(item.get("url", ""))
    blob = (src + " " + url + " " + str(item.get("title", ""))).lower()
    if "creative commons" in blob or "cc_by" in blob or src.endswith("cc") or "youtube_cc" in src:
        return {
            "license_assumption": "youtube_cc_candidate",
            "commercial_use_assumed": False,
            "attribution_required": True,
            "risk_level": "medium",
            "warnings": ["CC 여부는 원본 페이지에서 재확인 필요"],
        }
    return {
        "license_assumption": "youtube_public_or_unknown",
        "commercial_use_assumed": False,
        "attribution_required": True,
        "risk_level": "high",
        "warnings": ["비CC·일반 YouTube 클립은 상업 재사용 제한 가능성 높음"],
    }


def _row_from_item(item: Dict[str, Any], source_type: str) -> Dict[str, Any]:
    url = str(item.get("url", ""))
    local_path = str(item.get("local_path") or item.get("path") or "")
    base = {
        "source_type": source_type,
        "url": url,
        "local_path": local_path,
    }
    src = str(item.get("source", ""))

    if source_type.startswith("pexels"):
        return {
            **base,
            "license_assumption": "pexels_license",
            "commercial_use_assumed": True,
            "attribution_required": False,
            "risk_level": "low",
            "warnings": [],
        }
    if source_type in ("local_stock", "local_broll", "scene_clip"):
        return {
            **base,
            "license_assumption": "owned_or_local_stock",
            "commercial_use_assumed": True,
            "attribution_required": False,
            "risk_level": "low",
            "warnings": [] if source_type != "scene_clip" else ["부모 에셋 라이선스를 상속 — 원본 확인"],
        }
    if "youtube" in source_type or "yt_" in src or "youtube" in src:
        y = _classify_youtube_license_row({**item, "source": src or source_type})
        return {**base, **y}
    if source_type == "web_image_candidate":
        return {
            **base,
            "license_assumption": "unknown_web",
            "commercial_use_assumed": False,
            "attribution_required": True,
            "risk_level": "high",
            "warnings": ["자동 사용 금지 후보만 포함"],
        }

    return {
        **base,
        "license_assumption": "unknown",
        "commercial_use_assumed": False,
        "attribution_required": True,
        "risk_level": "medium",
        "warnings": ["수동 권리 확인 권장"],
    }


def _gather_items(visual_assets: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not isinstance(visual_assets, dict):
        return rows

    def walk(block_name: str, block: Any) -> None:
        if not isinstance(block, dict):
            return
        for it in block.get("downloaded", []) or []:
            if not isinstance(it, dict):
                continue
            st = block_name
            s = str(it.get("source", "")).lower()
            if "pexels_video" in s or block_name == "pexels_videos":
                st = "pexels_video"
            elif "pexels_photo" in s or block_name == "pexels_photos":
                st = "pexels_photo"
            elif block_name == "local_stock" or "local" in s or "broll" in s:
                st = "local_broll" if "broll" in s or "tagged" in s else "local_stock"
            elif block_name == "youtube" or "yt" in s:
                st = "youtube_download"
            elif block_name == "scene_clips":
                st = "scene_clip"
            rows.append(_row_from_item(it, st))

    for key in ("youtube", "pexels_videos", "pexels_photos", "local_stock", "scene_clips"):
        walk(key, visual_assets.get(key))

    wc = visual_assets.get("web_image_candidates") or {}
    for it in wc.get("candidates", []) or []:
        if isinstance(it, dict):
            rows.append(_row_from_item(it, "web_image_candidate"))
    return rows


def generate_source_license_report(
    video_path: Path,
    visual_assets: Dict[str, Any],
    context: Optional[Dict[str, Any]] = None,
) -> Path:
    """
    {video_stem}_source_license_report.json 생성.
    """
    ctx = dict(context or {})
    vp = Path(video_path)
    out = vp.parent / f"{vp.stem}_source_license_report.json"
    payload: Dict[str, Any] = {
        "video_path": str(vp),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "context": ctx,
        "entries": _gather_items(visual_assets),
        "note": "법적 효력 없는 내부 가정입니다. 실사용 전 권리자 확인이 필요합니다.",
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out
