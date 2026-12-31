#!/bin/bash
# no-any-types.sh: blocks Any and "type: ignore" in src/.
# PreToolUse hook for Write/Edit. It reads the event as JSON on stdin and
# checks the proposed text, because the file on disk is still the old one.

EVENT=$(cat)
FILE=$(jq -r '.tool_input.file_path // empty' <<<"$EVENT")
TEXT=$(jq -r '.tool_input | .content // .new_string // empty' <<<"$EVENT")

[[ "$FILE" == *src/spectra/* ]] || exit 0

if grep -qE "from typing import.*\bAny\b|(:|->)[[:space:]]*Any\b|\[(.*[^[:alnum:]_])?Any\b|# type: ignore" <<<"$TEXT"; then
    echo "BLOCKED: Any and '# type: ignore' are not allowed in src/. Use a specific type, a Protocol or a Generic" >&2
    exit 2 # 2 blocks the edit; any other code only shows a warning
fi
exit 0
