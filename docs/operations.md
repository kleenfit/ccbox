# Host operations

[Start here](../README.md) · [中文入门](../README.zh-CN.md) · [Team operations](team.md)

## Prepare the host

Use a dedicated, user-owned physical directory. Avoid shared writers, path aliases and commas or quotes in mount paths. Keep the application, projects and credential stores separate. The local launcher needs Bash, system Git and system Python. The maintenance tools require Python 3.11 or newer with `-IB`. The full suite uses macOS sandbox-exec, mount and lsof. Actual operation needs a local Docker Desktop engine with Linux containers and permission to mount the intended project. Do not use a remote Docker context.

From the reviewed source, run `python3 -IB tools/install.py --dry-run`, inspect both paths and then use `python3 -IB tools/install.py --apply` only for a fresh account entry. `--apply` checks HOME against the account and refuses existing files or links. The command creates a symlink and missing private parent directories. Check `command -v ccbox` and the exact link target before continuing. Use the full path to the reviewed launcher if you prefer no PATH changes.

## Build separately

The default build installs Claude Code 2.1.346 and Codex CLI 0.177.4 from versioned npm packages. **Neither needs the Antigravity or Cursor installer.** No login or provider key is needed for the build. Use an authorized connection for Docker Hub, Debian, PyPI and npm. The image also installs document tools and WebKit runtime libraries. Allow time, disk space and memory for a large first download.

Open a fresh shell in a clean, reviewed source directory containing `ccbox`. Set `CCBOX` to the absolute launcher below or to your newly installed entry. The launcher defaults to `ccbox:latest`, the `ccbox-net` bridge and shared per-client volumes. A new tag alone does not isolate those resources. On a shared or previously configured Docker engine, stop and arrange a disposable environment. The commands below assume a fresh local engine. Never reuse a production profile for a trial.

```sh
export CCBOX="$(pwd -P)/ccbox"
export CCBOX_ORCA=0
export CCBOX_IMAGE=ccbox:local-review
docker info >/dev/null && docker image ls --filter "reference=$CCBOX_IMAGE"
docker network ls --filter 'name=^ccbox-net$'
docker volume ls --filter 'name=^ccbox-'
```

Stop on any error or name collision. Inspect `Dockerfile` and `.dockerignore`. The context allowlist has 15 image files in addition to the Dockerfile and ignore rules. Do not add credentials, unreviewed files or archives to the context. The recipe pins both the Dockerfile frontend and the Node 24 base by multi-platform digest. Confirm each reference against the official Docker Hub index and the intended Linux platform manifest. Check npm package versions, registry signatures and integrity metadata, including native packages. The Debian and Python indexes and transitive dependencies still move. Do not treat these instructions as a reproducible lockfile.

```sh
"$CCBOX" build
docker image inspect "$CCBOX_IMAGE" --format '{{.Id}} {{index .Config.Labels "ccbox.agents"}}'
```

The launcher asks Docker to pull the base and prepares the bridge. The label for a default build should read `claude codex`. Keep the verified image ID. Leave the same variables set for each launch. If Docker reports insufficient CPUs or memory, choose limits within the local engine budget, for example `export CCBOX_CPUS=1 CCBOX_MEMORY=2g`.

### Optional clients

Add either client or both **at build time**, using a fresh image tag for each variant. Begin with the two HTTPS locations in the Dockerfile. Verify the publisher, redirects, script bytes and the binaries the script will install. Use signed vendor release data or independently reviewed, authenticated and pinned artifacts. Stop if those checks are unavailable or if the downstream payload may change without verification. Computing a digest from an unverified download and immediately passing it back defeats the check. Do not pipe a download to a shell. No installer hash, binary, license or subscription is supplied.

After independent review, set `AGY_HASH` or `CURSOR_HASH` to the approved installer digest. Pass only the argument for the desired client. To install both, pass both arguments in one build. The examples are alternatives, each with its own unused tag.

```sh
CCBOX_IMAGE=ccbox:local-agy "$CCBOX" build -- \
  --build-arg "AGY_INSTALLER_SHA256=${AGY_HASH:?supply the reviewed installer digest}"
```

```sh
CCBOX_IMAGE=ccbox:local-cursor "$CCBOX" build -- \
  --build-arg "CURSOR_INSTALLER_SHA256=${CURSOR_HASH:?supply the reviewed installer digest}"
```

Set `CCBOX_IMAGE` to the chosen tag before inspecting it or starting a client. Empty, implicit or malformed installer arguments are rejected by the launcher. A supplied installer must match the SHA-256 before execution. The build also checks Antigravity 1.5.30 or Cursor 2026.12.10-bbb5732, respectively. The version check happens after execution. A script checksum cannot authenticate a mutable payload. If a check fails, review the relevant source and version or omit that argument. Do not disable verification. Record dependency notices and independently validate the complete image before any wider use.

