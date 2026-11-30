<#
.SYNOPSIS
  Build dist\GWorkspaceHeadsUpNotifierSetup.exe: one file that installs GWorkspaceHeadsUpNotifier per user.

.DESCRIPTION
  1. GWorkspaceHeadsUpNotifier.exe and its files (PyInstaller, one folder, no console window)
  2. that folder zipped as the payload
  3. GWorkspaceHeadsUpNotifierSetup.exe (PyInstaller, one file) carrying the payload
  Needs the project's .venv with PyInstaller:  .venv\Scripts\python.exe -m pip install pyinstaller
#>
$ErrorActionPreference = 'Stop'
$root  = Split-Path -Parent $PSScriptRoot
$py    = Join-Path $root '.venv\Scripts\python.exe'
$build = Join-Path $root 'build'
$dist  = Join-Path $root 'dist'
$icon  = Join-Path $build 'app.ico'
# Package this checkout's code, even if the venv has another copy installed (pip install -e elsewhere),
# and stop if that still is not the copy Python finds.
$oldPythonPath = $env:PYTHONPATH
$env:PYTHONPATH = $root
try {
$module = & $py -c "import gchat_notifier; print(gchat_notifier.__file__)"
if (-not "$module".StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) {
    throw "gchat_notifier resolves to $module, not this checkout ($root)"
}
$name  = & $py -c "from gchat_notifier.config import FILE_NAME; print(FILE_NAME)"  # exe / folder name, no spaces
if ($LASTEXITCODE -or -not $name) { throw 'could not read the app name from gchat_notifier.config' }

# Keep build\work-* between builds (PyInstaller reuses its analysis); only the outputs go.
foreach ($old in 'app', 'payload.zip') { $p = Join-Path $build $old; if (Test-Path $p) { Remove-Item $p -Recurse -Force } }
New-Item -ItemType Directory -Force $build, $dist | Out-Null

Write-Host '1/3 App'
& $py -c "import sys, pathlib; from gchat_notifier.icons import save_app_ico; save_app_ico(pathlib.Path(sys.argv[1]))" $icon
if ($LASTEXITCODE) { throw 'icon failed' }
& $py -m PyInstaller --noconfirm --log-level WARN --windowed --name $name --icon $icon `
    --distpath (Join-Path $build 'app') --workpath (Join-Path $build 'work-app') --specpath $build `
    --collect-submodules gchat_notifier --collect-submodules winrt `
    --hidden-import pystray._win32 --hidden-import PIL.ImageTk `
    (Join-Path $PSScriptRoot 'app_main.py')
if ($LASTEXITCODE) { throw 'PyInstaller (app) failed' }

Write-Host '2/3 Payload'
$payload = Join-Path $build 'payload.zip'
Add-Type -AssemblyName System.IO.Compression.FileSystem  # far faster than Compress-Archive
# Stored, not compressed: PyInstaller compresses the setup file as a whole anyway.
[IO.Compression.ZipFile]::CreateFromDirectory((Join-Path $build "app\$name"), $payload,
    [IO.Compression.CompressionLevel]::NoCompression, $false)

Write-Host '3/3 Setup'
& $py -m PyInstaller --noconfirm --log-level WARN --onefile --windowed --name "${name}Setup" --icon $icon `
    --add-data "$payload;." --distpath $dist --workpath (Join-Path $build 'work-setup') --specpath $build `
    (Join-Path $PSScriptRoot 'setup_main.py')
if ($LASTEXITCODE) { throw 'PyInstaller (setup) failed' }

$setup = Get-Item (Join-Path $dist "${name}Setup.exe")
Write-Host ("Built {0} ({1:N1} MB)" -f $setup.FullName, ($setup.Length / 1MB))
} finally {
    $env:PYTHONPATH = $oldPythonPath
}
