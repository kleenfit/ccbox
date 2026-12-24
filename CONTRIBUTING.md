# Contributing to ccbox

Read the [security guidance](SECURITY.md), [license](LICENSE) and [third-party notices](THIRD_PARTY.md). Keep examples reproducible with synthetic data. Include the behavior you changed, the smallest case that demonstrates it and the checks you ran. Preserve attribution for any code you reuse.

## Validate a change

Start from the reviewed tip. Use a user-owned physical directory outside projects and a normal account. A shallow checkout or extracted source is sufficient. The commands use the standard library, system Git and Bash. Do not install a client to run tests.

```sh
python3 -IB tools/maint.py portable
python3 -IB tools/maint.py history
```

The first command checks syntax and runs the portable subset for observation consistency, roles, mail, review, handover, recovery, image batches and dispatch checks. The second reads the local history or reports that the archive has none. On macOS, add the full suite.

```sh
./ccbox --help
python3 -IB tools/install.py --dry-run
python3 -IB tools/maint.py check
python3 -IB tools/maint.py suite test_distribution.py
python3 -IB tools/maint.py suite test_org_versions.py
```

The full command runs every distributed Python test script, the sample verifier tests and the shell bridge suite. It constructs isolated Git repositories, exercises four client argument plans, checks mount denials, independent workers, missing receipts and both directions of simulated switching. Synthetic clients replace Docker and Orca. One suite uses temporary loopback listeners and passive listener checks. The runner refuses to substitute a live service. The CI workflow uses the runner's installed Python and a read-only checkout, with no persistent checkout credentials or project secrets.

## Restore a reviewed delivery offline

Start in the directory containing the two files and `SHA256SUMS`. Work in a fresh environment without user or system Git configuration, injected Git variables or credentials. Verify the checksums against a separately trusted handoff before parsing either file. The following expects a single complete branch and an unused destination. It creates no remote.

```sh
set -eu
umask 077
shasum -a 256 -c SHA256SUMS
bundle="$(pwd -P)/ccbox.bundle"
mkdir -m 700 review-tree
cd review-tree
git init --quiet --template= --object-format=sha1 --initial-branch=main
git bundle verify "$bundle"
git bundle list-heads "$bundle"
git bundle unbundle "$bundle"
git update-ref refs/heads/main "${REVIEWED_HEAD:?set the independently verified full commit ID}" ""
git read-tree HEAD
git checkout-index --all
git fsck --full --strict
git remote
git status --short
```

Only `refs/heads/main` should be listed, with the approved commit. Stop on any discrepancy. The last two commands should print nothing. For the source-only form, return to the delivery directory. Inspect `tar -tzf ccbox-source.tar.gz` for one `ccbox/` tree containing only ordinary files. After verification, extract in another fresh directory and run the same checks there. Keep the application separate from the original delivery and other projects.

## If a check stops

Only the current runner may retire its own test allocation. Files under `.testing` belong to a run. If a check stops during cleanup, keep the directory, marker and service ledger together. Verify the original process, lock, directory identity, mount state and absence of handles before a separate cleanup review. Never delete a directory or stop a listener by name, port or PID alone.

## Keep the comparisons meaningful

- The initial launcher is inert source under `tests/fixtures`. Its hash is checked before a disposable dry-run copy compares the launcher's argument vectors, output and return codes.
- The preceding registry writer is assembled only from hashed module files. Unchanged files are shared as source bytes. Changed ones live under `tests/fixtures/previous`. A missing fixture must fail. Review any fixture refresh against its documented stage before changing the hash.
- The five-hop rollback test uses fresh synthetic commits, links and receipts. It exercises real local Git and the switch logic, including an interrupted handoff. It makes no claim about any site's installed versions or readiness.
- Real Docker mounts, freshly built image contents, vendor login flows, native terminal ownership and live release samples require separate site authorization. Never attach real user records as test inputs.

## Review checklist

Use small commits and document behavior changes. Include the failing case and a successful next step. Run `git diff --check` in a Git checkout. Verify that scripts retain executable bits. Inspect all public commits for personal data, embedded links, unreviewed assets, hidden configuration, credentials, copied command output and service identifiers. Retain existing notices and document dependency changes. Do not include images, caches, raw telemetry, profile volumes or test workspaces. Keep the default CI read-only and do not test untrusted patches on a host with a production engine.

## Image and recovery changes

Use synthetic release metadata, archives, Docker replies, terminals and registry records. Keep all checks offline. See [image updates](docs/image-updates.md) for the user-facing behavior.

- In `test_image_update.py`, check picker cancellation, repeated batches, exact candidate reuse, interactive activation, redirected I/O, interrupted switches, rollback and uninstall with outstanding dependencies. Verify a failed batch leaves the active tag intact.
- In `test_image_sources.py`, `test_image_layers.py` and `test_image_probe.py`, reject ambiguous releases, missing checksums, cross-client writes and changes to untouched clients. Preserve explicit installer opt-ins for full builds.
- In `test_image_dispatch.py` and `test_image_update.py`, cover manual terminals, late assignments, native and independent starts, replaced volumes and stale launcher registrations. Verify ordinary launches and dispatches cannot confirm a profile. Check the next allowed launch.
- In `test_recovery_updates.py` and `test_recovery_image_ui.py`, distinguish the running client from the version that created the history. Recheck the original image and volume before issuing a recovery ticket.

## Native changes

Follow [the agent instructions](AGENTS.md) and [the authority matrix](docs/native-review.md). Check all paths, including the explicit OD interface. Review permissions and receipts separately for read, consume, send, wake, interrupt, approve, deny, dispatch, close and release. Include a negative test and the next allowed action.

For automatic release after manager loss, use `test_org_orphan_release.py` and `test_org_release_check.py` in the macOS suite. Cover both departure orders, a single reader detachment, transfer, changed delivery, retained resources, sibling isolation and replay. Verify that only the host owner can record the named worker's proven release. Check for no native writes, no reassignment and no invented receipt. Keep pending stop requests on their own reconciliation path.

An optional, local Node.js inventory comparison detects aliases and flags without executing a vendor program. The CI-compatible tests check data and permissions offline. A version match cannot prove runtime semantics. A separate operator controls any native integration test. The historical CLI fixture preserves its original prompts solely for compatibility comparison. Only the four reviewed consent lines may differ, with the complete launch argument vectors still compared.
