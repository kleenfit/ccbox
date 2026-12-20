"""Leader worktree operations. Invoked with -ISB by worktrees.sh on the host."""
import json
import os
from pathlib import Path
import re
import secrets
import sys

sys.path.append(str(Path(__file__).resolve().parent))
from worktree_host import Host, Refused, clean, decode, read, require, save, selector, snapshot

WARNING = ("改变真实父子关系，影响侧栏嵌套、整组休眠/删除和已释放员工的清理评估。"
           "撤销恢复父树、显示模式、名称和备注，不恢复关系来源和时间。展开/收起仅供手动参考。")
HEADER = "分组\t默认\t建议显示名\t工作树\t分支\t路径"
FLAGS = {
    "list": set(),
    "show": {"--worktree"},
    "create": {"--name", "--display-name", "--branch", "--base-branch", "--layout",
               "--parent-worktree", "--no-parent", "--group"},
    "create-verify": {"--operation"},
    "dispatch-verify": {"--worktree", "--dispatch"},
    "route": {"--name", "--group"},
    "set": {"--worktree", "--display-name", "--comment", "--parent-worktree", "--no-parent", "--group"},
    "preview": {"--body-file"},
    "apply": {"--plan"},
    "verify": {"--plan"},
    "undo": {"--plan"},
}


def parse(args):
    require(args and args[0] in FLAGS, "不支持的工作树命令")
    op, opts = args[0], {}
    it = iter(args[1:])
    for flag in it:
        require(flag in FLAGS[op] | {"--json"} and flag not in opts, "未知或重复选项")
        if flag in ("--json", "--no-parent"):
            opts[flag] = True
        else:
            value = next(it, None)
            require(value is not None and not value.startswith("-"), "缺少值或值以 - 开头")
            if value:
                clean(value)
            else:
                require(flag == "--comment", "参数不能为空")
            opts[flag] = value
    require(len(opts.keys() & {"--parent-worktree", "--no-parent", "--group"}) <= 1, "父树选项冲突")
    for flag in FLAGS[op] & {"--worktree", "--body-file", "--plan", "--operation", "--dispatch"}:
        require(flag in opts, "缺少 " + flag)
    return op, opts


def group_name(value):
    require(re.fullmatch(r"(?=.{1,40}\Z)\w[\w.-]*(?: [\w.-]+)*", value), "分类名不合法")
    return value


def metadata(value, limit):
    require(not value or (clean(value) and not value.startswith("-") and len(value.encode()) <= limit
                          and value.isprintable()), "名称或备注过长或含不安全字符，无法保证撤销")
    return value


def groups(host):
    file = host.store / "groups.json"
    require(file.is_file() and not file.is_symlink(), "先在宿主为本仓配置 groups.json")
    info = file.stat()
    require(info.st_uid == os.getuid() and not info.st_mode & 0o022, "配置权限不安全")
    config = decode(read(file, 65536))
    require(set(config) == {"repoId", "groups"} and config["repoId"] == host.repo, "配置不属于本仓")
    rules = config["groups"]
    require(isinstance(rules, dict) and 1 <= len(rules) <= 64)
    parents = set()
    for label, rule in rules.items():
        group_name(label)
        require(set(rule) == {"parent", "prefixes"} and isinstance(rule["prefixes"], list))
        parent = rule["parent"]
        require(clean(parent).startswith("identity:wt2:local:") and parent not in parents,
                "需要不同的本地父树实例")
        parents.add(parent)
        for prefix in rule["prefixes"]:
            require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}", prefix), "分类前缀不合法")
    return rules


def summary(row):
    return {k: v for k, v in snapshot(row).items() if k != "comment"}


def route(host, name, group):
    rules = groups(host)
    if name:
        require(re.fullmatch(r"\w[\w. -]{0,127}", name) and ".." not in name, "工作树名称不合法")
    if not group:
        matches = [k for k, r in rules.items() if any(name.startswith(p) for p in r["prefixes"])]
        require(len(matches) <= 1, "前缀匹配多个分类，请显式指定 --group")
        if not matches:
            return None
        group = matches[0]
    require(group_name(group) in rules, "未知分类")
    return dict(group=group, parent=summary(host.show(host.resolve(rules[group]["parent"]))), warning=WARNING)


