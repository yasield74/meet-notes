#!/bin/sh
# Builds the ScreenCaptureKit helper that records system audio on macOS and puts it where
# MeetNotes looks for it (src/meetnotes/bin/mac_audiotap).
# Needs Xcode or the Command Line Tools:  xcode-select --install
set -eu
cd "$(dirname "$0")/.."
root=$(pwd)

if [ "$(uname)" != "Darwin" ]; then
  echo "This helper is only needed (and can only be built) on macOS." >&2
  exit 1
fi
if ! command -v swift >/dev/null 2>&1; then
  echo "Swift not found. Install the Command Line Tools first:  xcode-select --install" >&2
  exit 1
fi

cd native/mac_audiotap
swift build -c release
mkdir -p "$root/src/meetnotes/bin"
cp "$(swift build -c release --show-bin-path)/mac_audiotap" "$root/src/meetnotes/bin/mac_audiotap"
codesign --force --sign - "$root/src/meetnotes/bin/mac_audiotap"  # ad-hoc signature (required on Apple Silicon)

echo "Built src/meetnotes/bin/mac_audiotap"
"$root/src/meetnotes/bin/mac_audiotap" check
