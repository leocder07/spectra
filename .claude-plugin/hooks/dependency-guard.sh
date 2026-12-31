#!/bin/bash
# dependency-guard.sh: blocks an edit that would break the layer rule.
# PreToolUse hook for Write/Edit. It reads the event as JSON on stdin and
# checks the proposed text, because the file on disk is still the old one.

EVENT=$(cat)
FILE=$(jq -r '.tool_input.file_path // empty' <<<"$EVENT")
TEXT=$(jq -r '.tool_input | .content // .new_string // empty' <<<"$EVENT")

case "$FILE" in
    *src/spectra/entities/*) FORBIDDEN="use_cases|adapters|infrastructure" ;;
    *src/spectra/use_cases/*) FORBIDDEN="adapters|infrastructure" ;;
    *src/spectra/adapters/*) FORBIDDEN="infrastructure" ;;
    *) exit 0 ;;
esac

if grep -qE "^[[:space:]]*(from|import)[[:space:]]+spectra\.($FORBIDDEN)\b" <<<"$TEXT"; then
    echo "BLOCKED: $FILE cannot import from spectra.($FORBIDDEN): dependencies only point inward" >&2
    exit 2 # 2 blocks the edit; any other code only shows a warning
fi
exit 0
