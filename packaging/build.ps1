<#
.SYNOPSIS
  Build dist\GWorkspaceHeadsUpNotifierSetup.exe: one file that installs GWorkspaceHeadsUpNotifier per user.

.DESCRIPTION
  1. GWorkspaceHeadsUpNotifier.exe and its files (PyInstaller, one folder, no console window)
  2. that folder zipped as the payload
  3. GWorkspaceHeadsUpNotifierSetup.exe (PyInstaller, one file) carrying the payload
  Needs the project's .venv with PyInstaller:  .venv\Scripts\python.exe -m pip install pyinstaller

  Code signing (so Smart App Control and SmartScreen let it run): pass the code-signing
  certificate's thumbprint. The certificate must be in your certificate store
  (Cert:\CurrentUser\My) with its key; Certum's SimplySign Desktop puts it there while you are
  connected. Every unsigned .exe, .dll and .pyd of the app is signed before it is zipped (Smart App
  Control checks each file it loads, not only the one you start), then the setup.
  Without a thumbprint the build is unsigned and says so.

.PARAMETER SignThumbprint
  Thumbprint of the code-signing certificate to sign with.
#>
param([string]$SignThumbprint)
$ErrorActionPreference = 'Stop'
$timestampServer = 'http://time.certum.pl'  # the signature stays valid after the certificate expires

function Get-SigningCertificate([string]$thumbprint) {
    if (-not $thumbprint) { return $null }
    $thumbprint = ($thumbprint -replace '[^0-9A-Fa-f]', '').ToUpperInvariant()  # pasted with spaces is fine
    $cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert | Where-Object Thumbprint -eq $thumbprint
    if (-not $cert) { throw "No code-signing certificate $thumbprint in Cert:\CurrentUser\My (is SimplySign Desktop connected?)" }
    if (-not $cert.HasPrivateKey) { throw "Certificate $thumbprint has no private key here" }
    return $cert
}

function Add-ReleaseSignature($cert, [string[]]$paths) {
    foreach ($path in $paths) {
        $result = Set-AuthenticodeSignature -FilePath $path -Certificate $cert -HashAlgorithm SHA256 `
            -TimestampServer $timestampServer  # the signature as read back from the file
        if ($result.Status -ne 'Valid') { throw "Signing $path failed: $($result.Status) $($result.StatusMessage)" }
    }
    Write-Host "  signed $($paths.Count) file(s)"
}

$signer = Get-SigningCertificate $SignThumbprint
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
if ($signer) {
    # Ours and the packages' own (Pillow, winrt...); Python's and Microsoft's are signed already.
    $binaries = Get-ChildItem (Join-Path $build "app\$name") -Recurse -File -Include *.exe, *.dll, *.pyd
    $unsigned = @($binaries | Where-Object { (Get-AuthenticodeSignature $_.FullName).Status -eq 'NotSigned' } |
        ForEach-Object FullName)
    Add-ReleaseSignature $signer $unsigned
    # Any file Smart App Control would still refuse (a broken or untrusted signature) stops the release.
    $bad = @($binaries | Where-Object { (Get-AuthenticodeSignature $_.FullName).Status -ne 'Valid' } |
        ForEach-Object Name)
    if ($bad) { throw "Not validly signed: $($bad -join ', ')" }
}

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

$setupPath = Join-Path $dist "${name}Setup.exe"
if ($signer) {
    Add-ReleaseSignature $signer @($setupPath)
    Write-Host "Signed by $($signer.Subject)"
} else {
    Write-Warning 'Not signed: Smart App Control will block it. Pass -SignThumbprint <thumbprint>.'
}
$setup = Get-Item $setupPath
Write-Host ("Built {0} ({1:N1} MB)" -f $setup.FullName, ($setup.Length / 1MB))
} finally {
    $env:PYTHONPATH = $oldPythonPath
}
