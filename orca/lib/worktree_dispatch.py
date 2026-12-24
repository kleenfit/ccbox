"""Place a supervised worker on a verified checkout, holding Host's repository lock."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import terminal_scope as scope

from worktree_host import (Refused, clean, decode, directory, git_line, local_scope, read,
                           require, save, selector, token)
from worktree_create import check_heads, head

BUSY = "目标已占用。请原负责人审核并释放，等待终端及原容器退出，勿接管或重复派发"
UNCERTAIN = ("派发可能已生效，禁止重派。先查 worker-list、worker-show 或 request-show；"
             "用 worktree dispatch-verify --worktree <原实例> --dispatch <原派发> 复核")
LABELS = {"claude": "", "codex": "codex", "antigravity": "agy", "cursor": "cursor"}
INSPECT = ('{{.Id}}|{{.State.Running}}|{{.HostConfig.AutoRemove}}|{{.Config.Tty}}|'
           '{{index .Config.Labels "ccbox"}}|{{index .Config.Labels "ccbox.orca.terminal"}}|'
           '{{index .Config.Labels "ccbox.mode"}}|{{index .Config.Labels "ccbox.project"}}|'
           # Docker can render an absent map entry as "<no value>". Claude omits
           # this label. Suppress only a missing/empty value, never a literal string.
           '{{if index .Config.Labels "ccbox.agent"}}{{index .Config.Labels "ccbox.agent"}}{{end}}')


def image_preflight(agent, project=None, reference=None, *, native=False, defer_unknown=False, dispatch=False):
    """Consult this installation's image journal before reserving a new client."""
    try:
        # The lightweight host kit may have no image manager. Only a genuinely
        # absent journal is optional. Bad permissions or a link must not opt out.
        try:
            (Path.home() / ".config/ccbox/image").lstat()
        except FileNotFoundError:
            return reference
        require(isinstance(agent, str) and agent in LABELS, "请指定支持的客户端")
        lib = Path(__file__).resolve().parents[2] / "lib"
        file = lib / "image.py"
        dependency = lib / "image_sources.py"
        for path in (file, dependency):
            require(path.resolve(strict=True) == path and path.is_file(), "镜像管理模块异常")
        loaded = sys.modules.get("image_sources")
        require(loaded is None or getattr(loaded, "__file__", None) == str(dependency),
                "镜像管理模块来源不符")
        spec = importlib.util.spec_from_file_location("_ccbox_image", file)
        module = importlib.util.module_from_spec(spec)
        previous = sys.path[:]
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path[:] = previous
        if native:
            return module.preflight(agent, project=project, native=True, defer_unknown=defer_unknown)
        if dispatch:
            return module.preflight(agent, project=project, reference=reference, dispatch=True)
        return module.preflight(agent, project=project, reference=reference)
    except ValueError as exc:
        raise Refused(str(exc)) from exc
    except (OSError, RuntimeError, ImportError, AttributeError, TypeError, SyntaxError) as exc:
        raise Refused("无法核实镜像和配置卷，请先核对 image status") from exc


def registry(host):
    path = host.store / "dispatches.json"
    if not os.path.lexists(path):
        require(not (host.priv / "targeted").exists(), "原派发记录丢失，需宿主复核")
        return dict(repoId=host.repo, pending={}, workers={})
    data = decode(read(path, 16 * 1024 * 1024))
    require(data["repoId"] == host.repo, "派发记录不属于本仓")
    return data


def persist(host, data):
    host.guard()
    save(host.store / "dispatches.json", data)


def target(host, key):
    require(key != host.tree, "本会话所在树请显式使用 current")
    return checkout_identity(host, key)


