#!/bin/sh
# Opens an issue for each upstream release line scripts/images.py releases
# found in Alpine, keeps an open one's body current, and comments (which
# notifies, unlike an edit) when the Alpine branches that package it change.
# A closed issue stays closed: someone decided to leave that line out.
#   announce.sh <releases.json>
# Needs GH_TOKEN (allowed to write issues).
set -eu
releases=$1
issues=$(gh issue list --state all --limit 1000 --json number,title,state,body)
field() { printf '%s\n' "$1" | jq -r "$2"; }
n=$(jq length "$releases")
i=0
while [ "$i" -lt "$n" ]; do
  item=$(jq -c ".[$i]" "$releases")
  i=$((i + 1))
  title=$(field "$item" .title) body=$(field "$item" .body) available=$(field "$item" .available)
  found=$(printf '%s\n' "$issues" | jq -c --arg t "$title" '[.[] | select(.title == $t)][0] // empty')
  if [ -z "$found" ]; then
    echo "$title: $(gh issue create --title "$title" --body "$body")"
    continue
  fi
  number=$(field "$found" .number) old=$(field "$found" .body)
  if [ "$(field "$found" .state)" != OPEN ]; then
    echo "$title: closed, left alone"
  elif [ "$old" = "$body" ]; then
    echo "$title: up to date"
  else
    gh issue edit "$number" --body "$body" >/dev/null
    was=$(printf '%s\n' "$old" | sed -n 's/^<!-- available: \(.*\) -->$/\1/p')
    if [ "$was" != "$available" ]; then
      gh issue comment "$number" --body "Now packaged in Alpine $available (was: ${was:-none})." >/dev/null
      echo "$title: in Alpine $available, commented"
    else
      echo "$title: updated"
    fi
  fi
done
