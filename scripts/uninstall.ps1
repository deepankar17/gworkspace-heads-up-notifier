<#
.SYNOPSIS
  Remove a source-folder install (scripts\install.ps1) for this user: shortcuts and registry entries.
  -Purge also deletes %LOCALAPPDATA%\gchat-notifier (sign-in token, OAuth client file, settings, log).
  The packaged app is removed from Settings → Apps → Installed apps instead.
#>
param([switch]$Purge)

$ErrorActionPreference = 'Stop'
$py = Join-Path (Split-Path -Parent $PSScriptRoot) '.venv\Scripts\python.exe'

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -match '-m gchat_notifier(\s|$)' -and $_.CommandLine -notmatch '--open|--uninstall' } |
    ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }

$uninstallArgs = @('-m', 'gchat_notifier', '--uninstall', '--quiet')
if ($Purge) { $uninstallArgs += '--purge' }
& $py @uninstallArgs
if ($LASTEXITCODE) { throw 'uninstall failed' }
Write-Host "Removed. The project folder and its .venv are left in place."
