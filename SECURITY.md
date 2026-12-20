# Security and risk reporting

## Report privately

No public reporting address has been approved. Use a verified private route to the owner if one is available. Otherwise keep the report offline until the owner publishes a channel. Do not open a public issue with sensitive material. Provide a minimized synthetic reproduction, affected code path, expected and observed behavior, and the smallest permission set that reproduces it. Exclude login material, prompts, terminal output, service identifiers, machine paths, private Git data and database copies.

## Trust model

- The host account, physical source directory, Docker engine, locally installed CLI and optional Orca bridge are trusted. A modified launcher or an untrusted path on the host can execute host commands. Review changes before running any script or workflow.
- Container startup uses Linux capabilities for firewall setup and user changes. The client runs as an unprivileged user. Never pass host Docker or Orca sockets, administrative directories, device access or an unrestricted host shell into an agent.
- The project is writable. Code in it may run, change files or affect later host builds. Git configuration and hook protections do not make repository content safe to execute. Protect other worktrees and inspect the effective mounts, including automatic mounts and nested read-only overlays. Back up valuable data separately.
- Initial profiles can enable automatic trust, bypass approvals, request remote control and store credentials as files. Review `image/seed`, `image/trust` and `image/policy` first. Keep host approval and credential settings separate. Treat each configuration volume as sensitive and accessible to the selected client.
- Default web access can transmit data. Network rules and the Claude-only strict mode reduce reachability. They do not prevent disclosure over permitted connections. Disable optional integration when it is unnecessary. Do not use this setup for hostile content on a sensitive host.

## Stop safely

On unexpected dispatch, credential exposure or a missing receipt, stop new assignments. Preserve the original request, instance identities and private evidence. Use the owner's read-only checks before considering recovery. Never repeat a release, overwrite a registry, switch a live bridge, force-stop a shared service or prune a worktree as a diagnostic. Revoke affected credentials through the appropriate provider under the owner's control. See [operations](docs/operations.md) and [team recovery](docs/team.md).
