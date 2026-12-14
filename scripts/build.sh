#!/bin/sh
# Builds the image for one Node.js version on this machine's architecture.
#   build.sh <version> <tag>          load it into docker as <tag>
#   build.sh <version> --push <repo>  push it by digest, print the digest
#   build.sh <version> --resolve <tag>
#       like the first, but without the lock check: what the lock should be
set -eu
version=$1 mode=$2 target=${3:-}
root=$(cd "$(dirname "$0")/.." && pwd)
pin() { sed -n "s/^$1=//p" "$root/pins.env"; }
alpine=$(pin "ALPINE_IMAGE_$version")
[ -n "$alpine" ] || { echo "pins.env: no ALPINE_IMAGE_$version" >&2; exit 1; }

set -- --build-arg NODE="$version" \
  --build-arg ALPINE_IMAGE="$alpine" \
  --build-arg ZPINIT_IMAGE="$(pin ZPINIT_IMAGE)" \
  --build-arg PNPM_VERSION="$(pin PNPM_VERSION)" \
  --build-arg PNPM_INTEGRITY="$(pin PNPM_INTEGRITY)" \
  --provenance=false --sbom=false "$root"
case "$mode" in
  --push)
    meta=$(mktemp)
    docker buildx build --label org.opencontainers.image.source="https://github.com/${GITHUB_REPOSITORY:-0ploy/docker-node}" \
      --output "type=image,name=$target,push-by-digest=true,name-canonical=true,push=true" \
      --metadata-file "$meta" "$@" >&2
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["containerimage.digest"])' "$meta"
    rm -f "$meta" ;;
  --resolve) docker buildx build -q --load -t "$target" --build-arg VERIFY=0 "$@" >/dev/null ;;
  *) docker buildx build --load -t "$mode" "$@" ;;
esac
