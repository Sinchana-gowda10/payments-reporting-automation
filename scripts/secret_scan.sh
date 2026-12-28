#!/usr/bin/env bash
# Secret scan of tracked files and of the lines added by commits not yet pushed.
#
#   scripts/secret_scan.sh [REVISION_RANGE]      (default: origin/main..HEAD, or all history if no remote)
#
# Exit 0 = clean, 1 = possible secret found.
set -euo pipefail

SCRIPT_NAME=secret_scan
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
cd "$ROOT"

PATTERN='AKIA[0-9A-Z]{16}|aws_secret_access_key|PRIVATE KEY|password=|token='
# Known non-secrets: SQLAlchemy's hide_password= keyword (it prevents printing a password).
ALLOW='hide_password=True'
SELF='scripts/secret_scan.sh'

if [[ -n "${1:-}" ]]; then
  RANGE="$1"
elif git rev-parse --verify --quiet origin/main >/dev/null; then
  RANGE="origin/main..HEAD"
else
  RANGE="HEAD"
fi

file_hits="$(git ls-files -z | grep -zv "^${SELF}\$" | xargs -0 grep -nIE "$PATTERN" -- 2>/dev/null | grep -v "$ALLOW" || true)"
commit_hits="$(git log -p --format='commit %h' "$RANGE" -- . ":(exclude)${SELF}" \
  | grep -E '^\+' | grep -vE '^\+\+\+' | grep -E "$PATTERN" | grep -v "$ALLOW" || true)"
n_files="$(git ls-files | wc -l | tr -d ' ')"
n_commits="$(git rev-list --count "$RANGE")"

if [[ -n "$file_hits" || -n "$commit_hits" ]]; then
  log ERROR "secret scan: possible secrets found"
  if [[ -n "$file_hits" ]]; then
    printf 'tracked files:\n%s\n' "$file_hits"
  fi
  if [[ -n "$commit_hits" ]]; then
    printf 'added lines in %s:\n%s\n' "$RANGE" "$commit_hits"
  fi
  exit 1
fi
log INFO "secret scan: clean (${n_files} tracked files, ${n_commits} commit(s) in ${RANGE})"
