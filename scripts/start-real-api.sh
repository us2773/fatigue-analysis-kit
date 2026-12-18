#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf '%s\n' 'Usage: bash scripts/start-real-api.sh [--config | --no-build]'
}

if (( $# > 1 )); then
  usage >&2
  exit 2
fi
action=${1:-}
case "$action" in
  --help|-h) usage; exit 0 ;;
  --config|--no-build|'') ;;
  *) usage >&2; exit 2 ;;
esac

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
if [[ ! -f .env ]]; then
  printf '%s\n' 'Copy .env.example to .env and fill in the deployment settings.' >&2
  exit 1
fi

# Compose normally prioritizes exported variables over .env.
while IFS= read -r name; do
  case "$name" in
    FF_*|DB_*|API_*|DOCKER_UID|DOCKER_GID|DOCKER_SOCKET_GID|DOCKER_COMPOSE_PROJECT|DOCKER_HOST_PROJECT_DIR|DOCKER_OPENFACE_USER|STACK_*) unset "$name" ;;
  esac
done < <(compgen -e)

compose=(docker compose --env-file .env --project-name fatigue-analysis-kit)
real_files=(-f compose.yaml -f compose.api.yaml -f compose.real.yaml)
if [[ $action == --config ]]; then
  exec "${compose[@]}" "${real_files[@]}" config api
fi
if [[ ! -f fatigued-face-space/pyproject.toml ]]; then
  printf '%s\n' 'Initialize the analysis submodule with git submodule update --init --recursive.' >&2
  exit 1
fi

# Resolve local .env settings through Compose without executing the file as shell code.
"${compose[@]}" "${real_files[@]}" config --quiet
compose_environment=$("${compose[@]}" -f compose.yaml config --environment)
analysis_env=''
while IFS='=' read -r name value; do
  if [[ $name == FF_ENV ]]; then
    analysis_env=$value
    break
  fi
done <<< "$compose_environment"

if [[ -z $analysis_env || $analysis_env == . || $analysis_env == .. ||
      $analysis_env == */* || $analysis_env == *\\* || ! -d "fatigued-face-space/conf/$analysis_env" ]]; then
  printf '%s\n' 'Set FF_ENV in .env to an environment folder in fatigued-face-space/conf.' >&2
  exit 2
fi
if [[ ! -S /var/run/docker.sock ]]; then
  printf '%s\n' 'The real API requires the local Docker socket at /var/run/docker.sock.' >&2
  exit 1
fi

mkdir -p data/01_raw/movie
if [[ $action == --no-build ]]; then
  exec "${compose[@]}" "${real_files[@]}" up --no-build --pull never -d api
fi
"${compose[@]}" -f compose.yaml build kedro
"${compose[@]}" -f compose.yaml pull openface
"${compose[@]}" "${real_files[@]}" up --build -d api
