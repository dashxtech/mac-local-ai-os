#!/bin/zsh
# Builds the Mac Local AI OS disk image (.dmg, drag to Applications) for GitHub Releases.
#
#   ./packaging/macos/build-dmg.sh               signed + notarized + stapled
#   ./packaging/macos/build-dmg.sh --no-notarize signed only
#   ./packaging/macos/build-dmg.sh --unsigned    local test build, no certificate needed
#
# The signing identity is found in your keychain ("Developer ID Application: ...").
# Several of them? Pick one:  DEVELOPER_ID_APP="Developer ID Application: Name (TEAMID)"
# Notarization uses the keychain profile laios-notary (NOTARY_PROFILE to change),
# created once with:  xcrun notarytool store-credentials laios-notary
# Nothing secret is stored in this repository.
set -euo pipefail

SIGN=1; NOTARIZE=1
for a in "$@"; do
  case "$a" in
    --unsigned) SIGN=0; NOTARIZE=0 ;;
    --no-notarize) NOTARIZE=0 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) print -u2 "Unknown option: $a"; exit 2 ;;
  esac
done

bold() { print -P "%B$1%b"; }
ok() { print -P "%F{green}✓%f $1"; }
fail() { print -P "%F{red}✗ $1%f" >&2; exit 1; }

HERE="${0:A:h}"
ROOT="${HERE:h:h}"
cd "$ROOT"

[[ "$(uname -s)" == "Darwin" ]] || fail "Build the disk image on a Mac."
for t in swiftc iconutil sips hdiutil codesign; do
  command -v $t >/dev/null || fail "$t is missing (install the Command Line Tools: xcode-select --install)."
done

VERSION="${LAIOS_VERSION:-}"
[[ -z "$VERSION" && -f mission-control/VERSION ]] && VERSION="$(tr -d ' \n' < mission-control/VERSION)"
[[ -z "$VERSION" ]] && VERSION="$(git describe --tags --always 2>/dev/null || echo 0.0.0)"
VERSION="${VERSION#v}"
BUILD="$(git rev-list --count HEAD 2>/dev/null || echo 1)"
APP_NAME="Mac Local AI OS"
VOL_NAME="Mac Local AI OS $VERSION"
OUT="$ROOT/dist"
WORK="$(mktemp -d)"
trap 'hdiutil detach "$WORK/mnt" -quiet 2>/dev/null || true; rm -rf "$WORK"' EXIT
mkdir -p "$OUT"
bold "Building $APP_NAME $VERSION ($BUILD)"

# --- signing identity ----------------------------------------------------------
if (( SIGN )); then
  if [[ -n "${DEVELOPER_ID_APP:-}" ]]; then
    APP_ID="$DEVELOPER_ID_APP"
  else
    ids="$(security find-identity -v -p codesigning | grep '"Developer ID Application:' | sed -E 's/^ *[0-9]+\) [0-9A-F]+ "(.*)"$/\1/' || true)"
    n="$(print -r -- "$ids" | grep -c . || true)"
    [[ "$n" == "0" ]] && fail "No \"Developer ID Application\" certificate in your keychain. Create one in Xcode > Settings > Accounts > Manage Certificates."
    if [[ "$n" != "1" ]]; then
      print -u2 "Several Developer ID Application certificates; run again with one of them:"
      print -r -- "$ids" | sed 's/^/  DEVELOPER_ID_APP="/; s/$/"/' >&2
      exit 1
    fi
    APP_ID="$ids"
  fi
  ok "Signing as: $APP_ID"
fi

# --- the app -----------------------------------------------------------------------
bold "App"
APP="$WORK/$APP_NAME.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
sed -e "s/__VERSION__/$VERSION/g" -e "s/__BUILD__/$BUILD/g" "$HERE/launcher/Info.plist" > "$APP/Contents/Info.plist"
plutil -lint "$APP/Contents/Info.plist" >/dev/null
swiftc -O -target arm64-apple-macos14.0 -swift-version 5 -framework AppKit \
  -o "$APP/Contents/MacOS/MacLocalAIOS" "$HERE/launcher/main.swift"
ok "Built the app (Apple silicon)"

# icon from the DashX logo (or ICON_PNG=/path/to/1024x1024.png)
SRC_PNG="${ICON_PNG:-}"
if [[ -z "$SRC_PNG" ]]; then
  LOGO="$ROOT/mission-control/frontend/public/dashx-logo.svg"
  [[ -f "$LOGO" ]] || fail "Logo not found: $LOGO (or set ICON_PNG)."
  SRC_PNG="$WORK/icon.png"
  # transparent corners and the usual margin of Mac icons (824 of 1024 points)
  cat > "$WORK/icon.swift" <<'SWIFT'
import AppKit
let a = CommandLine.arguments
guard let logo = NSImage(contentsOfFile: a[1]),
      let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 1024, pixelsHigh: 1024, bitsPerSample: 8,
                                 samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                 colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { exit(1) }
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
logo.draw(in: NSRect(x: 100, y: 100, width: 824, height: 824))
NSGraphicsContext.current?.flushGraphics()
guard let png = rep.representation(using: .png, properties: [:]) else { exit(1) }
try png.write(to: URL(fileURLWithPath: a[2]))
SWIFT
  swiftc -o "$WORK/icon" "$WORK/icon.swift" && "$WORK/icon" "$LOGO" "$SRC_PNG" || true
  [[ -f "$SRC_PNG" ]] || fail "Could not render the logo; set ICON_PNG to a 1024x1024 PNG."