def checkout_identity(host, key):
    row = host.show(key)
    check_heads(host, None)
    root = directory(Path(row["path"]))
    branch = row["branch"]
    require(head(host, branch) == host.rows[key]["head"], "工作树 HEAD 与本地分支不一致")
    # Include hidden checkouts too. A Git --force checkout can otherwise defeat branch exclusion.
    matches = 0
    admins = host.common / "worktrees"
    for admin in [host.common, *(directory(admins).iterdir() if os.path.lexists(admins) else [])]:
        if git_line(directory(admin) / "HEAD").casefold() == ("ref: " + branch).casefold():
            require(not os.path.lexists(admin / "locked"), "目标 Git 工作树已锁定")
            matches += 1
    require(matches == 1, "一条分支必须只对应一棵工作树")
    info = root.stat()
    return dict(id=key, path=row["path"], instanceId=row["instanceId"], branch=branch,
                dev=info.st_dev, ino=info.st_ino)


def overlaps(a, b):
    # A move or a branch switch must not make an unresolved claim disappear.
    return (a["id"] == b["id"] or a["instanceId"] == b["instanceId"]
            or (a["dev"], a["ino"]) == (b["dev"], b["ino"])
            or a["branch"].casefold() == b["branch"].casefold())


def docker(host, *args):
    host.guard()
    try:
        out = subprocess.run([os.environ.get("CCBOX_ORCA_DOCKER") or "docker", *args],
                             cwd=host.project, env=host.env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=min(6, host.deadline - time.monotonic()), check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused("Docker 占用或容器核验失败") from exc
    return out.stdout.decode().removesuffix("\n")


def containers(host, tree):
    ids = docker(host, "ps", "-q", "--no-trunc", "--filter", "label=ccbox=1",
                 "--filter", "label=ccbox.project=" + tree["path"]).splitlines()
    require(all(re.fullmatch("[a-f0-9]{64}", cid) for cid in ids), "容器 ID 异常")
    return ids


def idle(host, tree, *, dispatch=None):
    phase = "start" if dispatch is not None else "view"
    items = scope.inventory(host, tree, phase)
    live = []
    for item in items:
        if item.get("agentIdentity"):
            scope.block(phase, "agent", item["handle"])
        # Keep display-only tabs in the handle exclusion set.
        if scope.display_only(item):
            continue
        if item.get("connected") is not True or item.get("verdict", "live") != "live":
            scope.block(phase, "identity", item["handle"])
        live.append(item)
    result = host.call("agent", "list", "--worktree", selector(tree))
    agents, hosts = result["agents"], result["hostScope"]
    require(isinstance(agents, list) and result["truncated"] is False
            and hosts["hostIds"] == ["local"] and hosts["omittedHostIds"] == [], "占用清单不完整")
    require(not agents, f"Orca 列出 {len(agents)} 名 Agent。" + BUSY)
    ids = containers(host, tree)
    require(not ids, f"存在 {len(ids)} 个运行中的 ccbox 容器。" + BUSY)
    if dispatch is not None and live:
        if not (host.priv / "team-id").is_file():
            scope.block("start", "binding", live[0]["handle"])
        import org_state as db
        import model_start
        with db.locked() as s:
            actor = model_start.actor(s, host, dispatch, tree)
            scope.prepare(s, actor, host, tree, items, retry="--retry-of" in dispatch)
            if actor.get("launchPeers"):
                db.commit(s)
    return [item["handle"] for item in items]


def own_run(host, run_id):
    run = host.call("orchestration", "run-show", "--id", token(run_id), "--full")["run"]
    require(run["id"] == run_id and run["coordinator_handle"] == host.handle,
            "Run 不属于本终端")


def placement(effects, tree):
    rows = [e for e in effects if e["kind"] == "worktree"]
    require(len(rows) == 1 and rows[0]["id"] == tree["id"] and rows[0]["action"] == "reused",
            "派发未复用指定工作树")
    for item in effects:
        if "hostScope" in item:
            local_scope(item)
        if item["kind"] == "setup":
            require(item["action"] == "not_applicable", "派发异常执行了初始化")
    agents = [e for e in effects if e["kind"] == "terminal"]
    require(len(agents) == 1 and agents[0]["role"] == "agent" and agents[0]["action"] == "created",
            "没有新建独立员工终端")
    return token(agents[0]["id"])


def confirm_exit(host, resource):
    # Orca 1.4.312 can say identity_changed after a normal shutdown. As in
    # session.sh, only accept an exit record for the exact original process.
    term = token(resource["terminalHandle"])
    t = host.call("terminal", "show", "--terminal", term)["terminal"]
    require(t["handle"] == term and t["executionHostId"] == "local"
            and clean(t["ptyId"]) + ":" + token(t["incarnationId"]) == resource["endpointIncarnation"],
            "终端实例已变")
    t = host.call("terminal", "read", "--terminal", term, "--limit", "1")["terminal"]
    require(t["handle"] == term and t["status"] == "exited", "无法确认原终端退出")


def closed(host, info):
    """Orca can stop an unretained worker without a separate release request."""
    r = info["terminalResource"]
    status = info["observation"]["status"]
    if r.get("retainedReason") == "user_kept":
        return False
    if r["ownershipState"] == r["releaseState"] == "released":
        if status == "identity_changed":
            confirm_exit(host, r)
        return status in ("exited", "missing", "identity_changed")
    return (info["worker"]["state"] == "stopped" and r["ownershipState"] == "owned"
            and r["releaseState"] == "not_requested" and status in ("exited", "missing"))


def observe(host, dispatch, record, *, new=False, closing=False, op=None, info=None):
    """Full worker + owner + original terminal + ccbox CID, also used for recovery."""
    tree = record["tree"]
    require(record["leader"] == host.handle and record["session"] == host.instance
            and record["runtime"] == host.runtime and target(host, tree["id"]) == tree,
            "领导、工作树实例、路径或分支已变")
    if info is None:
        info = host.call("orchestration", "worker-show", "--dispatch", token(dispatch), "--full")
    d, w, r = info["dispatch"], info["worker"], info["terminalResource"]
    # 1.4.312 may leave the host scope null on a reused local checkout. In this
    # case require the resolved local instance, the original launch options AND
    # the live local terminal and matching endpoint below. Never accept remote scope.
    launch = w.get("startOptions") or {}
    if d["hostScope"] is not None:
        local_scope(d)
    if new or (d["hostScope"] is None and not record.get("previous")):
        require(launch["worktree"] == selector(tree) and launch["resolvedWorktreeId"] == tree["id"]
                and launch["agent"] == record["agent"] and launch["terminal"] is None
                and launch["setup"] == "not_applicable" and launch["setupSource"] == "existing_worktree",
                "无法确认原本地工作树启动参数")
    run, task = token(d["runId"]), token(d["taskId"])
    own_run(host, run)
    term = token(r["terminalHandle"])
    # A stop before readiness can leave both assignee fields null. This is
    # admissible ONLY for archiving a known, released failure, never for
    # acquiring control of a terminal or a follow-up Dispatch.
    unassigned = op == "retire" and d.get("assigneeHandle") is None
    if unassigned:
        require(new and closing and record["dispatch"] == dispatch and not record.get("grant")
                and d["assigneeHandle"] is None and d["processIncarnation"] is None
                and clean(d["capabilityRevokedAt"]) and d["lastFailure"] == "stopped"
                and d["followUpOf"] is None and r["releaseError"] is None
                and d["status"] == "failed" and w["state"] == "stopped" and w["stage"] == "process_stopped"
                and r["ownershipState"] == r["releaseState"] == "released" and clean(r["releaseCompletedAt"])
                and r["originDispatchId"] == dispatch and r["priorOwnerDispatchIds"] == []
                and r["worktreeId"] == tree["id"] and r["endpointId"] == w["runtimeEpoch"] == host.runtime)
        confirm_exit(host, r)
        require(term not in idle(host, tree))
    require(d["id"] == w["dispatchId"] == r["ownerDispatchId"] == dispatch
            and (unassigned or (d.get("assigneeHandle", term) == term
                 and d.get("processIncarnation", r["endpointIncarnation"]) == r["endpointIncarnation"]))
            and d.get("retryOfDispatchId") == record.get("retry")
            and d.get("followUpOf") == (None if record.get("explicitContinuation") else record.get("previous"))
            and (not record.get("explicitContinuation") or
                 (r["priorOwnerDispatchIds"] == record["lineage"] and record["lineage"][-1] == record["previous"]))
            and w["worktreeId"] == r.get("worktreeId", tree["id"]) == tree["id"]
            and r["endpointId"] == w.get("runtimeEpoch", host.runtime) == host.runtime
            and w["agentTerminalHandle"] == term and term.startswith("term_")
            and term != host.handle and not info.get("handedOnTo")
            and not info.get("server") and not info.get("coordinatedFrom")
            and info["observation"].get("terminalHandle", term) == term, "派发或终端归属不符")
    released = closed(host, info)
    if unassigned:
        require(released)
        record = dict(record, neverAssigned=True)
    require(not record.get("released") or released, "已结束的派发不能恢复控制权")
    status = info["observation"]["status"]
    retained = (r["ownershipState"] == "owned" and r["releaseState"] == "retained"
                and r["retainedReason"] == "user_requested")
    if op == "supplement":
        require(retained and w["state"] == "stopped", "停止后保留状态已变")
    if op == "fence":
        require(released and status != "identity_changed", "未确认原终端关闭")
    inactive = (op in ("supplement", "worker-release") and retained
                and w["state"] in ("stopped", "succeeded", "failed", "abandoned")
                and status in ("exited", "missing", "identity_changed"))
    if inactive and status == "identity_changed":
        confirm_exit(host, r)
    if not released and not inactive:
        require(status == "live" and info["observation"].get("exactWorker", True)
                and w["state"] in
                ("ready", "active", "succeeded", "failed", "stopped", "abandoned"),
                "员工未就绪或终端存活状态不明")
    if new:
        require(placement(w["effects"], tree) == term and term not in record["prior"],
                "未确认目标 Agent 或新终端")
    actual = dict(run=run, task=task, terminal=term, resource=token(r["id"]),
                  incarnation=clean(r["endpointIncarnation"]))
    if record.get("grant"):
        audit = decode(read(host.store / ("grant-" + token(record["grant"]) + ".json")))
        require(audit["request"] == record["grant"] and audit["runtime"] == host.runtime
                and audit["leader"] == host.handle and audit["session"] == host.instance
                and audit["tree"] == tree["id"] and audit["terminal"] == term
                and audit["incarnation"] == actual["incarnation"] and audit["run"] == run
                and (record.get("previous") or (audit["dispatch"] == dispatch and audit["task"] == task)),
                "缺少与原容器匹配的委派记录")
        require(record.get("cid", audit["cid"]) == audit["cid"], "委派容器已改变")
        record = dict(record, cid=audit["cid"])
    for k, value in actual.items():
        require(record.get(k) in (None, value), "任务、派发或终端已替换")
    ids = containers(host, tree)
    if released and op != "fence":
        require(closing and not ids, "尚未确认原终端与容器退出")
    elif inactive and not ids:
        require(record.get("cid"), "缺少原容器记录")
    else:
        require((r["ownershipState"] == "owned" or op == "fence") and len(ids) == 1
                and record.get("cid", ids[0]) == ids[0], "未确认唯一的原 ccbox 容器")
        require(status != "identity_changed", "终端身份已变")
        if status == "live":
            t = host.call("terminal", "show", "--terminal", term)["terminal"]
            require(t["handle"] == term and t["connected"] is True and t["orphaned"] is False
                    and t["executionHostId"] == "local" and t["worktreeId"] == tree["id"]
                    and t["worktreePath"] == tree["path"] and
                    clean(t["ptyId"]) + ":" + token(t["incarnationId"]) == actual["incarnation"],
                    "员工终端与工作树不符")
        cid = ids[0]
        details = docker(host, "container", "inspect", "-f", INSPECT, cid)
        require(details == "|".join([cid, "true", "true", "true", "1", term, "run", tree["path"],
                                    LABELS[record["agent"]]]), "员工容器身份或项目标签不符")
        actual["cid"] = cid
    host.check_terminal()
    return dict(record, **actual, released=released), w["state"]


def verify(host, value, dispatch):
    key = host.resolve(value)
    data = registry(host)
    record = data["workers"].get(dispatch)
    pending = record is None
    if pending:
        record = data["pending"].get(key)
    require(record and record["tree"]["id"] == key and record.get("dispatch", dispatch) == dispatch,
            "没有匹配的原派发或待核记录")
    if pending and record.get("grant") and not os.path.lexists(
            host.store / ("grant-" + token(record["grant"]) + ".json")):
        from grant_dispatch import failed_start
        failure = failed_start(host, dispatch, record)
        data.setdefault("failedStarts", {})[dispatch] = dict(record, **failure)
        del data["pending"][key]
        persist(host, data)
        return dict(verified=True, dispatchId=dispatch, state="failed", worktreeId=key,
                    selector=selector(record["tree"]), granted=False, terminalExited=True)
    record, state = observe(host, dispatch, record, new=pending,
                            closing=not pending or record.get("dispatch") == dispatch,
                            op="retire" if pending and record.get("dispatch") == dispatch else None)
    if pending:
        del data["pending"][key]
    if record.get("neverAssigned"):
        data.setdefault("failedStarts", {})[dispatch] = record
    else:
        data["workers"][dispatch] = record
    persist(host, data)
    return dict(verified=True, dispatchId=dispatch, state=state, runId=record["run"],
                worktreeId=key, selector=selector(record["tree"]), released=record["released"])


def bound(host, op, dispatch, original_cid):
    """Check the pinned identity before lifecycle calls and again before any fallback."""
    data = registry(host)
    require(dispatch not in data.get("failedStarts", {}), "这次委派未启动，原终端已退出")
    workers = data["workers"]
    info = host.call("orchestration", "worker-show", "--dispatch", token(dispatch), "--full")
    require(info["worker"]["worktreeId"] not in data["pending"]
            and not any(rec.get("dispatch") == dispatch for rec in data["pending"].values()), UNCERTAIN)
    resource = info["terminalResource"]
    previous = dispatch if dispatch in workers else None
    if previous is None:
        # Recover a lost send receipt only along Orca's recorded ownership chain.
        for key, row in workers.items():
            if "successor" not in row and (row["resource"] == resource["id"]
                                            or row["terminal"] == resource["terminalHandle"]):
                previous = key
                break
        if previous is None:
            return  # unrelated current/new-child dispatch
    require(op != "retry", "精准派发重试须用 --worktree 指定原实例")
    record = workers[previous]
    require("successor" not in record, "已交接，请使用最新派发编号")
    host.refresh()
    if op == "after" and info.get("handedOnTo"):
        dispatch = token(info["handedOnTo"])
        info = host.call("orchestration", "worker-show", "--dispatch", dispatch, "--full")
    if previous != dispatch:
        require(not (host.priv / "team-id").exists(), "意外的原生追单，禁止自动继承控制权")
        resource = info["terminalResource"]
        require(previous in resource["priorOwnerDispatchIds"] and dispatch not in workers
                and not record["released"], "无法证明原终端已转交给这个派发")
        record = dict(record, task=None, dispatch=dispatch, previous=previous, retry=None)
    checked, _ = observe(host, dispatch, record, closing=op == "after", op=op, info=info)
    if op == "worker-release" and original_cid == "":
        require(info["observation"]["status"] in ("exited", "missing", "identity_changed")
                and not containers(host, record["tree"]), "未确认原容器已退出")
    elif op in ("worker-stop", "worker-release", "fence", "supplement"):
        require(original_cid == record["cid"], "回收前容器身份已变")
    if op != "fence":
        if previous != dispatch:
            workers[previous]["successor"] = dispatch
        workers[dispatch] = checked
        persist(host, data)


def options(host, args, native=False):
    # Only accept the bridge's normalized argv. The selector, environment and output
    # flags are reconstructed here. No path from a container is opened on the host.
    opts = {}
    fields = {"--task", "--spec", "--task-title", "--spec-file", "--parent", "--deps",
              "--run", "--for", "--retry-of", "--agent", "--model", "--effort"}
    if native:
        fields.update(("--worktree", "--setup", "--name"))
    it = iter(args)
    for name in it:
        if name in ("--json", "--full"):
            continue
        if name == "--environment":
            require(next(it, None) == "local")
            continue
        require(name not in opts and (name in fields or name == "--keep-open"))
        opts[name] = None if name == "--keep-open" else next(it, None)
        if name in fields:
            require(opts[name] and not opts[name].startswith("-"))
    if "--spec-file" in opts:
        require(opts["--spec-file"] == str(host.priv / "f.1"))
    require(opts["--agent"] in LABELS)
    require("--effort" not in opts or "--model" in opts, "--effort 要同时指定 --model")
    return opts


def check_tasks(host, opts):
    run_id = opts.get("--run")
    if not run_id:
        run = host.call("orchestration", "run-current", "--full")["run"]
        if run:
            run_id = token(run["id"])
            require(run["coordinator_handle"] == host.handle)
    if run_id:
        own_run(host, run_id)
    tasks = set(json.loads(opts.get("--deps", "[]")))
    tasks.update(opts[k] for k in ("--task", "--parent") if k in opts)
    if tasks:
        require(run_id, "任务需要本终端已绑定的 Run")
        result = host.call("orchestration", "task-list", "--run", run_id, "--full")
        require(result["runId"] == run_id and not result["legacyReadOnly"]
                and tasks <= {t["id"] for t in result["tasks"] if t["run_id"] == run_id},
                "任务、依赖或父任务不属于本 Run")
    return run_id


def check_previous(host, data, tree, run, opts, *, verified=None):
    retry = opts.get("--retry-of")
    if retry:
        old = data["workers"].get(retry)
        if old:
            require(old["tree"] == tree and old["task"] == opts["--task"] and old["run"] == run,
                    "仅可在原树上重试本次派发的原任务")
            checked, state = observe(host, retry, old, closing=True)
            require(checked["released"] and state == "failed", "须先确认原派发已失败并释放")
        else:
            # A child created by its original start has no precise-dispatch record.
            require(verified == tree,"未确认原派发、退出及原树实例")
    for key, old in data["workers"].items():
        if old["released"] or "successor" in old or not overlaps(old["tree"], tree):
            continue
        # Native auto-release may have happened since the last call. Only retire a
        # claim with evidence that the original resource was released, never by TTL.
        info = host.call("orchestration", "worker-show", "--dispatch", key, "--full")
        r = info["terminalResource"]
        require(info["dispatch"]["id"] == info["worker"]["dispatchId"] == r["ownerDispatchId"] == key
                and info["worker"]["worktreeId"] == tree["id"] and info["dispatch"]["runId"] == old["run"]
                and r["endpointId"] == old["runtime"] and r["terminalHandle"] == old["terminal"]
                and r["id"] == old["resource"] and r["endpointIncarnation"] == old["incarnation"]
                and old["tree"] == tree and closed(host, info),
                "原派发 " + key + " 尚未确认释放。" + BUSY)
        old["released"] = True


def start(host, value, timeout, *args, grants=None, selection=None):
    opts = options(host, args)
    key = host.resolve(value)
    tree = target(host, key)
    data = registry(host)
    require(not any(overlaps(row["tree"], tree) for row in data["pending"].values()), UNCERTAIN)
    run = check_tasks(host, opts)
    # idle() may reserve terminal origins. Refuse before even that claim.
    image_preflight(opts["--agent"], tree["path"], native=True)
    verified = None
    if selection and "--retry-of" in opts:
        import model_start
        verified = model_start.precheck(host,dict(opts,**{"--run":run}),tree)
    check_previous(host, data, tree, run, opts, verified=verified)
    prior = idle(host, tree, dispatch=opts)
    host.refresh()
    require(target(host, key) == tree, "派发前工作树已变")
    host.check_terminal()
    if run:
        opts["--run"] = run
    opts["--worktree"] = selector(tree)
    argv = [host.bin, "orchestration", "worker-start", "--environment", "local", "--json", "--full"]
    for k, v in opts.items():
        argv.append(k)
        if v is not None:
            argv.append(v)
    record = dict(tree=tree, leader=host.handle, session=host.instance, runtime=host.runtime,
                  run=run, task=opts.get("--task"), agent=opts["--agent"], prior=prior,
                  requested={k:opts.get("--"+k) for k in ("agent","model","effort")},
                  retry=opts.get("--retry-of"), createdAt=time.time())
    grant = None
    if grants or selection:
        from grant_dispatch import Grant
        from grant_paths import check_project
        grant = Grant(host, grants, selection) if selection else Grant(host, grants)
        if selection:
            record.update(selection=selection, hasGrants=bool(grants))
        check_project(grant.plan, tree["path"])
        record["grant"] = grant.id
    data["pending"][key] = record
    (host.priv / "targeted").touch()
    persist(host, data)
    try:
        host.guard()
        remaining = min(int(timeout), host.deadline - time.monotonic() - 12)
        require(remaining > 0, "派发超时")
        if grant:
            proc = grant.run(argv, opts, tree, remaining)
        else:
            (host.priv / "issued").touch()
            proc = subprocess.run(argv, cwd=host.project, env=host.env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=remaining)
        # Preserve Orca's recovery IDs even when the receipt itself cannot be trusted.
        sys.stdout.buffer.write(proc.stdout)
        sys.stderr.buffer.write(proc.stderr)
        raw = decode(proc.stdout)
        require(raw["_meta"]["runtimeId"] == host.runtime, "Orca 运行时已变")
        result = raw["result"]
        dispatch = token(result["dispatchId"])
        record["dispatch"] = dispatch
        persist(host, data)
        if grant:
            grant.receipt(result)
        require(dispatch not in data["workers"] and proc.returncode == 0
                and raw["ok"] is True and result["state"] == "ready", "未收到全新 ready 回执")
        record["terminal"] = placement(result["effects"], tree)
        for field in ("task", "run"):
            actual = token(result[field + "Id"])
            require(record[field] in (None, actual), "派发的 Run 或任务与请求不符")
            record[field] = actual
        persist(host, data)
        host.refresh()
        verify(host, selector(tree), dispatch)
        print("ccbox: 已核验工作树实例、Run、独立终端和 ccbox 容器。", file=sys.stderr)
        return 0
    except (Refused, OSError, ValueError, TypeError, KeyError, AttributeError,
            RuntimeError, subprocess.SubprocessError) as exc:
        if (selection and getattr(grant,"submitted",None) is False
                and data["pending"].get(key) is record):
            # Never infer non-submission from the absence of the rate-limit marker.
            # An uncertain submission keeps the original claim for verification.
            del data["pending"][key]
            persist(host,data)
            print("ccbox: 派发前核验失败，未调用 Orca",str(exc) if isinstance(exc, Refused) else "",file=sys.stderr)
            return 126
        if grant:
            print("ccbox:", grant.failure or "", "核对 request-show --request " + grant.id, file=sys.stderr)
        print("ccbox:", str(exc) if isinstance(exc, Refused) else "未确认回执", UNCERTAIN, file=sys.stderr)
        return 75
