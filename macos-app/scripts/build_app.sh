#!/bin/bash
# Builds VoxOS.app (release) and zips it, plus a .dmg, into macos-app/dist/.
#
#   macos-app/scripts/build_app.sh                 ad-hoc signed (runs on this Mac; Gatekeeper warns elsewhere)
#   VERSION=1.2.0 macos-app/scripts/build_app.sh   set the version (default: latest git tag without the v, else 0.1.0)
#
# Signing and notarization (optional; needs the owner's Apple Developer ID):
#   DEVELOPER_ID="Developer ID Application: Your Name (TEAMID)"   sign with that identity instead of ad hoc
#   NOTARY_PROFILE=voxos-notary                                    notarize with a stored notarytool profile
#     (create it once: xcrun notarytool store-credentials voxos-notary --apple-id you@example.com --team-id TEAMID)
#   or NOTARY_APPLE_ID + NOTARY_TEAM_ID + NOTARY_PASSWORD (app-specific password), as CI does
#
# Other knobs: BUNDLE_ID (default com.voxos.menubar), ARCHS (default arm64: the backend is MLX, Apple silicon only;
# "arm64 x86_64" builds a universal binary), NO_DMG=1 skips the disk image, SKIP_TESTS=1 skips swift test.
#
# This script only builds and packages. It never opens or runs the app.
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"

BUNDLE_ID="${BUNDLE_ID:-com.voxos.menubar}"
ARCHS="${ARCHS:-arm64}"
if [[ -z "${VERSION:-}" ]]; then
  VERSION="$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//' || true)"
  VERSION="${VERSION:-0.1.0}"
fi
BUILD="${BUILD_NUMBER:-$(git rev-list --count HEAD 2>/dev/null || echo 1)}"
DIST="$HERE/dist"
APP="$DIST/VoxOS.app"
NAME="VoxOS-$VERSION"

echo "==> VoxOS $VERSION ($BUILD), $ARCHS, bundle id $BUNDLE_ID"

if [[ -z "${SKIP_TESTS:-}" ]]; then
  echo "==> swift test"
  swift test
fi

ARCH_FLAGS=()
for a in $ARCHS; do ARCH_FLAGS+=(--arch "$a"); done
echo "==> swift build -c release ${ARCH_FLAGS[*]}"
swift build -c release --product VoxOS "${ARCH_FLAGS[@]}"
BIN_DIR="$(swift build -c release --product VoxOS "${ARCH_FLAGS[@]}" --show-bin-path)"

echo "==> assembling $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN_DIR/VoxOS" "$APP/Contents/MacOS/VoxOS"
sed -e "s/__BUNDLE_ID__/$BUNDLE_ID/" -e "s/__VERSION__/$VERSION/" -e "s/__BUILD__/$BUILD/" \
  Resources/Info.plist > "$APP/Contents/Info.plist"
if [[ -f Resources/AppIcon.icns ]]; then
  cp Resources/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
  plutil -insert CFBundleIconFile -string AppIcon "$APP/Contents/Info.plist"
fi
printf 'APPL????' > "$APP/Contents/PkgInfo"
plutil -lint "$APP/Contents/Info.plist" >/dev/null

echo "==> signing"
if [[ -n "${DEVELOPER_ID:-}" ]]; then
  codesign --force --timestamp --options runtime --entitlements Resources/VoxOS.entitlements \
    --sign "$DEVELOPER_ID" "$APP"
else
  # Ad hoc: fine on this Mac. Note that macOS ties privacy grants to the signature, and an ad-hoc signature changes
  # with every build, so permissions may need granting again after a rebuild.
  codesign --force --options runtime --entitlements Resources/VoxOS.entitlements --sign - "$APP"
fi
codesign --verify --strict --verbose=2 "$APP"

notarize() {   # $1: file to submit (.zip or .dmg)
  if [[ -n "${NOTARY_PROFILE:-}" ]]; then
    xcrun notarytool submit "$1" --keychain-profile "$NOTARY_PROFILE" --wait
  else
    xcrun notarytool submit "$1" --apple-id "$NOTARY_APPLE_ID" --team-id "$NOTARY_TEAM_ID" \
      --password "$NOTARY_PASSWORD" --wait
  fi
}
WANT_NOTARY=""
if [[ -n "${DEVELOPER_ID:-}" && ( -n "${NOTARY_PROFILE:-}" || -n "${NOTARY_APPLE_ID:-}" ) ]]; then
  WANT_NOTARY=1
fi

ZIP="$DIST/$NAME.zip"
rm -f "$ZIP"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"
if [[ -n "$WANT_NOTARY" ]]; then
  echo "==> notarizing the app"
  notarize "$ZIP"
  xcrun stapler staple "$APP"
  rm -f "$ZIP"
  ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"     # re-zip with the ticket stapled
fi
echo "==> $ZIP"

if [[ -z "${NO_DMG:-}" ]]; then
  DMG="$DIST/$NAME.dmg"
  STAGE="$(mktemp -d "${TMPDIR:-/tmp}/voxos-dmg.XXXXXX")"
  trap 'rm -rf "$STAGE"' EXIT
  cp -R "$APP" "$STAGE/"
  ln -s /Applications "$STAGE/Applications"
  rm -f "$DMG"
  hdiutil create -quiet -volname "VoxOS $VERSION" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
  if [[ -n "${DEVELOPER_ID:-}" ]]; then
    codesign --force --timestamp --sign "$DEVELOPER_ID" "$DMG"
    if [[ -n "$WANT_NOTARY" ]]; then
      echo "==> notarizing the disk image"
      notarize "$DMG"
      xcrun stapler staple "$DMG"
    fi
  fi
  echo "==> $DMG"
fi

rm -f "$DIST/$NAME.sha256"
(cd "$DIST" && shasum -a 256 "$NAME".zip $( [[ -z "${NO_DMG:-}" ]] && echo "$NAME.dmg" ) > "$NAME.sha256")
echo "==> $DIST/$NAME.sha256"
echo "done"
