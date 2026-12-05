#!/bin/sh
# Smoke-tests an image the way zdev uses it: the tools as a non-root user (as
# in an agent sandbox), zpinit as PID 1 (as root, the image's user, like a
# zdev service) supervising the project's mounted services.
#   test.sh <image> <version>
# Needs docker and network (npm, pnpm and git fetch packages).
set -eu
image=$1 version=$2
root=$(cd "$(dirname "$0")/.." && pwd)
want=$(sed -n "s/^nodejs\(-current\)\{0,1\}-\($version\.[0-9.]*\)-r[0-9]*$/\2/p" "$root/locks/$version.txt")
[ -n "$want" ] || { echo "no Node.js $version in locks/$version.txt" >&2; exit 1; }
pnpm=$(sed -n 's/^PNPM_VERSION=//p' "$root/pins.env")

echo ">>> tools"
docker run --rm --user 1000:1000 -e HOME=/tmp -e WANT="$want" -e PNPM="$pnpm" --entrypoint sh "$image" -euc '
  v=$(node -v)
  [ "$v" = "v$WANT" ] || { echo "node reports $v, want $WANT"; exit 1; }
  v=$(pnpm -v)
  [ "$v" = "$PNPM" ] || { echo "pnpm reports $v, want $PNPM"; exit 1; }
  npm -v >/dev/null
  v=$(node -e "console.log((1234.5).toLocaleString(\"de-DE\"))")
  [ "$v" = "1.234,5" ] || { echo "no full ICU: de-DE formats 1234.5 as $v"; exit 1; }
  bash -c "a=(1 2); [[ \${#a[@]} -eq 2 ]]"
  git --version >/dev/null && curl -fsS -o /dev/null https://github.com/
  cd /tmp && git clone -q --depth 1 https://github.com/madler/zlib.git r
  mkdir a b
  (cd a && npm init -y >/dev/null && npm install --silent --no-audit --no-fund is-number && node -e "require(\"is-number\")")
  (cd b && pnpm init >/dev/null && pnpm add --silent is-number && node -e "require(\"is-number\")")'

echo ">>> zpinit with a mounted service: node http server"
work=$(mktemp -d)
name=node-test-$$
trap 'docker rm -f "$name" >/dev/null 2>&1; rm -rf "$work"' EXIT
mkdir -p "$work/zpinit/services" "$work/app"
echo 'require("http").createServer((q, r) => r.end("hello " + process.version)).listen(8000)' >"$work/app/server.js"
cat >"$work/zpinit/services/10_web.toml" <<'TOML'
command = ["node", "/app/server.js"]
[ready]
command = ["curl", "-fsS", "-o", "/dev/null", "http://127.0.0.1:8000/"]
TOML
chmod -R a+rX "$work"
docker run -d --name "$name" -v "$work/zpinit:/etc/zpinit:ro" -v "$work/app:/app:ro" "$image" >/dev/null
for _ in $(seq 1 30); do
  out=$(docker exec "$name" curl -fsS http://127.0.0.1:8000/ 2>/dev/null) && break
  sleep 1
done
[ "${out:-}" = "hello v$want" ] || { docker logs "$name"; echo "web service answered: ${out:-nothing}"; exit 1; }
docker exec "$name" zpctl status | grep -q web
echo "node $version ($want): ok"
