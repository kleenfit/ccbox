# Host operations

[Start here](../README.md) · [中文入门](../README.zh-CN.md) · [Team operations](team.md)

## Prepare the host

Use a dedicated, user-owned physical directory. Avoid shared writers, path aliases and commas or quotes in mount paths. Keep the application, projects and credential stores separate. The local launcher needs Bash, system Git and system Python. The maintenance tools require Python 3.11 or newer with `-IB`. The full suite uses macOS sandbox-exec, mount and lsof. Actual operation needs a local Docker Desktop engine with Linux containers and permission to mount the intended project. Do not use a remote Docker context.

From the reviewed source, run `python3 -IB tools/install.py --dry-run`, inspect both paths and then use `python3 -IB tools/install.py --apply` only for a fresh account entry. `--apply` checks HOME against the account and refuses existing files or links. The command creates a symlink and missing private parent directories. Check `command -v ccbox` and the exact link target before continuing. Use the full path to the reviewed launcher if you prefer no PATH changes.

## Build separately

The following steps require separate online authorization. Inspect `Dockerfile` and `.dockerignore`. Do not put secrets in build arguments, the build context or the image. Select a new local image name and use it throughout. Review the Dockerfile frontend, resolve the Node base for the intended platform to a verified digest, inspect the Debian, Python and npm dependency sets and record versions and integrity data privately. The default Node tag and package indexes move.

The recipe requests Claude Code 2.1.346 and Codex CLI 0.177.4. It checks for Antigravity 1.5.30 and Cursor 2026.12.10-bbb5732 after their installers run. These are review targets. Availability and compatibility still need to be checked. For each vendor installer, verify the publisher and redirects, save a copy without running it, compare with trusted release information, review its payload downloads and verify their signatures or digests independently. Compute `shasum -a 256` on the reviewed script. If the source cannot be authenticated or the payload changes, stop. Never pipe a download into a shell. Enter the reviewed hashes and base reference as local shell variables.

```sh
export CCBOX_IMAGE=ccbox:local-review
ccbox build -- \
  --build-arg "NODE_IMAGE=${NODE_IMAGE:?supply the reviewed digest reference}" \
  --build-arg "AGY_INSTALLER_SHA256=${AGY_HASH:?review the script first}" \
  --build-arg "CURSOR_INSTALLER_SHA256=${CURSOR_HASH:?review the script first}"
```

This requests a pull and builds for the local platform. Select an unused name. The host will also prepare its Docker network. A changed installer or unexpected version must stop the build. Exact script digests and client versions alone cannot guarantee a reproducible image. Pin package indexes and transitive packages, collect notices and record the final image ID before wider use. Confirm all four client versions, effective mounts, startup user, firewall and guide loading in a separate non-sensitive environment. Do not use a prior image just because its tag looks familiar.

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
