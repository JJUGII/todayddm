#!/usr/bin/env bash
# 야간 렌더 테스트 (cron/launchd): mkdir lockdir 기본, 요약 JSON, 비제로 exit code.
# 중복 실행 → SKIPPED_BUSY summary + exit 2

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="${TODAYDDM_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"

export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH:-}"

usage() {
  cat <<EOF
Usage: bash jobs/todayddm_night_render_test.sh [night-render-test CLI options]

Environment:
  TODAYDDM_DIR   project root (default: parent of jobs/)

Defaults (no args):
  --max-count 1

Examples:
  bash jobs/todayddm_night_render_test.sh --dry-run --send-telegram false
  TODAYDDM_DIR="/path/to/todayddm" bash jobs/todayddm_night_render_test.sh --max-count 1 --min-score 60 --send-telegram false
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

echo "todayddm root: ${ROOT}"

cd "${ROOT}" || {
  echo "FATAL: cd failed: ${ROOT}" >&2
  exit 1
}

PYTHON_BIN="${ROOT}/venv311/bin/python"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "FATAL: venv311 python not found or not executable: ${PYTHON_BIN}" >&2
  echo "  Run: cd \"${ROOT}\" && python3 -m venv venv311 && ./venv311/bin/pip install -r requirements.txt" >&2
  exit 1
fi

LOG_DIR="${ROOT}/logs"
LOCK_DIR="${ROOT}/state"
mkdir -p "${LOG_DIR}" "${LOCK_DIR}"

STAMP="$(date +%Y%m%d_%H%M%S)"
LOG_FILE="${LOG_DIR}/night_render_test_cron_${STAMP}.log"
LOCKDIR="${LOCK_DIR}/night_render_test_cron.lockdir"
LOCK_MODE=""

export TODAYDDM_NIGHT_RENDER_STAMP="${STAMP}"
export TODAYDDM_NIGHT_RENDER_CRON_LOG="${LOG_FILE}"

echo "cron log: ${LOG_FILE}"
echo "summary:  ${LOG_DIR}/night_render_test_summary_${STAMP}.json (written by python)"
echo "python:   ${PYTHON_BIN}"

{
  echo "=== todayddm_night_render_test cron $(date -Iseconds) pid=$$ ==="
  echo "root: ${ROOT}"
  echo "log: ${LOG_FILE}"
} | tee "${LOG_FILE}"

cleanup_lock() {
  if [[ "${LOCK_MODE}" == "mkdir" && -d "${LOCKDIR}" ]]; then
    rm -rf "${LOCKDIR}"
    echo "$(date -Iseconds) lock released (${LOCKDIR})" | tee -a "${LOG_FILE}"
  fi
}

write_skipped_busy_summary() {
  local lock_pid="${1:-}"
  local out=""
  set +e
  out="$(
    "${PYTHON_BIN}" -c "
from pathlib import Path
from todayddm_night_render_test import write_skipped_busy_summary
p = write_skipped_busy_summary(
    Path('logs'),
    stamp='${STAMP}',
    cron_log_path='${LOG_FILE}',
    lock_dir='${LOCKDIR}',
    lock_pid='${lock_pid}',
)
print(p)
" 2>&1
  )"
  local wexit=$?
  set -e
  if [[ "${wexit}" -ne 0 ]]; then
    echo "$(date -Iseconds) warning: skipped_busy summary write failed: ${out}" | tee -a "${LOG_FILE}" >&2
    return
  fi
  echo "$(date -Iseconds) skipped_busy summary: ${out}" | tee -a "${LOG_FILE}"
}

