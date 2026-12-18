#!/usr/bin/env python3
"""Upstream tracking and release planning for the images.

  check [--cooldown-days N]   update pins.env and locks/ to what upstream has
                              now, past each cooldown; print the proposal as
                              JSON ({} when there is nothing to propose)
  validate                    pins.env and locks/ are well-formed
  verify-change <base pins>   every pin that differs from <base pins> is an
                              upgrade that exists upstream as pinned
  inputs <version>            hash of everything the image is built from
  plan                        JSON list of the versions to release: those
                              whose inputs differ from their latest tag's
  versions                    JSON list of all versions
  releases                    JSON list of the issues to open for upstream
                              release lines newer than VERSIONS that Alpine
                              packages
  name                        the image's name in the registry

pins.env holds the images and files every version is built from, locks/
the Alpine packages each version installs. Alpine's repositories keep only
the newest build of a package, so a lock can't select versions: it records
what the build installs, the build refuses anything else, and a change
reaches the images only through a pull request that changes the lock.
"""
import datetime
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PINS = os.path.join(ROOT, "pins.env")
LOCKS = os.path.join(ROOT, "locks")

VERSIONS = ["24", "26"]
NAME = "node"
# The package whose version names the image (nodejs-24.22.3-r0 → 24.22.3);
# the Dockerfile installs the same. Each version has its own Alpine series
# (ALPINE_IMAGE_<version> in pins.env), chosen so the version is nodejs: in
# main, which Alpine updates for two years, not only until its next release.
PACKAGES = {"24": "nodejs", "26": "nodejs"}
MAIN_PACKAGE = PACKAGES.get
LABEL = "Node.js"
# The Alpine repositories (x86_64) a new release line's package comes from:
# nodejs is in main, nodejs-current in community.
ALPINE_REPOS = ["main", "community"]
# What adding a release line takes, for its issue.
ADD_STEPS = """To add it:

- [ ] add `"{v}"` to `VERSIONS` in scripts/images.py
- [ ] add `ALPINE_IMAGE_{v}` to pins.env: the Alpine series that packages it (table above), as `nodejs` if one does
- [ ] set its package in `PACKAGES` in scripts/images.py and the Dockerfile's `case`
- [ ] run `python3 scripts/images.py check` (needs Docker) to write `locks/{v}.txt`
- [ ] add {v} to the README's versions"""

# Days a release must be public before it is proposed. Not for Alpine's
# packages: Alpine keeps only the newest build of each, so once a newer one
# is out the lock's can't be installed, and waiting would only keep the
# builds broken. A package build is proposed once Alpine has it for every
# architecture the images are built for, so the lock fits both builders.
COOLDOWN_DAYS = {"alpine": 3, "pnpm": 3, "zpinit": 0}
# Those architectures, and the repositories the images install from.
ARCHES = ["x86_64", "aarch64"]
LOCK_REPOS = ["main", "community"]

# Each version's Alpine image, then what all versions share.
ALPINE_PINS = {v: f"ALPINE_IMAGE_{v}" for v in VERSIONS}
PIN_SHAPES = {
    **{k: r"alpine:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}" for k in ALPINE_PINS.values()},
    "ZPINIT_IMAGE": r"ghcr\.io/0ploy/zpinit:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}",
    "PNPM_VERSION": r"\d+\.\d+\.\d+",
    "PNPM_INTEGRITY": r"sha512-[A-Za-z0-9+/]{86}==",
}

UA = {"User-Agent": "docker-images-upstream-check"}


def log(*a):
    print(*a, file=sys.stderr)


def get(url, attempts=4, headers=None):
    """GET with retries: runners and registries have short network hiccups."""
    h = dict(UA, **(headers or {}))
    for i in range(attempts):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=60) as r:
                return r.read()
        except (OSError, urllib.error.URLError) as e:
            if i == attempts - 1:
                raise SystemExit(f"{url}: {e}")
            log(f"{url}: {e}, retrying")
            time.sleep(5 * (i + 1))


def github(path):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return json.loads(get("https://api.github.com" + path, headers=headers))


def vtuple(v):
    return tuple(int(x) for x in v.split("."))


def parse_time(s):
    """2026-11-08T14:24:43.040363Z → aware datetime (Python 3.9's
    fromisoformat takes neither Z nor fractions of other lengths)."""
    return datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", s).replace("Z", "+00:00"))


def age_days(when):
    return (datetime.datetime.now(datetime.timezone.utc) - when).total_seconds() / 86400


# pins.env

