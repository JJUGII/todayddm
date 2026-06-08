#!/usr/bin/env python3
"""Post-reboot check summary → Telegram (ALLOWED_CHAT_ID)."""
from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from todayddm_night_render_test import _send_telegram_text

_BOT_KO = {
    "already_running": "이미 실행 중",
    "started": "기동함",
    "not_running": "미실행 (기동 안 함)",
    "skipped_fail": "환경 FAIL로 기동 생략",
    "start_failed": "기동 실패",
    "unchecked": "미확인",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", required=True, help="post_reboot_check log path")
    ap.add_argument("--bot-action", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--ok", type=int, default=0)
    ap.add_argument("--warn", type=int, default=0)
    ap.add_argument("--fail", type=int, default=0)
    args = ap.parse_args()

    log_path = Path(args.log)
    tail = ""
    if log_path.is_file():
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        tail = "\n".join(lines[-35:])

    host = socket.gethostname()
    bot_ko = _BOT_KO.get(args.bot_action, args.bot_action)
    result_ko = {
        "ALL OK": "정상",
        "PASS_WARN": "통과 (경고 있음)",
        "FAIL": "실패",
    }.get(args.result, args.result)
    header = (
        "🔄 TodayDDM 재부팅 점검\n"
        f"호스트: {host}\n"
        f"결과: {result_ko} (OK={args.ok} WARN={args.warn} FAIL={args.fail})\n"
        f"Telegram 봇: {bot_ko}\n"
        f"로그: {log_path.name}\n"
        "---\n"
    )
    body = header + (tail or "(로그 없음)")
    ok, note = _send_telegram_text(body)
    if ok:
        print(f"OK|{note}")
        return 0
    print(f"FAIL|{note}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
