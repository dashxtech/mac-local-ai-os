#!/bin/zsh
# Builds "Mac Local AI OS Helper.app" (Mac control) with the Xcode Command Line Tools.
# Usage: build.sh "/path/to/Mac Local AI OS Helper.app"
# The app is signed for this Mac only. macOS ties its permissions to the build, so
# a rebuild means giving Accessibility and Screen Recording again.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="$1"
[[ "$app" == *"/Mac Local AI OS Helper.app" ]] || { print -u2 "error: unexpected app path"; exit 1; }
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
new="$work/Mac Local AI OS Helper.app"
mkdir -p "$new/Contents/MacOS"
cp "$here/Info.plist" "$new/Contents/Info.plist"
swiftc -O -swift-version 5 -target "$(uname -m)-apple-macos14.0" -o "$new/Contents/MacOS/MacLocalAIOSHelper" "$here"/*.swift
codesign --force --sign - --identifier com.dashx.mac-local-ai-os.helper "$new"
mkdir -p "$(dirname "$app")"
rm -rf "$app"
mv "$new" "$app"
print "Built $app"