def read_pins(path=PINS):
    pins = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                k, _, v = line.partition("=")
                pins[k] = v
    return pins


def write_pins(pins):
    with open(PINS) as f:
        lines = f.read().splitlines()
    out = []
    for line in lines:
        k = line.partition("=")[0]
        out.append(f"{k}={pins[k]}" if not line.startswith("#") and k in pins else line)
    with open(PINS, "w") as f:
        f.write("\n".join(out) + "\n")


def split_image(ref):
    """repo, tag, digest of repo:tag@sha256:..."""
    name, _, digest = ref.partition("@")
    repo, _, tag = name.rpartition(":")
    return repo, tag, digest


def image_digest(ref):
    """The registry's digest for ref, from the manifest's own bytes."""
    for i in range(4):
        r = subprocess.run(["docker", "buildx", "imagetools", "inspect", "--raw", ref], capture_output=True)
        if r.returncode == 0:
            return "sha256:" + hashlib.sha256(r.stdout).hexdigest()
        log(f"{ref}: {r.stderr.decode().strip()}, retrying")
        time.sleep(5 * (i + 1))
    raise SystemExit(f"{ref}: not found")


# upstream sources

def alpine_latest(series):
    """(version, pushed) of the newest x.y.z tag of the series on Docker Hub."""
    data = json.loads(get(f"https://hub.docker.com/v2/repositories/library/alpine/tags?page_size=100&name={series}."))
    tags = [(t["name"], t["tag_last_pushed"]) for t in data["results"]
            if re.fullmatch(re.escape(series) + r"\.\d+", t["name"])]
    if not tags:
        raise SystemExit(f"no alpine {series}.x tags")
    name, pushed = max(tags, key=lambda t: vtuple(t[0]))
    return name, parse_time(pushed)


def zpinit_latest():
    r = github("/repos/0ploy/zpinit/releases/latest")
    return r["tag_name"].lstrip("v"), parse_time(r["published_at"])


def pnpm_release(version="latest"):
    """(version, published, integrity) of a pnpm release on the npm registry."""
    meta = json.loads(get("https://registry.npmjs.org/pnpm"))
    v = meta["dist-tags"]["latest"] if version == "latest" else version
    if v not in meta["versions"]:
        raise SystemExit(f"pnpm {v}: not on the registry")
    return v, parse_time(meta["time"][v]), meta["versions"][v]["dist"]["integrity"]


def new_lines():
    """[(major, newest release)] of Node.js's even majors (the ones that
    become LTS) newer than the newest in VERSIONS that have a release, from
    nodejs.org."""
    newest = max(int(v) for v in VERSIONS)
    found = {}
    for r in json.loads(get("https://nodejs.org/dist/index.json")):
        m = re.fullmatch(r"v((\d+)\.\d+\.\d+)", r["version"])
        if m and int(m.group(2)) > newest and int(m.group(2)) % 2 == 0:
            major, v = m.group(2), m.group(1)
            if major not in found or vtuple(v) > vtuple(found[major]):
                found[major] = v
    return sorted(found.items(), key=lambda f: int(f[0]))


def alpine_package(line, index):
    """The package-version in an Alpine index that installs the major, or None."""
    for p in ("nodejs", "nodejs-current"):
        if index.get(p, "").split(".")[0] == line:
            return f"{p}-{index[p]}"
    return None


def apk_records(text):
    """The records of an APKINDEX or /lib/apk/db/installed: [{field: value}]."""
    records = []
    for block in text.split("\n\n"):
        f = dict(l.split(":", 1) for l in block.splitlines() if len(l) > 2 and l[1] == ":")
        if "P" in f:
            records.append(f)
    return records


def alpine_series(ref):
    """alpine:3.24.4@sha256:... → 3.24"""
    return ".".join(split_image(ref)[1].split(".")[:2])


def alpine_branches():
    """[(label, path)] of the Alpine branches a release line can come from:
    the pinned series, the newest stable one and edge."""
    pins = read_pins()
    pinned = sorted({alpine_series(pins[k]) for k in ALPINE_PINS.values()}, key=vtuple)
    y = get("https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/x86_64/latest-releases.yaml").decode()
    stable = re.search(r"version: (\d+\.\d+)", y).group(1)
    out = [(f"{series} (pinned)", f"v{series}") for series in pinned]
    if stable not in pinned:
        out.append((stable, f"v{stable}"))
    return out + [("edge", "edge")]


_INDEXES = {}


def alpine_index(path, repos, arch="x86_64"):
    """{package: version} of repositories of an Alpine branch."""
    key = (path, tuple(repos), arch)
    if key not in _INDEXES:
        _INDEXES[key] = _alpine_index(path, repos, arch)
    return _INDEXES[key]


