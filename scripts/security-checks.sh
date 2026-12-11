#!/usr/bin/env bash
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

case "${1:-}" in
  dependencies)
    lockfiles=()
    while IFS= read -r -d '' path; do
      lockfiles+=(--lockfile "$path")
    done < <(git ls-files -z -- pdm.lock 'apps/*/pdm.lock' 'packages/*/pdm.lock')

    if (( ${#lockfiles[@]} == 0 )); then
      echo "No tracked PDM lockfiles found." >&2
      exit 1
    fi
    osv-scanner scan source --no-resolve "${lockfiles[@]}"
    ;;
  secrets)
    snapshot=$(mktemp -d)
    trap 'rm -rf -- "$snapshot"' EXIT
    git archive HEAD | tar -x -C "$snapshot"
    # Gitleaks interprets 100 as a percentage. Redact the entire secret.
    gitleaks dir --redact=100 --no-banner "$snapshot"
    ;;
  *)
    echo "Usage: bash scripts/security-checks.sh {dependencies|secrets}" >&2
    exit 2
    ;;
esac
