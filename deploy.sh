#!/usr/bin/env bash
# Push this folder to the firstpass Sprite and restart the service if it exists.
# Uses tar over stdin because `sprite file push -r` on Windows writes
# backslash-named files instead of directories.
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")"
SPRITE="${SPRITE_BIN:-sprite}"
command -v "$SPRITE" >/dev/null 2>&1 || SPRITE="$LOCALAPPDATA/Programs/Sprite/sprite.exe"
NAME="${FIRSTPASS_SPRITE:-firstpass}"

# Never ship a red build.
PY="$(command -v python || command -v python3)"
"$PY" -W ignore -m unittest discover -s tests -q || { echo "tests failed; not deploying" >&2; exit 1; }

tar -cz --exclude=__pycache__ --exclude=.git --exclude=deploy.sh . \
  | "$SPRITE" exec --stdin -s "$NAME" -- sh -c 'mkdir -p ~/firstpass && tar -xzm -C ~/firstpass'

"$SPRITE" exec --no-stdin -s "$NAME" -- sh -c '
  cd ~/firstpass
  if sprite-env services get firstpass >/dev/null 2>&1; then
    sprite-env services restart firstpass && echo "service restarted"
  fi
  echo "deployed $(date -u +%H:%M:%S)"'
