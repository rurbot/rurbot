# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# rurbot bootstrap for Windows 11 (22H2 or newer, x64).
#   irm <url>/install.ps1 | iex
#   .\install.ps1 [-Source <git-url-or-path>] [-- rurbot install options...]
# Installs uv (pinned), the rurbot CLI, then runs `rurbot install`. Needs no administrator rights.
param(
  [string]$Source = $(if ($env:RURBOT_SOURCE) { $env:RURBOT_SOURCE } else { "" }),
  [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest
)
$ErrorActionPreference = "Stop"
# set by tools/set-repository.py when a release is made
$Repository = "rurbot/rurbot"
if (-not $Source -and $Repository) { $Source = "git+https://github.com/$Repository.git@stable" }
if ($env:RURBOT_WINDOWS_PREVIEW -ne "1") {
  throw "rurbot 0.1 supports Linux only; Windows is still being tested. Testers: set RURBOT_WINDOWS_PREVIEW=1"
}
if (-not $Source) { throw "this installer has no download address yet: run it with -Source <git URL or folder>" }
$UvVersion = "0.14.0"

$build = [int](Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion").CurrentBuildNumber
if ($build -lt 22621) { throw "rurbot needs Windows 11 22H2 (build 22621) or newer; this is build $build" }
if (-not [Environment]::Is64BitOperatingSystem) { throw "rurbot needs 64-bit Windows" }
foreach ($t in @("git")) { if (-not (Get-Command $t -ErrorAction SilentlyContinue)) { throw "please install $t first (winget install Git.Git)" } }

$localBin = Join-Path $env:USERPROFILE ".local\bin"
$env:Path = "$localBin;$env:Path"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  Write-Host "→ installing uv $UvVersion (Python package manager)"
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/$UvVersion/install.ps1 | iex" | Out-Null
}
Write-Host "→ installing the rurbot command"
uv tool install --quiet --force --python 3.12 $Source
$rurbot = (Get-Command rurbot -ErrorAction SilentlyContinue).Source
if (-not $rurbot) { $rurbot = Join-Path $localBin "rurbot.exe" }
$env:RURBOT_SOURCE = $Source   # remembered for `rurbot update`
& $rurbot install @Rest
exit $LASTEXITCODE
