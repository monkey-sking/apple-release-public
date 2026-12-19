#!/bin/bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -z "${APPLE_RELEASE_HOME:-}" ]]; then
  if [[ -f "${HOME}/apple-release/lib/common.sh" ]]; then
    APPLE_RELEASE_HOME="${HOME}/apple-release"
  else
    APPLE_RELEASE_HOME="$(cd "${SCRIPT_DIR}/.." && pwd)"
  fi
fi
# shellcheck disable=SC1091
source "${APPLE_RELEASE_HOME}/lib/common.sh"
apple_release_load_project_env ""

SERVICE_NAME="${SIGNING_KEYCHAIN_PASSWORD_ITEM:-SIGNING_KEYCHAIN_PASSWORD}"
ACCOUNT_NAME="${SIGNING_KEYCHAIN_PASSWORD_ACCOUNT:-${USER:-$(id -un)}}"
KEYCHAIN_PATH="${SIGNING_KEYCHAIN_PASSWORD_KEYCHAIN:-$HOME/Library/Keychains/login.keychain-db}"

if [[ -z "${SIGNING_KEYCHAIN_PASSWORD:-}" && ! -t 0 ]]; then
  echo "Set SIGNING_KEYCHAIN_PASSWORD before running this script." >&2
  exit 1
fi

apple_release_security delete-generic-password -s "$SERVICE_NAME" -a "$ACCOUNT_NAME" "$KEYCHAIN_PATH" >/dev/null 2>&1 || true
if [[ -n "${SIGNING_KEYCHAIN_PASSWORD:-}" ]]; then
  apple_release_security_stdin add-generic-password \
    -U \
    -s "$SERVICE_NAME" \
    -a "$ACCOUNT_NAME" \
    -w "$SIGNING_KEYCHAIN_PASSWORD" \
    "$KEYCHAIN_PATH"
else
  apple_release_security add-generic-password \
    -U \
    -s "$SERVICE_NAME" \
    -a "$ACCOUNT_NAME" \
    -w \
    "$KEYCHAIN_PATH"
fi

echo "Stored signing keychain password item:"
echo "  service: $SERVICE_NAME"
echo "  account: $ACCOUNT_NAME"
echo "  keychain: $KEYCHAIN_PATH"

