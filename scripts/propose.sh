#!/bin/sh
# Opens (or updates) the pull request for scripts/images.py check's proposal
# on the branch upstream/refresh. It gets auto-merge unless it needs a review
# (a new major version): pins.env and locks/ have no code owner, so CI, which
# checks each pin against its source, is the only gate.
#   propose.sh <proposal.json>
# Needs GH_TOKEN (a GitHub App's: pull requests opened with GITHUB_TOKEN
# don't run CI) and a checkout that can push with it.
set -eu
proposal=$1
title=$(jq -r '.title // empty' "$proposal")
[ -n "$title" ] || { echo "nothing to propose"; exit 0; }
review=$(jq -r .review "$proposal")
branch=upstream/refresh

git checkout -q -B "$branch"
git add pins.env locks
git commit -q -m "$title"
if git fetch -q origin "$branch" 2>/dev/null && git diff --quiet FETCH_HEAD HEAD -- pins.env locks; then
  echo "$title: already proposed"
  exit 0
fi
git push -q -f origin "$branch"

if [ "$review" = true ]; then
  gate="A new major version: **needs a review**, so this one doesn't merge by itself."
else
  gate="Merges by itself once CI (build and smoke tests on both architectures) passes; the merge releases the images that change."
fi
body="$(jq -r .body "$proposal")

Each update is older than its cooldown in scripts/images.py. CI checks every changed pin against its source.

$gate"
pr=$(gh pr list --head "$branch" --state open --json number --jq '.[0].number // empty')
if [ -n "$pr" ]; then
  gh pr edit "$pr" --title "$title" --body "$body"
else
  pr=$(gh pr create --base main --head "$branch" --title "$title" --body "$body" | sed 's|.*/||')
fi
[ "$review" = true ] || gh pr merge "$pr" --auto --squash
echo "$title: #$pr"
