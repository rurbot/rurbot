#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# rurbot bootstrap for Linux and macOS (Apple Silicon).
#   curl -fsSL <url>/install.sh | bash        or        wget -qO- <url>/install.sh | bash
#   bash install.sh [--source <git-url-or-folder>] [rurbot install options...]
# Installs uv (a pinned, checksum-verified release), the rurbot command, then runs `rurbot install`.
# Needs no admin rights, except to install git when it is missing (you are asked first).
#
# Everything runs inside main(), called on the last line: if the download stops halfway,
# bash never runs a half-written script.

main() {
set -euo pipefail

UV_VERSION="0.14.0"
# set by tools/set-repository.py when a release is made; the stable branch only gets tested releases
REPOSITORY="rurbot/rurbot"
if [ -n "$REPOSITORY" ]; then
  DEFAULT_SOURCE="git+https://github.com/$REPOSITORY.git@stable"
else
  DEFAULT_SOURCE=""
fi
SOURCE="${RURBOT_SOURCE:-$DEFAULT_SOURCE}"
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --source)
      [ $# -ge 2 ] && [ -n "$2" ] || die "--source needs a git URL or a folder"
      SOURCE="$2"; shift 2 ;;
    --source=*) SOURCE="${1#--source=}"; shift ;;
    *) ARGS+=("$1"); shift ;;
  esac
done

case "$(uname -s)" in
  Linux) OS=unknown-linux-gnu ;;
  Darwin) [ "${RURBOT_MACOS_PREVIEW:-}" = 1 ] || die "rurbot 0.1 supports Linux only; macOS is still being tested (testers: RURBOT_MACOS_PREVIEW=1)"
          [ "$(uname -m)" = "arm64" ] || die "Intel Macs are not supported (Apple Silicon only)"; OS=apple-darwin ;;
  *) die "use install.ps1 on Windows" ;;
esac
case "$(uname -m)" in
  x86_64|amd64) ARCH=x86_64 ;;
  aarch64|arm64) ARCH=aarch64 ;;
  *) die "this processor ($(uname -m)) is not supported" ;;
esac
[ "$(id -u)" != 0 ] || die "please run this as your normal user, not as root (no sudo)"
[ -n "$SOURCE" ] || die "this installer has no download address yet: run it with --source <git URL or folder>"
check_space


need_tools

export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  install_uv
fi
command -v uv >/dev/null 2>&1 || die "uv installation failed"

busy "installing the rurbot command" uv tool install --quiet --force --python 3.12 "$SOURCE"
RURBOT="$HOME/.local/bin/rurbot"
[ -x "$RURBOT" ] || RURBOT="$(command -v rurbot || true)"
[ -n "$RURBOT" ] && [ -x "$RURBOT" ] || die "the rurbot command was not installed"
uv tool update-shell >/dev/null 2>&1 || true   # new terminals find `rurbot`

export RURBOT_SOURCE="$SOURCE"   # remembered for `rurbot update`
if [ ! -t 0 ] && (exec </dev/tty) 2>/dev/null; then
  # piped from curl/wget: answer the setup questions on the terminal
  exec "$RURBOT" install ${ARGS[@]+"${ARGS[@]}"} < /dev/tty
fi
exec "$RURBOT" install ${ARGS[@]+"${ARGS[@]}"}
}

# Disk space before anything is downloaded, so a full disk leaves nothing behind. The same figures as
# `rurbot install` (MIN_DISK_GB, MIN_DISK_REPAIR_GB): 8 GB new, 2 GB when rurbot is already installed.
check_space() {
  local home="${RURBOT_HOME:-$HOME/.rurbot}" probe need free_kb
  probe="$home"
  while [ ! -d "$probe" ]; do probe="$(dirname "$probe")"; done
  if [ -e "$home/rurbot.toml" ]; then need=2; else need=8; fi
  free_kb="$(df -Pk "$probe" 2>/dev/null | awk 'NR==2 {print $4}')"
  case "$free_kb" in ''|*[!0-9]*) return 0 ;; esac   # can't tell: rurbot install checks again
  if [ "$free_kb" -lt $((need * 1024 * 1024)) ]; then
    die "only $(awk -v k="$free_kb" 'BEGIN {printf "%.1f", k / 1048576}') GB free in $probe; rurbot needs $need GB$( [ $need = 8 ] && printf ' (about 6 GB without the voice pack)'). Free up $(awk -v k="$free_kb" -v n="$need" 'BEGIN {printf "%.1f", n - k / 1048576}') GB, then run the same command again"
  fi
}

