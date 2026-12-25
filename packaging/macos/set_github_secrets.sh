#!/usr/bin/env bash
# Put the release secrets into a GitHub repository, from this Mac, without any of them being printed.
#
#   packaging/macos/set_github_secrets.sh [--public] OWNER/REPO path/to/DeveloperID.p12 path/to/AuthKey_KEYID.p8 ISSUER_ID
#
# --public: allow a public repository. GitHub never shows
# secrets and does not pass them to workflows started from forks; the workflow runs on tags and by hand only.
#
# Before: export the "Developer ID Application" certificate WITH its private key from Keychain Access
# (login keychain > My Certificates > right-click > Export, .p12, choose a password). This script asks for
# that password (typed, not shown). Needs the GitHub CLI signed in: `brew install gh && gh auth login`.
# Sets MACOS_CERT_P12, MACOS_CERT_PASSWORD, NOTARY_KEY, NOTARY_KEY_ID, NOTARY_ISSUER.
set -euo pipefail
PUBLIC=0
if [[ "${1:-}" == "--public" ]]; then PUBLIC=1; shift; fi
REPO="${1:?usage: set_github_secrets.sh OWNER/REPO cert.p12 AuthKey_KEYID.p8 ISSUER_ID}"
P12="${2:?the exported .p12}"
P8="${3:?the App Store Connect .p8 key}"
ISSUER="${4:?the Issuer ID}"
[[ -f "$P12" ]] || { echo "no such file: $P12" >&2; exit 1; }
[[ -f "$P8" ]] || { echo "no such file: $P8" >&2; exit 1; }
KEY_ID="$(basename "$P8" .p8)"; KEY_ID="${KEY_ID#AuthKey_}"
command -v gh >/dev/null || { echo "needs the GitHub CLI: brew install gh && gh auth login" >&2; exit 1; }
gh auth status >/dev/null 2>&1 || { echo "sign in first: gh auth login" >&2; exit 1; }
if [[ "$PUBLIC" != 1 ]]; then
  gh repo view "$REPO" --json visibility -q .visibility | grep -qx PRIVATE \
    || { echo "$REPO is not private: refusing (add --public for the release repo)" >&2; exit 1; }
fi

read -r -s -p "Password you chose when exporting the .p12: " PW; echo

base64 -i "$P12" | gh secret set MACOS_CERT_P12 -R "$REPO"
printf %s "$PW" | gh secret set MACOS_CERT_PASSWORD -R "$REPO"
gh secret set NOTARY_KEY -R "$REPO" < "$P8"
printf %s "$KEY_ID" | gh secret set NOTARY_KEY_ID -R "$REPO"
printf %s "$ISSUER" | gh secret set NOTARY_ISSUER -R "$REPO"
unset PW
echo "Done. Secrets in $REPO:"
gh secret list -R "$REPO"
echo "You can delete the exported .p12 now (the certificate stays in your keychain)."
