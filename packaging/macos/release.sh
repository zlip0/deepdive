#!/usr/bin/env bash
# The whole release on an Apple Silicon Mac: build, sign, make the DMG. Ends with dist/DeepDive-<version>.dmg and its sha256.
#
#   packaging/macos/release.sh                                       # Developer ID: signed, notarized and stapled
#   DEEPDIVE_SIGN_IDENTITY="My Certificate" packaging/macos/release.sh  # any other certificate: free, not notarized
#
# Not notarized: whoever downloads it has to choose Open Anyway once (README.md). Use the same certificate for every
# release: macOS ties the permissions people gave to it.
# Developer ID needs a one-time setup (packaging/macos/README.md, "Signing setup"): the certificate in the login
# keychain, and the notary profile "DeepDive".
set -euo pipefail
source "$(dirname "$0")/config.sh"

export DEEPDIVE_SIGN_IDENTITY="${DEEPDIVE_SIGN_IDENTITY:-$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application: .*\)"/\1/p' | head -1)}"
[[ -n "$DEEPDIVE_SIGN_IDENTITY" ]] || die "no Developer ID Application certificate in the keychain: set DEEPDIVE_SIGN_IDENTITY to the name of another one"
[[ "$DEEPDIVE_SIGN_IDENTITY" != "-" ]] || die "an ad-hoc signature is another one with every build: people would have to give the permissions again after each update"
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
