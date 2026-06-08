# -*- coding: utf-8 -*-
"""
SaaS 전환 준비용 로컬 데이터 레이어 (TodayDDM 15차).

- RESOURCE_DIR/saas/channel_profiles.json
- RESOURCE_DIR/saas/brand_templates.json
- RESOURCE_DIR/saas/usage_limits.json
- RESOURCE_DIR/saas/active_profile.json  (현재 선택 채널 id만)

웹 서비스 없음 — JSON 스키마·로드/저장·CLI만 제공.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from common import load_json, save_json


def _resource_dir() -> Path:
    return Path(os.getenv("RESOURCE_DIR", "todayddm_resources")).resolve()


def saas_dir() -> Path:
    d = _resource_dir() / "saas"
    d.mkdir(parents=True, exist_ok=True)
    return d


def channel_profiles_path() -> Path:
    return saas_dir() / "channel_profiles.json"


def brand_templates_path() -> Path:
    return saas_dir() / "brand_templates.json"


def usage_limits_path() -> Path:
    return saas_dir() / "usage_limits.json"


def active_profile_path() -> Path:
    return saas_dir() / "active_profile.json"


def _default_channel_profiles() -> Dict[str, Any]:
    return {
        "version": 1,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "channels": [
            {
                "channel_id": "todayddm",
                "channel_name": "지금뭐뜸?",
                "tone": "",
                "target_audience": "",
                "allowed_categories": [],
                "blocked_categories": [],
                "default_template": "",
                "monetization_models": [],
            }
        ],
    }


def _default_brand_templates() -> Dict[str, Any]:
    return {
        "version": 1,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "templates": [
            {
                "template_id": "todayddm_default",
                "template_name": "TodayDDM 기본 쇼츠",
                "tone_hint": "속보·압축·질문 마무리",
                "hook_style": "digit_or_question_lead",
                "thumbnail_text_max": 12,
                "description_boilerplate": "",
                "cta_style": "subscribe_and_comment",
            }
        ],
    }


def _default_usage_limits() -> Dict[str, Any]:
    return {
        "version": 1,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "plan_tier": "self_hosted",
        "global_defaults": {
            "max_make_queue_depth": 50,
            "max_videos_per_batch": 10,
            "max_collect_runs_per_day": 8,
            "max_youtube_api_units_hint": 10000,
        },
        "per_channel_overrides": {
            "todayddm": {
                "max_videos_per_batch": 5,
            }
        },
        "feature_flags": {
            "youtube_upload": True,
            "pexels": True,
            "leadgen_widgets": False,
        },
    }


def ensure_saas_files() -> None:
    """필요 시 기본 JSON 파일을 생성합니다."""
    saas_dir()
    if not channel_profiles_path().exists():
        save_json(channel_profiles_path(), _default_channel_profiles())
    if not brand_templates_path().exists():
        save_json(brand_templates_path(), _default_brand_templates())
    if not usage_limits_path().exists():
        save_json(usage_limits_path(), _default_usage_limits())
    if not active_profile_path().exists():
        save_json(
            active_profile_path(),
            {
                "channel_id": "todayddm",
                "switched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )


def load_channel_profiles() -> Dict[str, Any]:
    ensure_saas_files()
    data = load_json(channel_profiles_path()) or {}
    if not data.get("channels"):
        data = _default_channel_profiles()
        save_json(channel_profiles_path(), data)
    return data


def load_brand_templates() -> Dict[str, Any]:
    ensure_saas_files()
    data = load_json(brand_templates_path()) or {}
    if not data.get("templates"):
        data = _default_brand_templates()
        save_json(brand_templates_path(), data)
    return data


def load_usage_limits() -> Dict[str, Any]:
    ensure_saas_files()
    data = load_json(usage_limits_path()) or {}
    if not data.get("global_defaults"):
        data = _default_usage_limits()
        save_json(usage_limits_path(), data)
    return data


def load_active_profile() -> Dict[str, Any]:
    ensure_saas_files()
    data = load_json(active_profile_path()) or {}
    cid = str(data.get("channel_id", "") or "").strip()
    if not cid:
        cid = "todayddm"
        save_json(
            active_profile_path(),
            {"channel_id": cid, "switched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
        )
    return {"channel_id": cid, "switched_at": data.get("switched_at", "")}


def get_channel_by_id(channel_id: str) -> Optional[Dict[str, Any]]:
    cid = (channel_id or "").strip()
    if not cid:
        return None
    payload = load_channel_profiles()
    for ch in payload.get("channels") or []:
        if isinstance(ch, dict) and str(ch.get("channel_id", "")).strip() == cid:
            return dict(ch)
    return None


def get_active_channel_id() -> str:
    return str(load_active_profile().get("channel_id") or "todayddm").strip() or "todayddm"


def get_active_channel_profile() -> Optional[Dict[str, Any]]:
    return get_channel_by_id(get_active_channel_id())


def switch_active_channel(channel_id: str) -> Dict[str, Any]:
    cid = (channel_id or "").strip()
    if not cid:
        raise ValueError("channel_id 비어 있음")
    if get_channel_by_id(cid) is None:
        known = [str(c.get("channel_id")) for c in (load_channel_profiles().get("channels") or []) if isinstance(c, dict)]
        raise ValueError(f"등록되지 않은 채널: {cid} (등록됨: {known})")
    row = {
        "channel_id": cid,
        "switched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_json(active_profile_path(), row)
    return row


def print_channel_profile_cli(log_fn: Callable[..., None] = print) -> None:
    """현재 활성 채널·프로필·템플릿·한도 파일 경로 요약."""
    log = log_fn
    ensure_saas_files()
    active = load_active_profile()
    cid = active.get("channel_id")
    prof = get_active_channel_profile()
    limits = load_usage_limits()
    brands = load_brand_templates()

    log("SaaS 프로필 (로컬 JSON)")
    log(f"  활성 channel_id: {cid}  (전환 시각: {active.get('switched_at', '')})")
    log(f"  channel_profiles: {channel_profiles_path()}")
    log(f"  brand_templates:  {brand_templates_path()}")
    log(f"  usage_limits:      {usage_limits_path()}")
    log(f"  active_profile:    {active_profile_path()}")
    log("")
    if prof:
        log("현재 채널 프로필:")
        log(json.dumps(prof, ensure_ascii=False, indent=2))
    else:
        log("⚠️ 활성 채널에 해당하는 프로필 레코드가 없습니다. channel_profiles.json 을 확인하세요.")
    log("")
    log(f"등록 채널 수: {len(load_channel_profiles().get('channels') or [])}")
    log(f"브랜드 템플릿 수: {len(brands.get('templates') or [])}")
    log(f"요금제 티어: {limits.get('plan_tier', '')}")


def switch_profile_cli(channel_id: str, log_fn: Callable[..., None] = print) -> None:
    log = log_fn
    row = switch_active_channel(channel_id)
    log(f"✅ 활성 채널 전환: {row.get('channel_id')} @ {row.get('switched_at')}")
    prof = get_active_channel_profile()
    if prof:
        log(json.dumps(prof, ensure_ascii=False, indent=2))
