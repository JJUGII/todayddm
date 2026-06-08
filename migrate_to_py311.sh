#!/usr/bin/env bash
set -euo pipefail

# TodayDDM Python 3.11 migration helper.
# - Keeps existing venv (default: ./venv) untouched
# - Creates new venv (default: ./venv311)
# - Exports old lock file
# - Installs into new venv
# - Runs smoke/compile checks
#
# Usage:
#   bash migrate_to_py311.sh
#   bash migrate_to_py311.sh --project-dir ~/openclaw_automations/todayddm --run-cli-checks
#   bash migrate_to_py311.sh --new-venv venv311_test --skip-install

PROJECT_DIR="$(pwd)"
OLD_VENV_NAME="venv"
NEW_VENV_NAME="venv311"
OLD_LOCK_FILE="requirements-310-lock.txt"
NEW_LOCK_FILE="requirements-311-lock.txt"
RUN_CLI_CHECKS=0
SKIP_INSTALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project-dir)
      PROJECT_DIR="$2"
      shift 2
      ;;
    --old-venv)
      OLD_VENV_NAME="$2"
      shift 2
      ;;
    --new-venv)
      NEW_VENV_NAME="$2"
      shift 2
      ;;
    --run-cli-checks)
      RUN_CLI_CHECKS=1
      shift 1
      ;;
    --skip-install)
      SKIP_INSTALL=1
      shift 1
      ;;
    -h|--help)
      sed -n '1,32p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $1"
      exit 1
      ;;
  esac
done

PROJECT_DIR="$(cd "$PROJECT_DIR" && pwd)"
OLD_VENV_PATH="$PROJECT_DIR/$OLD_VENV_NAME"
NEW_VENV_PATH="$PROJECT_DIR/$NEW_VENV_NAME"
OLD_PY="$OLD_VENV_PATH/bin/python"
OLD_PIP="$OLD_VENV_PATH/bin/pip"
NEW_PY="$NEW_VENV_PATH/bin/python"
NEW_PIP="$NEW_VENV_PATH/bin/pip"

log() {
  printf '[migrate-py311] %s\n' "$1"
}

die() {
  printf '[migrate-py311] ERROR: %s\n' "$1" >&2
  exit 1
}

run_cmd() {
  log "RUN: $*"
  "$@"
}

log "Project: $PROJECT_DIR"
[[ -d "$PROJECT_DIR" ]] || die "Project directory not found: $PROJECT_DIR"
[[ -x "$OLD_PY" ]] || die "Old venv python not found: $OLD_PY"

command -v python3.11 >/dev/null 2>&1 || die "python3.11 not found. Install with: sudo apt install -y python3.11 python3.11-venv python3.11-dev"
command -v ffmpeg >/dev/null 2>&1 || die "ffmpeg not found in PATH"
command -v ffprobe >/dev/null 2>&1 || die "ffprobe not found in PATH"

log "Old python version: $("$OLD_PY" -V 2>&1)"
log "System python3.11 version: $(python3.11 -V 2>&1)"

cd "$PROJECT_DIR"

run_cmd "$OLD_PIP" freeze > "$OLD_LOCK_FILE"
log "Exported old lock: $PROJECT_DIR/$OLD_LOCK_FILE"

if [[ ! -d "$NEW_VENV_PATH" ]]; then
  run_cmd python3.11 -m venv "$NEW_VENV_PATH"
else
  log "New venv already exists, reusing: $NEW_VENV_PATH"
fi

run_cmd "$NEW_PY" -V
run_cmd "$NEW_PIP" install --upgrade pip setuptools wheel

if [[ "$SKIP_INSTALL" -eq 0 ]]; then
  run_cmd "$NEW_PIP" install -r "$OLD_LOCK_FILE"
else
  log "Skipping package install (--skip-install)"
fi

log "Smoke imports (numpy/opencv/moviepy/PIL)"
"$NEW_PY" - <<'PY'
import importlib
mods = ["numpy", "cv2", "moviepy", "PIL"]
for m in mods:
    mod = importlib.import_module(m)
    ver = getattr(mod, "__version__", "n/a")
    print(f"[import-ok] {m} {ver}")
PY

log "TodayDDM core imports"
"$NEW_PY" - <<'PY'
import todayddm_cli
import todayddm_trend_factory
import broll_indexer
print("[import-ok] todayddm modules")
PY

log "Compile checks"
run_cmd "$NEW_PY" -m py_compile todayddm_cli.py
run_cmd "$NEW_PY" -m py_compile todayddm_trend_factory.py
run_cmd "$NEW_PY" -m py_compile todayddm_broll_selector.py
run_cmd "$NEW_PY" -m py_compile broll_indexer.py

if [[ "$RUN_CLI_CHECKS" -eq 1 ]]; then
  log "Running optional CLI checks"
  run_cmd "$NEW_PY" todayddm_cli.py --mode broll-summary
  run_cmd "$NEW_PY" todayddm_cli.py --mode broll-pick-test --emotion money --keyword city
fi

run_cmd "$NEW_PIP" freeze > "$NEW_LOCK_FILE"
log "Exported new lock: $PROJECT_DIR/$NEW_LOCK_FILE"

cat <<EOF

[migrate-py311] Completed.

Next steps:
1) Manual runtime checks:
   $NEW_PY todayddm_cli.py --mode job-worker
2) If all good, switch cron to:
   $NEW_PY
3) Rollback (if needed): point cron back to:
   $OLD_PY

Old venv is preserved at:
  $OLD_VENV_PATH
New venv is:
  $NEW_VENV_PATH
EOF
