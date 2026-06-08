#!/usr/bin/env bash
set -euo pipefail

# TodayDDM standalone Telegram bot (OpenClaw 없음)
# 사용: bash jobs/run_telegram_bot.sh
#      bash jobs/run_telegram_bot.sh --foreground

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"

mkdir -p logs state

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
export TODAYDDM_PYTHON="${TODAYDDM_PYTHON:-$ROOT/venv311/bin/python}"
export PYTHONUNBUFFERED=1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

if ! python -c "import telegram" 2>/dev/null; then
  echo "[INFO] python-telegram-bot 설치 중..."
  pip install -r requirements-telegram.txt
fi

if pgrep -f "python.*todayddm_telegram_bot.py" >/dev/null 2>&1; then
  if [ "${1:-}" = "--if-stopped" ]; then
    echo "[OK] todayddm_telegram_bot.py 이미 실행 중 (기동 생략)"
    pgrep -fl "python.*todayddm_telegram_bot.py" || true
    exit 0
  fi
  echo "[ERROR] todayddm_telegram_bot.py가 이미 실행 중입니다."
  pgrep -fl "python.*todayddm_telegram_bot.py" || true
  exit 1
fi

if [ "${1:-}" = "--if-stopped" ]; then
  shift
fi

if [ ! -f "$ROOT/.env" ]; then
  echo "[ERROR] $ROOT/.env 가 없습니다. TELEGRAM_BOT_TOKEN, ALLOWED_CHAT_ID를 설정하세요."
  exit 1
fi

if ! grep -q '^TELEGRAM_BOT_TOKEN=' "$ROOT/.env" 2>/dev/null; then
  echo "[WARN] .env에 TELEGRAM_BOT_TOKEN이 없습니다."
fi

LOG_FILE="$ROOT/logs/telegram_bot.log"
PID_FILE="$ROOT/state/telegram_bot.pid"

if [ "${1:-}" = "--foreground" ]; then
  echo "Telegram bot foreground (Ctrl+C 종료)"
  exec python "$ROOT/todayddm_telegram_bot.py"
fi

nohup python "$ROOT/todayddm_telegram_bot.py" >>"$LOG_FILE" 2>&1 &
echo $! >"$PID_FILE"
echo "[OK] Telegram bot started pid=$(cat "$PID_FILE")"
echo "     log: $LOG_FILE"
echo "     tail: tail -f $LOG_FILE"
