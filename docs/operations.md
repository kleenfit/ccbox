# Host operations

[Start here](../README.md) · [中文入门](../README.zh-CN.md) · [Image updates](image-updates.md) · [Team operations](team.md)

## Prepare the host

Use a dedicated, user-owned physical directory. Avoid shared writers, path aliases and commas or quotes in mount paths. Keep the application, projects and credential stores separate. The local launcher needs Bash, system Git and system Python. The maintenance tools require Python 3.11 or newer with `-IB`. The full suite uses macOS sandbox-exec, mount and lsof. Actual operation needs a local Docker Desktop engine with Linux containers and permission to mount the intended project. Do not use a remote Docker context.

Review the installer in the source tree. The installation step follows the build and account-free test below. A clean account entry is required. The installer cannot overwrite another installation.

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
"$CCBOX" build &&
docker image inspect "$CCBOX_IMAGE" --format '{{.Id}} {{index .Config.Labels "ccbox.agents"}}'
```

The launcher pulls the base, builds under a temporary `ccbox:initial-` tag and checks that the destination is still free before tagging the result and preparing the network. If the destination changes, preserve the temporary image for review. The default label should read `claude codex`. Record the full image ID for the launch check below. If Docker reports insufficient CPUs or memory, choose limits within the local engine budget, for example `export CCBOX_CPUS=1 CCBOX_MEMORY=2g`.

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

Inspect the chosen tag and pin its reviewed full ID for launches as below. Empty, implicit or malformed installer arguments are rejected by the launcher. A supplied installer must match the SHA-256 before execution. The build also checks Antigravity 1.5.30 or Cursor 2026.12.10-bbb5732, respectively. The version check happens after execution. A script checksum cannot authenticate a mutable payload. If a check fails, review the relevant source and version or omit that argument. Do not disable verification. Record dependency notices and independently validate the complete image before any wider use.

## Test without signing in

Choose an existing empty, disposable directory at a physical path outside this checkout and set `PROJECT` to that path. Check each printed mount, profile and resource limit before continuing. Use a different project for future real work. Version and help invocations can create credentials directories, client trust records and empty profile volumes even without signing in. Normal launches can reach allowed public services.

Set `REVIEWED_IMAGE` to the full ID you recorded with the `sha256:` prefix. The tag below belongs to the default build. Change it for a different reviewed variant. Stop if the preview is missing or the arguments differ from your plan.

```sh
export CCBOX_IMAGE="${REVIEWED_IMAGE:?set the verified full image ID}" &&
TAG_ID="$(docker image inspect --format '{{.Id}}' ccbox:local-review)" &&
test "$TAG_ID" = "$CCBOX_IMAGE" && (
  cd "${PROJECT:?choose an empty project}" &&
  CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
)
```

After inspecting the preview, check both clients. The subshell returns you to the source directory.

```sh
(
  cd "${PROJECT:?choose an empty project}" &&
  "$CCBOX" --isolated --agent codex -- --version &&
  "$CCBOX" --isolated --agent claude -- --version &&
  "$CCBOX" --isolated --agent codex -- --help &&
  "$CCBOX" --isolated --agent claude -- --help
)
```

Check the two versions, help output and clean exit. For a shell check, first enter the same project with `cd "$PROJECT"`. Then run `"$CCBOX" shell --isolated --agent codex`, verify `id -u` prints `1000` and `pwd` matches the chosen project, then type `exit`. Check that the trial containers have exited. Keep or retire only profiles whose identity and ownership you have confirmed. If a client asks to authenticate during these checks, stop. A successful version check gives no account or model result.

## Install from the reviewed source

Run each step separately and stop at any failure. Start with the source path saved above and the same shell. Review the paths the installer prints. Skip installation if the link or another entry already exists.

```sh
cd "${CCBOX%/ccbox}" &&
python3 -IB tools/install.py --dry-run
```

Create a new account entry only once, after reviewing the plan.

```sh
python3 -IB tools/install.py --apply
```

For a **fresh standalone terminal**, set `PROJECT` to the physical project path and `REVIEWED_IMAGE` to the reviewed full image ID. The installer does not persist environment variables. The following checks the tag and previews a standalone launch by ID, without `ccbox:latest`. If you skipped installation, use your source launcher’s absolute path instead of the user link.

```sh
export CCBOX="$HOME/.local/bin/ccbox" CCBOX_ORCA=0
cd "${PROJECT:?set the physical project path}" &&
export CCBOX_IMAGE="${REVIEWED_IMAGE:?set the verified full image ID}" &&
TAG_ID="$(docker image inspect --format '{{.Id}}' ccbox:local-review)" &&
test "$TAG_ID" = "$CCBOX_IMAGE" &&
CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
```

For another reviewed variant, substitute the corresponding local tag in the comparison and set its full ID. If a check fails or no preview appears, stop before login. Use absolute paths for the launcher and your project. Inspect `"$CCBOX" --help` to check the selected installation.

### Select the same image in Orca

First check that `command -v orca` and `command -v docker` resolve to trusted executables in the actual terminal environment. Outside Orca, a plain terminal session can start without the Orca CLI. An interactive client launched with an Orca terminal handle needs the CLI to verify dispatch ownership. If it cannot find the CLI, the launch stops. A desktop process may start with a fresh environment and forget a terminal export. Use one reviewed, owner-controlled launcher for each client. With a supported local Orca integration, use the following small executable file as the profile command. Create it outside projects in a private directory, set its mode to 0700 and replace the capitalized placeholder with only the reviewed ID's 64 lowercase hexadecimal digits. Use the review tag for that build in the comparison. Verify the link points at your reviewed source first. Do not embed credentials.

```sh
#!/bin/sh
set -eu
export CCBOX_ORCA=1 CCBOX_IMAGE=sha256:REPLACE_WITH_REVIEWED_HEX
test "$(docker image inspect --format '{{.Id}}' ccbox:local-review)" = "$CCBOX_IMAGE" || exit 1
exec "$HOME/.local/bin/ccbox" --isolated "$@"
```

Keep `--isolated` consistent with the login for that project. Set the client arguments separately, for example `--agent codex --` or `--agent claude --`. Do not add remote control, prompts, approval overrides or model defaults for this test. Verify the command in an isolated project with a preview, and check actual nested profile selection, image IDs and role with `orca team me` before granting access. This profile recipe is for local environments that allow an executable plus arguments. Other integrations need independent validation. Avoid creating an alias named after a host tool. The wrapper selects the bridge without changing settings on existing sessions. A plain terminal has no Orca identity. Strict mode disables the bridge.

After every image switch or rollback, verify the new full ID and change each wrapper's pin separately. Keep the comparison above. An old pin will stop the wrapper when the tag moves. Check for [stale native registrations](image-updates.md#confirm-only-when-needed) before dispatching from a new session.

## Minimal use

Sign in only when ready. Use **the same physical directory, agent and profile flag** for both commands. A linked checkout can have a different profile. For a shared per-client profile omit `--isolated` from both commands and from that launcher in Orca. Shared authentication and history then span projects. Optional clients need their own reviewed image and matching image check.

| Client | First login | Launch |
| --- | --- | --- |
| Claude Code | `"$CCBOX" login --isolated --agent claude` | `"$CCBOX" --isolated --agent claude` |
| Codex CLI | `"$CCBOX" login --isolated --agent codex` | `"$CCBOX" --isolated --agent codex` |
| Antigravity | `"$CCBOX" login --isolated --agent agy` | `"$CCBOX" --isolated --agent agy` |
| Cursor | `"$CCBOX" login --isolated --agent cursor` | `"$CCBOX" --isolated --agent cursor` |

New Claude profiles start with `remoteControlAtStartup: false`. Normal launches and native assignments do not request Remote Control. Existing settings take precedence, including an earlier opt-in. The user can still choose `/rc`, `/remote-control`, an explicit `"$CCBOX" serve --isolated --agent claude`, or automatic connection in their own profile. Check client and account support. Remote access can expose work and actions. The default approval mode remains `bypassPermissions`. Review trust, mounts and permissions separately before continuing.

To change the automatic connection choice later, use a trusted shell in the same project and profile, for example `"$CCBOX" shell --isolated --agent claude`. Review the existing Claude settings and change only `remoteControlAtStartup` to the JSON boolean `true` or `false` if you choose. Leave managed policies and approval preferences intact. The seed only applies when the file is absent. An explicit service uses a restart policy and bypasses approval prompts. Check its identity before use. For a verified service created by you, use the matching project's stop operation when finished. No online connection is required for the offline checks.

Follow only the selected provider's prompts. Review data use, trust, approvals and remote control before accepting anything. Do not send authorization links or codes to an agent. Container authentication files, history and configuration may persist after exit. Keep sensitive input out of project files and command lines.

By default the selected project is writable. Add `-r "$ASSETS"` for read-only input and `-w "$OUTPUT"` only for a required output directory. Inspect automatic mounts of the Git common directory and sibling worktrees. Configuration copies under `pins` may contain sensitive Git data. Retain them while containers depend on them. No action should expose a user's whole home, system directories, app internals, login stores or control sockets. `--strict` and `serve` are Claude-only. The former disables Orca access. Remote control requires a separate risk review.

Interactive Codex starts with a separate background service policy enabled by default. `"$CCBOX" --isolated --agent codex --codex-isolation off` follows native settings once. `"$CCBOX" lead defaults codex-isolation on` selects the default for new or restored sessions. Check client support for `--no-daemon`. Existing processes do not change.

## Claude approval and Remote Control

For ordinary launches, ccbox copies [the initial Claude settings](../image/seed/settings.json) only when the selected profile has no settings file. The initial permission mode is `bypassPermissions`. To request prompts, set `permissions.defaultMode` to `default` in that profile, remove any explicit `--dangerously-skip-permissions` from your launch arguments (including Orca), and verify the mode in a fresh session. Check the project trust settings as well.

Automatic Remote Control starts off in new profiles. Changing `remoteControlAtStartup` does not change the permission mode. The separate `ccbox serve` command explicitly starts a remote service with `--permission-mode bypassPermissions`. Avoid it when you require manual approval.

## Upgrade and rollback

### Installed clients

Back up profiles and pause new launches and dispatches. From the host, inspect the original tag and open the picker. Enter activates the selected batch after verification. To review first, use `image build --only claude,codex --candidate-only` with the same tag. Follow [image updates](image-updates.md) for trials, rollback, launcher pins and explicit confirmation for new services, noninteractive runs or managed recovery.

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image status --offline
CCBOX_IMAGE=ccbox:local-review "$CCBOX" update
```