def tsv(host):
    # The shim has already read --body-file. Its original path is never sent to the host.
    data = read(host.priv / "f.1", 262144).decode("utf-8-sig").replace("\r\n", "\n")
    lines = data.removesuffix("\n").split("\n")
    require(lines[0] == HEADER and 2 <= len(lines) <= 65, "需要六列 TSV 表头和 1–64 条记录")
    rules = groups(host)
    defaults = {}
    for index, line in enumerate(lines[1:], 2):
        cells = line.split("\t")
        require(len(cells) == 6, f"第 {index} 行列数不对")
        label, fold, display, target, branch, path = cells
        require(label in rules and fold in ("展开", "收起")
                and defaults.setdefault(label, fold) == fold, f"第 {index} 行分类或折叠建议冲突")
        # Exact IDs or unambiguous existing labels. The path is solely an assertion.
        if target.startswith(("id:", "identity:")) or "::" in target:
            key = host.resolve(target)
        else:
            found = [k for k, row in host.rows.items()
                     if clean(target) in (Path(row["path"]).name, row["displayName"])]
            require(len(found) == 1, f"第 {index} 行工作树不唯一")
            key = found[0]
        row = host.rows[key]
        require(path == row["path"] and branch in (row["branch"], row["branch"][11:]),
                f"第 {index} 行路径或分支与本仓清单不符")
        protected = None
        if row["isMainWorktree"]:
            protected = "main"
        elif selector(row) in {r["parent"] for r in rules.values()}:
            require(selector(row) == rules[label]["parent"], f"第 {index} 行父树与配置分类冲突")
            protected = "anchor"
        yield dict(key=key, group=label, default=fold, display=display, protected=protected,
                   parent=host.resolve(rules[label]["parent"]))


def single(host, opts):
    request = {"key": host.resolve(opts["--worktree"])}
    if "--group" in opts:
        choice = route(host, "", opts["--group"])
        request.update(group=choice["group"], parent=choice["parent"]["id"])
    if "--parent-worktree" in opts:
        request["parent"] = host.resolve(opts["--parent-worktree"])
    if "--no-parent" in opts:
        request["parent"] = None
    if "--display-name" in opts:
        request["display"] = opts["--display-name"]
    if "--comment" in opts:
        request["comment"] = opts["--comment"]
    require(len(request) > 1, "没有提供修改内容")
    return request


def rename_allowed(row):
    require(not row.get("pendingFirstAgentMessageRename") and not row.get("firstAgentMessageRenameError"),
            "存在未完成的自动命名，不能改名")


def preview(host, requests):
    rows, parents, updates = [], {}, {}
    labels = set(host.labels)
    seen = set()
    for item in requests:
        key = item["key"]
        require(key not in seen, "重复工作树")
        seen.add(key)
        before = host.show(key)
        if item.get("protected"):
            rows.append(dict(before=before, after=before, group=item["group"], default=item["default"],
                             protected=item["protected"], suggestedName=item["display"], status="protected"))
            continue
        after = dict(before)
        if item.get("display") and item["display"] != before["displayName"]:
            rename_allowed(host.rows[key])
            require(item["display"] not in labels, "建议显示名重复，请先消除冲突")
            labels.add(item["display"])
            metadata(before["displayName"], 512)
            after.update(displayName=metadata(item["display"], 512), displayNameMode="fixed")
        if "comment" in item:
            metadata(before["comment"], 2048)
            after["comment"] = metadata(item["comment"], 2048)
        if "parent" in item:
            require(not host.rows[key]["isMainWorktree"], "禁止调整主树父子关系")
            after["parentWorktreeId"] = item["parent"]
        for source in (before, after):
            parent = source["parentWorktreeId"]
            if parent:
                require(key != parent, "不能以自身为父树")
                parents[parent] = summary(host.show(parent))
        updates[key] = after["parentWorktreeId"]
        rows.append(dict(before=before, after=after, group=item.get("group"), default=item.get("default"),
                         status="unchanged" if before == after else "pending"))
    check_names(host, rows)
    host.acyclic(updates)
    require(not parents.keys() & updates.keys(), "请将父树与子树拆成不同批次")
    plan = dict(plan=secrets.token_hex(16), repoId=host.repo, parents=parents, rows=rows, warning=WARNING)
    require(len(encode(plan)) <= 480000, "计划过大，请拆分")
    host.guard()
    save(host.store / (plan["plan"] + ".json"), plan)
    return plan


