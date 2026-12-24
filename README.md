# ccbox

[中文入门](README.zh-CN.md) · [Try it offline](#try-it-offline) · [Update clients](#update-clients) · [Connect to Orca](#connect-to-orca) · [Harbor Atlas example](#harbor-atlas-example) · [Host operations](docs/operations.md)

Run a coding agent in a Docker container on your Mac. Start in a project directory and choose which other folders the agent can read or write. The default build installs Claude Code and Codex CLI. Antigravity and Cursor are optional.

- **Standalone.** Launch one client with `CCBOX_ORCA=0`. Use `--isolated` to give that client a separate profile for this project. You can start without Orca or per-project setup files.
- **With local Orca.** Keep native tasks, messages and dispatches. A host bridge checks the agent's role, manager, worktree and assignment before forwarding a request.

![The macOS launcher checks mounts and starts the agent in a Linux container. Optional Orca commands pass through a host bridge to native tasks and mail.](docs/diagrams/architecture.svg)

**Before using real files**, check the [security boundaries](SECURITY.md). The project is writable. Profiles can retain credentials and permitted network traffic can carry project data. New Claude profiles skip individual approvals by default, even with automatic Remote Control off.

[MIT license](LICENSE) · [Third-party software](THIRD_PARTY.md) · [Change history](CHANGELOG.md)

## Try it offline

Clone the default branch or extract the source, then open the directory containing `ccbox`. Use a clean, personally owned physical path outside other projects, without symlinks, shared writers or credentials. Run one block at a time and stop on errors. The offline steps need no account, Docker engine or Orca service.

On a POSIX host with `/bin/bash` and Python 3.11+, run the portable checks.

```sh
python3 -IB tools/maint.py portable
```

On macOS with the [host prerequisites](#support-and-boundaries), check the launcher, preview the install and run the full offline suite. The first two commands let Apple's system tools initialize their lookup cache before the tests restrict writes. The installer prints `Plan only`. An existing entry, even a broken link, blocks installation.

```sh
/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/git --version &&
/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/python3 --version &&
./ccbox --help &&
python3 -IB tools/install.py --dry-run &&
python3 -IB tools/maint.py check
```

**Preview a standalone launch.** This creates an empty project under your home directory and prints a Docker command. It leaves the shell in the source directory with `PROJECT` set for the next step.

```sh
SOURCE_DIR="$(pwd -P)" &&
PROJECT="$(mktemp -d "$HOME/ccbox-demo.XXXXXXXX")" && (
  cd "$PROJECT" &&
  CCBOX_ORCA=0 CCBOX_IMAGE=ccbox:local-review CCBOX_DRYRUN=1 \
    "$SOURCE_DIR/ccbox" --isolated --agent codex -- --help
)
```

Look for the new directory, one Codex profile and `ccbox:local-review`. No host Docker or Orca socket should appear. Nothing starts. The preview shows intended mounts and limits. You still need to verify the running container separately. Keep raw output private.

## Support and boundaries

| Use | Platform and prerequisites | What it covers |
| --- | --- | --- |
| Portable subset | POSIX, Bash at `/bin/bash` and Python 3.11+ | Syntax and thirteen offline suites using synthetic data |
| Host installer, launcher and full checks | macOS, Bash 3.2+, Command Line Tools with `/usr/bin/git` and `/usr/bin/python3` 3.9+, separate Python 3.11+, sandbox-exec, lsof and mount | Protected local account, Git worktrees, mock clients and bridge, loopback lifecycle checks |
| Real clients | macOS on Apple silicon, Docker Desktop with Linux containers, BuildKit, shared project paths and authorized vendor accounts | Claude and Codex by default, two optional clients with individual trust checks. |
| Optional teams | Local Orca with compatible CLI, terminal integration and native orchestration | Role and dispatch controls. No remote runtime or direct socket passthrough |
| Other hosts | Linux can try the portable subset | Intel Mac, Windows, Linux host launching and alternate Docker backends are unverified |

## Build and test locally

Use a **fresh local Docker engine** and follow the [dependency and name checks](docs/operations.md#build-separately) first. A new image tag can still share the `ccbox-net` network and profile volumes. Stop if any resources are shared or already in use.

From the source directory, keep the same terminal and `PROJECT` from the preview. The build downloads dependencies. Claude and Codex need no optional installer digests. [Adding Antigravity or Cursor](docs/operations.md#optional-clients) requires a separately verified digest for each installer.

```sh
export CCBOX="$(pwd -P)/ccbox" CCBOX_ORCA=0 CCBOX_IMAGE=ccbox:local-review
"$CCBOX" build &&
docker image inspect "$CCBOX_IMAGE" --format '{{.Id}} {{index .Config.Labels "ccbox.agents"}}'
```

Check for `claude codex` and record the full image ID. Copy the independently verified ID into `REVIEWED_IMAGE` in the same shell, including `sha256:` and all 64 lowercase hex digits. The next block compares the tag with your record and selects the image by ID. Stop if you see no preview or if the ID, project, mounts or limits differ from what you expect.

```sh
export CCBOX_IMAGE="${REVIEWED_IMAGE:?set the verified full image ID}" &&
TAG_ID="$(docker image inspect --format '{{.Id}}' ccbox:local-review)" &&
test "$TAG_ID" = "$CCBOX_IMAGE" && (
  cd "${PROJECT:?choose an empty project}" &&
  CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
)
```

The next four commands start containers. They can create profile volumes and project trust records. Each should print a version or help and exit without signing in or sending a model request. Stop if prompted to log in.

```sh
(
  cd "${PROJECT:?choose an empty project}" &&
  "$CCBOX" --isolated --agent codex -- --version &&
  "$CCBOX" --isolated --agent claude -- --version &&
  "$CCBOX" --isolated --agent codex -- --help &&
  "$CCBOX" --isolated --agent claude -- --help
)
```

## Use ccbox standalone

The launcher works by absolute path. For a new user link, check the source and target again. Skip installation if an entry already exists.

```sh
cd "${CCBOX%/ccbox}" &&
python3 -IB tools/install.py --dry-run
```

Only after reviewing the plan, create `~/.local/bin/ccbox` once. Keep the source directory in place.

```sh
python3 -IB tools/install.py --apply
```

In each new terminal, set `PROJECT` to the physical path of your chosen project and `REVIEWED_IMAGE` to the ID you recorded. If you skipped the link, use the full path to the source launcher on the first line. The installer leaves your shell settings unchanged.

```sh
export CCBOX="$HOME/.local/bin/ccbox" CCBOX_ORCA=0
cd "${PROJECT:?set the physical project path}" &&
export CCBOX_IMAGE="${REVIEWED_IMAGE:?set the verified full image ID}" &&
TAG_ID="$(docker image inspect --format '{{.Id}}' ccbox:local-review)" &&
test "$TAG_ID" = "$CCBOX_IMAGE" &&
CCBOX_DRYRUN=1 "$CCBOX" --isolated --agent codex -- --help
```

Continue only after checking the preview. To sign in and launch, pick **one row** and run its commands separately, in the same physical directory. Use the same agent and profile flag both times. A linked worktree can have a separate profile. Omitting `--isolated` from both commands shares that client's login and history across projects. Match this choice in Orca too. Optional clients also need their own reviewed image and matching tag check.

| Client | First login | Launch |
| --- | --- | --- |
| Claude Code | `"$CCBOX" login --isolated --agent claude` | `"$CCBOX" --isolated --agent claude` |
| Codex CLI | `"$CCBOX" login --isolated --agent codex` | `"$CCBOX" --isolated --agent codex` |
| Antigravity | `"$CCBOX" login --isolated --agent agy` | `"$CCBOX" --isolated --agent agy` |
| Cursor | `"$CCBOX" login --isolated --agent cursor` | `"$CCBOX" --isolated --agent cursor` |

New Claude profiles start with `remoteControlAtStartup: false`. Normal launches and native assignments do not request Remote Control. Existing settings take precedence, including an earlier opt-in. The user can still choose `/rc`, `/remote-control`, an explicit `"$CCBOX" serve --isolated --agent claude`, or automatic connection in their own profile. Check client and account support. Remote access can expose work and actions. The default approval mode remains `bypassPermissions`. Review [trust, mounts and approval settings](docs/operations.md#claude-approval-and-remote-control) before continuing.

## Update clients

On the host, pause new launches and dispatches. Back up profiles before a newer client can open them. Use the original management tag for these commands, even if your shell pins launches to a full ID. Check the inventory, then open the `ccbox update` picker.

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image status --offline
CCBOX_IMAGE=ccbox:local-review "$CCBOX" update
```

Available upgrades start selected. Move with ↑/↓, toggle with Space, select all or clear with A, and cancel with Esc. **Enter builds or reuses a verified candidate and activates the whole selection.** R offers rollback when available.

For repeat updates, choose one of these alternatives. Each batch starts from the current image. Only installed clients are eligible.

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image build --only claude,codex
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image build --all
```

Interactive builds activate automatically. Add `--candidate-only` to stage for review. Redirecting stdin or stdout also stages only. Use `image try --agent codex` for a temporary profile, `image use` to select a candidate or `image rollback` to undo the last switch, with the same tag prefix. No digest entry is needed.

**After each switch or rollback**, verify the new full ID against the tag and update `REVIEWED_IMAGE`, the exported launch ID and each pinned Orca wrapper separately. Existing containers keep their image and profile. Rollback cannot undo profile migrations. Current interactive launches and verified native or independent dispatches need no per-volume confirmation and create no confirmation proof. See [image updates](docs/image-updates.md) for profile checks, services, unattended runs and recovery.

## Connect to Orca

1. **On the Mac**, check that the local Orca integration supports interactive terminals and native orchestration. Verify `command -v orca` and `command -v docker` in that environment. Use the [per-client launcher](docs/operations.md#select-the-same-image-in-orca) with `CCBOX_ORCA=1` and the same reviewed image. Set arguments such as `--agent claude --` and `--agent codex --` separately. Desktop launches may ignore terminal exports.
2. **In a new connected container**, run the two read-only queries below. Check the client, profile and image for each level before dispatch. A missing CLI, a plain terminal or `--strict` leaves the bridge unavailable.

   ```sh
   orca team me &&
   orca team guide
   ```

3. **On the host**, the owner uses `"$CCBOX" lead` to inspect sessions and appoint a manager. Check `orca team me` again inside the container. A coordinator handle grants no role. A manual Worker without a manager can work independently.

### Staff and recovery

The [staff page](docs/team-controls.md) lists registered ccbox agents only. An empty list makes no Orca calls. An unverified row is read-only. Use `X` for recovery or `C` for closeout. Press `Tab` to select a role, lowercase `o` to toggle Director and OD, `Enter` to confirm or `Esc` to cancel. Only the owner can grant OD, which allows cross-project management.

Use numbers from `ccbox lead </dev/null` for numbered commands. The interactive tree has its own numbering. Running `ccbox lead --off` without a number also revokes management roles held by registered shells. If revocation is incomplete, check `ccbox lead list` before proceeding.

Open the terminal in the intended Orca worktree. An ordinary subdirectory is allowed. Changing into a different checkout with `cd` blocks a bridge-enabled launch or resume before Docker starts. For managed Claude resumes, prefer `ccbox --resume <UUID>`. Check the original terminal before using the interactive picker or `--continue` because the selected ID is unknown in advance.

If a manager is lost after a native worker delivered and Orca already released it, the owner can [check that worker’s release](docs/team.md#missing-receipts) on the host. This records verified exit evidence without stopping or reassigning anyone.

## Harbor Atlas example

In this fictional project, a team adds a legend to a harbor map. Each role works in a separate Git worktree. The arrows show who assigns the work. A tree's sidebar parent and its Git base are independent of that relationship.

![Director on main assigns a Leader on review, who sends a Worker to legend. Icons are read-only and the report directory is writable. Review and release the Worker first, then the Leader. Keep the files and trees.](docs/diagrams/harbor-atlas.svg)

1. On `main`, the Codex Director dispatches Claude to `review` with `--keep-open`, read access to `assets/` and write access to `runs/`. Once this direct report is eligible, the Director appoints it as Leader. The Leader keeps the upstream assignment and opens a separate Run.
2. The Leader [opens a review](docs/team.md#review-and-release) and sends a Codex Worker to idle `legend` with `--keep-open`. The Worker edits that tree, reads icons with `-r "$ASSETS"` and writes `runs/report.md` with `-w "$MAIN/runs"`. The Leader can only delegate its own access. Use a [verified tree ID or selector](docs/team.md#independent-trees-and-precise-dispatch) and set `ASSETS` and `MAIN` to the absolute paths of the existing assets directory and main checkout.
3. The Leader checks the diff and report, approves the verified delivery and releases the Worker. The Director checks the Leader's separate delivery and releases the Leader. Verify each release against its dispatch. The files and trees remain available for another session.

## Adjust a managed session

Use `orca team me` and `orca team list` to confirm the reporting line and the employee's SID. Only a direct manager can apply a change to a verified Codex session started with `--model-control session`. Choose a listed model and a compatible level. Use a unique request key.

```sh
orca team model list codex
orca team model show "$SID"
orca team model set "$SID" --request tune-01 --model "$MODEL" --effort high
orca team model check "$SID" --request tune-01
```

A queued change waits for a safe boundary. Check the next answered turn. A canceled or aborted turn supplies no success evidence. Other clients can start with a model choice and require an explicit handover for a change. A replacement is a new session. See [support and examples](docs/team-controls.md), [team permissions](docs/team.md) and [native review](docs/native-review.md).

## Further reading

Use `-r` for read-only input, `-w` for a writable output directory and `--` before client flags. Only Claude supports `--strict` and `serve`. For upgrades, rollback and removing only the verified link, follow [host operations](docs/operations.md). Avoid broad cleanup with shared resources. The host help and container guide are primarily in Chinese. Review [contributing](CONTRIBUTING.md) and [third-party software](THIRD_PARTY.md) before distributing anything.