acquire_lock() {
  # lockdir(mkdir) 기본 — macOS cron/launchd 호환
  if mkdir "${LOCKDIR}" 2>/dev/null; then
    LOCK_MODE="mkdir"
    printf '%s\n' "$$" >"${LOCKDIR}/pid"
    printf '%s\n' "$(date -Iseconds)" >"${LOCKDIR}/created_at"
    trap cleanup_lock EXIT INT TERM
    echo "$(date -Iseconds) lock acquired via mkdir (${LOCKDIR}, pid=$$)" | tee -a "${LOG_FILE}"
    return 0
  fi

  local lock_pid="" created_at=""
  if [[ -f "${LOCKDIR}/pid" ]]; then
    lock_pid="$(tr -cd '0-9' <"${LOCKDIR}/pid" || true)"
  fi
  if [[ -f "${LOCKDIR}/created_at" ]]; then
    created_at="$(cat "${LOCKDIR}/created_at" 2>/dev/null || true)"
  fi

  if [[ -n "${lock_pid}" ]] && kill -0 "${lock_pid}" 2>/dev/null; then
    echo "$(date -Iseconds) skipped_busy: lock held (${LOCKDIR}, pid=${lock_pid}, since=${created_at:-unknown})" | tee -a "${LOG_FILE}"
    write_skipped_busy_summary "${lock_pid}"
    return 1
  fi

  echo "$(date -Iseconds) stale lock cleanup: removed ${LOCKDIR} (pid=${lock_pid:-none}, since=${created_at:-unknown})" | tee -a "${LOG_FILE}"
  rm -rf "${LOCKDIR}"
  if mkdir "${LOCKDIR}" 2>/dev/null; then
    LOCK_MODE="mkdir"
    printf '%s\n' "$$" >"${LOCKDIR}/pid"
    printf '%s\n' "$(date -Iseconds)" >"${LOCKDIR}/created_at"
    trap cleanup_lock EXIT INT TERM
    echo "$(date -Iseconds) lock acquired via mkdir after stale cleanup (${LOCKDIR}, pid=$$)" | tee -a "${LOG_FILE}"
    return 0
  fi

  echo "$(date -Iseconds) skipped_busy: lock still held (${LOCKDIR})" | tee -a "${LOG_FILE}"
  write_skipped_busy_summary "${lock_pid}"
  return 1
}

if ! acquire_lock; then
  echo "exit_code=2 (SKIPPED_BUSY)" | tee -a "${LOG_FILE}"
  exit 2
fi

ARGS=("$@")
if [[ "${#ARGS[@]}" -eq 0 ]]; then
  ARGS=(--max-count 1)
fi

echo "$(date -Iseconds) starting: ${PYTHON_BIN} todayddm_cli.py --mode night-render-test ${ARGS[*]}" | tee -a "${LOG_FILE}"

# rhythm TTS + audio-offset subtitles (cron/launchd에서 .env 누락 방지)
export USE_PER_UNIT_TTS="${USE_PER_UNIT_TTS:-true}"
export USE_SUBTITLE_AUDIO_OFFSETS="${USE_SUBTITLE_AUDIO_OFFSETS:-true}"

set +e
"${PYTHON_BIN}" todayddm_cli.py --mode night-render-test "${ARGS[@]}" 2>&1 | tee -a "${LOG_FILE}"
EXIT="${PIPESTATUS[0]}"
set -e

SUMMARY_GLOB="${LOG_DIR}/night_render_test_summary_${STAMP}.json"
if [[ -f "${SUMMARY_GLOB}" ]]; then
  echo "$(date -Iseconds) summary json: ${SUMMARY_GLOB}" | tee -a "${LOG_FILE}"
else
  latest="$(ls -t "${LOG_DIR}"/night_render_test_summary_*.json 2>/dev/null | head -1 || true)"
  if [[ -n "${latest}" ]]; then
    echo "$(date -Iseconds) summary json (latest): ${latest}" | tee -a "${LOG_FILE}"
  else
    echo "$(date -Iseconds) warning: summary json not found for stamp=${STAMP}" | tee -a "${LOG_FILE}"
  fi
fi

echo "$(date -Iseconds) finished exit_code=${EXIT}" | tee -a "${LOG_FILE}"
echo "cron log: ${LOG_FILE}"
exit "${EXIT}"