An image switch leaves running containers, their profiles and the host launcher unchanged. Profile data may change once a client opens it. Keep prior images while services or interrupted sessions depend on them.

### Host launcher and bridge

Keep reviewed immutable versions, the previous image by full ID, a verified rollback record and any live checkouts. Plan a pause in new launches. Allow writers to drain normally. Complete, review or explicitly hand off work under the original authority. Inspect original terminal, mount, process, container, mailbox and worktree evidence separately. A missing registry, changed instance or pending review blocks a switch. Never initialize an empty registry as a workaround.

For a standalone installation with no team integration, retain both versions and test the new one by absolute path against disposable inputs. Once all dependencies are accounted for, an owner can retire only the verified old link and use the fresh installer for the new source. To revert, repeat the checks and restore the original link and verified image choice. Keep configuration and original paths available. Do not overwrite a shared entry or move a live tree.

For a managed deployment, `python3 -IB tools/release_diagnose.py` is a host-only read-only prerequisite. A result of 0 means no registry blocker was observed, 1 means an outstanding dependency and 2 means unknown. Check the physical account HOME first. The switch tool requires sibling Git checkouts of the same repository, an existing verified link, an exact revision, a protected new record and a separately authorized live sample for deploy. The source archive cannot serve as that checkout. Inspect `python3 -IB tools/release.py --help`. The default mode performs checks only. Rollback uses the same record and checks both endpoints. Already pointing to the previous version is a no-op and supplies no new readiness evidence. Site-specific live collection, login and database access are excluded from this distribution. The synthetic suite cannot authorize a switch.

## Remove the entry

Stop new launches and inspect outstanding work first. To retire only the launcher link, verify its physical target against your installation record and remove just that link. Leave profiles, worktrees, rollback files and active processes intact.

`CCBOX_DRYRUN=1 CCBOX_IMAGE=ccbox:local-review "$CCBOX" uninstall` prints planned Docker commands without checking live resources. Avoid uninstall on a shared engine or as an update step. It **never stops containers**. Any labeled ccbox container, including a stopped one, or unresolved recovery reference on any image blocks removal.

After confirmation and successful checks, uninstall removes the selected image reference and attempts to remove the network. It leaves candidate and rollback tags in place. A separate prompt covers **all labeled profile volumes** on that engine. The dependency checks run again before volume deletion. Decline unless the owner has verified every volume, backup and logout decision. See [security guidance](../SECURITY.md).
