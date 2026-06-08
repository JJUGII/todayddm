#!/usr/bin/env bash
# crontab 안의 todayddm/venv/bin/python → venv311/bin/python 치환 (백업 후)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="${TODAYDDM_DIR:-${SCRIPT_DIR}}"
ROOT="$(cd "${ROOT}" && pwd)"

export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH:-}"

BACKUP="${HOME}/.crontab.bak.$(date +%Y%m%d_%H%M%S)"
TMP="$(mktemp)"

crontab -l >"$TMP" 2>/dev/null || { echo "crontab 비어 있음 또는 없음"; rm -f "$TMP"; exit 0; }
cp "$TMP" "$BACKUP"
echo "백업: $BACKUP"

OLD_PY="${ROOT}/venv/bin/python"
NEW_PY="${ROOT}/venv311/bin/python"

if [[ ! -x "${NEW_PY}" ]]; then
  echo "[오류] venv311 python 없음 또는 실행 불가: ${NEW_PY}" >&2
  rm -f "$TMP"
  exit 1
fi

if ! grep -qF "${OLD_PY}" "$TMP"; then
  echo "${OLD_PY} 참조가 없습니다. 변경 없음."
  rm -f "$TMP"
  exit 0
fi

python3 - "$TMP" "$OLD_PY" "$NEW_PY" <<'PY' | crontab -
import sys
path, old, new = sys.argv[1:4]
with open(path, "r", encoding="utf-8") as f:
    print(f.read().replace(old, new), end="")
PY
rm -f "$TMP"
echo "crontab 적용 완료: ${OLD_PY} → ${NEW_PY}"
crontab -l | grep -E 'todayddm|venv311' || true
