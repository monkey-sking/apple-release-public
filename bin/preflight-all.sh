#!/bin/bash

set -euo pipefail

APPLE_RELEASE_HOME="${APPLE_RELEASE_HOME:-$HOME/apple-release}"
REPO_HOME="$APPLE_RELEASE_HOME"
PROJECTS=()

if [[ $# -gt 0 ]]; then
  PROJECTS=("$@")
else
  # shellcheck disable=SC1091
  source "${REPO_HOME}/lib/common.sh"
  apple_release_load_shared_env
  projects_dir="${APPLE_RELEASE_PROJECTS_DIR:-${APPLE_RELEASE_HOME}/config/projects}"

  for env_file in "${projects_dir}"/*.env; do
    if [[ ! -f "$env_file" ]]; then
      continue
    fi
    base="$(basename "$env_file")"
    case "$base" in
      _template.env|*.example.env)
        continue
        ;;
    esac
    PROJECTS+=("${base%.env}")
  done

  if [[ ${#PROJECTS[@]} -eq 0 ]]; then
    echo "No configured projects found in ${projects_dir}. Pass project names explicitly or bootstrap a project config first." >&2
    exit 1
  fi
fi

for project in "${PROJECTS[@]}"; do
  "${REPO_HOME}/bin/preflight-project.sh" "$project"
done

echo "All Apple release preflights OK: ${PROJECTS[*]}"
