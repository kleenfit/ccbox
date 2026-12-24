"""Read release metadata and render context-free Docker builds for installed clients."""
from datetime import date
import http.client
import json
import re
from urllib.parse import urlsplit


_NPM = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex"}
_BIN = "/usr/local/bin/"
ROOTS = {
    **{k: (_BIN + k, "/usr/local/lib/node_modules/" + v) for k, v in _NPM.items()},
    "agy": (_BIN + "agy",),
    "cursor": (_BIN + "cursor-agent", "/opt/cursor-agent"),
}
_CPU = {"amd64": "x64", "arm64": "arm64"}
_MANIFEST = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests"
_GOOGLE = "https://storage.googleapis.com/antigravity-public/antigravity-cli"
_CURSOR = "https://downloads.cursor.com/lab"
_ARCHIVE = "agent-cli-package.tar.gz"


def valid_version(agent, version):
    """Only concrete stable releases. Cursor includes the release commit."""
    if not isinstance(version, str) or not isinstance(agent, str) or agent not in ROOTS:
        return False
    if agent != "cursor":
        part = r"(?:0|[1-9][0-9]{0,8})"
        return re.fullmatch(rf"{part}\.{part}\.{part}", version) is not None
    if not re.fullmatch(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[a-f0-9]{7,40}", version):
        return False
    try:
        date.fromisoformat(version[:10].replace(".", "-"))
        return True
    except ValueError:
        return False


def _read(url, limit=256 * 1024):
    # Fixed HTTPS origins only. No redirects, credentials, cookies or local cache.
    target = urlsplit(url)
    connection = http.client.HTTPSConnection(target.hostname, timeout=8)
    try:
        connection.request("GET", target.path)
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"{target.hostname} returned HTTP {response.status}")
            body = response.read(limit + 1)
            if len(body) > limit or response.length:
                raise RuntimeError("Incomplete or oversized release metadata")
            return body.decode("utf-8")
    except (OSError, ValueError, http.client.HTTPException):
        raise RuntimeError(f"Cannot read release metadata from {target.hostname}") from None
    finally:
        connection.close()


