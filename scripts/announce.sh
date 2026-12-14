#!/bin/sh
# Opens an issue for each upstream release line scripts/images.py releases
# found, and keeps an open one's body current. A closed issue stays closed:
# someone decided to leave that release line out.
#   announce.sh <releases.json>
# Needs GH_TOKEN (allowed to write issues).
set -eu
releases=$1
issues=$(gh issue list --state all --limit 1000 --json number,title,state,body)
n=$(jq length "$releases")
i=0
while [ "$i" -lt "$n" ]; do
  title=$(jq -r ".[$i].title" "$releases")
  body=$(jq -r ".[$i].body" "$releases")
  i=$((i + 1))
  found=$(printf '%s\n' "$issues" | jq -c --arg t "$title" '[.[] | select(.title == $t)][0] // empty')
  if [ -z "$found" ]; then
    echo "$title: $(gh issue create --title "$title" --body "$body")"
  elif [ "$(printf '%s\n' "$found" | jq -r .state)" != OPEN ]; then
    echo "$title: closed, left alone"
  elif [ "$(printf '%s\n' "$found" | jq -r .body)" = "$body" ]; then
    echo "$title: up to date"
  else
    gh issue edit "$(printf '%s\n' "$found" | jq -r .number)" --body "$body" >/dev/null
    echo "$title: updated"
  fi
done
