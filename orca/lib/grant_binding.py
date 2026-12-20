"""Prove which *new* Orca terminal can receive a pending host-side mount grant."""
from worktree_host import Refused, clean, local_scope, require, selector, token
from worktree_create import check_heads


def placement(host, worker, opts, term, project, expected):
    key = worker["worktreeId"]
    require(key == host.repo + "::" + project, "启动目录与派发工作树不符")
    mode = opts["--worktree"]
    start = worker["startOptions"]
    require(start["worktree"] == mode and start["terminal"] is None
            and start["mode"]["mode"] == "terminal" and start["baseBranch"] is None
            and start["name"] == opts.get("--name"), "不是请求的新终端启动")
    effects = worker["effects"]
    require(isinstance(effects, list)
            and sorted(e["kind"] for e in effects) == ["setup", "terminal", "worktree"],
            "派发效果不完整或存在额外终端")
    for item in effects:
        if "hostScope" in item:
            local_scope(item)
    effect = {e["kind"]: e for e in effects}
    tree, setup, terminal = effect["worktree"], effect["setup"], effect["terminal"]
    require(tree["id"] == key and terminal["role"] == "agent"
            and terminal["action"] == "created" and terminal["id"] == term
            and setup["state"] == worker["setupState"], "员工终端、工作树或初始化不符")
    host.refresh()
    if mode == "new-child":
        local_scope(tree)
        require(expected is None and key != host.tree and tree["action"] == "created_child"
                and start["resolvedWorktreeId"] is None and start["repo"] == host.repo
                and opts["--setup"] == start["setup"] == setup["action"]
                == setup["requested"] == setup["effective"] == "skip"
                and start["setupSource"] == setup["source"] == "explicit_request"
                and setup["state"] in ("not_configured", "skipped") and not setup.get("terminalHandle"),
                "未确认新子树或跳过初始化")
        row = host.show(key)
        require(row["parentWorktreeId"] == host.tree, "新树不属于本次派发的父树")
        check_heads(host, row)
    else:
        require(tree["action"] == "reused" and start["resolvedWorktreeId"] == key
                and start["repo"] is None and "--setup" not in opts
                and start["setupSource"] == "existing_worktree"
                and start["setup"] == setup["action"] == setup["state"] == "not_applicable",
                "未确认复用原树或存在异常初始化")
        if mode == "current":
            require(expected is None and key == host.tree and project == host.project,
                    "派发位置不是当前树")
            check_heads(host, None)
        else:
            from worktree_dispatch import target
            require(expected is not None and mode == selector(expected)
                    and key == expected["id"] and target(host, key) == expected,
                    "精准派发原树实例、分支或目录已变")
    return key


def pending(host, request_id):
    req = host.call("orchestration", "request-show", "--request", token(request_id), "--full")
    require(req["requestId"] == request_id and req["state"] == "pending"
            and req["method"] == "orchestration.workerStart", "不是本次待启动的请求")
    accepted = req["receipt"]["accepted"]
    dispatch, task = token(accepted["dispatchId"]), token(accepted["taskId"])
    info = host.call("orchestration", "worker-show", "--dispatch", dispatch, "--full")
    return dispatch, task, info


def bind(host, request_id: str, opts: dict, term: str, project: str, agent: str, expected) -> dict:
    """Read one snapshot. Never infer a match from a path, agent or launch order alone."""
    try:
        require(token(term).startswith("term_") and term != host.handle)
        name = opts["--agent"]
        require(agent == {"claude": "claude", "codex": "codex", "antigravity": "agy",
                          "cursor": "cursor"}[name], "启动的 Agent 不符")
        dispatch, task, info = pending(host, request_id)
        d, w, r = info["dispatch"], info["worker"], info["terminalResource"]
        run = token(d["runId"])
        require(d["id"] == w["dispatchId"] == dispatch and d["status"] == "pending"
                and d["taskId"] == task == opts.get("--task", task) and run == opts.get("--run", run)
                and d["retryOfDispatchId"] == opts.get("--retry-of")
                and d["followUpOf"] is None and d["capabilityRevokedAt"] is None
                and not info.get("handedOnTo") and not info.get("server") and not info.get("coordinatedFrom")
                and w["state"] == "starting" and w["stage"] == "terminal_readying",
                "任务、重试或派发状态不匹配")
        if d["hostScope"] is not None:
            local_scope(d)
        # While Orca waits for the foreground agent, observation can say
        # identity_changed and the assignee can still be null. Custody is already
        # durable. Require its original endpoint and check that endpoint directly.
        require(r["originDispatchId"] == r["ownerDispatchId"] == dispatch
                and r["priorOwnerDispatchIds"] == [] and r["ownershipState"] == "owned"
                and r["releaseState"] == "not_requested" and r["worktreeId"] == w["worktreeId"]
                and r["endpointId"] == w["runtimeEpoch"] == host.runtime
                and r["terminalHandle"] == w["agentTerminalHandle"] == term
                and d["assigneeHandle"] in (None, term)
                and d["processIncarnation"] in (None, r["endpointIncarnation"]),
                "派发未持有新终端或终端归属已变")
        start = w["startOptions"]
        requested = start["launch"]["requested"]
        require(start["agent"] == requested["agent"] == start["launch"]["effective"]["agent"] == name
                and requested["model"] == opts.get("--model")
                and requested["effort"] == opts.get("--effort"), "Agent 或启动参数不符")
        owner = host.call("orchestration", "run-show", "--id", run, "--full")["run"]
        require(owner["id"] == run and owner["coordinator_handle"] == host.handle,
                "Run 不属于当前 Leader")
        key = placement(host, w, opts, term, project, expected)
        t = host.call("terminal", "show", "--terminal", term)["terminal"]
        incarnation = clean(t["ptyId"]) + ":" + token(t["incarnationId"])
        require(t["handle"] == term and t["connected"] is True and t["orphaned"] is False
                and t["executionHostId"] == "local" and t["worktreeId"] == key
                and t["worktreePath"] == project and incarnation == r["endpointIncarnation"]
                and incarnation != host.instance, "无法核实新员工的本地终端实例")
        host.check_terminal()
        return dict(dispatch=dispatch, task=task, run=run, terminal=term, incarnation=incarnation, tree=key)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        raise Refused("无法核实委派请求、工作树和终端归属") from exc
