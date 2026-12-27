#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the prebuilt desktop app for rurbot's pinned Hermes, in a throwaway container, so nothing
# is ever compiled on a user's computer. Output: dist/rurbot-desktop-<commit12>-linux-x86_64.tar.gz
# plus its sha256 (put both in bundle.toml [desktop."linux-x86_64"] once it is hosted), and
# dist/rurbot-desktop-<commit12>-source.tar.gz: the app's source, which the GPL requires to be
# published next to the app wherever the app is offered.
#
# With --windows: the Windows x64 app instead, cross-built in the same kind of container (with Mono),
# as dist/rurbot-desktop-<commit12>-windows-x86_64.tar.gz.
#
# Usage: tools/build-desktop.sh [--windows] [--keep]
# Test an install with it:  RURBOT_DESKTOP_ARTIFACT=<file> RURBOT_DESKTOP_SHA256=<sha> bash install/install.sh ...
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NAME="${RURBOT_BUILD_NAME:-rurbot-desktop-build}"
read -r -a LIMITS <<< "${RURBOT_BUILD_LIMITS:-}"   # e.g. "--memory 12g --cpus 8"
KEEP=0; OS="linux"; PACKAGES="build-essential python3"; TARGET=""
for arg in "$@"; do
  case "$arg" in
    --keep) KEEP=1 ;;
    --windows) OS="windows"; TARGET="--target windows-x86_64"
      PACKAGES="$PACKAGES mono-mcs libmono-system-windows-forms4.0-cil" ;;
    *) echo "usage: $0 [--windows] [--keep]" >&2; exit 2 ;;
  esac
done
mkdir -p "$ROOT/dist"

docker build -q -t rurbot-test-ubuntu2404 "$ROOT/tools/build-container" >/dev/null
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --label rurbot-test=1 ${LIMITS[@]+"${LIMITS[@]}"} rurbot-test-ubuntu2404 >/dev/null
cleanup() { [ "$KEEP" = 1 ] || docker rm -f "$NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT

docker exec -u root "$NAME" bash -c "apt-get update -qq && apt-get install -y -qq --no-install-recommends $PACKAGES >/dev/null"
tar -C "$ROOT" --exclude=.venv --exclude=.git --exclude='.env*' --exclude='__pycache__' --exclude='.*_cache' --exclude=dist -cf - . \
  | docker exec -i -u root "$NAME" bash -c 'mkdir -p /src/rurbot && tar -C /src/rurbot -xf - && chown -R tester:tester /src'

# rurbot's own installer fetches the pinned Hermes; no AI service is needed to build the app
docker exec -u tester "$NAME" bash -lc \
  'bash /src/rurbot/install/install.sh --source /src/rurbot --non-interactive --defer-provider --no-schedule'
docker exec -u tester "$NAME" bash -lc \
  "export PATH=\$HOME/.local/bin:\$PATH; rurbot app build $TARGET --output /tmp/out/rurbot-desktop.tar.gz --source /src/rurbot" | tee "$ROOT/dist/build.log"
C12="$(sed -n '/^\[hermes\]/,/^\[/s/^commit = "\([0-9a-f]\{12\}\).*/\1/p' "$ROOT/src/rurbot/data/bundle.toml")"
FILE="rurbot-desktop-$C12-$OS-x86_64.tar.gz"
docker cp "$NAME:/tmp/out/rurbot-desktop.tar.gz" "$ROOT/dist/$FILE"
SRC="rurbot-desktop-$C12-source.tar.gz"
docker cp "$NAME:/tmp/out/$SRC" "$ROOT/dist/$SRC"
( cd "$ROOT/dist" && sha256sum "$FILE" | tee "$FILE.sha256" && sha256sum "$SRC" | tee "$SRC.sha256" )
