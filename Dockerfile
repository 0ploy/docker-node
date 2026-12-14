# Node.js from Alpine's packages with npm and pnpm, bash, git, curl and
# zpinit as the entrypoint. Built by scripts/build.sh with the pins from
# pins.env; the installed packages must match locks/<version>.txt.
ARG ALPINE_IMAGE
ARG ZPINIT_IMAGE

FROM ${ZPINIT_IMAGE} AS zpinit

FROM ${ALPINE_IMAGE}
ARG NODE
ARG PNPM_VERSION
ARG PNPM_INTEGRITY
ARG VERIFY=1

RUN --mount=type=bind,source=locks,target=/tmp/locks <<'EOF'
set -eu
# Alpine's stable branch has the LTS release as nodejs (in main, updated for
# two years), the newest as nodejs-current. Each version is built on the
# Alpine series (ALPINE_IMAGE_<version> in pins.env) that has it as nodejs.
case "$NODE" in
  24) node=nodejs ;;
  26) node=nodejs ;;
  *) echo "no package for Node.js $NODE" >&2; exit 1 ;;
esac
apk upgrade --no-cache
apk add --no-cache bash ca-certificates curl git icu-data-full $node npm

if [ "$VERIFY" = 1 ]; then
  apk info -v 2>/dev/null | sort >/tmp/installed
  diff -u "/tmp/locks/$NODE.txt" /tmp/installed || {
    echo "the installed packages differ from locks/$NODE.txt" >&2; exit 1; }
  rm /tmp/installed
fi

# pnpm from the npm registry, checked against the pinned integrity.
cd /tmp
wget -q "https://registry.npmjs.org/pnpm/-/pnpm-$PNPM_VERSION.tgz"
sum=$(node -e 'const c = require("crypto"), f = require("fs");
  process.stdout.write("sha512-" + c.createHash("sha512").update(f.readFileSync(process.argv[1])).digest("base64"))' \
  "pnpm-$PNPM_VERSION.tgz")
[ "$sum" = "$PNPM_INTEGRITY" ] || { echo "pnpm-$PNPM_VERSION.tgz: integrity mismatch" >&2; exit 1; }
npm install -g --no-audit --no-fund --ignore-scripts "./pnpm-$PNPM_VERSION.tgz"
rm -rf "pnpm-$PNPM_VERSION.tgz" /root/.npm
EOF

COPY --from=zpinit /usr/local/bin/zpinit /usr/local/bin/zpctl /usr/local/bin/

ENTRYPOINT ["zpinit"]
