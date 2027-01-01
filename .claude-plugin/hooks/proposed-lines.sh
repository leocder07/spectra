#!/bin/bash
# proposed-lines.sh: prints the lines that a Write or Edit would add or change.
# It reads the hook event as JSON on stdin. An edit is applied to a copy of the
# file first: the replaced words alone may be half a line, such as one name in
# an import. Lines that are already in the file are left out.

EVENT=$(cat)
FILE=$(jq -r '.tool_input.file_path // empty' <<<"$EVENT")
NOW=/dev/null
[ -f "$FILE" ] && NOW=$FILE

jq -r --rawfile now "$NOW" '
    .tool_input
    | (.old_string // "") as $old
    | (.new_string // "") as $new
    | if .content then .content
      elif $old == "" then $new
      else ($now | split($old)) as $parts
        | if ($parts | length) < 2 then $new
          elif .replace_all then $parts | join($new)
          else $parts[0] + $new + ($parts[1:] | join($old))
          end
      end' <<<"$EVENT" | grep -vxFf "$NOW"
exit 0
