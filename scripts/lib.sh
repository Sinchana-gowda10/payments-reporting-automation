#!/usr/bin/env bash
# Shared helpers for the ops scripts. Sourced, not executed.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ROOT

# Python to use: $PYTHON, else the project virtualenv (Linux or Windows layout), else python3/python.
find_python() {
  if [[ -n "${PYTHON:-}" ]]; then
    printf '%s\n' "$PYTHON"
    return 0
  fi
  local candidate
  for candidate in "$ROOT/.venv/bin/python" "$ROOT/.venv/Scripts/python.exe"; do
    if [[ -x "$candidate" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  command -v python3 || command -v python
}

# Same layout as the Python log lines, so healthcheck/diagnose parse both the same way.
log() {
  printf '%s | %-7s | %-18s | %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" "${SCRIPT_NAME:-script}" "$2"
}

# Resolve a possibly-relative path against the project root.
abs_path() {
  case "$1" in
    /* | [A-Za-z]:*) printf '%s\n' "$1" ;;
    *) printf '%s\n' "$ROOT/$1" ;;
  esac
}

OUTPUT_DIR="$(abs_path "${PAYAUDIT_OUTPUT_DIR:-output/audit}")"
LOG_DIR="$(abs_path "${PAYAUDIT_LOG_DIR:-logs}")"
export OUTPUT_DIR LOG_DIR
