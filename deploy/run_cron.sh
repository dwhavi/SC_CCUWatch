#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="${PROJECT_DIR}/logs"
LOCK_FILE="${LOG_DIR}/ccu_watch.lock"
mkdir -p "${LOG_DIR}"

# Optional: load environment secrets if present (e.g. SC_DISCORD_WEBHOOK_URL, SC_TELEGRAM_BOT_TOKEN)
if [[ -f "${PROJECT_DIR}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${PROJECT_DIR}/.env"
  set +a
fi

cd "${PROJECT_DIR}"

if command -v flock >/dev/null 2>&1; then
  exec flock -n "${LOCK_FILE}" /usr/bin/env python3 "${PROJECT_DIR}/ccu_watch.py" --quiet >> "${LOG_DIR}/ccu_watch.log" 2>&1
else
  exec /usr/bin/env python3 "${PROJECT_DIR}/ccu_watch.py" --quiet >> "${LOG_DIR}/ccu_watch.log" 2>&1
fi
