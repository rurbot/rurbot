# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# rurbot bootstrap for Windows 11 (22H2 or newer, x64). Paste into PowerShell or Terminal, not as administrator:
#   irm https://raw.githubusercontent.com/rurbot/rurbot/stable/install/install.ps1 | iex
#   powershell -ExecutionPolicy Bypass -File install.ps1 [-Source <git URL or folder>] [rurbot install options...]
# Installs git (portable, only when it is missing) and uv, both pinned and checksum-verified, then the rurbot command,
# then runs `rurbot install`. Needs no administrator rights.
#
# Everything runs inside Install-Rurbot, called on the last line, so a download that stops halfway runs nothing.
# Only ASCII here: Windows PowerShell reads a script file in the system's old code page.
[CmdletBinding(PositionalBinding = $false)]
param(
  [string]$Source = $env:RURBOT_SOURCE,
  [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest
)

function Install-Rurbot([string]$Source, [string[]]$Rest) {
  $ErrorActionPreference = "Stop"
  $ProgressPreference = "SilentlyContinue"   # the progress bar makes Windows PowerShell's downloads many times slower
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

  $UvVersion = "0.14.0"
  $UvSum = "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"
  # the same Git, in the same place, that Hermes brings for itself (scripts/install.ps1 of the pinned Hermes)
  $GitFolder = "git-2.56.1+1-win32-x64"
  $GitUrl = "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.1/PortableGit-2.56.1-64-bit.7z.exe"
  $GitSum = "9dd04a608ceb5f6ab32a73709e0ecb159d211da71b697c45ff81f6dd0c6b49c7"

  # set by tools/set-repository.py when a release is made; the stable branch only gets tested releases
$Repository = "rurbot/rurbot"
  if (-not $Source -and $Repository) { $Source = "git+https://github.com/$Repository.git@stable" }
  if (-not $Source) { throw "this installer has no download address yet: run it with -Source <git URL or folder>" }

  $build = [Environment]::OSVersion.Version.Build
  if ($build -lt 22621) { throw "rurbot needs Windows 11 22H2 (build 22621) or newer; this is build $build" }
  $arch = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment").PROCESSOR_ARCHITECTURE
  if ($arch -ne "AMD64") { throw "this processor ($arch) is not supported: rurbot needs 64-bit Windows on an Intel or AMD processor" }
  $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
  if ($me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "please open PowerShell or Terminal normally, not as administrator, and run this again"
  }

  $rurbotHome = if ($env:RURBOT_HOME) { $env:RURBOT_HOME } else { Join-Path $env:USERPROFILE ".rurbot" }
  # The same figures as `rurbot install` (MIN_DISK_GB, MIN_DISK_REPAIR_GB)
  $need = if (Test-Path (Join-Path $rurbotHome "rurbot.toml")) { 2 } else { 8 }
  $free = ([IO.DriveInfo][IO.Path]::GetPathRoot($rurbotHome)).AvailableFreeSpace / 1GB
  if ($free -lt $need) {
    throw ("only {0:N1} GB free; rurbot needs {1} GB. Free up {2:N1} GB, then run the same command again" -f $free, $need, ($need - $free))
  }

  $temp = Join-Path ([IO.Path]::GetTempPath()) "rurbot-setup-$PID"
  New-Item -ItemType Directory -Force $temp | Out-Null
  try {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
      $tools = Join-Path $rurbotHome "hermes\tools"
      $git = Join-Path $tools $GitFolder
      if (-not (Test-Path "$git\cmd\git.exe")) {
        Show-Busy "installing Git (keeps the history of your memory files; about 60 MB)" {
          Get-Verified $GitUrl $GitSum "$temp\git.7z.exe"
          New-Item -ItemType Directory -Force $tools | Out-Null
          $new = Join-Path $tools ".staging-git-rurbot-$PID"
          $p = Start-Process "$temp\git.7z.exe" -ArgumentList "-o`"$new`"", "-y" -PassThru -Wait
          if ($p.ExitCode -or -not (Test-Path "$new\cmd\git.exe")) { throw "couldn't unpack Git (code $($p.ExitCode)); an antivirus program may have stopped it" }
          for ($i = 1; ; $i++) {   # the antivirus may still be reading the new files
            try { [IO.Directory]::Move($new, $git); break } catch { if ($i -ge 8) { throw }; Start-Sleep -Seconds $i }
          }
        }
      }
      $env:Path = "$git\cmd;$env:Path"
    }

    $localBin = Join-Path $env:USERPROFILE ".local\bin"
    $env:Path = "$localBin;$env:Path"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
      Show-Busy "installing uv $UvVersion (Python package manager)" {
        Get-Verified "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" $UvSum "$temp\uv.zip"
      }
      Expand-Archive "$temp\uv.zip" "$temp\uv" -Force
      New-Item -ItemType Directory -Force $localBin | Out-Null
      Get-ChildItem "$temp\uv" -Recurse -Include uv.exe, uvx.exe | Copy-Item -Destination $localBin -Force
    }
  } finally {
    Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
  }

  # A rurbot that is already here runs in the background. Windows lets its files be moved, but not replaced.
  $letters = [Console]::OutputEncoding   # uv writes UTF-8; Windows PowerShell expects the old code page
  try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }
  $tools = uv tool dir
  try { [Console]::OutputEncoding = $letters } catch { }
  $aside = Join-Path (Split-Path $tools) ("rurbot-old-program\" + [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssfff"))
  $moved = @()
  foreach ($old in (Join-Path $tools "rurbot"), (Join-Path $localBin "rurbot.exe")) {
    if (Test-Path $old) {
      New-Item -ItemType Directory -Force $aside | Out-Null
      Move-Item -LiteralPath $old -Destination $aside
      $moved += $old
    }
  }
  Show-Busy "installing the rurbot command" {
    uv tool install --quiet --force --python 3.12 $Source
  }
  if ($LASTEXITCODE) {
    foreach ($old in $moved) {   # the one from before goes on working
      Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue
      Move-Item -LiteralPath (Join-Path $aside (Split-Path $old -Leaf)) -Destination $old
    }
    throw "the rurbot command could not be installed (see above)"
  }
  $rurbot = Join-Path $localBin "rurbot.exe"
  if (-not (Test-Path $rurbot)) { $rurbot = (Get-Command rurbot).Source }
  $ErrorActionPreference = "Continue"   # Windows PowerShell takes a program's ordinary messages for errors
  uv tool update-shell 2>&1 | Out-Null   # new terminals find `rurbot`

  $env:RURBOT_SOURCE = $Source   # remembered for `rurbot update`
  & $rurbot install @Rest
}

# Says what it does, with a clock: without one, a slow download looks stuck
function Show-Busy([string]$Text, [scriptblock]$Work) {
  if ([Console]::IsOutputRedirected) { Write-Host "-> $Text"; & $Work; return }
  $clock = [PowerShell]::Create().AddScript({
    param($text)
    $since = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
      [Console]::Write("`r-> {0}  {1}:{2:00}", $text, [Math]::Floor($since.Elapsed.TotalMinutes), $since.Elapsed.Seconds)
      Start-Sleep -Seconds 1
    }
  }).AddArgument($Text)
  $null = $clock.BeginInvoke()
  try { & $Work } finally { $clock.Stop(); $clock.Dispose(); [Console]::WriteLine() }
}

function Get-Verified([string]$Url, [string]$Sum, [string]$File) {
  for ($i = 1; ; $i++) {
    try { Invoke-WebRequest $Url -OutFile $File -UseBasicParsing; break } catch {
      if ($i -ge 4) { throw "couldn't download $Url (check the internet connection): $($_.Exception.Message)" }
      Start-Sleep -Seconds 5
    }
  }
  if ((Get-FileHash $File -Algorithm SHA256).Hash -ne $Sum) { throw "a download doesn't match its checksum; not installing it: $Url" }
}

$failed = $false
try { Install-Rurbot $Source $Rest } catch { $failed = $true; Write-Host "x $($_.Exception.Message)" -ForegroundColor Red }
# `exit` would close the window of someone who pasted the command, so only a script file ends with a code
if ($PSCommandPath) { if ($failed) { exit 1 } else { exit $LASTEXITCODE } }
