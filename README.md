# docker-node

Node.js images for development with [zdev](https://github.com/0ploy/zdev),
the Docker-based local development environment: small, with what most
projects need, and nothing to build yourself.

```
ghcr.io/0ploy/node:24
```

All tags: [ghcr.io/0ploy/node](https://github.com/orgs/0ploy/packages/container/package/node)

| Tag | Points to |
|---|---|
| `24` | the newest build of Node.js 24 |
| `24.22.3` | the newest build of Node.js 24.22.3 |
| `24.22.3-1` | one build; never changes |
| `latest` | the newest build of the newest version |

Versions: 24 and 26 (both LTS). Architectures: amd64, arm64.

## What's inside

- Node.js from Alpine's packages, with full ICU (every locale)
- npm and pnpm
- bash, git, curl
- [zpinit](https://github.com/0ploy/zpinit) as the entrypoint

## Use with zdev

Without a command the container runs zpinit, which supervises the services in
`/etc/zpinit/services/`. Mount your project's service files there and you
need no Dockerfile. A dev server, for example:

```toml
# .zdev/zpinit/services/10_dev.toml
command = ["pnpm", "dev", "--host", "0.0.0.0", "--port", "3000"]
cwd = "/app"
```

```yaml
# .zdev/config.yaml
services:
  app:
    image: ghcr.io/0ploy/node:24
    volumes:
      - ${PROJECTPATH}:/app
      - ${PROJECTPATH}/.zdev/zpinit:/etc/zpinit
    routing:
      port: 3000
```

With a command (`docker run ghcr.io/0ploy/node:24 node -v`) zpinit runs that
instead.

## Updates

The images are rebuilt when Alpine, its packages, pnpm or zpinit release an
update. Every build has a provenance attestation:

```
gh attestation verify oci://ghcr.io/0ploy/node:24 --repo 0ploy/docker-node
```

## License

The files in this repository are MIT licensed. The images contain software
under its own licenses: see [NOTICE](NOTICE).
