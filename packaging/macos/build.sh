#!/usr/bin/env bash
# Build dist/DeepDive.app on an Apple Silicon Mac: a self-contained app with its own Python inside.
#
#   packaging/macos/build.sh            # build, then sign ad-hoc
#   packaging/macos/release.sh          # build, sign, make the DMG (notarized with a Developer ID)
#
# Needs: macOS on Apple Silicon, the Xcode Command Line Tools (clang, codesign: `xcode-select --install`),
# internet for the first build (the Python download is cached in build/macos/cache, wheels in pip's cache).
#
# What goes where inside the app (see packaging/macos/README.md):
#   Contents/MacOS/DeepDive          launcher.c: runs the bundled Python in-process on `deepdive.app`
#   Contents/Resources/python/       python-build-standalone + the pinned wheels (requirements-app.txt)
#   Contents/Resources/app/          the fastcu and deepdive packages, LICENSE, the build's pip freeze
#   Contents/Resources/DeepDive.icns assets/icon/DeepDive.icns
set -euo pipefail
source "$(dirname "$0")/config.sh"

[[ "$(uname -s)" == Darwin ]] || die "build.sh runs on macOS (it compiles the launcher and signs the app)"
[[ "$(uname -m)" == arm64 ]] || die "build.sh needs an Apple Silicon Mac (the app is arm64 only)"
command -v clang >/dev/null || die "clang not found: run xcode-select --install"
[[ -n "$VERSION" ]] || die "no __version__ in deepdive/__init__.py"

BUILD_NUMBER="${DEEPDIVE_BUILD_NUMBER:-$(git -C "$REPO_ROOT" rev-list --count HEAD 2>/dev/null || echo 1)}"
CACHE="$DEEPDIVE_BUILD/cache"
RES="$APP/Contents/Resources"
PYHOME="$RES/python"
PY="$PYHOME/bin/python$PY_MM"
SITE="$PYHOME/lib/python$PY_MM/site-packages"
mkdir -p "$CACHE" "$DEEPDIVE_DIST"

step "Python $PBS_PYTHON (python-build-standalone $PBS_TAG)"
TARBALL="$CACHE/$PBS_FILE"
if [[ ! -f "$TARBALL" ]]; then
  curl -fL --retry 3 -o "$TARBALL.part" "$PBS_URL"
  mv "$TARBALL.part" "$TARBALL"
fi
echo "$PBS_SHA256  $TARBALL" | shasum -a 256 -c - >/dev/null || { rm -f "$TARBALL"; die "sha256 mismatch for $PBS_FILE (removed; run again)"; }

step "Fresh bundle at $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$RES/app"
tar -xzf "$TARBALL" -C "$RES"                     # -> Resources/python
# Not needed in the app: Tk (tkinter, IDLE and their Tcl/Tk libraries), the test suite, the dev tools
rm -rf "$PYHOME"/lib/{itcl*,tcl*,tk*,thread*,libtcl*,libtk*} "$PYHOME/share" \
       "$PYHOME"/lib/python"$PY_MM"/{tkinter,idlelib,turtledemo,test,ensurepip} \
       "$PYHOME"/lib/python"$PY_MM"/lib-dynload/_tkinter* \
       "$PYHOME"/bin/{idle3*,2to3*,pydoc3*}

step "Packages (requirements-app.txt)"
"$PY" -m pip install --disable-pip-version-check --no-warn-script-location --only-binary=:all: \
  --no-compile -q -r "$PACKAGING/requirements-app.txt"
