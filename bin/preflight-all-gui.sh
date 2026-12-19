#!/bin/bash

set -euo pipefail

home_dir="${APPLE_RELEASE_HOME:-$HOME/apple-release}"

# shellcheck disable=SC1091
source "${home_dir}/lib/common.sh"

script_path="${home_dir}/bin/preflight-all.sh"

if [[ $# -gt 0 ]]; then
  for project in "$@"; do
    if ! apple_release_validate_project_name "$project"; then
      echo "Invalid Apple release project name: $project" >&2
      exit 64
    fi
  done

  osascript \
    -e 'on run argv' \
    -e 'set cmd to "APPLE_RELEASE_HOME=" & quoted form of (item 1 of argv) & " /bin/bash " & quoted form of (item 2 of argv)' \
    -e 'repeat with i from 3 to count of argv' \
    -e 'set cmd to cmd & " " & quoted form of (item i of argv)' \
    -e 'end repeat' \
    -e 'do shell script cmd' \
    -e 'end run' \
    -- "$home_dir" "$script_path" "$@"
else
  osascript \
    -e 'on run argv' \
    -e 'set cmd to "APPLE_RELEASE_HOME=" & quoted form of (item 1 of argv) & " /bin/bash " & quoted form of (item 2 of argv)' \
    -e 'do shell script cmd' \
    -e 'end run' \
    -- "$home_dir" "$script_path"
fi