def _alpine_index(path, repos, arch):
    pkgs = {}
    for repo in repos:
        data = get(f"https://dl-cdn.alpinelinux.org/alpine/{path}/{repo}/{arch}/APKINDEX.tar.gz")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            text = t.extractfile("APKINDEX").read().decode()
        pkgs.update((f["P"], f["V"]) for f in apk_records(text))
    return pkgs


# locks

def lock_path(version):
    return os.path.join(LOCKS, version + ".txt")


def read_lock(version):
    try:
        with open(lock_path(version)) as f:
            return f.read().split()
    except FileNotFoundError:
        return []


def resolve(version):
    """{package-version: build time} the image installs today, built with
    the current pins.env on this machine's architecture."""
    tag = f"resolve-{NAME}:{version}"
    subprocess.run([os.path.join(ROOT, "scripts", "build.sh"), version, "--resolve", tag], check=True)
    db = subprocess.run(["docker", "run", "--rm", "--entrypoint", "cat", tag, "/lib/apk/db/installed"],
                        capture_output=True, text=True, check=True).stdout
    subprocess.run(["docker", "rmi", "-f", tag], capture_output=True)
    return {f"{f['P']}-{f['V']}": datetime.datetime.fromtimestamp(int(f["t"]), datetime.timezone.utc)
            for f in apk_records(db)}


def package_name(entry):
    """libcurl-8.23.0-r0 → libcurl"""
    return re.sub(r"-\d[^-]*-r\d+$", "", entry)


def not_on_every_arch(entries, series):
    """The package-versions among entries that Alpine's index of the series
    doesn't have for one of ARCHES, with that architecture. A lock fits both
    builders only if this is empty for all of it: an entry the lock keeps can
    be gone on the other architecture as well as a new one be missing there."""
    missing = []
    for arch in ARCHES:
        index = alpine_index(f"v{series}", LOCK_REPOS, arch)
        for e in entries:
            name = package_name(e)
            if index.get(name) != e[len(name) + 1:]:
                missing.append(f"{e} ({arch})")
    return sorted(missing)


def image_version(version, lock=None):
    main = MAIN_PACKAGE(version)
    for e in lock if lock is not None else read_lock(version):
        if package_name(e) == main:
            return re.match(r".*-(\d+\.\d+\.\d+)[^-]*-r\d+$", e).group(1)
    raise SystemExit(f"no {main} in locks/{version}.txt")


def lock_diff(old, new):
    o = {package_name(e): e for e in old}
    n = {package_name(e): e for e in new}
    lines = []
    for p in sorted(set(o) | set(n)):
        if o.get(p) != n.get(p):
            a = o[p][len(p) + 1:] if p in o else "(new)"
            b = n[p][len(p) + 1:] if p in n else "(removed)"
            lines.append(f"{p} {a} → {b}")
    return lines


# commands

