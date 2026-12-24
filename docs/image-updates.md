# Update installed clients

Use the reviewed host launcher in `CCBOX` from [host operations](operations.md). Keep the original account, HOME, local Docker engine and context. **Rehearse on a disposable engine with test profiles first.** Offline checks do not verify live Docker builds or vendor sign-in.

Pause new launches and dispatches. Record the current full image ID and back up sensitive profiles. Check that you can restore them. Switching a tag leaves existing containers and their mounts intact. A later launch can migrate data that an older client cannot read. Avoid concurrent writers, including services.

## Inspect and choose

Use your reviewed management tag for each command below. This leaves your shell's full-ID launch pin intact. Run each step separately and stop on discrepancies.

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image status --offline
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image status
CCBOX_IMAGE=ccbox:local-review "$CCBOX" update
```

Both status commands use Docker and probe local versions as `dev` in a disposable read-only container with networking disabled. The second also queries upstream releases from the host. Check the active ID, previous switch, recorded images, native launcher registrations, pending profiles, containers and recovery references. Keep the output private. Image commands reject `CCBOX_DRYRUN`.

The `ccbox update` picker needs an interactive terminal of at least 48 × 14. Only clear upgrades are selectable, all initially checked. Investigate failed lookups, newer local versions or different Cursor builds on the same date separately.

| Key | Action |
| --- | --- |
| ↑ / ↓ or k / j | Move between available upgrades |
| Space | Toggle one client |
| A | Select all or clear the selection |
| Enter | Build or reuse the selected batch, verify and **activate immediately** |
| R | Offer rollback when history exists |
| Esc or q | Leave without switching |

## Repeat a batch or stage it first

Each batch starts from the current image. Choose one comma-separated `--only` list without duplicates, or `--all` for every **installed** client. Repeat as needed. Matching versions are skipped. If all match, nothing changes. A missing client or ambiguous target stops the batch.

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image build --only claude,codex
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image build --all
```

**With stdin and stdout on a terminal, a successful build activates the whole batch without another prompt.** The picker and interactive builds targeting the latest releases can reuse a single verified, unused candidate with the same base, exact changes and target versions. ccbox rechecks the candidate before switching. A larger batch cannot stand in for a smaller one.

For review before activation, add `--candidate-only`. Redirecting either stdin or stdout also leaves the tag unchanged. If Codex has an upgrade, stage it, try it and decide whether to activate it.

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image build --only codex --candidate-only
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image try --agent codex
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image use
```

`try` and `use` select the sole matching unused candidate for the current base or list numbered choices. `try` filters by updated client. `use` activates the whole candidate. Check your selection again, especially after trying one client in a batch. Press Enter at the number prompt to cancel. Review the impact before answering `y` to `use`. Both commands require a terminal and accept an optional full image ID. No digest entry is needed. Rebuild unused candidates if the base changes.

`try` opens a fresh anonymous volume. Both `try` and `confirm` start in the container home without a project, Git mounts, Docker socket or Orca bridge. Verify the existing `ccbox-net` bridge first. The entrypoint sets the strict firewall as root and runs the client as `dev`. Only selected Anthropic endpoints are allowed by default, so other clients may lack connectivity. Exit normally and check for leftovers after interruptions.

## Switch back or finish an interrupted switch

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image rollback
```

Review the changes and answer `y` to return the **whole image** to the ID before the most recent switch. Each completed switch saves a rollback point. To select another previously activated image, `image use` also accepts its verified full ID. **Rollback does not restore volume data.** Check compatibility first.

After an interruption, inspect `image status --offline` with the same tag. Compare the engine, current ID and recorded pair. For a pending switch, `image use` finishes the recorded target and `image rollback` restores the source while preserving the previous rollback point. If evidence conflicts, retain the records and images for owner review.

## Refresh launch pins after every switch or rollback

Check status again. Set `REVIEWED_IMAGE` to the independently verified target ID, including `sha256:` and all 64 lowercase hex digits. Compare it with the tag before exporting it in each launch environment. Stop on a mismatch.

```sh
TAG_ID="$(docker image inspect --format '{{.Id}}' ccbox:local-review)" &&
test "$TAG_ID" = "${REVIEWED_IMAGE:?set the reviewed full ID}" &&
export CCBOX_IMAGE="$REVIEWED_IMAGE"
```

