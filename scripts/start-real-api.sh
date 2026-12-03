#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf '%s\n' 'Usage: bash scripts/start-real-api.sh [--analysis-env NAME]'
}

if (( $# == 1 )) && [[ $1 == -h || $1 == --help ]]; then
  usage
  exit 0
fi
if (( $# == 2 )) && [[ $1 == --analysis-env && -n $2 ]]; then
  export FF_API_ENV="$2"
elif (( $# != 0 )); then
  usage >&2
  exit 2
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
if [[ ! -f fatigued-face-space/pyproject.toml ]]; then
  printf '%s\n' 'Initialize the analysis submodule with git submodule update --init --recursive.' >&2
  exit 1
fi

export FF_API_HOST_PROJECT_DIR="$(pwd -P)"
compose=(docker compose --project-name fatigue-analysis-kit)
real_files=(-f compose.yaml -f compose.api.yaml -f compose.real.yaml)

# Resolve local .env settings through Compose without executing the file as shell code.
compose_environment=$("${compose[@]}" -f compose.yaml config --environment)
analysis_env='' stack_uid='' stack_gid='' docker_gid=''
while IFS='=' read -r name value; do
  case "$name" in
    FF_API_ENV) analysis_env=$value ;;
    STACK_UID) stack_uid=$value ;;
    STACK_GID) stack_gid=$value ;;
    FF_API_DOCKER_GID) docker_gid=$value ;;
  esac
done <<< "$compose_environment"

if [[ -z $analysis_env || $analysis_env == . || $analysis_env == .. ||
      $analysis_env == */* || $analysis_env == *\\* || ! -d "fatigued-face-space/conf/$analysis_env" ]]; then
  printf '%s\n' 'Choose an environment folder in fatigued-face-space/conf using --analysis-env or FF_API_ENV.' >&2
  exit 2
fi
if [[ ! -S /var/run/docker.sock ]]; then
  printf '%s\n' 'The real API requires the local Docker socket at /var/run/docker.sock.' >&2
  exit 1
fi

STACK_UID=${stack_uid:-$(id -u)}
STACK_GID=${stack_gid:-$(id -g)}
FF_API_DOCKER_GID=${docker_gid:-$(stat -Lc '%g' /var/run/docker.sock)}
export STACK_UID STACK_GID FF_API_DOCKER_GID

"${compose[@]}" "${real_files[@]}" config --quiet
mkdir -p data/01_raw/movie
"${compose[@]}" -f compose.yaml build kedro
"${compose[@]}" -f compose.yaml pull openface
"${compose[@]}" "${real_files[@]}" up --build -d api
