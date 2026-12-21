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
compose_files=(-f compose.yaml -f compose.api.yaml)
"${compose[@]}" "${compose_files[@]}" config --quiet
compose_environment=$("${compose[@]}" "${compose_files[@]}" config --environment)
mode=''
analysis_env=''
while IFS='=' read -r name value; do
  case "$name" in
    FF_ANALYSIS_MODE) mode=$value ;;
    FF_ENV) analysis_env=$value ;;
  esac
done <<< "$compose_environment"
case "$mode" in
  real) compose_files+=(-f compose.real.yaml) ;;
  sample) ;;
  *) printf '%s\n' 'Set FF_ANALYSIS_MODE to real or sample.' >&2; exit 2 ;;
esac
if [[ $action == --config ]]; then
  exec "${compose[@]}" "${compose_files[@]}" config api
fi
if [[ $mode == real && ! -f fatigued-face-space/pyproject.toml ]]; then
  printf '%s\n' 'Initialize the analysis submodule with git submodule update --init --recursive.' >&2
  exit 1
fi

"${compose[@]}" "${compose_files[@]}" config --quiet

if [[ $mode == real ]] && [[ -z $analysis_env || $analysis_env == . || $analysis_env == .. ||
      $analysis_env == */* || $analysis_env == *\\* || ! -d "fatigued-face-space/conf/$analysis_env" ]]; then
  printf '%s\n' 'Set FF_ENV in .env to an environment folder in fatigued-face-space/conf.' >&2
  exit 2
fi
if [[ $mode == real && ! -S /var/run/docker.sock ]]; then
  printf '%s\n' 'The real API requires the local Docker socket at /var/run/docker.sock.' >&2
  exit 1
fi

mkdir -p data/01_raw/movie
if [[ $action == --no-build ]]; then
  exec "${compose[@]}" "${compose_files[@]}" up --no-build --pull never api
fi
if [[ $mode == real ]]; then
  "${compose[@]}" -f compose.yaml build kedro
  "${compose[@]}" -f compose.yaml pull openface
fi
"${compose[@]}" "${compose_files[@]}" up --build api
