#!/usr/bin/env bash
# Send DeepDive.app or its DMG to Apple's notary service, wait for the verdict, and staple the ticket to it.
#
#   packaging/macos/notarize.sh dist/DeepDive.app
#   packaging/macos/notarize.sh dist/DeepDive-0.2.0.dmg
#
# Credentials, one of:
#   - a keychain profile (default name "DeepDive", DEEPDIVE_NOTARY_PROFILE), made once on this Mac:
#       xcrun notarytool store-credentials DeepDive --key ~/Downloads/AuthKey_XXXXXXXXXX.p8 \
#             --key-id XXXXXXXXXX --issuer xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
#   - or, on CI: NOTARY_KEY_PATH (the .p8 file), NOTARY_KEY_ID and NOTARY_ISSUER.
set -euo pipefail
source "$(dirname "$0")/config.sh"
TARGET="${1:?usage: notarize.sh path/to/DeepDive.app or .dmg}"
[[ -e "$TARGET" ]] || die "$TARGET not found"
mkdir -p "$DEEPDIVE_BUILD"

if [[ -n "${NOTARY_KEY_PATH:-}" ]]; then
  AUTH=(--key "$NOTARY_KEY_PATH" --key-id "${NOTARY_KEY_ID:?}" --issuer "${NOTARY_ISSUER:?}")
else
  AUTH=(--keychain-profile "$DEEPDIVE_NOTARY_PROFILE")
fi

SUBMIT="$TARGET"
if [[ -d "$TARGET" ]]; then                      # an .app is sent as a zip; the ticket is stapled to the app
  SUBMIT="$DEEPDIVE_BUILD/$(basename "$TARGET" .app)-notarize.zip"
  rm -f "$SUBMIT"
  ditto -c -k --sequesterRsrc --keepParent "$TARGET" "$SUBMIT"
fi

step "Notarizing $(basename "$TARGET") ($(du -h "$SUBMIT" | cut -f1)); this usually takes a few minutes"
OUT="$DEEPDIVE_BUILD/notary-$(basename "$TARGET").json"
xcrun notarytool submit "$SUBMIT" "${AUTH[@]}" --wait --output-format json > "$OUT" || true
STATUS="$(/usr/bin/plutil -extract status raw -o - "$OUT" 2>/dev/null || echo unknown)"
ID="$(/usr/bin/plutil -extract id raw -o - "$OUT" 2>/dev/null || echo)"
echo "notary status: $STATUS (submission $ID)"
if [[ "$STATUS" != "Accepted" ]]; then
  if [[ -n "$ID" ]]; then
    xcrun notarytool log "$ID" "${AUTH[@]}" "$DEEPDIVE_BUILD/notary-log.json" || true
    echo "Apple's log: $DEEPDIVE_BUILD/notary-log.json (the \"issues\" list names each file it refused)" >&2
  else
    cat "$OUT" >&2
  fi
  die "notarization failed"
fi
[[ -d "$TARGET" ]] && rm -f "$SUBMIT"

step "Stapling the ticket"
xcrun stapler staple "$TARGET"
xcrun stapler validate "$TARGET"
