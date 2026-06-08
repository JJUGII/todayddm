#!/usr/bin/env bash
# 재부팅 후: 환경 점검 → Telegram 봇 기동(필요 시) → Telegram 요약 알림.
#
# Usage:
#   bash jobs/todayddm_post_reboot_recover.sh
#
# 로그인 시 자동 실행은 LaunchAgent 예시: jobs/com.todayddm.post-reboot-recover.plist.example

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
exec bash "${SCRIPT_DIR}/todayddm_post_reboot_check.sh" --recover "$@"