def expected(row):
    return row["after"] if row["status"] == "applied" else row["before"]


def check_parents(host, plan):
    for key, original in plan["parents"].items():
        require(summary(host.show(key)) == original, "父树已变，停止整理")


def name_conflict(host, row):
    before, after = row["before"], row["after"]
    if before["displayName"] == after["displayName"]:
        return False
    return any(host.labels.get(s["displayName"], set()) - {before["id"]} for s in (before, after))


def check_names(host, rows):
    reserved = {}
    for row in rows:
        require(not name_conflict(host, row), "原显示名或目标显示名已被其他工作树占用")
        if row["before"]["displayName"] != row["after"]["displayName"]:
            for side in ("before", "after"):
                name, key = row[side]["displayName"], row[side]["id"]
                require(reserved.setdefault(name, key) == key, "批次内显示名冲突")


def transition(host, plan, row, path, undo):
    source, dest = (row["after"], row["before"]) if undo else (row["before"], row["after"])
    key = source["id"]
    host.refresh()
    for parent in {source["parentWorktreeId"], dest["parentWorktreeId"]} - {None}:
        require(summary(host.show(parent)) == plan["parents"][parent], "父树已变，停止整理")
    require(host.show(key) == source, "工作树并发变更")
    if source["displayName"] != dest["displayName"]:
        rename_allowed(host.rows[key])
        check_names(host, [row])
    host.acyclic({key: dest["parentWorktreeId"]})
    # Write-ahead marker. A crash between calls never grants permission to repeat a write.
    row["status"] = "unknown"
    save(path, plan)
    error = None
    try:
        host.write(source, dest)
    except Refused as exc:
        error = exc
    current = host.show(key, fresh=True)
    if current == dest:
        row["status"] = "undone" if undo else "applied"
    elif current == source:
        row["status"] = "applied" if undo else "failed"
    save(path, plan)
    if error:
        raise error
    require(current == dest, "写后复核不符")


def process(host, plan_id, op):
    require(re.fullmatch("[0-9a-f]{32}", plan_id), "计划编号错误")
    path = host.store / (plan_id + ".json")
    plan = decode(read(path))
    require(plan["plan"] == plan_id and plan["repoId"] == host.repo, "计划不属于本仓")
    rows = plan["rows"]
    if op == "verify":
        check_parents(host, plan)
        matches = []
        for row in rows:
            actual = host.show(row["before"]["id"])
            report = dict(id=actual["id"], status=row["status"], before=actual == row["before"],
                          after=actual == row["after"], matches=actual == expected(row)
                          and row["status"] != "unknown")
            if name_conflict(host, row):
                report.update(matches=False, conflict="原显示名或目标显示名已被其他工作树占用")
            if not report["matches"]:
                report.update(original=row["before"], current=actual)
            matches.append(report)
        goal = "before" if plan.get("closed") else "after"
        return dict(plan=plan_id, rows=matches, goal=goal,
                    verified=all(m["matches"] and m[goal] for m in matches))
    undo = op == "undo"
    if not undo:
        require(not any(r["status"] in ("failed", "unknown") for r in rows),
                "存在异常，请复核并重新预览剩余项")
        if plan.get("closed"):
            require(all(r["status"] in ("undone", "unchanged", "protected") for r in rows),
                    "仅完整撤销且无异常的计划可再次应用")
            for row in rows:
                if row["status"] == "undone":
                    row["status"] = "pending"
            plan["closed"] = False
    if not undo and any(r["group"] and r["status"] == "pending" for r in rows):
        rules = groups(host)
        for row in rows:
            if row["group"] and not row.get("protected"):
                require(row["group"] in rules, "分类映射已变")
                parent = rules[row["group"]]["parent"]
                require(host.resolve(parent) == row["after"]["parentWorktreeId"], "分类映射已变")
    check_parents(host, plan)
    check_names(host, [r for r in rows if not undo or r["status"] == "applied"])
    # Validate the entire batch before the first mutation. Undo never adopts an external change.
    for row in rows:
        if not undo or row["status"] == "applied":
            require(host.show(row["before"]["id"]) == expected(row), "计划与当前工作树冲突")
    if undo:
        plan["closed"] = True
        save(path, plan)
    for row in reversed(rows) if undo else rows:
        if row["status"] == ("applied" if undo else "pending"):
            transition(host, plan, row, path, undo)
    require(not any(r["status"] == "unknown" for r in rows), "仍有不确定项，需单独核对")
    if any(r["before"]["displayName"] != r["after"]["displayName"] for r in rows):
        host.refresh()
        check_names(host, rows)
    return plan


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def manage(host, op, opts):
    if op in ("create", "create-verify"):
        from worktree_create import create, verify
        return create(host, opts) if op == "create" else verify(host, opts["--operation"])
    if op == "dispatch-verify":
        from worktree_dispatch import verify
        return verify(host, opts["--worktree"], opts["--dispatch"])
    if op == "list":
        return dict(repoId=host.repo, configKey=host.key,
                    worktrees=[dict(summary(r), selector=selector(r), access="manageable",
                                    main=r["isMainWorktree"]) for r in host.rows.values()],
                    readOnly=host.readonly, unverifiableCount=host.unverified)
    if op == "show":
        row = host.show(host.resolve(opts["--worktree"]))
        return dict(row, selector=selector(row))
    if op == "route":
        return route(host, opts.get("--name", ""), opts.get("--group", "")) or dict(group=None)
    if op == "set":
        return preview(host, [single(host, opts)])
    if op == "preview":
        return preview(host, tsv(host))
    return process(host, opts["--plan"], op)


