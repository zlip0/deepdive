#!/usr/bin/env bash
# Put DeepDive.app in a compressed disk image: a styled drag-to-Applications window (dmg/background.png,
# dmg/settings.py, through dmgbuild), signed when DEEPDIVE_SIGN_IDENTITY names a certificate.
#
#   packaging/macos/make_dmg.sh [path/to/DeepDive.app]     -> dist/DeepDive-<version>.dmg
#
# dmgbuild runs in its own small Python under build/macos/tools (never inside the app). If it cannot be
# installed (offline), the image is made with hdiutil alone: same contents, plain window.
set -euo pipefail
source "$(dirname "$0")/config.sh"
SRC="${1:-$APP}"
[[ -d "$SRC" ]] || die "no app at $SRC"
DMG="$DEEPDIVE_DIST/DeepDive-$VERSION.dmg"
DMGBUILD_VERSION=2.0.0
TOOLS="$DEEPDIVE_BUILD/tools"
rm -f "$DMG"

dmgbuild_python() {
  local py="$TOOLS/python/bin/python$PY_MM"
  if [[ ! -x "$py" ]]; then
    local tarball="$DEEPDIVE_BUILD/cache/$PBS_FILE"
    [[ -f "$tarball" ]] || curl -fsSL --retry 3 -o "$tarball" "$PBS_URL"
    echo "$PBS_SHA256  $tarball" | shasum -a 256 -c - >/dev/null || return 1
    rm -rf "$TOOLS" && mkdir -p "$TOOLS" && tar -xzf "$tarball" -C "$TOOLS" || return 1
  fi
  "$py" -c "import dmgbuild" 2>/dev/null ||
    "$py" -m pip install -q --disable-pip-version-check "dmgbuild==$DMGBUILD_VERSION" >/dev/null || return 1
  echo "$py"
}

step "Disk image $DMG"
if PY_TOOLS="$(dmgbuild_python)"; then
  ICON=""
  [[ -f "$REPO_ROOT/assets/icon/DeepDive.icns" ]] && ICON="$REPO_ROOT/assets/icon/DeepDive.icns"
  "$PY_TOOLS" -m dmgbuild -s "$PACKAGING/dmg/settings.py" -D app="$SRC" \
    -D background="$PACKAGING/dmg/background.png" -D icon="$ICON" "DeepDive" "$DMG"
else
  echo "warning: dmgbuild unavailable: plain disk image" >&2
  STAGE="$DEEPDIVE_BUILD/dmg"
  rm -rf "$STAGE" && mkdir -p "$STAGE"
  ditto "$SRC" "$STAGE/DeepDive.app"               # ditto keeps the signature and the stapled ticket
  ln -s /Applications "$STAGE/Applications"
  hdiutil create -quiet -volname "DeepDive" -srcfolder "$STAGE" -fs HFS+ -format ULFO -ov "$DMG"
  rm -rf "$STAGE"
fi

IDENTITY="${DEEPDIVE_SIGN_IDENTITY:-}"
if [[ -n "$IDENTITY" && "$IDENTITY" != "-" ]]; then
  STAMP="--timestamp=none"
  [[ "$IDENTITY" == "Developer ID Application:"* ]] && STAMP="--timestamp"
  codesign --force --sign "$IDENTITY" "$STAMP" "$DMG"
  codesign --verify --verbose=1 "$DMG"
fi
echo "$(du -h "$DMG" | cut -f1)  $DMG"