Separately update each [pinned Orca wrapper](operations.md#select-the-same-image-in-orca). Keep its tag comparison, explicit bridge setting and profile mode. A wrapper with the old pin will reject a moved tag. Desktop processes may ignore shell exports. Verify a fresh session and child dispatches in a disposable project before resuming work.

## Which launches need confirmation?

These rules apply to clients affected by a switch. Only confirm a pending profile when the intended launch requires it. Managed launches for those clients require an image in the engine's switch history, even when using an alias or full ID.

| Launch | What to do |
| --- | --- |
| Interactive standalone or manual Orca session on the active image | Launch normally. In Orca, ccbox verifies that the local terminal is live and unassigned. Unknown ownership or a late assignment blocks the manual launch. |
| Verified native dispatch or independent `team start` on the active image | Use the existing local profile. ccbox checks the image and target volume and remembers the volume identity across switches. No per-volume confirmation is required. |
| New Claude `serve`, noninteractive run or managed recovery that starts a container | Confirm the exact image and volume first. Managed launches on a historical ID also require a matching confirmation. |
| Existing container or service | It keeps its original image. Attaching does not upgrade it. To migrate a service, arrange a safe shutdown of that specific service, check the profile and explicitly recreate it. |

An ordinary launch, login, shell, trial or dispatch creates **no confirmation proof**. The owner's `ccbox manual` command starts a fresh Orca session with saved role defaults. It cannot resume a session or take client arguments.

For isolated dispatch, create the tree separately and log in from its physical directory before selecting it. An unresolved new child has no target profile to verify. If a dispatch detects a replaced volume, check the original, backup and replacement before explicitly confirming the new volume.

### Confirm only when needed

Use the original management tag. Choose the first command for a shared profile or the second from the **original physical project directory** for an isolated profile.

```sh
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image confirm --agent codex
CCBOX_IMAGE=ccbox:local-review "$CCBOX" image confirm --agent codex --isolated
```

Verify the name, backup and absence of writers. Answer `y` to open the existing **writable** volume, handle first-run prompts, exit normally and type `OK`. Missing or busy volumes are refused. Opening it invalidates the previous confirmation even if the client fails. All tags on the engine share one latest confirmation per volume. Recheck status after failures. A different tag or ID cannot substitute for the required proof.

**Native launcher exceptions.** Native preflight defaults to the coordinator's image and profile mode. If the worker launcher differs or a binding is stale, verify the actual wrapper first. Repeat the matching confirmation with `--native` and answer the additional `y` prompt. This replaces that client's registration on the engine with the active tag, ID and profile mode. Orca settings stay unchanged. A moved tag, wrong image or mismatched mode blocks dispatch. Independent starts and owner recovery use separate tickets.

**Managed recovery.** Inspect `"$CCBOX" lead recovery --all`. Preserve the original checkout, image and volume. For eligible Claude or Codex sessions, verify writer exit and compatibility. Recovery checks the running client version separately from the version that created the history. To confirm a prior image, add `--image "${PREVIOUS:?verify the original full ID}"` without `--native`. The ID must belong to this tag's switch history. Use the suggested one-time `CCBOX_IMAGE` override for that SID only. The active tag stays unchanged. Reconfirm the current image before a launch that requires proof.

## Sources and limits

- Updates cannot add clients. Use a [full build on an unused tag](operations.md#optional-clients) to add Antigravity or Cursor. Each requires its own independently verified installer SHA-256. A script digest cannot authenticate a mutable payload. A checksum from the download site alone cannot establish publisher identity.
- Only a single `--only` client accepts `--version`. Claude and Codex use three-part versions and platform-specific npm packages. Antigravity (`agy`) uses its manifest and SHA-512. Another build requires `--version`, a 16-digit `--agy-build` and `--sha256`. Cursor uses a date and commit suffix with the upstream archive checksum or a separately reviewed `--version` and `--sha256`. Archive SHA-256 values are 64 hex digits without a prefix.
- BuildKit derives one Linux amd64 or arm64 image per batch. Before running a candidate, the host streams the image archive and checks added layer digests, paths and ownership. It verifies architecture, base layers, image configuration, selected versions and unchanged client fingerprints. This can take minutes. Derived updates leave Node and system libraries in place. Status recommends a fresh build after five generations.
- Keep the private per-engine journal under `~/.config/ccbox/image/`, referenced images and rollback tags. Older unpartitioned records require owner review. Never launch temporary `ccbox:checking-` or `ccbox:initial-` images. The local lock cannot prevent external Docker changes. Avoid manual journal edits, pruning, bulk stops and [uninstall](operations.md#remove-the-entry) during updates.
