#!/usr/bin/env bash
# The whole release on an Apple Silicon Mac: build, sign, make the DMG. Ends with dist/DeepDive-<version>.dmg and its sha256.
#
#   packaging/macos/release.sh
#
# With a Developer ID certificate in the login keychain the app is notarized and stapled too (needs a paid account and a
# one-time setup: packaging/macos/README.md, "Signing setup"). Without one it is signed ad-hoc, which is free: whoever
# downloads it chooses Open Anyway once, and gives the permissions again after an update (README.md).
set -euo pipefail
source "$(dirname "$0")/config.sh"

export DEEPDIVE_SIGN_IDENTITY="${DEEPDIVE_SIGN_IDENTITY:-$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application: .*\)"/\1/p' | head -1)}"
DEEPDIVE_SIGN_IDENTITY="${DEEPDIVE_SIGN_IDENTITY:--}"
NOTARIZE=0
[[ "$DEEPDIVE_SIGN_IDENTITY" == "Developer ID Application:"* ]] && NOTARIZE=1

DEEPDIVE_SKIP_SIGN=1 "$PACKAGING/build.sh"
"$PACKAGING/sign.sh" "$APP"
if [[ "$NOTARIZE" == 1 ]]; then "$PACKAGING/notarize.sh" "$APP"; fi
"$PACKAGING/make_dmg.sh" "$APP"
DMG="$DEEPDIVE_DIST/DeepDive-$VERSION.dmg"
if [[ "$NOTARIZE" == 1 ]]; then
  "$PACKAGING/notarize.sh" "$DMG"
  step "Gatekeeper's verdict (what a downloaded copy will get)"
  spctl --assess --type execute --verbose "$APP"
  spctl --assess --type open --context context:primary-signature --verbose "$DMG"
else
  step "Not notarized: a downloaded copy needs Open Anyway once (README.md)"
fi
(cd "$DEEPDIVE_DIST" && shasum -a 256 "$(basename "$DMG")") | tee "$DMG.sha256"
echo
echo "Release ready: $DMG"
