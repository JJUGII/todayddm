# -*- coding: utf-8 -*-
"""첫 3초 훅 품질 휴리스틱 (TodayDDM 4차)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


_HOOK_WORDS = [
    "충격", "반전", "실화", "진짜", "레전드", "미친", "경악", "최초", "긴급", "속보",
    "왜", "뭐", "어떻게", "사람들", "아무도", "숨겨", "충격적", "믿기", "불가",
]
_EXPLAIN_START = re.compile(
    r"^(오늘은|이번 영상에서는|안녕하세요|여러분|먼저|일단|설명|알려드|정리해|말씀드)",
    re.I,
)


def score_first_3_seconds(
    script_lines: List[str],
    ctr_pack: Dict[str, Any],
    visual_assets: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    warnings: List[str] = []
    lines = [str(x).strip() for x in script_lines if str(x).strip()]
    first = lines[0] if lines else ""
    title = str((ctr_pack or {}).get("main_title") or (ctr_pack or {}).get("title") or "")

    first_caption_length_ok = 8 <= len(first) <= 52
    if len(first) < 8:
        warnings.append("첫 줄이 너무 짧음")
    elif len(first) > 52:
        warnings.append("첫 줄이 길어 3초 내 읽기 부담")

    lower = first.lower()
    has_hook_word = any(w in first for w in _HOOK_WORDS) or "?" in first
    if not has_hook_word:
        warnings.append("충격/궁금증 트리거 단어 약함")

    title_hook_match = False
    if title and first:
        tset = set(re.findall(r"[가-힣]{2,}", title)) | set(re.findall(r"[A-Za-z]{3,}", title.lower()))
        fset = set(re.findall(r"[가-힣]{2,}", first)) | set(re.findall(r"[A-Za-z]{3,}", lower))
        title_hook_match = len(tset & fset) >= 1 or (title[:3] in first or first[:3] in title)
    if title and not title_hook_match:
        warnings.append("제목과 첫 줄 키워드 연결 약함")

    explain_tone = bool(_EXPLAIN_START.match(first))
    if explain_tone:
        warnings.append("첫 문장이 설명/인사 톤 — 훅 약화")

    retention_cue = any(
        x in first
        for x in ["끝까지", "마지막", "반전", "댓글", "공감", "여러분은", "결론"]
    )
    if not retention_cue and not has_hook_word:
        warnings.append("댓글·반전·궁금증 장치 부족")

    hook_strength = 35
    if has_hook_word:
        hook_strength += 28
    if first_caption_length_ok:
        hook_strength += 12
    if title_hook_match:
        hook_strength += 15
    if explain_tone:
        hook_strength -= 22
    if retention_cue:
        hook_strength += 10
    hook_strength = int(max(0, min(100, hook_strength)))

    first_3_seconds_score = int(round(hook_strength * 0.92 + (18 if first_caption_length_ok else 6)))
    first_3_seconds_score = max(0, min(100, first_3_seconds_score))

    rewrite_suggestion = ""
    if warnings:
        rewrite_suggestion = "첫 줄을 짧은 질문·단정·숫자 한 줄로 바꾸고 제목 핵심 단어 1개를 반복하세요."

    return {
        "first_3_seconds_score": first_3_seconds_score,
        "hook_strength": hook_strength,
        "first_caption_length_ok": first_caption_length_ok,
        "title_hook_match": title_hook_match,
        "warnings": warnings,
        "rewrite_suggestion": rewrite_suggestion,
    }
