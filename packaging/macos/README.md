# DeepDive.app

How DeepDive becomes a Mac app you can download: a self-contained `DeepDive.app` in a drag-to-Applications DMG,
signed with a Developer ID and notarized by Apple, or without a paid account: signed with a certificate of your own. Everything here runs on an Apple
Silicon Mac.

```bash
packaging/macos/build.sh        # dist/DeepDive.app, signed ad-hoc: runs on this Mac only
packaging/macos/release.sh      # dist/DeepDive-<version>.dmg: Developer ID, notarized, stapled
DEEPDIVE_SIGN_IDENTITY="My Certificate" packaging/macos/release.sh   # the same with your own certificate: free, not notarized
```

The first build downloads Python (25 MB, cached in `build/macos/cache`) and the wheels (in pip's
cache); notarization adds a few minutes per upload.

## What is inside

| Path in the bundle | What |
|---|---|
| `Contents/MacOS/DeepDive` | [`launcher.c`](launcher.c): starts the bundled Python *in this process* and runs `deepdive.app` |
| `Contents/Resources/python/` | CPython from [python-build-standalone](https://github.com/astral-sh/python-build-standalone), pinned by sha256 in [`config.sh`](config.sh), with the wheels of [`requirements-app.txt`](requirements-app.txt) |
| `Contents/Resources/app/` | the `fastcu` and `deepdive` packages, `LICENSE`, the build's `pip freeze` and commit |
| `Contents/Resources/DeepDive.icns` | `assets/icon/DeepDive.icns` |
| `Contents/Info.plist` | from [`Info.plist.in`](Info.plist.in): bundle id, version, menu-bar app (`LSUIElement`), the Microphone and Automation prompts' text |

Why an in-process launcher and not a script that runs `python`: macOS gives Microphone, Accessibility,
Screen Recording and Automation permission to the *app's* code signature. With Python running inside
`DeepDive`'s own process, the prompts say "DeepDive", the grants stick to DeepDive, and the Info.plist
texts are used.

It needs macOS 14 or later. No model is inside or downloaded: they are in the cloud.

### Where the app keeps things

| | |
|---|---|
| session logs | `~/Library/Application Support/DeepDive/live_traces/` (`$FASTCU_HOME`) |
| settings | `~/.config/fastcu/settings.toml` (shared with a terminal install) |
| API keys | the login Keychain, service "DeepDive" |
| log | `~/Library/Logs/DeepDive/deepdive.log` (also in Console.app) |

Nothing is ever written inside the signed bundle (`write_bytecode` is off and the bytecode is compiled at
build time).

On a start from Finder, a window asks for the permissions that are missing
([`deepdive/permissions_window.py`](../../deepdive/permissions_window.py)). If DeepDive can't start, a dialog says why.

From a terminal there are no windows or dialogs:

```bash
dist/DeepDive.app/Contents/MacOS/DeepDive --no-voice      # same flags as python -m deepdive
```

## Without a paid account

Make a certificate in Keychain Access (Certificate Assistant > Create a Certificate… > Self-Signed Root, Code Signing) and give its
name to `release.sh`. macOS stops a downloaded copy until its owner chooses **Open Anyway** once (see the main README), and may not
offer that on a Mac that a company manages. Keep the certificate and a backup of its key: with another one, everyone has to give
Microphone, Accessibility and Screen Recording again after the update.

## Signing setup (once per Mac)

You need an [Apple Developer Program](https://developer.apple.com/programs/) membership. Both pieces end
up in this Mac's keychain; nothing secret goes into the repository.

**1. A "Developer ID Application" certificate** (only the account holder can create one). Either:

- **Xcode**: Settings > Accounts > your Apple ID > Manage Certificates… > **+** > Developer ID Application. Or
- **the website**: in Keychain Access, Certificate Assistant > Request a Certificate From a Certificate
  Authority… > your email, "Saved to disk". Then on
  [developer.apple.com > Certificates](https://developer.apple.com/account/resources/certificates/add)
  choose **Developer ID Application** (G2 Sub-CA), upload the request, download the `.cer` and open it.

`security find-identity -v -p codesigning` should then list `Developer ID Application: <Name> (<TEAMID>)`.

**2. Notarization credentials**, as an App Store Connect API key:
[App Store Connect > Users and Access > Integrations > App Store Connect API](https://appstoreconnect.apple.com/access/integrations/api)
> Team Keys > **+**, access **Developer**. Download the `.p8` (only once possible) and note the Key ID and
the Issuer ID shown on that page. Then:

```bash
xcrun notarytool store-credentials DeepDive \
  --key ~/Downloads/AuthKey_XXXXXXXXXX.p8 --key-id XXXXXXXXXX --issuer xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
```

The key is now in the keychain under the profile name `DeepDive`; the `.p8` can be moved somewhere safe.

## Release

```bash
packaging/macos/release.sh
```

builds, signs every Mach-O file and then the app (hardened runtime, [`entitlements.plist`](entitlements.plist)),
notarizes and staples the app, puts it in the DMG (a styled drag-to-Applications window:
[`dmg/background.html`](dmg/background.html) rendered by `dmg/render_background.js`, laid out by
[`dmg/settings.py`](dmg/settings.py) through [dmgbuild](https://github.com/dmgbuild/dmgbuild)), signs, notarizes and staples the DMG, and prints
Gatekeeper's verdict and the DMG's sha256. A refused notarization saves Apple's log in
`build/macos/notary-log.json`.

### Releasing from CI

[`.github/workflows/macos-app.yml`](../../.github/workflows/macos-app.yml) runs the same scripts on GitHub's
Apple Silicon runners, by hand or for a `v*` tag. Without secrets it only checks that the app builds. With
these repository secrets it makes the notarized DMG, checks that the app in it starts, and adds it to a **draft** release (`v<version>` for a tag, `v<version>-build<run>` by hand). Nothing is
published until someone publishes the draft. `packaging/macos/set_github_secrets.sh` sets them all from a Mac
without printing any (it refuses a public repository):

| Secret | Value |
|---|---|
| `MACOS_CERT_P12` | the Developer ID certificate with its private key, exported from Keychain Access as .p12, base64 (`base64 -i cert.p12 \| pbcopy`) |
| `MACOS_CERT_PASSWORD` | the password chosen at that export |
| `NOTARY_KEY` | the text of the `.p8` file |
| `NOTARY_KEY_ID`, `NOTARY_ISSUER` | the Key ID and Issuer ID |

## Changing things

- **Dependencies**: edit `requirements.txt`, then `packaging/macos/lock.sh`
  (needs [uv](https://docs.astral.sh/uv/); runs on any OS) to re-pin `requirements-app.txt`.
- **Python**: the three `PBS_*` values in `config.sh` (the sha256 is in the release's `SHA256SUMS`).
- **Version**: `__version__` in `deepdive/__init__.py` and `version` in `pyproject.toml` (a test keeps them
  equal). The build number is the commit count.
- **Bundle id** (`com.zlip0.deepdive`, `config.sh`): macOS ties every permission grant to it, so
  changing it after a release makes everyone grant Microphone, Accessibility and Screen Recording again.

Not done yet: automatic updates (Sparkle), launch at login, an Intel build.
