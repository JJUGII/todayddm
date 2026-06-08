#!/usr/bin/env bash
# TodayDDM: Python 3.10 venv → 3.11 venv311 마이그레이션 (기존 venv/ 는 삭제하지 않음)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${TODAYDDM_DIR:-${SCRIPT_DIR}}"
ROOT="$(cd "${ROOT}" && pwd)"
cd "$ROOT"

export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH:-}"

echo "=============================================="
echo "TodayDDM → Python 3.11 (venv311) 마이그레이션"
echo "ROOT: $ROOT"
echo "=============================================="

if ! command -v python3.11 >/dev/null 2>&1; then
  echo ""
  echo "[오류] python3.11 이 없습니다."
  if [ "$(uname -s)" = "Darwin" ]; then
    echo "  macOS 예시: brew install python@3.11"
    echo "  PATH: export PATH=\"/opt/homebrew/opt/python@3.11/bin:\$PATH\"  (Apple Silicon)"
    echo "        export PATH=\"/usr/local/opt/python@3.11/bin:\$PATH\"  (Intel Homebrew)"
  else
    echo "  Ubuntu/WSL 예시:"
    echo "  python3.11 --version"
    echo "  sudo apt update"
    echo "  sudo apt install -y python3.11 python3.11-venv"
  fi
  echo ""
  exit 1
fi

echo ""
echo "[1] Python 3.11 확인"
python3.11 --version

if [ ! -x "venv/bin/python" ]; then
  echo "[오류] $ROOT/venv/bin/python 이 없습니다. 기존 venv를 먼저 준비하세요."
  exit 1
fi

echo ""
echo "[2] 기존 venv에서 패키지 목록 저장 → requirements-runtime-lock.txt"
# shellcheck source=/dev/null
source venv/bin/activate
python --version
pip freeze > requirements-runtime-lock.txt
deactivate
echo "    → $(wc -l < requirements-runtime-lock.txt) lines"

echo ""
echo "[3] venv311 생성 (없으면 새로, 있으면 건너뜀 — 수동 삭제 후 재실행 가능)"
if [ ! -d venv311 ]; then
  python3.11 -m venv venv311
fi

echo ""
echo "[4] venv311에 패키지 설치 (시간이 걸릴 수 있음)"
# shellcheck source=/dev/null
source venv311/bin/activate
python -m pip install --upgrade pip setuptools wheel
INSTALL_REQUIREMENTS=("requirements-runtime-lock.txt")
if [ "$(uname -s)" = "Darwin" ] && [ -f "requirements-macos.txt" ]; then
  INSTALL_REQUIREMENTS=("requirements-macos.txt")
  if [ -f "requirements-broll.txt" ]; then
    INSTALL_REQUIREMENTS+=("requirements-broll.txt")
  fi
fi
for req in "${INSTALL_REQUIREMENTS[@]}"; do
  echo "    pip install -r ${req}"
  pip install -r "$req"
done
deactivate

echo ""
echo "[5] 검증"
# shellcheck source=/dev/null
source venv311/bin/activate
python --version
python todayddm_cli.py --mode job-queue >/tmp/todayddm_migrate_job_queue.txt 2>/tmp/todayddm_migrate_job_queue.err
head -5 /tmp/todayddm_migrate_job_queue.txt || true
python todayddm_cli.py --mode broll-summary >/tmp/todayddm_migrate_broll.txt 2>/tmp/todayddm_migrate_broll.err
head -8 /tmp/todayddm_migrate_broll.txt || true
python -m py_compile todayddm_cli.py
echo "    py_compile: OK"

CLI_WARN=/tmp/todayddm_migrate_cli_warnings.txt
: >"$CLI_WARN"
cat /tmp/todayddm_migrate_job_queue.err /tmp/todayddm_migrate_broll.err >>"$CLI_WARN" 2>/dev/null || true
python -W default -c "import google.api_core" 2>>"$CLI_WARN" || true
if grep -qi 'FutureWarning' "$CLI_WARN" 2>/dev/null; then
  echo "    FutureWarning: CLI stderr 또는 google.api_core import 중 감지됨"
  grep -i 'FutureWarning' "$CLI_WARN" | head -20 || true
else
  echo "    FutureWarning: job-queue / broll-summary / google.api_core 기준 미감지"
fi
deactivate

echo ""
echo "=============================================="
echo "운영 환경 전환 완료 (venv311)"
echo "=============================================="
echo ""
echo "다음 수동 작업:"
echo "  1) crontab: ./venv/bin/python → ./venv311/bin/python (flock 유지)"
echo "     예: bash $ROOT/apply_crontab_venv311.sh"
echo "  2) Telegram 봇 .env 의 TODAYDDM_DIR/TODAYDDM_PYTHON 이 현재 workspace venv311 을 가리키는지 확인"
echo "  3) 봇·크론 재시작"
echo ""
echo "venv311 경로: $ROOT/venv311"
echo "TODAYDDM_PYTHON 권장: $ROOT/venv311/bin/python"
