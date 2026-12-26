#!/usr/bin/env bash
# Sign DeepDive.app inside out: every Mach-O file in the bundle, then the app with its entitlements.
#
#   packaging/macos/sign.sh [path/to/DeepDive.app]
#   DEEPDIVE_SIGN_IDENTITY="Developer ID Application: Name (TEAMID)" packaging/macos/sign.sh
#
# DEEPDIVE_SIGN_IDENTITY "-" (what build.sh uses by default) signs ad-hoc: other Macs ask before they
# open the app (Open Anyway), and macOS forgets its permissions at every rebuild. A Developer ID identity signs with
# the hardened runtime and a secure timestamp, which notarization requires. Any other name is a certificate made on
# this Mac: other Macs ask before they open it (Open Anyway), but every build counts as the same app and keeps its permissions.
set -euo pipefail
source "$(dirname "$0")/config.sh"
TARGET="${1:-$APP}"
IDENTITY="${DEEPDIVE_SIGN_IDENTITY:-}"
ENTITLEMENTS="$PACKAGING/entitlements.plist"
[[ -d "$TARGET" ]] || die "no app at $TARGET (run build.sh first)"
if [[ -z "$IDENTITY" ]]; then
  IDENTITY="$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application: .*\)"/\1/p' | head -1)"
  [[ -n "$IDENTITY" ]] || die "no Developer ID Application certificate in the keychain (see packaging/macos/README.md), or set DEEPDIVE_SIGN_IDENTITY=- for ad-hoc"
fi

JOBS=8
if [[ "$IDENTITY" == "-" ]]; then
  step "Signing ad-hoc (no certificate)"
  OPTS=(--force --sign -)
elif [[ "$IDENTITY" != "Developer ID Application:"* ]]; then
  step "Signing with $IDENTITY (not notarized: other Macs ask first)"
  OPTS=(--force --sign "$IDENTITY" --timestamp=none)
  JOBS=1                                 # several at once can fail while the keychain asks whether codesign may use the key
else
  step "Signing with $IDENTITY"
  OPTS=(--force --sign "$IDENTITY" --options runtime --timestamp)
fi

# Every Mach-O file except the main executable: extension modules, dylibs, and helper executables
# (python3.12). Executables get the entitlements too, in case one is ever started.
LIST="$(mktemp)"
trap 'rm -f "$LIST" "$LIST".*' EXIT
: > "$LIST.lib"; : > "$LIST.exe"
while IFS= read -r -d '' f; do
  kind="$(file -b "$f")"
  case "$kind" in
    *Mach-O*executable*) echo "$f" >> "$LIST.exe" ;;
    *Mach-O*) echo "$f" >> "$LIST.lib" ;;
  esac
done < <(find "$TARGET/Contents" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) \
           ! -path "$TARGET/Contents/MacOS/DeepDive" -print0)
cat "$LIST.lib" "$LIST.exe" > "$LIST"
echo "$(wc -l < "$LIST" | tr -d ' ') Mach-O files"
if [[ -s "$LIST.lib" ]]; then
  tr '\n' '\0' < "$LIST.lib" | xargs -0 -n 50 -P "$JOBS" codesign "${OPTS[@]}"
fi
if [[ -s "$LIST.exe" ]]; then
  tr '\n' '\0' < "$LIST.exe" | xargs -0 -n 20 -P "$JOBS" codesign "${OPTS[@]}" --entitlements "$ENTITLEMENTS"
fi

codesign "${OPTS[@]}" --entitlements "$ENTITLEMENTS" "$TARGET"

step "Checking the signature"
codesign --verify --deep --strict --verbose=1 "$TARGET"
if [[ "$IDENTITY" == "Developer ID Application:"* ]]; then
  # Before notarization this says "Unnotarized Developer ID": expected; notarize.sh fixes it.
  spctl --assess --type execute --verbose "$TARGET" 2>&1 || true
fi