## Test without signing in

Choose an existing empty, disposable directory at a physical path outside this checkout and set `PROJECT` to that path. Check each printed mount, profile and resource limit before continuing. Use a different project for future real work. Version and help invocations can create credentials directories, client trust records and empty profile volumes even without signing in. Normal launches can reach allowed public services.

```sh
cd "${PROJECT:?choose an empty project}"
CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
"$CCBOX" --isolated --agent codex -- --version
"$CCBOX" --isolated --agent claude -- --version
"$CCBOX" --isolated --agent codex -- --help
"$CCBOX" --isolated --agent claude -- --help
```

Check the two versions, help output and clean exit. For a shell check, run `"$CCBOX" shell --isolated --agent codex`, verify `id -u` prints `1000` and `pwd` matches the chosen project, then type `exit`. Check that the trial containers have exited. Keep or retire only profiles whose identity and ownership you have confirmed. If a client asks to authenticate during these checks, stop. A successful version check gives no account or model result.

## Minimal use

Use an empty, non-sensitive project. Review `CCBOX_ORCA=0 CCBOX_DRYRUN=1 ccbox --agent codex -- --help` first. For a separate project profile, use `--isolated` on both login and launch. The default profile is shared across projects for a given client. Verify each subordinate launch independently. Do not assume a parent's isolated profile will be inherited.

| Client | First login | Launch |
| --- | --- | --- |
| Claude Code | `ccbox login --isolated` | `ccbox --isolated` |
| Codex CLI | `ccbox login --agent codex --isolated` | `ccbox --agent codex --isolated` |
| Antigravity | `ccbox login --agent agy --isolated` | `ccbox --agent agy --isolated` |
| Cursor | `ccbox login --agent cursor --isolated` | `ccbox --agent cursor --isolated` |

Follow only the selected provider's prompts. Review data use, trust, approvals and remote control before accepting anything. Do not send authorization links or codes to an agent. Container authentication files, history and configuration may persist after exit. Keep sensitive input out of project files and command lines.

By default the selected project is writable. Add `-r "$ASSETS"` for read-only input and `-w "$OUTPUT"` only for a required output directory. Inspect automatic mounts of the Git common directory and sibling worktrees. Configuration copies under `pins` may contain sensitive Git data. Retain them while containers depend on them. No action should expose a user's whole home, system directories, app internals, login stores or control sockets. `--strict` and `serve` are Claude-only. The former disables Orca access. Remote control requires a separate risk review.

Interactive Codex starts with a separate background service policy enabled by default. `ccbox --agent codex --codex-isolation off` follows native settings once. `ccbox lead defaults codex-isolation on` selects the default for new or restored sessions. Check client support for `--no-daemon`. Existing processes do not change.

## Upgrade and rollback

Keep reviewed immutable versions, the previous image by full ID, a verified rollback record and any live checkouts. Plan a pause in new launches. Allow writers to drain normally. Complete, review or explicitly hand off work under the original authority. Inspect original terminal, mount, process, container, mailbox and worktree evidence separately. A missing registry, changed instance or pending review blocks a switch. Never initialize an empty registry as a workaround.

For a standalone installation with no team integration, retain both versions and test the new one by absolute path against disposable inputs. Once all dependencies are accounted for, an owner can retire only the verified old link and use the fresh installer for the new source. To revert, repeat the checks and restore the original link and verified image choice. Keep configuration and original paths available. Do not overwrite a shared entry or move a live tree.

For a managed deployment, `python3 -IB tools/release_diagnose.py` is a host-only read-only prerequisite. A result of 0 means no registry blocker was observed, 1 means an outstanding dependency and 2 means unknown. Check the physical account HOME first. The switch tool requires sibling Git checkouts of the same repository, an existing verified link, an exact revision, a protected new record and a separately authorized live sample for deploy. The source archive cannot serve as that checkout. Inspect `python3 -IB tools/release.py --help`. The default mode performs checks only. Rollback uses the same record and checks both endpoints. Already pointing to the previous version is a no-op and supplies no new readiness evidence. Site-specific live collection, login and database access are excluded from this distribution. The synthetic suite cannot authorize a switch.

## Remove the entry

Stop new launches and inspect outstanding work first. If only the launcher link is disposable, verify its physical target against your own installation record and remove just that link. Leave profiles, worktrees, rollback files and active processes intact. `CCBOX_DRYRUN=1 ccbox uninstall` previews broader Docker actions. An actual `uninstall` can force-remove all labeled containers, the selected image and the network and can separately delete login volumes. Avoid it on a shared engine. Handle logout, backups and profile retirement as separate owner decisions. See [security guidance](../SECURITY.md).
