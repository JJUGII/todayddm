#!/usr/bin/env bash
# 재부팅·마운트 후 TodayDDM 환경 점검 (+ 선택: Telegram 봇 기동·알림).
#
# Usage:
#   bash jobs/todayddm_post_reboot_check.sh
#   bash jobs/todayddm_post_reboot_check.sh --recover
#   bash jobs/todayddm_post_reboot_check.sh --start-telegram --notify-telegram
#
# Options:
#   --recover            = --start-telegram --notify-telegram
#   --start-telegram     봇 미실행 시 jobs/run_telegram_bot.sh --if-stopped
#   --notify-telegram    점검 요약을 ALLOWED_CHAT_ID 로 전송 (HTTP API, 봇 프로세스 불필요)
#   --no-notify          알림 생략 (--recover 와 함께 쓸 때)
#
# Exit: 0 = 필수 항목 OK, 1 = 하나 이상 FAIL

set -euo pipefail

START_TELEGRAM=false
NOTIFY_TELEGRAM=false

for arg in "$@"; do
  case "$arg" in
    --recover)
      START_TELEGRAM=true
      NOTIFY_TELEGRAM=true
      ;;
    --start-telegram) START_TELEGRAM=true ;;
    --notify-telegram) NOTIFY_TELEGRAM=true ;;
    --no-notify) NOTIFY_TELEGRAM=false ;;
    -h|--help)
      sed -n '2,16p' "$0"
      exit 0
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="${TODAYDDM_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:${PATH:-}"

BOT_ACTION="unchecked"

LOG_DIR="${ROOT}/logs"
mkdir -p "${LOG_DIR}" 2>/dev/null || true
STAMP="$(date +%Y%m%d_%H%M%S)"
LOG_FILE="${LOG_DIR}/post_reboot_check_${STAMP}.log"

PASS=0
WARN=0
FAIL=0

log_line() {
  echo "$@" | tee -a "${LOG_FILE}"
}

ok() {
  PASS=$((PASS + 1))
  log_line "  [OK]   $*"
}

warn() {
  WARN=$((WARN + 1))
  log_line "  [WARN] $*"
}

fail() {
  FAIL=$((FAIL + 1))
  log_line "  [FAIL] $*"
}

check_path_readable() {
  local label="$1"
  local p="$2"
  if [[ -e "$p" ]]; then
    ok "${label}: ${p}"
  else
    fail "${label} 없음: ${p}"
  fi
}

check_env_key() {
  local key="$1"
  if [[ ! -f "${ROOT}/.env" ]]; then
    return
  fi
  if grep -q "^${key}=" "${ROOT}/.env" 2>/dev/null; then
    local val
    val="$(grep "^${key}=" "${ROOT}/.env" | head -1 | cut -d= -f2- | tr -d '[:space:]"'"'"'')"
    if [[ -n "${val}" && "${val}" != "your_"* && "${val}" != "CHANGE_ME" ]]; then
      ok ".env ${key} 설정됨"
    else
      warn ".env ${key} 비어 있거나 placeholder"
    fi
  else
    warn ".env ${key} 없음 (선택/기능별)"
  fi
}

log_line "=== TodayDDM post-reboot check $(date -Iseconds) ==="
log_line "root: ${ROOT}"
log_line "log:  ${LOG_FILE}"
log_line ""

# --- 1. 프로젝트 루트 / 외장 디스크 ---
if [[ -d "${ROOT}" ]]; then
  ok "프로젝트 루트 접근"
else
  fail "프로젝트 루트 접근 불가 (외장 디스크 /Volumes/JJU 마운트 확인)"
fi