say() { printf '%s\n' "$*"; }
die() { printf '✗ %s\n' "$*" >&2; exit 1; }

busy() {  # busy TEXT COMMAND...: in a terminal with a clock, because a slow download looks stuck without one
  local text="$1" start=$SECONDS clock="" said="" code=0
  shift
  if [ -t 1 ]; then
    while kill -0 $$ 2>/dev/null; do   # ends with the installer, also after Ctrl-C
      printf '\r→ %s  %d:%02d' "$text" $(((SECONDS - start) / 60)) $(((SECONDS - start) % 60)); sleep 1
    done &
    clock=$!
  else
    say "→ $text"
  fi
  said="$("$@" 2>&1)" || code=$?
  if [ -n "$clock" ]; then kill "$clock"; wait "$clock" 2>/dev/null || true; printf '\n'; fi
  [ -z "$said" ] || say "$said" >&2
  return "$code"
}

fetch() {  # fetch URL FILE
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 4 --retry-delay 5 -o "$2" "$1"
  else
    wget -q --tries=4 --waitretry=5 -O "$2" "$1"
  fi
}

need_tools() {  # git keeps the history of your memory files; curl is used by the Hermes installer
  local missing="" tool
  for tool in git curl; do command -v "$tool" >/dev/null 2>&1 || missing="$missing $tool"; done
  [ -z "$missing" ] && return 0
  say "rurbot needs:$missing"
  # shellcheck disable=SC2086
  install_packages $missing || die "please install$missing, then run this again. If you can't use sudo on this computer, ask whoever manages it to install$missing; rurbot itself needs no administrator rights"
}

install_packages() {  # install_packages NAME...: with the system's package manager, after asking
  local cmd=""
  if command -v apt-get >/dev/null 2>&1; then cmd="apt-get install -y -qq"
  elif command -v dnf >/dev/null 2>&1; then cmd="dnf install -y"
  elif command -v zypper >/dev/null 2>&1; then cmd="zypper --non-interactive install"
  elif command -v pacman >/dev/null 2>&1; then cmd="pacman -S --noconfirm --needed"
  elif command -v brew >/dev/null 2>&1; then brew install "$@"; return $?
  else return 1; fi
  command -v sudo >/dev/null 2>&1 || return 1
  [ -r /dev/tty ] || return 1
  printf '%s' "Install $* now with \"sudo $cmd $*\"? It asks for your password. [Y/n] " > /dev/tty
  local answer=""
  read -r answer < /dev/tty || true
  case "$answer" in [nN]*) return 1 ;; esac
  case "$cmd" in apt-get*) sudo apt-get update -qq || true ;; esac
  # shellcheck disable=SC2086
  sudo $cmd "$@"
}

install_uv() {
  local name="uv-$ARCH-$OS" sum=""
  case "$name" in
    uv-x86_64-unknown-linux-gnu) sum=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9 ;;
    uv-aarch64-unknown-linux-gnu) sum=8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef ;;
    uv-aarch64-apple-darwin) sum=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1 ;;
    *) die "no uv build for $name" ;;
  esac
  local tmp
  tmp="$(mktemp -d)"
  busy "installing uv $UV_VERSION (Python package manager)" \
    fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$name.tar.gz" "$tmp/uv.tgz" \
    || { rm -rf "$tmp"; die "couldn't download uv (check the internet connection)"; }
  local got
  if command -v sha256sum >/dev/null 2>&1; then got="$(sha256sum "$tmp/uv.tgz" | cut -d' ' -f1)"
  else got="$(shasum -a 256 "$tmp/uv.tgz" | cut -d' ' -f1)"; fi
  [ "$got" = "$sum" ] || { rm -rf "$tmp"; die "the uv download doesn't match its checksum; not installing it"; }
  tar -xzf "$tmp/uv.tgz" -C "$tmp"
  mkdir -p "$HOME/.local/bin"
  install -m 755 "$tmp/$name/uv" "$tmp/$name/uvx" "$HOME/.local/bin/"
  rm -rf "$tmp"
}

main "$@"
