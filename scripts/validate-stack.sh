#!/usr/bin/env bash
set -euo pipefail

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/stack-env.sh"

export_stack_env
require_stack_paths
require_uv
require_container_runtime

cd "${stack_root}"

run_stack_python ./scripts/release_manifest.py validate
bash -n docker/malachite/run-node.sh
"${XIAN_CONTAINER_RUNTIME}" compose -f docker-compose-contracting.yml config -q
"${XIAN_CONTAINER_RUNTIME}" compose --profile monitoring -f docker-compose-monitoring.yml config -q
if [[ -f "${XIAN_INTENTKIT_DIR}/docker-compose.yml" ]]; then
  "${XIAN_CONTAINER_RUNTIME}" compose --env-file /dev/null \
    --project-name "${XIAN_INTENTKIT_PROJECT_NAME:-xian-intentkit-stack-v4}" \
    --project-directory "${XIAN_INTENTKIT_DIR}" \
    -f "${XIAN_INTENTKIT_DIR}/docker-compose.yml" \
    -f docker-compose-intentkit.yml -f docker-compose-intentkit-linux.yml \
    config -q
fi
uv run --project "${XIAN_CLI_DIR}" python3 "${XIAN_CONFIGS_DIR}/scripts/validate-manifests.py"
./scripts/test-monitoring-rules.sh

printf 'xian-stack validation passed\n'
