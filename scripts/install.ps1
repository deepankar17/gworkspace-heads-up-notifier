<#
.SYNOPSIS
  Install GWorkspaceHeadsUpNotifier from this source folder for the current Windows user (developers).
  Everyone else: run GWorkspaceHeadsUpNotifierSetup.exe (see packaging\build.ps1). No admin rights needed.

.DESCRIPTION
  - creates .venv and installs the package
  - runs `python -m gchat_notifier --setup`: finds the Chrome "Google Chat" app, registers the
    alert sender name/icon and the gchat-notifier: link handler (HKCU only), adds Start menu and
    Startup shortcuts (skip Startup with -NoStartup)
#>
param([switch]$NoStartup)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root '.venv'
$py   = Join-Path $venv 'Scripts\python.exe'

Write-Host "1/2 Python environment"
if (-not (Test-Path $py)) {
    if (Get-Command py -ErrorAction SilentlyContinue) { & py -3.12 -m venv $venv }
    if (-not (Test-Path $py)) { & python -m venv $venv }  # no py launcher, or no 3.12 under it
    if (-not (Test-Path $py)) { throw 'Could not create .venv: install Python 3.11+ first' }
}
& $py -m pip install --quiet --disable-pip-version-check -e $root
if ($LASTEXITCODE) { throw 'pip install failed' }

Write-Host "2/2 Register for this user"
$setupArgs = @('-m', 'gchat_notifier', '--setup')
if ($NoStartup) { $setupArgs += '--no-startup' }
& $py @setupArgs
if ($LASTEXITCODE) { throw 'setup failed (see %LOCALAPPDATA%\gchat-notifier\gchat-notifier-cli.log)' }

Write-Host ""
Write-Host "Installed. Start 'GWorkspaceHeadsUpNotifier' from the Start menu; its Settings window links your"
Write-Host "Google Cloud client file and signs you in."
