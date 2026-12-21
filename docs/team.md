# Teams, worktrees and recovery

[Host operations](operations.md) · [Container quick reference](../image/policy/guide.md)

## Choose the correct context

A plain launch needs no Orca. For native dispatch, the owner must first configure a compatible local Orca CLI and interactive terminal integration. Follow the [per-client image and profile steps](operations.md) to invoke the reviewed launcher with `--agent claude --`, `--agent codex --`, `--agent agy --` or `--agent cursor --` as appropriate. Confirm each nested client and profile before assigning real work. Avoid automatic approval flags. The bridge is unavailable in strict mode or with `CCBOX_ORCA=0`.

On the **host**, `ccbox lead` opens the appointment and inspection interface. Launching with `--lead` is a deliberate host choice. A coordinator handle alone grants no management rights. The owner controls appointments and defaults. An authorized director can appoint direct staff and delegate work. A leader controls an assigned scope. A worker reports to the current assigning manager. A manually launched worker without a manager can work independently. Never infer abandonment from a missing manager.

Inside a **connected container**, start with the following read-only queries. The local bridge filters commands by identity and role. Running the native host CLI instead can have different effects.

```sh
orca team me
orca team guide
orca team guide worker
```

If no current task is recorded, do not invent a completion message. After reassignment, recovery or promotion, check the current role, reporting line, run and dispatch again. An independent job uses `orca team progress` and `orca team complete`. The authorized manager reviews and uses `orca team accept "$SID"` before closure. Mail delivery and resource exit do not count as acceptance.

## Session controls and notification choices

Use the [manager examples](team-controls.md) to start, adjust and check employees. Verified Codex control uses a dedicated service within one container. Other TUI clients need an explicit handover for model changes. Read the [authority and capability review](native-review.md) before adapting any client interface.

- Use `orca team send` for authorized ordinary letters and native `orca orchestration check --json --full` and `reply` to receive and answer. Once accepted, a message may be known to its original recipient even after revocation. Current access still governs every new action. Legacy `team inbox` handles old letters and local role notices.
- A direct manager can ask for a handover, request immediate delivery or explicitly request a turn interrupt. A native receipt can report ordinary delivery without interruption. Check the original employee's reply and the state of any tools separately. A partial handover requires truthful failure reporting.
- `team deny` can deny a single proven pending prompt. It grants no approval power. Recheck a stop on the original request. Abandon only with explicit acknowledgment that processes, mounts and files may remain. Keep same-directory manual sessions independent.
- Do not assume a broad administrator passthrough. Even explicit OD access uses normal dispatch and checkout checks. A new command, alias or permission requires review.
- Claude's bundled new profile starts with automatic Remote Control off. The bridge does not add an RC flag. Existing preferences and explicit service or manual connection requests still apply.

## Independent trees and precise dispatch

A leader can inspect `orca worktree list --json`. Match the complete ID or instance selector, physical path, Git branch, current writer and repository. Use separate trees for concurrent writers. The owner must prepare an explicit creation root only for independent creation. In the protected account directory `~/.config/ccbox/worktrees/<configKey>`, verify the project key from the inspected repository. The directory must be private (0700) and `roots.json` must be private (0600). Back up existing rules and substitute actual verified values in this schema.

```json
{
  "repoId": "REPOSITORY_ID",
  "default": "project",
  "roots": {
    "project": "/example/path/to/project/.trees"
  }
}
```

Use an existing owner-controlled, ignored subdirectory inside the project for `project`. A verified external Orca-managed worktree root can instead be named `orca`. Verify external tree visibility in Orca. Never use aliases or a guessed path. Existing target dispatch and directory delegation do not need this file.

Inside an authorized leader container, the following creates one tree without an agent. Inspect its receipt, including branch, HEAD, path, parent, instance and verification status.

```sh
orca worktree create --name parser --branch feature/parser --display-name "Parser checks" \
  --base-branch main --no-parent --json
```

A local branch or verified full commit selects the Git base. Use `--parent-worktree "$PARENT"` instead of `--no-parent` to select an existing sidebar parent. Omitting both allows group routing. Preview display-name changes with `orca worktree set --worktree "$TREE" --display-name "Parser"`. Inspect the plan, then use `orca worktree apply --plan "$PLAN"` and `orca worktree verify --plan "$PLAN"`. The reporting line is independent of the tree hierarchy.

Use `orca orchestration run-current --json` to inspect the manager's run. If one is needed, create it once with `orca orchestration run-create --objective "Check parser behavior" --json`. For a normal unreviewed assignment, set `TREE` to the verified selector. Set `MAIN` and `ASSETS` to already authorized absolute paths. Both extra directories must exist. Omit unnecessary grants.

```sh
orca orchestration worker-start --worktree "$TREE" --agent codex --keep-open \
  -w "$MAIN/runs" -r "$ASSETS" --spec "Check the parser and report failing cases" --json --full
orca worktree dispatch-verify --worktree "$TREE" --dispatch "$DISPATCH" --json
```

Read `DISPATCH` from the first response before running the second line. `current` shares the current tree and `new-child` creates a child during dispatch. An existing target must be idle. Delegation cannot increase the manager's actual access, remove a nested read-only restriction or grant internal mounts. Extra mounts are opt-in. Revoking a role does not unmount an existing directory. Plan a safe handoff before changing mounts.

## Review and release

For a reviewed assignment, first create the source task in the manager's run. Open the gate with `orca team review open "$TASK"` before defining downstream dependencies. Depend on the review ID. Replace `--spec` and its text with `--task "$TASK" --run "$RUN"` and keep `--keep-open` for every attempt. See `orca team guide leader` for the exact flow.

A native worker reads `orca orchestration brief --dispatch "$DISPATCH" --json`, asks with `orca orchestration ask --question "Which inputs matter?" --json` if necessary, reads replies with `orca orchestration check --json --full` and sends one accurate `worker_done` report for that task and dispatch. The manager consumes the report, examines the actual artifacts and approves only the verified result with `orca team review approve "$GATE" "$DISPATCH"`. A returned attempt retains its own outcome. Renewed work must be checked against its new dispatch. A director with an appointed native leader checks the upstream assignment separately.

After acceptance and settlement of descendants, release retained staff from leaves upward using `orca orchestration worker-release --dispatch "$DISPATCH" --json`. Verify the original terminal and full container identity, task and review status, then recheck the worktree. A later leader may dispatch a different client to the same verified tree. Terminals, listeners, container exits and workspace activity are separate facts.

## Missing receipts

Preserve the exact request and original identities. Do not reissue an uncertain action. Inside the container use `orca team guide recovery`. The owner can inspect `ccbox lead closeout "$SID"` on the host. After checking the evidence, `ccbox lead stop-check "$MANAGER_SID"` reconciles a pending stop or release request. `ccbox lead release-check "$WORKER_SID"` checks an observed automatic release. Neither recreates the original receipt. Stopped and released are distinct. Unknown ownership, changed consumers, unresolved reviews and manual retention require owner review. Mailbox transfer does not transfer approval authority. Do not infer that a workspace is inactive from process exit.