def check(cooldown_override=None):
    def cooldown(kind):
        return COOLDOWN_DAYS[kind] if cooldown_override is None else cooldown_override

    pins = read_pins()
    new = dict(pins)
    changes, review = [], False

    for v, k in ALPINE_PINS.items():
        repo, tag, digest = split_image(pins[k])
        latest, pushed = alpine_latest(alpine_series(pins[k]))
        d = image_digest(f"alpine:{latest}")
        if (latest, d) != (tag, digest):
            if age_days(pushed) >= cooldown("alpine"):
                new[k] = f"alpine:{latest}@{d}"
                changes.append(f"Alpine image for {v} {tag} → {latest} (pushed {pushed:%Y-%m-%d})")
            else:
                log(f"alpine {latest}: pushed {pushed:%Y-%m-%d %H:%M}, inside the cooldown")

    repo, tag, digest = split_image(pins["ZPINIT_IMAGE"])
    latest, published = zpinit_latest()
    if vtuple(latest) > vtuple(tag) and age_days(published) >= cooldown("zpinit"):
        new["ZPINIT_IMAGE"] = f"{repo}:{latest}@{image_digest(f'{repo}:{latest}')}"
        changes.append(f"zpinit {tag} → {latest} (published {published:%Y-%m-%d})")
        review |= vtuple(latest)[0] != vtuple(tag)[0]

    cur = pins["PNPM_VERSION"]
    latest, published, integrity = pnpm_release()
    if vtuple(latest) > vtuple(cur):
        if age_days(published) >= cooldown("pnpm"):
            new["PNPM_VERSION"], new["PNPM_INTEGRITY"] = latest, integrity
            changes.append(f"pnpm {cur} → {latest} (published {published:%Y-%m-%d})")
            review |= vtuple(latest)[0] != vtuple(cur)[0]
        else:
            log(f"pnpm {latest}: published {published:%Y-%m-%d %H:%M}, inside the cooldown")

    if new != pins:
        write_pins(new)
    details, locks = [], {}
    for v in VERSIONS:
        old = read_lock(v)
        found = resolve(v)
        lock = sorted(found)
        if lock == old:
            continue
        lagging = not_on_every_arch(lock, alpine_series(new[ALPINE_PINS[v]]))
        if lagging:
            log(f"{v}: {', '.join(lagging)} not in Alpine for every architecture (one builder is behind); nothing proposed")
            write_pins(pins)
            return {}
        if not image_version(v, lock).startswith(v + "."):
            raise SystemExit(f"{v}: Alpine now installs {image_version(v, lock)}")
        locks[v] = lock
        details.append(f"**{NAME} {v}**\n" + "\n".join(f"- {l}" for l in lock_diff(old, lock)))
    for v, lock in locks.items():
        with open(lock_path(v), "w") as f:
            f.write("\n".join(lock) + "\n")
    if locks:
        changes.append("Alpine packages for " + ", ".join(locks))
    if not changes:
        return {}
    title = "Update " + "; ".join(c.split(" (")[0] for c in changes)
    if len(title) > 100:
        title = "Update upstream: " + ", ".join(c.split(" ")[0] for c in changes)
    return {"title": title, "review": review,
            "body": "\n".join(f"- {c}" for c in changes) + ("\n\n" + "\n\n".join(details) if details else "")}


def releases():
    """An issue for each upstream release line newer than VERSIONS that an
    Alpine branch packages: [{title, body, available}], available naming
    those branches. Until one does, the line can't be added: no issue."""
    lines = new_lines()
    if not lines:
        return []
    branches = [(label, alpine_index(path, ALPINE_REPOS)) for label, path in alpine_branches()]
    out = []
    for line, newest in lines:
        packages = [(label, alpine_package(line, index)) for label, index in branches]
        available = ", ".join(label for label, p in packages if p)
        if not available:
            log(f"{LABEL} {line}: released ({newest}), not in Alpine yet")
            continue
        rows = "\n".join(f"| Alpine {label} | {p or 'not yet'} |" for label, p in packages)
        out.append({"title": f"{LABEL} {line} is in Alpine", "available": available, "body": f"""\
{LABEL} {line} is released and Alpine packages it; the images have {", ".join(VERSIONS)}.

| Branch | Package |
|---|---|
{rows}

{ADD_STEPS.format(v=line)}

The Upstream workflow (`scripts/images.py releases`) keeps this issue current while it is open, and comments when another Alpine branch packages {LABEL} {line}. Close it to leave {LABEL} {line} out: a closed issue stays closed.

<!-- available: {available} -->"""})
        log(f"{LABEL} {line}: in Alpine {available}")
    return out


def validate():
    pins = read_pins()
    if set(pins) != set(PIN_SHAPES):
        raise SystemExit(f"pins.env must set exactly {', '.join(PIN_SHAPES)}")
    for k, shape in PIN_SHAPES.items():
        if not re.fullmatch(shape, pins[k]):
            raise SystemExit(f"pins.env: {k}={pins[k]} doesn't look like {shape}")
    for v in VERSIONS:
        lock = read_lock(v)
        if not lock or lock != sorted(set(lock)):
            raise SystemExit(f"locks/{v}.txt: missing, unsorted or with duplicates")
        for e in lock:
            if not re.fullmatch(r"[a-z0-9][a-z0-9._+-]*-\d[^-\s]*-r\d+", e):
                raise SystemExit(f"locks/{v}.txt: {e} is not a package-version")
        image_version(v)
    readme_examples()
    extra = set(os.listdir(LOCKS)) - {v + ".txt" for v in VERSIONS}
    if extra:
        raise SystemExit(f"locks/: no version for {', '.join(sorted(extra))}")


def readme_examples():
    """The README's examples (image references and the tag table) show the
    newest version, so adding a version means updating them."""
    latest = VERSIONS[-1]
    with open(os.path.join(ROOT, "README.md")) as f:
        text = f.read()
    tags = re.findall(r"ghcr\.io/0ploy/" + NAME + r":([0-9][^\s`]*)", text)
    tags += re.findall(r"^\| `([0-9][^`]*)` \|", text, re.M)
    stale = sorted({t for t in tags if t != latest and not t.startswith(latest + ".")})
    if stale:
        raise SystemExit(f"README.md: examples use {', '.join(stale)}; show {latest}, the newest version")