if [[ "${ROOT}" == /Volumes/* ]]; then
  vol="${ROOT#/Volumes/}"
  vol="${vol%%/*}"
  if mount | grep -q " on /Volumes/${vol} "; then
    ok "볼륨 마운트: /Volumes/${vol}"
  else
    fail "볼륨 미마운트: /Volumes/${vol}"
  fi
fi

# --- 2. Python venv ---
PY="${ROOT}/venv311/bin/python"
check_path_readable "venv311 python" "${PY}"
if [[ -x "${PY}" ]]; then
  ver="$("${PY}" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")' 2>/dev/null || true)"
  if [[ -n "${ver}" ]]; then
    ok "Python ${ver}"
  fi
  if ! "${PY}" -c "import moviepy" 2>/dev/null; then
    warn "moviepy import 실패 (렌더 불가 가능)"
  else
    ok "moviepy import"
  fi
fi

# --- 3. .env (값은 출력하지 않음) ---
check_path_readable ".env" "${ROOT}/.env"
if [[ -f "${ROOT}/.env" ]]; then
  if grep -qE '/home/|\\\\wsl|openclaw_automations' "${ROOT}/.env" 2>/dev/null; then
    warn ".env에 WSL/구 경로 문자열이 남아 있을 수 있음"
  fi
  check_env_key "OPENAI_API_KEY"
  check_env_key "TELEGRAM_BOT_TOKEN"
  check_env_key "ALLOWED_CHAT_ID"
fi

# --- 4. ffmpeg / node / yt-dlp ---
if command -v ffmpeg >/dev/null 2>&1; then
  ok "ffmpeg: $(command -v ffmpeg)"
else
  fail "ffmpeg 없음 (brew install ffmpeg)"
fi

if command -v ffprobe >/dev/null 2>&1; then
  ok "ffprobe: $(command -v ffprobe)"
else
  warn "ffprobe 없음"
fi

if command -v node >/dev/null 2>&1; then
  ok "node: $(node -v 2>/dev/null || echo '?')"
else
  warn "node 없음 (yt-dlp JS runtime 일부 실패 가능)"
fi

if [[ -x "${PY}" ]]; then
  if "${PY}" -m yt_dlp --version >/dev/null 2>&1; then
    ok "yt-dlp (python -m yt_dlp)"
  else
    warn "yt-dlp 모듈 실행 실패"
  fi
fi

# --- 5. 템플릿·폰트 (선택) ---
tpl="${ROOT}/template_assets/shorts_template.png"
if [[ -f "${tpl}" ]]; then
  ok "shorts_template.png"
else
  warn "template_assets/shorts_template.png 없음 (품질 black_frame 경고 가능)"
fi

# --- 6. 잠금 / 큐 ---
if [[ -d "${ROOT}/state/night_render_test_cron.lockdir" ]]; then
  lock_pid=""
  [[ -f "${ROOT}/state/night_render_test_cron.lockdir/pid" ]] && lock_pid="$(tr -cd '0-9' <"${ROOT}/state/night_render_test_cron.lockdir/pid" || true)"
  if [[ -n "${lock_pid}" ]] && kill -0 "${lock_pid}" 2>/dev/null; then
    warn "night_render lockdir 점유 중 pid=${lock_pid}"
  elif [[ -n "${lock_pid}" ]]; then
    warn "night_render stale lockdir (pid=${lock_pid} 죽음) — 야간 스크립트가 정리하거나 수동 삭제"
  else
    ok "night_render lockdir (비어 있거나 pid 없음)"
  fi
fi

if [[ -f "${ROOT}/state/night_render_test_cron.lock" ]]; then
  warn "구형 night_render_test_cron.lock 파일 존재 (삭제해도 무방할 수 있음)"
fi

if [[ -f "${ROOT}/todayddm_resources/jobs/job_queue.json" ]]; then
  running="$("${PY}" -c "
import json
from pathlib import Path
p = Path('${ROOT}/todayddm_resources/jobs/job_queue.json')
d = json.loads(p.read_text(encoding='utf-8'))
jobs = d.get('jobs') or []
print(sum(1 for j in jobs if str(j.get('status')) == 'running'))
" 2>/dev/null || echo "?")"
  if [[ "${running}" == "0" ]]; then
    ok "job_queue running=0"
  elif [[ "${running}" == "?" ]]; then
    warn "job_queue 파싱 실패"
  else
    warn "job_queue running=${running} (재부팅 후 고착 가능 → job-reset-running 검토)"
  fi
fi

# --- 7. Telegram 봇 ---
if pgrep -f "python.*todayddm_telegram_bot.py" >/dev/null 2>&1; then
  ok "Telegram 봇 프로세스 실행 중"
  BOT_ACTION="already_running"
elif [[ "${START_TELEGRAM}" == "true" ]]; then
  if [[ "${FAIL}" -gt 0 ]]; then
    warn "Telegram 봇 기동 생략 (환경 FAIL ${FAIL}건)"
    BOT_ACTION="skipped_fail"
  elif [[ ! -f "${ROOT}/.env" ]]; then
    fail "Telegram 봇 기동 불가 (.env 없음)"
    BOT_ACTION="start_failed"
  else
    set +e
    start_out="$(bash "${SCRIPT_DIR}/run_telegram_bot.sh" --if-stopped 2>&1)"
    start_rc=$?
    set -e
    while IFS= read -r line; do
      log_line "  [bot]  ${line}"
    done <<<"${start_out}"
    sleep 2
    if pgrep -f "python.*todayddm_telegram_bot.py" >/dev/null 2>&1; then
      bot_pid="$(pgrep -f "python.*todayddm_telegram_bot.py" | head -1)"
      ok "Telegram 봇 기동됨 pid=${bot_pid}"
      BOT_ACTION="started"
    elif [[ "${start_rc}" -eq 0 ]]; then
      ok "Telegram 봇 (스크립트 OK)"
      BOT_ACTION="started"
    else
      fail "Telegram 봇 기동 실패 (rc=${start_rc})"
      BOT_ACTION="start_failed"
    fi
  fi
else
  warn "Telegram 봇 미실행 (bash jobs/run_telegram_bot.sh 또는 --start-telegram)"
  BOT_ACTION="not_running"
fi

# --- 8. cron / LaunchAgent 등록 여부 (정보) ---
if crontab -l 2>/dev/null | grep -qi todayddm; then
  warn "crontab에 todayddm 항목 있음 (재부팅 후 로그인·마운트 시각 확인)"
else
  ok "crontab todayddm 항목 없음 (자동 스케줄 없음)"
fi

if ls "${HOME}/Library/LaunchAgents/"*todayddm* 2>/dev/null | grep -q .; then
  warn "LaunchAgents에 todayddm plist 있음"
else
  ok "LaunchAgents todayddm plist 없음"
fi

# --- 요약 ---
RESULT_LABEL="ALL OK"
if [[ "${FAIL}" -gt 0 ]]; then
  RESULT_LABEL="FAIL"
elif [[ "${WARN}" -gt 0 ]]; then
  RESULT_LABEL="PASS_WARN"
fi

log_line ""
log_line "=== 요약: OK=${PASS} WARN=${WARN} FAIL=${FAIL} ==="
if [[ "${FAIL}" -gt 0 ]]; then
  log_line "결과: FAIL — 위 [FAIL] 항목을 먼저 해결하세요."
else
  if [[ "${WARN}" -gt 0 ]]; then
    log_line "결과: PASS (경고 ${WARN}건) — 렌더/봇 가능하나 확인 권장."
  else
    log_line "결과: ALL OK"
  fi
fi

# --- Telegram 알림 (선택) ---
if [[ "${NOTIFY_TELEGRAM}" == "true" ]]; then
  if [[ -x "${PY}" ]]; then
    set +e
    notify_out="$(
      cd "${ROOT}" && "${PY}" "${SCRIPT_DIR}/todayddm_post_reboot_notify.py" \
        --log "${LOG_FILE}" \
        --bot-action "${BOT_ACTION}" \
        --result "${RESULT_LABEL}" \
        --ok "${PASS}" \
        --warn "${WARN}" \
        --fail "${FAIL}" 2>&1
    )"
    notify_rc=$?
    set -e
    if [[ "${notify_rc}" -eq 0 && "${notify_out}" == OK\|* ]]; then
      ok "Telegram 알림 전송: ${notify_out#OK|}"
    else
      warn "Telegram 알림 실패: ${notify_out:-rc=${notify_rc}}"
    fi
  else
    warn "Telegram 알림 생략 (venv python 없음)"
  fi
fi

if [[ "${FAIL}" -gt 0 ]]; then
  exit 1
fi
exit 0
