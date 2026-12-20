# ccbox

[中文入门](README.zh-CN.md) · [Host operations](docs/operations.md) · [Teams](docs/team.md) · [Changes](CHANGELOG.md)

Run Claude Code, Codex CLI, Antigravity or Cursor against a local project in a Linux container on a Mac. A small host launcher prepares the project and Git mounts. An optional bridge connects an interactive session to Orca for native work dispatch, review and recovery. A project needs no ccbox files to start.

**Local review candidate.** The owner has not chosen a license or approved redistribution. No image, client, login material or service is included. Use only the reviewed tip. Older reconstructed commits are incomplete records of development.

**Check the trust boundary first.** A normal launch exposes a writable project. The image seeds permissive agent settings, including approval bypass and file-based logins. Some clients may trust a project automatically. An agent can change mounted files and send data over allowed network paths. Start with disposable data. Review [security guidance](SECURITY.md) before granting access to real files.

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
CCBOX_ORCA=0 CCBOX_DRYRUN=1 "$SOURCE_DIR/ccbox" --agent codex -- --help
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
cd "${PROJECT:?choose an empty project}"
"$CCBOX" --isolated --agent codex -- --version
"$CCBOX" --isolated --agent claude -- --help
```

The default build includes Claude and Codex. It needs no vendor installer hash for either of them. Antigravity and Cursor are independent options. Each needs its own pre-reviewed installer digest. A missing optional client is reported before its profile is created. The build needs network access. These checks need no login or model request. They can create Docker resources and project trust records. Stop if the engine or profiles are shared.

## Install deliberately

After review, `python3 -IB tools/install.py --apply` creates a new `~/.local/bin/ccbox` symlink. Keep the source in place and put the link directory on your own PATH. It does not build the image or change shell profiles. Follow [the build and login procedure](docs/operations.md) before a real launch. It covers dependencies, first login, limiting mounts, upgrades, rollback and removal.

From a trusted project, `ccbox` selects Claude. Use `ccbox --agent codex`, `ccbox --agent agy` or `ccbox --agent cursor` for the other clients. Pass client options after `--`. Host help and the in-container guide are primarily in Chinese. No Orca installation is needed for a plain launch.

For role-aware workflows see [worktree and team operations](docs/team.md). For tests, source history and safe changes see [contributing](CONTRIBUTING.md). See [third-party software](THIRD_PARTY.md) before building or distributing anything.
