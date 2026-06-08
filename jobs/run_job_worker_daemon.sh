#!/usr/bin/env bash
# job-worker 데몬 루프
#
# todayddm_cli.py --mode job-worker 는 큐의 작업 1개씩 처리 후 종료한다.
# cron 등록 없이 백그라운드로 매 분 호출하기 위한 무한 루프 데몬.
#
# 사용법:
#   bash jobs/run_job_worker_daemon.sh            # 데몬 백그라운드 시작
#   bash jobs/run_job_worker_daemon.sh --foreground  # 포어그라운드 (Ctrl+C로 종료)
#   bash jobs/run_job_worker_daemon.sh --stop      # 데몬 중지
#
# 기본 동작:
#   - 60초마다 job-worker 1회 호출
#   - fcntl 잠금 덕분에 중복 worker는 자동 방지 (singleton)
#   - PID 파일: state/job_worker_daemon.pid
#   - 로그: logs/job_worker_daemon.log

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"

mkdir -p logs state

PID_FILE="$ROOT/state/job_worker_daemon.pid"
LOG_FILE="$ROOT/logs/job_worker_daemon.log"
INTERVAL="${JOB_WORKER_INTERVAL_SEC:-60}"

# stop 모드
if [ "${1:-}" = "--stop" ]; then
  if [ -f "$PID_FILE" ]; then
    OLD_PID=$(cat "$PID_FILE")
    if kill -0 "$OLD_PID" 2>/dev/null; then
      kill -TERM "$OLD_PID" 2>/dev/null || true
      sleep 2
      kill -0 "$OLD_PID" 2>/dev/null && kill -KILL "$OLD_PID" 2>/dev/null || true
      echo "[OK] job-worker daemon stopped (PID $OLD_PID)"
    else
      echo "[INFO] daemon PID $OLD_PID 이미 죽음"
    fi
    rm -f "$PID_FILE"
  else
    echo "[INFO] PID 파일 없음 — 데몬 안 돌고 있음"
  fi
  exit 0
fi

# 이미 도는 데몬이 있는지 확인
if [ -f "$PID_FILE" ]; then
  EXISTING=$(cat "$PID_FILE" 2>/dev/null || true)
  if [ -n "$EXISTING" ] && kill -0 "$EXISTING" 2>/dev/null; then
    echo "[INFO] 이미 데몬 실행 중 PID=$EXISTING"
    exit 0
  fi
  rm -f "$PID_FILE"
fi

# venv 활성화
if [ -f "$ROOT/venv311/bin/activate" ]; then
  # shellcheck source=/dev/null
  source "$ROOT/venv311/bin/activate"
elif [ -f "$ROOT/venv/bin/activate" ]; then
  # shellcheck source=/dev/null
  source "$ROOT/venv/bin/activate"
else
  echo "[ERROR] venv311 또는 venv가 없습니다."
  exit 1
fi

export TODAYDDM_DIR="${TODAYDDM_DIR:-$ROOT}"
export PYTHONUNBUFFERED=1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

# foreground 모드
if [ "${1:-}" = "--foreground" ]; then
  echo "[FG] job-worker daemon (interval=${INTERVAL}s, Ctrl+C 종료)"
  while true; do
    python todayddm_cli.py --mode job-worker || true
    sleep "$INTERVAL"
  done
  exit 0
fi

# 백그라운드 nohup 데몬
nohup bash -c "
  while true; do
    python '$ROOT/todayddm_cli.py' --mode job-worker || true
    sleep $INTERVAL
  done
" >>"$LOG_FILE" 2>&1 &

DAEMON_PID=$!
echo "$DAEMON_PID" > "$PID_FILE"

echo "[OK] job-worker daemon started PID=$DAEMON_PID interval=${INTERVAL}s"
echo "     log: $LOG_FILE"
echo "     stop: bash jobs/run_job_worker_daemon.sh --stop"