"$PY" -m pip freeze --disable-pip-version-check > "$RES/app/BUILD-REQUIREMENTS.txt"
"$PY" -m pip uninstall --disable-pip-version-check -y -q pip setuptools wheel 2>/dev/null || true
find "$SITE" -name '__pycache__' -type d -prune -exec rm -rf {} +
# The commands that came with the packages: not used here, and their first line names the folder on this Mac
for f in "$PYHOME"/bin/*; do
  if [[ -f "$f" && ! -L "$f" ]] && head -c 512 "$f" | LC_ALL=C grep -aqF "$PYHOME"; then rm "$f"; fi
done

step "DeepDive itself"
for pkg in fastcu deepdive; do
  rsync -a --exclude '__pycache__' --exclude '*.pyc' "$REPO_ROOT/$pkg" "$RES/app/"
done
cp "$REPO_ROOT/LICENSE" "$RES/app/"
echo "../../../../app" > "$SITE/deepdive-app.pth"                  # Resources/app on sys.path
git -C "$REPO_ROOT" rev-parse HEAD > "$RES/app/BUILD-COMMIT" 2>/dev/null || echo unknown > "$RES/app/BUILD-COMMIT"

step "Bytecode (the signed bundle is read-only, so it is compiled now)"
# -s: without the folder on this Mac that the bundle is built in; -f: also what is compiled already
"$PY" -m compileall -q -f -j 0 -s "$RES" --invalidation-mode unchecked-hash "$RES/app" "$PYHOME/lib/python$PY_MM" >/dev/null || true

step "Launcher"
clang -O2 -Wall -arch arm64 -mmacosx-version-min="$DEEPDIVE_MIN_MACOS" \
  -I"$PYHOME/include/python$PY_MM" "$PACKAGING/launcher.c" \
  -L"$PYHOME/lib" -lpython"$PY_MM" -Wl,-rpath,@executable_path/../Resources/python/lib \
  -o "$APP/Contents/MacOS/DeepDive"
rm -rf "$PYHOME/include" "$PYHOME"/lib/pkgconfig "$PYHOME"/lib/libpython*.tbd* "$PYHOME"/bin/python*-config

step "Info.plist and icon"
sed -e "s/@BUNDLE_ID@/$DEEPDIVE_BUNDLE_ID/" -e "s/@VERSION@/$VERSION/" -e "s/@BUILD@/$BUILD_NUMBER/" \
    -e "s/@MIN_MACOS@/$DEEPDIVE_MIN_MACOS/" "$PACKAGING/Info.plist.in" > "$APP/Contents/Info.plist"
printf 'APPL????' > "$APP/Contents/PkgInfo"
if [[ -f "$REPO_ROOT/assets/icon/DeepDive.icns" ]]; then
  cp "$REPO_ROOT/assets/icon/DeepDive.icns" "$RES/DeepDive.icns"
  cp "$REPO_ROOT/assets/icon/"MenuBarIconTemplate*.png "$RES/"     # the logo in the menu bar
else
  echo "warning: assets/icon/DeepDive.icns not found: the app gets the generic icon" >&2
  plutil -remove CFBundleIconFile "$APP/Contents/Info.plist"
fi
plutil -lint "$APP/Contents/Info.plist" >/dev/null

step "Smoke test: the bundled Python imports DeepDive and what it needs"
"$PY" -I -c '
import sys; sys.path.insert(0, sys.argv[1])
import deepdive, deepdive.app, deepdive.permissions_window
import fastcu.live.__main__, fastcu.live.sight, fastcu.live.scribe, fastcu.live.voice, fastcu.ui.engine, fastcu.ui.mac, fastcu.ui.prefs
import numpy, PIL.Image, sounddevice, certifi, AppKit, Quartz, WebKit, AVFoundation, ApplicationServices
print("ok: DeepDive", deepdive.__version__)
' "$RES/app"

if [[ "${DEEPDIVE_SKIP_SIGN:-}" != 1 ]]; then
  DEEPDIVE_SIGN_IDENTITY="${DEEPDIVE_SIGN_IDENTITY:--}" "$PACKAGING/sign.sh" "$APP"
fi

step "Built $APP ($(du -sh "$APP" | cut -f1), version $VERSION build $BUILD_NUMBER)"
