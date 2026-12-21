# Working on ccbox

Read [contributor checks](CONTRIBUTING.md), [the native review matrix](docs/native-review.md) and [security boundaries](SECURITY.md) before changing the launcher or bridge.

- Prefer native Orca tasks, mail, dispatch and receipts. Limit local extensions to verified gaps. Explain the observed counterexample, minimum state retained, who may read it, retirement conditions and tests.
- Check the actual appointment, live authority, project, runtime, recipient, worktree, task, dispatch instance and lifecycle for each operation. Repeat at issue. Test equivalent entry points, aliases, OD, unknown flags, revocation, delayed responses and a legal next step. Deny new rights by default.
- Send ordinary messages once through native mail. The original recipient may retain accepted messages. Recheck all later replies and actions under current authority. Do not build a second inbox. Separate delivery, collection, answers, tool exit and acceptance.
- Use Python 3.11+ with `python3 -IB tools/maint.py portable`. On macOS also run `python3 -IB tools/maint.py check`. Use synthetic, disposable fixtures. No real account, production daemon, shared container, socket, unrelated checkout or live record belongs in a test. Leave uncertain resources for owner review.
- Never publish credentials, account identifiers, host paths, client binaries or logs. Keep existing deployments, user work, settings, messages and rollback references intact. Ask the owner before any release or external action.
