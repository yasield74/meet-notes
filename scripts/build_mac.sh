#!/bin/sh
# Builds dist/MeetNotes.app and dist/MeetNotes-<version>.dmg on a Mac.
#
#     sh scripts/build_mac.sh            # app + dmg
#     sh scripts/build_mac.sh --no-dmg   # just the app
#
# What it does:
#   1. builds the ScreenCaptureKit audio helper (scripts/build_mac_helper.sh)
#   2. copies uv's standalone Python 3.12 into MeetNotes.app/Contents/Resources/python
#   3. installs the locked dependencies (uv.lock) and MeetNotes into it
#   4. adds the launcher, Info.plist (microphone/audio permission texts) and icon
#   5. signs everything ad hoc (free; fine for your own Macs) and makes a .dmg
#
# Needs: Xcode Command Line Tools (xcode-select --install) and uv (brew install uv, or pipx install uv).
# Ad-hoc signatures change with every build, so after installing a new build macOS asks for the
# Microphone and Screen Recording permissions again.
set -eu
cd "$(dirname "$0")/.."
root=$(pwd)
make_dmg=1
[ "${1:-}" = "--no-dmg" ] && make_dmg=0

step() { printf '\n==> %s\n' "$1"; }
[ "$(uname)" = "Darwin" ] || { echo "Run this on a Mac." >&2; exit 1; }
command -v uv >/dev/null || { echo "uv not found: brew install uv" >&2; exit 1; }
command -v clang >/dev/null || { echo "clang not found: xcode-select --install" >&2; exit 1; }

version=$(sed -n 's/^version *= *"\(.*\)"/\1/p' pyproject.toml | head -1)
build="$root/build/macos"
app="$root/dist/MeetNotes.app"
res="$app/Contents/Resources"
py="$res/python/bin/python3"
echo "Building MeetNotes $version"

step "Audio helper"
sh scripts/build_mac_helper.sh

step "Copying Python 3.12"
rm -rf "$app" "$build"
mkdir -p "$app/Contents/MacOS" "$res" "$build"
uv python install 3.12
found=$(uv python find --managed-python --no-project 3.12)
base=$("$found" -c 'import sys; print(sys.base_prefix)')
cp -R "$base" "$res/python"
[ -f "$res/python/lib/libpython3.12.dylib" ] || { echo "This Python has no libpython3.12.dylib" >&2; exit 1; }
rm -f "$res/python/lib/python3.12/EXTERNALLY-MANAGED"

step "Installing dependencies (uv.lock)"
uv export --frozen --no-dev --no-emit-project --no-hashes --format requirements-txt -o "$build/requirements.txt" >/dev/null
uv pip install --python "$py" --break-system-packages --link-mode copy --compile-bytecode -r "$build/requirements.txt"
uv pip install --python "$py" --break-system-packages --link-mode copy --compile-bytecode \
    --no-deps --reinstall-package meetnotes "$root"
[ -x "$res/python/lib/python3.12/site-packages/meetnotes/bin/mac_audiotap" ] \
    || { echo "The audio helper didn't make it into the app" >&2; exit 1; }

step "Trimming files only needed to compile code"
rm -rf "$res/python/include" "$res/python/lib/python3.12/site-packages/torch/include"
find "$res/python" -name "*.a" -delete

step "Launcher, Info.plist and icon"
clang -O2 -mmacosx-version-min=13.0 -o "$app/Contents/MacOS/MeetNotes" packaging/macos/launcher.c
sed "s/@VERSION@/$version/g" packaging/macos/Info.plist > "$app/Contents/Info.plist"
printf 'APPL????' > "$app/Contents/PkgInfo"
"$py" scripts/make_icons.py "$build/icons"
iconutil -c icns "$build/icons/MeetNotes.iconset" -o "$res/MeetNotes.icns"

step "Checking the bundled Python"
PYTHONNOUSERSITE=1 "$py" -I -c "
import torch, pyannote.audio, PySide6, meetnotes.ui.app, meetnotes.ui.main_window
try:
    import mlx_whisper; engine = 'mlx-whisper'
except ImportError:
    import faster_whisper; engine = 'faster-whisper'
print('torch', torch.__version__, '| MPS', torch.backends.mps.is_available(), '|', engine)
"

step "Signing (ad hoc)"
# every library and program inside, then the app itself
find "$res/python" -type f \( -name "*.so" -o -name "*.dylib" -o -perm -u+x \) -print0 \
    | xargs -0 -n 200 sh -c 'for f; do file -b "$f" | grep -q Mach-O && echo "$f"; done' sh \
    | while IFS= read -r f; do codesign --force --sign - "$f" 2>/dev/null || echo "  could not sign $f"; done
codesign --force --sign - "$app"
codesign --verify --strict "$app" && echo "Signature OK"
du -sh "$app"

if [ "$make_dmg" = 1 ]; then
    step "Disk image"
    stage="$build/dmg"
    mkdir -p "$stage"
    cp -R "$app" "$stage/"
    ln -s /Applications "$stage/Applications"
    rm -f "$root/dist/MeetNotes-$version.dmg"
    hdiutil create -volname MeetNotes -srcfolder "$stage" -format UDZO -ov "$root/dist/MeetNotes-$version.dmg" >/dev/null
    rm -rf "$stage"
    echo "Done: dist/MeetNotes-$version.dmg"
fi
echo "App: $app  (drag it to Applications, or: open \"$app\")"