def _metadata(url, agent):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    try:
        data = json.loads(_read(url), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise RuntimeError(f"Invalid {agent} release metadata") from None
    if not isinstance(data, dict) or not valid_version(agent, data.get("version")):
        raise RuntimeError(f"Invalid {agent} release version")
    return data


def _agy_url(arch, version, build):
    platform = "linux-arm" if arch == "arm64" else "linux-x64"
    return f"{_GOOGLE}/{version}-{build}/{platform}/cli_linux_{_CPU[arch]}.tar.gz"


def _agy(arch):
    data = _metadata(f"{_MANIFEST}/linux_{arch}.json", "agy")
    version, url, digest = (data.get(key) for key in ("version", "url", "sha512"))
    match = re.search(r"-([0-9]{16})/", url) if isinstance(url, str) else None
    if not match or url != _agy_url(arch, version, match[1]):
        raise RuntimeError("Unexpected Antigravity release URL")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{128}", digest):
        raise RuntimeError("Missing or invalid Antigravity SHA-512")
    return version, url, digest.lower()


def _check(agent, arch):
    if not isinstance(agent, str) or agent not in ROOTS or arch not in ("arm64", "amd64"):
        raise ValueError("Unknown client or unsupported Linux architecture")


def latest(agent, arch):
    """Query only the requested upstream. Never execute the Cursor installer."""
    _check(agent, arch)
    if agent in _NPM:
        name = _NPM[agent]
        data = _metadata(f"https://registry.npmjs.org/{name}/latest", agent)
        if data.get("name") != name:
            raise RuntimeError("Unexpected npm package")
        return data["version"]
    if agent == "agy":
        return _agy(arch)[0]
    urls = re.findall(r"^DOWNLOAD_URL=(.*)$", _read("https://cursor.com/install"), re.M)
    if len(urls) == 1:
        match = re.fullmatch(r'"https://downloads\.cursor\.com/lab/([^/]+)/'
                             r'\$\{OS\}/\$\{ARCH\}/agent-cli-package\.tar\.gz"', urls[0])
        if match and valid_version(agent, match[1]):
            return match[1]
    raise RuntimeError("Unknown Cursor CLI release format")


def _archive(agent, arch, version, sha256, agy_build):
    if agent == "cursor":
        url = f"{_CURSOR}/{version}/linux/{_CPU[arch]}/{_ARCHIVE}"
        if sha256 is None:
            raw = _read(url + ".sha256", 4096)
            match = re.fullmatch(r"([a-fA-F0-9]{64})(?:[ \t]+\*?agent-cli-package\.tar\.gz)?",
                                 raw.strip(" \t\r\n"))
            if not match:
                raise RuntimeError("Missing or invalid Cursor CLI SHA-256")
            sha256 = match[1].lower()
        return url, [sha256]
    if agy_build is not None:
        if not isinstance(agy_build, str) or not re.fullmatch("[0-9]{16}", agy_build) or not sha256:
            raise ValueError("An explicit 16-digit Antigravity build requires SHA-256")
        return _agy_url(arch, version, agy_build), [sha256]
    current, url, digest = _agy(arch)
    if version != current:
        raise RuntimeError("Antigravity manifest version differs. Specify --agy-build and --sha256")
    return url, [digest, sha256] if sha256 else [digest]


def _run(commands, options=""):
    argv = ["/usr/bin/env", "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/tmp",
            "/bin/sh", "-euc", "\n".join(["cd /", "umask 022", 'test "$(id -u)" = 0', *commands])]
    return "RUN " + options + json.dumps(argv) + "\n"


def _validate_target(agent, arch, version, base):
    _check(agent, arch)
    if not valid_version(agent, version):
        raise ValueError("Expected a specific stable release")
    if not isinstance(base, str) or not re.fullmatch(r"ccbox:base-[0-9a-f]{24}", base):
        raise ValueError("Expected the local base tag")


def dockerfile(agent, arch, version, base, sha256=None, agy_build=None):
    """Render a single upgrade, including optional explicit archive pins."""
    _validate_target(agent, arch, version, base)
    fetch, install = _stages(agent, arch, version, base, "fetch", sha256, agy_build)
    return fetch + f"FROM {base}\n" + install


def batch_dockerfile(versions, arch, base):
    """Fetch each client from the same base and install in the given order in one image."""
    if not isinstance(versions, dict) or not versions:
        raise ValueError("Expected an ordered mapping of clients to specific releases")
    targets = list(versions.items())
    # Check every target before the first archive checksum or manifest request.
    for agent, version in targets:
        _validate_target(agent, arch, version, base)
    fetches, installs = [], []
    for agent, version in targets:
        fetch, install = _stages(agent, arch, version, base, f"fetch-{agent}")
        fetches.append(fetch)
        installs.append(install)
    return "".join(fetches) + f"FROM {base}\n" + "".join(installs)


def _stages(agent, arch, version, base, name, sha256=None, agy_build=None):
    """Keep downloads, npm side effects and caches outside the final stage."""
    if agy_build is not None and agent != "agy":
        raise ValueError("Only Antigravity accepts a build number")
    if sha256 is not None:
        if agent in _NPM or not isinstance(sha256, str) or not re.fullmatch("[0-9a-fA-F]{64}", sha256):
            raise ValueError("SHA-256 is a 64-digit hex archive digest for Antigravity or Cursor")
        sha256 = sha256.lower()

    binary = ROOTS[agent][0]
    fetch = [f'test "$(dpkg --print-architecture)" = {arch}', "cd /tmp"]
    finish = ['test "$(readlink -e /usr/local/bin)" = /usr/local/bin', f"rm -f {binary}"]
    stage = f"FROM {base} AS {name}\n"
    if agent in _NPM:
        source = dest = ROOTS[agent][1]
        entry = dest + ("/bin/claude.exe" if agent == "claude" else "/bin/codex.js")
        fetch += [f"rm -f {binary}", f"rm -rf {source}",
                  "npm install -g --prefix /usr/local --registry=https://registry.npmjs.org/ "
                  "--include=optional --ignore-scripts --no-fund --no-audit "
                  f"{_NPM[agent]}@{version}",
                  f"test -d {source}/node_modules/{_NPM[agent]}-linux-{_CPU[arch]}"]
        stage += _run(fetch)
        if agent == "claude":
            # The npm launcher is a placeholder until the package links its native dependency.
            stage += _run([f"chown -R dev:dev {source}",
                           f"setpriv --reuid=dev --regid=dev --init-groups -- node {source}/install.cjs"],
                          "--network=none ")
    else:
        url, hashes = _archive(agent, arch, version, sha256, agy_build)
        source = "/tmp/unpacked"
        fetch += ["status=$(curl -q -fsS --proto '=https' --connect-timeout 15 --max-time 600 "
                  f"-o archive -w '%{{http_code}}' {url})", 'test "$status" = 200']
        fetch += [f"echo '{digest}  archive' | sha{len(digest) * 4}sum --strict -c -" for digest in hashes]
        fetch += [f"mkdir {source}"]
        if agent == "agy":
            fetch += [f"tar -xOzf archive antigravity > {source}/agy", f"test -s {source}/agy"]
            finish += [f"install -o root -g root -m 0755 /tmp/agy {binary}"]
        else:
            fetch += [f"chown dev:dev {source}", "setpriv --reuid=dev --regid=dev --init-groups -- "
                      f"tar --no-same-owner --no-same-permissions --strip-components=1 -xzf archive -C {source}"]
            dest = f"{ROOTS[agent][1]}/versions/{version}"
            entry = dest + "/cursor-agent"
        stage += _run(fetch)

    # Only this read-only stage mount can supply files. Copy as root, preserving hard links.
    if agent != "agy":
        root = ROOTS[agent][1]
        parent = root.rsplit("/", 1)[0]
        finish += [f'test "$(readlink -e {parent})" = {parent}', f"rm -rf {root}"]
        if agent == "cursor":
            finish += [f"mkdir -p {root}/versions"]
        finish += [f"cp -RP --preserve=links /tmp {dest}", f"chmod -R a+rX,go-w,ugo-s {dest}",
                   f'test "$(readlink -e {entry})" = {entry}', f"ln -s {entry} {binary}"]
    finish += [f"test -f {binary}", f"test -x {binary}"]
    return stage, _run(
        finish, f"--network=none --mount=type=bind,from={name},source={source},target=/tmp ")
