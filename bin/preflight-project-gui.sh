#!/bin/bash

set -euo pipefail

project="${1:?Usage: preflight-project-gui.sh <project>}"
home_dir="${APPLE_RELEASE_HOME:-$HOME/apple-release}"

# shellcheck disable=SC1091
source "${home_dir}/lib/common.sh"

if ! apple_release_validate_project_name "$project"; then
  echo "Invalid Apple release project name: $project" >&2
  exit 64
fi

script_path="${home_dir}/bin/preflight-project.sh"

osascript \
  -e 'on run argv' \
  -e 'set cmd to "APPLE_RELEASE_HOME=" & quoted form of (item 1 of argv) & " /bin/bash " & quoted form of (item 2 of argv) & " " & quoted form of (item 3 of argv)' \
  -e 'do shell script cmd' \
  -e 'end run' \
  -- "$home_dir" "$script_path" "$project"