fi
ICONSET="$WORK/AppIcon.iconset"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$SRC_PNG" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$SRC_PNG" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"
ok "Icon (DashX logo)"

# first launch runs this: the same file as the README one-liner
git show HEAD:install.sh > "$APP/Contents/Resources/install.sh"
# ... and installs this source, so the app always brings the version it was tested with.
# The whole git history goes in: build from a clone of the PUBLIC repository.
[[ "$(git rev-parse --is-shallow-repository)" == "false" ]] || fail "This is a shallow clone; run: git fetch --unshallow"
[[ "$(git rev-parse --abbrev-ref HEAD)" == "main" ]] || fail "Switch to the main branch first."
git diff --quiet HEAD || print "  (uncommitted changes are not included)"
git bundle create "$APP/Contents/Resources/source.bundle" HEAD main 2>/dev/null
# the launcher compares this with an installed copy, to offer the update
git log -1 --format='%H %ct' HEAD > "$APP/Contents/Resources/commit"
git bundle verify "$APP/Contents/Resources/source.bundle" >/dev/null 2>&1 || fail "The source bundle is not complete."
ok "Source $(git rev-parse --short HEAD) ($(git rev-list --count HEAD) commits)"

if (( SIGN )); then
  codesign --force --options runtime --timestamp --sign "$APP_ID" "$APP"
  codesign --verify --strict --verbose=2 "$APP"
  ok "Signed the app"
else
  # ad-hoc seal (no certificate): without it a downloaded copy is reported as damaged
  codesign --force --sign - "$APP"
  codesign --verify --strict "$APP"
  ok "Sealed the app (ad hoc, test build only)"
fi

# --- disk image (app + Applications shortcut) ---------------------------------------------
bold "Disk image"
STAGE="$WORK/stage"; mkdir -p "$STAGE"
ditto "$APP" "$STAGE/$APP_NAME.app"
ln -s /Applications "$STAGE/Applications"
NAME="Mac-Local-AI-OS-$VERSION"
(( SIGN )) || NAME="$NAME-unsigned"
FINAL="$OUT/$NAME.dmg"
rm -f "$FINAL"
hdiutil create -volname "$VOL_NAME" -srcfolder "$STAGE" -fs APFS -format UDRW -ov "$WORK/rw.dmg" >/dev/null
# window layout: big icons, app on the left, Applications on the right
mkdir -p "$WORK/mnt"
hdiutil attach "$WORK/rw.dmg" -mountpoint "$WORK/mnt" -nobrowse -quiet
osascript <<OSA >/dev/null 2>&1 || print "  (window layout skipped: allow Terminal to control Finder to get it)"
with timeout of 60 seconds
tell application "Finder"
  set f to POSIX file "$WORK/mnt" as alias
  open f
  set w to container window of f
  set current view of w to icon view
  set toolbar visible of w to false
  set statusbar visible of w to false
  set bounds of w to {200, 200, 760, 520}
  set o to icon view options of w
  set arrangement of o to not arranged
  set icon size of o to 112
  set position of item "$APP_NAME.app" of f to {150, 150}
  set position of item "Applications" of f to {410, 150}
  close w
end tell
end timeout
OSA
cp "$APP/Contents/Resources/AppIcon.icns" "$WORK/mnt/.VolumeIcon.icns" && SetFile -a C "$WORK/mnt" 2>/dev/null || true
sync
hdiutil detach "$WORK/mnt" -quiet
hdiutil convert "$WORK/rw.dmg" -format ULFO -o "$FINAL" >/dev/null
ok "Built $FINAL"

if (( SIGN )); then
  codesign --force --timestamp --sign "$APP_ID" "$FINAL"
  codesign --verify --verbose=2 "$FINAL"
  ok "Signed the disk image"
fi

# --- notarize + staple --------------------------------------------------------------------
if (( NOTARIZE )); then
  bold "Notarizing (Apple usually answers in a few minutes)"
  PROFILE="${NOTARY_PROFILE:-laios-notary}"
  xcrun notarytool submit "$FINAL" --keychain-profile "$PROFILE" --wait | tee "$WORK/notary.txt"
  if ! grep -q "status: Accepted" "$WORK/notary.txt"; then
    id="$(awk '/^ *id:/{print $2; exit}' "$WORK/notary.txt")"
    [[ -n "$id" ]] && xcrun notarytool log "$id" --keychain-profile "$PROFILE" || true
    fail "Apple did not accept the disk image (log above)."
  fi
  xcrun stapler staple "$FINAL"
  xcrun stapler validate "$FINAL"
  spctl -a -vv -t open --context context:primary-signature "$FINAL"
  ok "Notarized and stapled"
fi

# same file under a fixed name, so one link always downloads the newest release:
# https://github.com/dashxtech/mac-local-ai-os/releases/latest/download/Mac-Local-AI-OS.dmg
if (( SIGN )); then
  cp -f "$FINAL" "$OUT/Mac-Local-AI-OS.dmg"
  ok "Also saved as dist/Mac-Local-AI-OS.dmg (attach both to the release)"
fi

print ""
bold "Done: $FINAL"
print "Size: $(du -h "$FINAL" | cut -f1) (no AI models inside: each user picks one in the setup window)"
print "SHA-256 (paste into the release notes):"
shasum -a 256 "$FINAL"
