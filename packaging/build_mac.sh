#!/bin/bash
# Build the macOS app: dist/<display name>.app, zipped and in a disk image (.dmg).
#
#   1. the app bundle (PyInstaller, windowed, one folder)
#   2. Info.plist: menu bar app (no Dock icon), the gchat-notifier: link, version
#   3. ad-hoc signature (Apple silicon runs only signed code; not notarized)
#   4. dist/GWorkspaceHeadsUpNotifier-macos-<arch>.zip and .dmg (no version in the name, so the
#      README can link to releases/latest/download/…, as for the Windows setup)
#
# Needs the project's .venv with PyInstaller:  .venv/bin/python -m pip install -e . pyinstaller
# (or PYTHON=/path/to/python). Runs on macOS only; CI: .github/workflows/macos.yml
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
py="${PYTHON:-$root/.venv/bin/python}"
build="$root/build/mac"
dist="$root/dist"
export PYTHONPATH="$root"  # package this checkout's code, even if the venv has another copy

module="$("$py" -c 'import gchat_notifier; print(gchat_notifier.__file__)')"
case "$module" in "$root"/*) ;; *) echo "gchat_notifier resolves to $module, not this checkout" >&2; exit 1 ;; esac
read -r name bundle_id version < <("$py" -c 'from gchat_notifier import __version__, config; print(config.FILE_NAME, config.AUMID, __version__)')
display="$("$py" -c 'from gchat_notifier.config import DISPLAY_NAME; print(DISPLAY_NAME)')"
arch="$(uname -m)"
app="$dist/$display.app"

rm -rf "$build/app" "$app"
mkdir -p "$build" "$dist"

echo "1/4 App"
"$py" -c 'import sys; from gchat_notifier.icons import app_icon; app_icon(1024).save(sys.argv[1])' "$build/app.icns"
"$py" -m PyInstaller --noconfirm --log-level WARN --windowed --name "$name" --icon "$build/app.icns" \
    --osx-bundle-identifier "$bundle_id" \
    --distpath "$build/app" --workpath "$build/work" --specpath "$build" \
    --collect-submodules gchat_notifier --hidden-import pystray._darwin --hidden-import PIL.ImageTk \
    "$root/packaging/app_main.py"
mv "$build/app/$name.app" "$app"  # the name people see in Finder and Launchpad

echo "2/4 Info.plist"
"$py" - "$app/Contents/Info.plist" "$display" "$version" "$bundle_id" <<'PY'
import plistlib, sys
path, display, version, bundle_id = sys.argv[1:]
with open(path, "rb") as f:
    info = plistlib.load(f)
info.update({
    "CFBundleDisplayName": display,
    "CFBundleName": display,
    "CFBundleShortVersionString": version,
    "CFBundleVersion": version,
    "LSUIElement": True,  # menu bar app: no Dock icon (Settings shows one while it is open)
    "LSMinimumSystemVersion": "11.0",
    "NSHighResolutionCapable": True,
    "CFBundleURLTypes": [{"CFBundleURLName": bundle_id, "CFBundleURLSchemes": ["gchat-notifier"]}],
})
with open(path, "wb") as f:
    plistlib.dump(info, f)
PY

echo "3/4 Signature (ad hoc)"
codesign --force --deep --sign - "$app"
codesign --verify --deep --strict "$app"

echo "4/4 Zip and disk image"
base="$dist/$name-macos-$arch"
rm -f "$base.zip" "$base.dmg"
ditto -c -k --keepParent "$app" "$base.zip"
stage="$build/dmg"
rm -rf "$stage" && mkdir -p "$stage"
cp -R "$app" "$stage/"
ln -s /Applications "$stage/Applications"  # drag the app onto it
for attempt in 1 2 3; do  # hdiutil sometimes finds the disk "busy" for a moment
    if hdiutil create -quiet -volname "$display" -srcfolder "$stage" -ov -format UDZO "$base.dmg"; then break; fi
    [ "$attempt" = 3 ] && exit 1
    sleep 5
done

echo "Built $app"
ls -lh "$base.zip" "$base.dmg"