def main():
    os.umask(0o077)
    mode, args = sys.argv[6], sys.argv[7:]
    if mode == "manage":
        op, opts = parse(args)
    # Leave room in the shim's 150 s window for worker-start (default timeout 120 s).
    timeout = {"manage": 100, "dispatch": 140, "delegate": 140, "bound": 20}.get(mode, 13)
    host = Host(*sys.argv[1:6], timeout=timeout, lazy=mode in ("prepare", "bound"))
    if mode == "dispatch":
        from worktree_dispatch import start
        sys.exit(start(host, *args))
    if mode == "delegate":
        from grant_dispatch import delegate
        sys.exit(delegate(host, *args))
    if mode == "bound":
        from worktree_dispatch import bound
        bound(host, *args)
        return
    file = host.priv / "group-start"
    if mode == "prepare":
        choice = route(host, *args)
        host.guard()
        if choice:
            save(file, dict(choice=choice, ids=list(host.all_ids), actor=host.actor, args=args))
        return
    if mode == "finish":
        prepared = decode(read(file))
        choice = prepared["choice"]
        require(host.actor == prepared["actor"] and route(host, *prepared["args"]) == choice,
                "领导工作树或分类已改变")
        key = host.started(decode(read(host.priv / "out")))
        require(key not in prepared["ids"] and host.show(key)["parentWorktreeId"] == host.tree,
                "不是本次新建的直属子树")
        plan = preview(host, [dict(key=key, group=choice["group"], parent=choice["parent"]["id"])])
        print("ccbox: 分类计划 " + plan["plan"] + "，可用 worktree verify / undo --plan 复核或撤销。", flush=True)
        process(host, plan["plan"], "apply")
        print("ccbox: 已归类到 " + choice["group"] + "。" + WARNING)
        return
    if mode == "manage":
        try:
            result = manage(host, op, opts)
        except Exception:
            if op in ("apply", "undo"):
                print("ccbox: 操作中止，可能部分生效。请先 worktree verify --plan 核对原计划。", file=sys.stderr)
            raise
        output = encode(result)
        require(len(output) <= 524280, "输出过大，请分批操作")
        host.guard()
        sys.stdout.buffer.write(output + b"\n")
        if result.get("verified") is False:
            sys.exit(75)


if __name__ == "__main__":
    try:
        main()
    except (Refused, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        print("ccbox:", str(exc) if isinstance(exc, Refused) else "无法确认本仓身份、配置或回执", file=sys.stderr)
        sys.exit(126)
