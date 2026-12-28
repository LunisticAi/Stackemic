#!/usr/bin/env bash
set -euo pipefail

tracked_generated="$(git ls-files | grep -E '(^|/)(__pycache__/|.*\.egg-info/|node_modules/)' || true)"
if [ -n "${tracked_generated}" ]; then
  echo "Tracked generated artifacts are not allowed:"
  echo "${tracked_generated}"
  exit 1
fi

echo "No tracked generated artifacts detected."
