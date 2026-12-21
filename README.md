# ccbox

[中文入门](README.zh-CN.md) · [Host operations](docs/operations.md) · [Teams](docs/team.md) · [Changes](CHANGELOG.md)

Run coding agents in Docker on macOS. Use ccbox on its own for one project or connect it to Orca to delegate work across a team.

| How you work | What ccbox does |
| --- | --- |
| **Standalone** | Starts a Linux container in your project, protects Git configuration and lets you choose which extra directories the agent can read or write. Use `--isolated` for a separate client profile. |
| **With Orca** | Keeps Orca's native tasks and messages. A host bridge checks each agent's role, reporting line and worktree before forwarding requests. Managers can delegate a checkout, review a delivery and release the worker. |

**Example.** Give a Codex worker its own worktree, read-only access to shared assets and write access to a separate results directory. A Claude leader can review the work through Orca while the main project stays outside the worker's writable scope. See [directory delegation](docs/team.md) and [manager commands](docs/team-controls.md).

The default build installs Claude Code and Codex CLI. Antigravity and Cursor are optional. You can try the offline checks without Docker, Orca or a login. No per-project ccbox files are required.

[MIT license](LICENSE) · [Third-party software](THIRD_PARTY.md) · [Security](SECURITY.md)

## Try it offline

In a fresh, personally owned copy, open a terminal at the directory containing `ccbox`. Keep it outside your projects. Use a real path with no symlink components, no group or public write access and no inherited credentials. Both a Git checkout and the extracted source work.

```sh
python3 -IB tools/maint.py portable
```

On a Mac with the dependencies below, continue with the following commands. They require no client, login, Docker engine or Orca service. The installer only prints a plan. It refuses to overwrite an existing entry.

```sh
./ccbox --help
python3 -IB tools/install.py --dry-run
python3 -IB tools/maint.py check
```

To preview a container, choose a separate, empty directory at a safe physical path. Set `PROJECT` to that absolute path. Avoid system temporary directories. No Docker command should execute.

```sh
SOURCE_DIR="$(pwd -P)"
cd "${PROJECT:?choose an existing scratch directory}"
CCBOX_ORCA=0 CCBOX_IMAGE=ccbox:local-review CCBOX_DRYRUN=1 "$SOURCE_DIR/ccbox" --isolated --agent codex -- --help
cd "$SOURCE_DIR"
```

Inspect the printed `docker run` arguments for a single client profile, the intended project and the absence of a host socket. A preview cannot prove the running container's mounts or network policy. Do not post raw previews.

## Support and boundaries

| Use | Platform and prerequisites | What it covers |
| --- | --- | --- |
| Portable subset | POSIX, Bash at `/bin/bash` and Python 3.11+ | Syntax and six offline suites using synthetic data |
| Host installer, launcher and full checks | macOS, Bash 3.2+, Command Line Tools with `/usr/bin/git` and `/usr/bin/python3` 3.9+, separate Python 3.11+, sandbox-exec, lsof and mount | Protected local account, Git worktrees, mock clients and bridge, loopback lifecycle checks |
| Real clients | macOS on Apple silicon, Docker Desktop with Linux containers, BuildKit, shared project paths and authorized vendor accounts | Claude and Codex by default, two optional clients with individual trust checks. |
| Optional teams | Local Orca with compatible CLI, terminal integration and native orchestration | Role and dispatch controls. No remote runtime or direct socket passthrough |
| Other hosts | Linux can try the portable subset | Intel Mac, Windows, Linux host launching and alternate Docker backends are unverified |

## First local build

Start in the source directory containing `ccbox`. On a fresh Docker engine, first follow [the prerequisite and name checks](docs/operations.md). Keep the launcher path and image selection in the same shell. Use a new, empty project outside this directory and set `PROJECT` to its physical path.

```sh
export CCBOX="$(pwd -P)/ccbox" CCBOX_ORCA=0 CCBOX_IMAGE=ccbox:local-review
"$CCBOX" build
docker image inspect "$CCBOX_IMAGE" --format '{{.Id}} {{index .Config.Labels "ccbox.agents"}}'
```

Check the full image ID and the expected `claude codex` label. Save the ID separately. Then run the version and help checks.