def verify_change(base_path):
    """A pin that changed must be an upgrade that exists upstream as pinned:
    the image digest is the registry's for that tag, pnpm's integrity is
    the registry's integrity for that pnpm version."""
    base, pins = read_pins(base_path), read_pins()
    for k in (*ALPINE_PINS.values(), "ZPINIT_IMAGE"):
        if pins[k] == base.get(k):
            continue
        repo, tag, digest = split_image(pins[k])
        if k not in base:
            # A new version's Alpine image (or one renamed): it must exist as pinned.
            if image_digest(f"{repo}:{tag}") != digest:
                raise SystemExit(f"{k}: {digest} is not {repo}:{tag}")
            log(f"{k}: new, {tag}: ok")
            continue
        brepo, btag, _ = split_image(base[k])
        if repo != brepo:
            raise SystemExit(f"{k}: {brepo} → {repo}: another image")
        if vtuple(tag) < vtuple(btag):
            raise SystemExit(f"{k}: {btag} → {tag} is a downgrade")
        if image_digest(f"{repo}:{tag}") != digest:
            raise SystemExit(f"{k}: {digest} is not {repo}:{tag}")
        log(f"{k}: {btag} → {tag}: ok")
    if (pins["PNPM_VERSION"], pins["PNPM_INTEGRITY"]) != (base["PNPM_VERSION"], base["PNPM_INTEGRITY"]):
        v, bv = pins["PNPM_VERSION"], base["PNPM_VERSION"]
        if vtuple(v) < vtuple(bv):
            raise SystemExit(f"pnpm: {bv} → {v} is a downgrade")
        if pnpm_release(v)[2] != pins["PNPM_INTEGRITY"]:
            raise SystemExit(f"PNPM_INTEGRITY is not that of pnpm {v} on the registry")
        log(f"pnpm: {bv} → {v}: ok")


def inputs(version):
    """Hash of the Dockerfile, the pins the version is built with (not the
    other versions' Alpine images) and its lock."""
    others = {k for v, k in ALPINE_PINS.items() if v != version}
    pins = "".join(f"{k}={p}\n" for k, p in sorted(read_pins().items()) if k not in others).encode()
    h = hashlib.sha256()
    for rel in ("Dockerfile", "pins", f"locks/{version}.txt"):
        if rel == "pins":
            data = pins
        else:
            with open(os.path.join(ROOT, rel), "rb") as f:
                data = f.read()
        h.update(f"{rel} {len(data)}\n".encode() + data)
    return h.hexdigest()


def plan():
    """The versions to release: {version, full, tag, inputs} for each whose
    inputs differ from its newest tag <full>-<n>'s (the tag's message)."""
    out = []
    for v in VERSIONS:
        full, want = image_version(v), inputs(v)
        names = subprocess.run(["git", "-C", ROOT, "tag", "-l", f"{full}-*"],
                               capture_output=True, text=True, check=True).stdout.split()
        latest, n = None, 0
        for t in names:
            m = re.fullmatch(re.escape(full) + r"-(\d+)", t)
            if m and int(m.group(1)) > n:
                msg = subprocess.run(["git", "-C", ROOT, "tag", "-l", "--format=%(contents)", t],
                                     capture_output=True, text=True, check=True).stdout
                found = re.search(r"^inputs: ([0-9a-f]{64})$", msg, re.M)
                n, latest = int(m.group(1)), found and found.group(1)
        if latest == want:
            log(f"{NAME} {v} ({full}): unchanged since {full}-{n}")
            continue
        out.append({"version": v, "full": full, "tag": f"{full}-{n + 1}", "inputs": want})
        log(f"{NAME} {v}: release {full}-{n + 1}")
    return out


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else ""
    if cmd == "check":
        days = float(args[2]) if len(args) == 3 and args[1] == "--cooldown-days" else None
        print(json.dumps(check(days), indent=2))
    elif cmd == "validate":
        validate()
    elif cmd == "verify-change" and len(args) == 2:
        verify_change(args[1])
    elif cmd == "inputs" and len(args) == 2:
        print(inputs(args[1]))
    elif cmd == "plan":
        print(json.dumps(plan()))
    elif cmd == "name":
        print(NAME)
    elif cmd == "versions":
        print(json.dumps(VERSIONS))
    elif cmd == "releases":
        print(json.dumps(releases(), indent=2))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
