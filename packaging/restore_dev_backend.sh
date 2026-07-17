#!/bin/bash
# Restores the dev sidecar script (runs `python api.py` from the venv) after
# packaging/build_backend.sh replaced it with a production forwarding
# script. Run this to go back to `cargo tauri dev` against live source.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_TRIPLE="$(rustc -vV | grep host | cut -d' ' -f2)"
SIDECAR_PATH="$REPO_ROOT/desktop-app/src-tauri/binaries/api-$TARGET_TRIPLE"
DEV_BACKUP_PATH="$REPO_ROOT/desktop-app/src-tauri/binaries/.api-dev-backup-$TARGET_TRIPLE"

if [ ! -f "$DEV_BACKUP_PATH" ]; then
  echo "No dev backup found at $DEV_BACKUP_PATH -- nothing to restore."
  exit 1
fi

cp "$DEV_BACKUP_PATH" "$SIDECAR_PATH"
chmod +x "$SIDECAR_PATH"
echo "==> Restored dev sidecar script. 'cargo tauri dev' will now run against the live venv again."
