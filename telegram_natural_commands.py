# -*- coding: utf-8 -*-
"""
OpenClaw / Telegram 등에서 자연어 → todayddm_cli 인자로 매핑합니다.

사용 예 (봇 핸들러 내부):
    from pathlib import Path
    import subprocess
    from telegram_natural_commands import match_todayddm_cli_argv, clip_telegram

    argv_suffix = match_todayddm_cli_argv(user_text)
    if argv_suffix:
        base = Path(__file__).resolve().parent
        py_bin = base / "venv311" / "bin" / "python"
        if not py_bin.is_file():
            py_bin = base / "venv" / "bin" / "python"
        cmd = [str(py_bin), str(base / "todayddm_cli.py"), *argv_suffix]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
        reply = clip_telegram((out.stdout or "") + (out.stderr or ""))
        # send reply to Telegram (try/except로 감싸세요)
"""

from __future__ import annotations

import re
from typing import List, Optional

TELEGRAM_SAFE_MAX_LEN = 3500


def clip_telegram(text: str, max_len: int = TELEGRAM_SAFE_MAX_LEN) -> str:
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    return text[: max_len - 20] + "\n…(생략)…"


def match_todayddm_cli_argv(message: str) -> Optional[List[str]]:
    """매칭되면 todayddm_cli.py 뒤에 붙일 인자 리스트. 예: ['--mode', 'candidates']"""
    raw = (message or "").strip()
    if not raw:
        return None

    m = re.search(
        r"(\d+)\s*번\s*(상세보기|자세히|상세|소스검사|preflight|리소스검사)",
        raw,
        re.I,
    )
    if m:
        n = int(m.group(1))
        kind = m.group(2).lower()
        if kind in ("소스검사", "preflight", "리소스검사"):
            return ["--mode", "preflight", "--detail-index", str(n)]
        return ["--mode", "detail", "--detail-index", str(n)]

    m_rev = re.search(r"(\d+)\s*번\s*수익화\s*전략", raw)
    if m_rev:
        return ["--mode", "revenue-plan", "--detail-index", str(int(m_rev.group(1)))]

    if re.search(r"작업\s*큐\s*보여\s*줘|작업\s*큐|큐\s*상태", raw):
        return ["--mode", "job-queue"]

    m_cancel = re.search(r"(\d+)\s*번\s*작업\s*취소", raw)
    if m_cancel:
        return ["--mode", "job-cancel", "--job-index", str(int(m_cancel.group(1)))]

    if re.search(r"실패\s*작업\s*다시|실패한\s*작업\s*다시", raw):
        return ["--mode", "job-retry-failed"]

    if re.search(r"다음\s*작업\s*먼저", raw):
        return ["--mode", "job-prioritize", "--job-index", "2"]

    m_pri = re.search(r"(\d+)\s*번\s*작업\s*먼저", raw)
    if m_pri:
        return ["--mode", "job-prioritize", "--job-index", str(int(m_pri.group(1)))]

    if re.search(r"전체\s*작업\s*비워", raw):
        return ["--mode", "job-clear"]

    m_make_multi = re.search(r"(\d+(?:\s*,\s*\d+)+)\s*(만들어\s*줘|만들어줘|제작해\s*줘|제작해줘|제작|렌더)", raw, re.I)
    if m_make_multi:
        parts = [p.strip() for p in m_make_multi.group(1).split(",")]
        nums = [p for p in parts if p.isdigit()]
        if nums:
            return ["--mode", "make-queue", "--select", ",".join(nums)]

    m_make_one = re.search(
        r"(\d+)\s*번\s*(만들어\s*줘|만들어줘|제작해\s*줘|제작해줘|제작|렌더|영상\s*만들)",
        raw,
        re.I,
    )
    if m_make_one:
        return ["--mode", "make-queue", "--select", str(int(m_make_one.group(1)))]

    if re.search(r"후보\s*(다시\s*)?(보여\s*줘|보여줘)|후보\s*목록", raw):
        return ["--mode", "candidates"]

    if re.search(r"실패한\s*것만\s*다시|실패\s*재시도|실패한\s*번호\s*다시", raw):
        return ["--mode", "retry-failed"]

    if re.search(r"오늘\s*만든\s*영상\s*목록|최근\s*영상\s*목록|제작\s*영상\s*목록", raw):
        return ["--mode", "recent-videos"]

    if re.search(r"오늘\s*업로드\s*계획", raw):
        return ["--mode", "channel-plan"]

    if re.search(r"최근\s*영상\s*댓글\s*후속\s*소재\s*뽑아\s*줘", raw):
        return ["--mode", "followups", "--followups-recent"]

    m_vid = re.search(
        r"댓글\s*기반\s*후속\s*소재\s*뽑아\s*줘\s+([a-zA-Z0-9_-]{6,32})",
        raw,
    )
    if m_vid:
        return ["--mode", "followups", "--video-id", m_vid.group(1)]

    return None