Use a disposable project first. The project is writable, new Claude profiles use `bypassPermissions`, and automatic Remote Control is off. [Check mounts and approval settings](docs/operations.md#claude-approval-and-remote-control) before using real files.

```sh
cd "${PROJECT:?choose an empty project}"
CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
"$CCBOX" --isolated --agent codex -- --version
"$CCBOX" --isolated --agent claude -- --version
"$CCBOX" --isolated --agent codex -- --help
"$CCBOX" --isolated --agent claude -- --help
```

The default build includes Claude and Codex. It needs no vendor installer hash for either of them. Antigravity and Cursor are independent options. Each needs its own pre-reviewed installer digest. A missing optional client is reported before its profile is created. The build needs network access. These checks need no login or model request. They can create Docker resources and project trust records. Stop if the engine or profiles are shared.

## Install and choose the image

Run each step separately and stop at any failure. Start with the source path saved above and the same shell. Review the paths the installer prints. Skip installation if the link or another entry already exists.

```sh
cd "${CCBOX%/ccbox}"
python3 -IB tools/install.py --dry-run
```

Only for a new entry, keep the reviewed source in place and create the user link once.

```sh
python3 -IB tools/install.py --apply
```

For **every fresh terminal**, set `PROJECT` to the physical working directory and `REVIEWED_IMAGE` to the full `sha256` ID you recorded after reviewing your build. This checks the review tag against that ID, selects the image directly and restores the bridge setting. Stop on a mismatch or if the preview lists a different image. The installer does not persist environment variables. No `ccbox:latest` tag is needed.

```sh
export CCBOX="$HOME/.local/bin/ccbox"
export CCBOX_IMAGE="${REVIEWED_IMAGE:?set the verified full image ID}" CCBOX_ORCA=1
cd "${PROJECT:?set the same physical project path}" &&
test "$(docker image inspect --format '{{.Id}}' ccbox:local-review)" = "$CCBOX_IMAGE" &&
CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
```

Orca may start with a different environment. Configure each native client separately with the same image ID, launcher and project profile. Use the [per-client instructions](docs/operations.md) and verify the child before real dispatch. `CCBOX_ORCA=1` enables integration only in a supported local Orca terminal.

Sign in only when ready. Use **the same physical directory, agent and profile flag** for both commands. A linked checkout can have a different profile. For a shared per-client profile omit `--isolated` from both commands and from that launcher in Orca. Shared authentication and history then span projects. Optional clients need their own reviewed image and matching image check.

| Client | First login | Launch |
| --- | --- | --- |
| Claude Code | `"$CCBOX" login --isolated --agent claude` | `"$CCBOX" --isolated --agent claude` |
| Codex CLI | `"$CCBOX" login --isolated --agent codex` | `"$CCBOX" --isolated --agent codex` |
| Antigravity | `"$CCBOX" login --isolated --agent agy` | `"$CCBOX" --isolated --agent agy` |
| Cursor | `"$CCBOX" login --isolated --agent cursor` | `"$CCBOX" --isolated --agent cursor` |

New Claude profiles start with `remoteControlAtStartup: false`. Normal launches and native assignments do not request Remote Control. Existing settings take precedence, including an earlier opt-in. The user can still choose `/rc`, `/remote-control`, an explicit `"$CCBOX" serve --isolated --agent claude`, or automatic connection in their own profile. Check client and account support. Remote access can expose work and actions. The default approval mode remains `bypassPermissions`. Review trust, mounts and permissions separately before continuing.

## Assign and adjust

Inside a managed session, check `orca team me` and the employee's SID. Only a direct manager can apply a change to a verified Codex session started with `--model-control session`. Choose a listed model and a compatible level. Use a unique request key.

```sh
orca team model list codex
orca team model show "$SID"
orca team model set "$SID" --request tune-01 --model "$MODEL" --effort high
orca team model check "$SID" --request tune-01
```

A queued change waits for a safe boundary. Check the next answered turn. A canceled or aborted turn supplies no success evidence. Other clients can start with a model choice and require an explicit handover for a change. A replacement is a new session. See [support and examples](docs/team-controls.md), [team permissions](docs/team.md) and [native review](docs/native-review.md).

For upgrades, rollback and removing only the verified link, follow [host operations](docs/operations.md). Avoid broad cleanup with shared resources. The host help and container guide are primarily in Chinese. Review [contributing](CONTRIBUTING.md) and [third-party software](THIRD_PARTY.md) before distributing anything.
