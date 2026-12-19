#!/bin/bash

apple_release_require_file() {
    local path="${1:?artifact path required}"
    if [[ ! -f "$path" && ! -d "$path" ]]; then
        echo "❌ Required artifact not found: $path" >&2
        return 1
    fi
}

apple_release_sha256() {
    local path="${1:?artifact path required}"
    local digest_line=""
    apple_release_require_file "$path" || return 1
    if [[ -d "$path" ]]; then
        digest_line="$(ditto -c -k --sequesterRsrc --keepParent "$path" - | shasum -a 256)" || return 1
    else
        digest_line="$(shasum -a 256 "$path")" || return 1
    fi
    awk '{print $1}' <<<"$digest_line"
}

apple_release_print_artifact_summary() {
    local label="${1:?artifact label required}"
    local path="${2:?artifact path required}"
    local sha256=""
    apple_release_require_file "$path" || return 1
    sha256="$(apple_release_sha256 "$path")" || return 1
    echo "   ${label}: ${path}"
    echo "   ${label} SHA-256: ${sha256}"
}

apple_release_verify_ipa() {
    local path="${1:?IPA path required}"
    local sha256=""
    apple_release_require_file "$path" || return 1
    [[ "$(file -b "$path")" == *Zip* ]] || { echo "❌ IPA is not a ZIP archive: $path" >&2; return 1; }
    sha256="$(apple_release_sha256 "$path")" || return 1
    echo "✅ IPA: $path"
    echo "   SHA-256: ${sha256}"
}

apple_release_verify_app() {
    local path="${1:?app path required}"
    local sha256=""
    apple_release_require_file "$path" || return 1
    "${APPLE_RELEASE_CODESIGN:-/usr/bin/codesign}" --verify --deep --strict "$path" || return 1
    sha256="$(apple_release_sha256 "$path")" || return 1
    echo "✅ Signed app: $path"
    echo "   SHA-256: ${sha256}"
}
