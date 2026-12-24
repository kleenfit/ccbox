"""Host-only, opt-in updates. No Docker socket is exposed to a client."""
import argparse
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time

LIB = Path(__file__).resolve().parent
sys.path[:0] = [str(LIB), str(LIB.parent / "orca/lib")]
import image_sources as sources

DEFAULT = os.getenv("CCBOX_IMAGE") or "ccbox:latest"
VOLUMES = {"claude": ("ccbox-home", ".claude"), "codex": ("ccbox-codex-home", ".codex"),
           "agy": ("ccbox-agy-home", ".gemini"), "cursor": ("ccbox-cursor-home", ".cursor")}
ID = r"sha256:[0-9a-f]{64}"
HEX = r"[0-9a-f]{64}"


def need(ok, message):
    if not ok:
        raise ValueError(message)


def docker(*args, data=None, timeout=60):
    p = subprocess.run(["docker", *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout, check=False)
    if p.returncode:
        # Never echo a CLI diagnostic containing a URL, credentials or container environment.
        raise RuntimeError("Docker %s 失败，退出码 %d" % (" ".join(args[:2]), p.returncode))
    return p.stdout.decode().strip()


def engine():
    key = [docker("context", "show"), docker("info", "--format", "{{.ID}} {{.Driver}}")]
    need(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", key[0]) and len(key[1].split()) == 2 and "<no value>" not in key[1], "Docker 引擎不可核实")
    return key


def inspect(ref):
    row, = json.loads(docker("image", "inspect", "--", ref))
    need(re.fullmatch(ID, row["Id"]) and (not ref.startswith("sha256:") or row["Id"] == ref),
         "镜像 ID 不一致")
    cfg = row["Config"]
    need(row["Os"] == "linux" and row["Architecture"] in ("amd64", "arm64")
         and cfg.get("Entrypoint") == ["/opt/ccbox/entrypoint.sh"] and not cfg.get("Volumes")
         and not cfg.get("OnBuild") and cfg.get("User", "") in ("", "0", "root")
         and row["RootFS"]["Layers"], "需要已核实的 ccbox Linux 镜像")
    return row


def clients(row):
    names = (row["Config"].get("Labels") or {}).get("ccbox.agents", "").split()
    need(len(names) == len(set(names)) and {"claude", "codex"} <= set(names) <= set(VOLUMES),
         "客户端标签不完整或未知")
    return set(names)


def version(agent, output):
    values = [s[1:] if agent in ("agy", "cursor") and s.startswith("v") else s
              for s in output.split()]
    tokens = [s for s in values if sources.valid_version(agent, s)]
    need(len(tokens) == 1, "无法识别 " + agent + " 版本")
    return tokens[0]


def probe(row, full=False):
    script = LIB / "image_probe.py"
    need(not script.is_symlink() and script.is_file(), "镜像检查程序异常")
    result = json.loads(docker(
        "run", "--rm", "-i", "--network=none", "--read-only", "--user=dev", "--cap-drop=ALL",
        "--security-opt=no-new-privileges=true", "--pids-limit=128", "--memory=1g",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=256m,mode=1777", "--workdir=/tmp",
        "-e", "PATH=/usr/local/bin:/usr/bin:/bin", "-e", "HOME=/tmp",
        "-e", "CLAUDE_CONFIG_DIR=/tmp/.claude", "-e", "CODEX_HOME=/tmp/.codex",
        "--entrypoint=/usr/bin/python3", row["Id"], "-ISB", "-", json.dumps(sources.ROOTS),
        "full" if full else "versions", data=script.read_bytes(), timeout=240))
    present = clients(row)
    need(set(result) == set(VOLUMES), "镜像检查不完整")
    checked = {}
    for agent, value in result.items():
        try:
            if agent not in present and value is None:
                continue
            need(agent in present and isinstance(value, list) and len(value) == 2
                 and (not full or re.fullmatch(HEX, value[1] or "")), agent + " 版本或文件核验失败")
            checked[agent] = [version(agent, value[0]), value[1]]
        except ValueError:
            if full:
                raise
            checked[agent] = None
    return checked


def verify_candidate(base, candidate, before, after, updates):
    layers = base["RootFS"]["Layers"]
    extra = candidate["RootFS"]["Layers"]
    need(len(extra) > len(layers) and extra[:len(layers)] == layers
         and candidate["Architecture"] == base["Architecture"] and base["Id"] != candidate["Id"],
         "候选没有从指定镜像派生")
    for key in ("Entrypoint", "Cmd", "Env", "WorkingDir", "User", "Labels", "Volumes",
                "Healthcheck", "ExposedPorts", "StopSignal", "Shell", "OnBuild"):
        need(base["Config"].get(key) == candidate["Config"].get(key), "候选改变了镜像配置 " + key)
    need(set(before) == set(after) == clients(base) and updates and updates.keys() <= after.keys(),
         "候选客户端清单不符")
    for agent, prior in before.items():
        if agent in updates:
            need(after[agent][0] == updates[agent], agent + " 目标版本不符")
        else:
            need(after[agent] == prior, "无需更新的客户端发生变化 " + agent)


def classify(agent, current, latest):
    if not latest or not current:
        return "查询失败"
    if current == latest:
        return "已是最新"
    if agent == "cursor" and current[:10] == latest[:10]:
        return "同日不同构建"
    def key(v):
        return tuple(map(int, v.partition("-")[0].split(".")))
    return "可升级" if key(current) < key(latest) else "比上游新"


def exists(path):
    # Permission errors must not turn a managed profile into an unmanaged one.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def engine_folder(identity):
    return "engine-" + hashlib.sha256(identity[1].split()[0].encode()).hexdigest()


def state_dir(create=False):
    path = Path.home()
    for part in (".config", "ccbox", "image", None):
        if part is None:
            # A development journal from before engine partitioning is ambiguous.
            need(not exists(path / "state.json") and not any(re.fullmatch(HEX, f.name) for f in path.iterdir()),
                 "发现旧版候选记录。请先核对引擎和配置卷，未自动迁移")
            part = engine_folder(engine())
        path /= part
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        try:
            st = path.lstat()
        except FileNotFoundError:
            return None
        private = part not in (".config", "ccbox")
        need(path == path.resolve() and stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()
             and not st.st_mode & (0o077 if private else 0o022), "镜像记录目录不可信")
    return path


def read_book(folder, identity):
    # One atomic file and one lock per engine. A volume belongs to the engine,
    # so opening it on a different tag must invalidate the previous approval.
    if folder is not None:
        need(folder.name == engine_folder(identity), "引擎已改变")
    if folder is not None and exists(folder / "state.json"):
        with os.fdopen(os.open(folder / "state.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            st = os.fstat(f.fileno())
            need(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077
                 and st.st_nlink == 1 and st.st_size <= 8 * 1024 * 1024, "镜像记录文件异常")
            book = json.load(f)
        need(book["schema"] == 2 and book["engine"] == identity[1] and type(book["tags"]) is dict
             and type(book["confirmed"]) is dict and type(book["native"]) is dict
             and type(book.get("dispatchKeys", {})) is dict, "引擎或记录版本不一致")
        for record in book["tags"].values():
            need(type(record["images"]) is dict and type(record["history"]) is list
                 and "pending" in record and "confirmed" not in record and "engine" not in record,
                 "镜像标签记录异常")
        return book
    return dict(schema=2, engine=identity[1], tags={}, confirmed={}, native={})


def tag_state(book, tag, identity):
    record = book["tags"].get(tag, dict(images={}, history=[], pending=None))
    return dict(record, engine=identity, confirmed=book["confirmed"], native=book["native"])


def load(folder):
    identity = engine()
    return tag_state(read_book(folder, identity), DEFAULT, identity)


def update_book(book, tag, state):
    need(book["engine"] == state["engine"][1], "引擎已改变")
    # Keep the volume identity across image upgrades. Only an explicit,
    # successful re-confirmation can replace an existing fingerprint.
    for name, proof in book["confirmed"].items():
        book.setdefault("dispatchKeys", {}).setdefault(name, proof[1])
    for name, proof in state["confirmed"].items():
        if book["confirmed"].get(name) != proof:
            book.setdefault("dispatchKeys", {})[name] = proof[1]
    book["tags"][tag] = {k: v for k, v in state.items() if k not in ("confirmed", "engine", "native")}
    book["confirmed"] = dict(state["confirmed"])
    book["native"] = state["native"]


def save(folder, state):
    book = read_book(folder, state["engine"])
    update_book(book, DEFAULT, state)
    write_book(folder, book)


def write_book(folder, book):
    raw = json.dumps(book, sort_keys=True).encode()
    need(len(raw) <= 8 * 1024 * 1024, "镜像记录过大，请先由 Owner 核对")
    tmp = folder / (".pending-" + secrets.token_hex(12))
    with tmp.open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, folder / "state.json")
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def locked():
    folder = state_dir(True)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("已有镜像操作进行中，请先查看原终端。旧版切换提示可直接回车取消") from None
        yield folder, load(folder)
    finally:
        os.close(fd)


def current(s, expected):
    need(s["engine"] == engine() and inspect(DEFAULT)["Id"] == expected,
         "当前镜像或引擎已变化，未继续。请重新核对 image status")


def pin(image, tag):
    docker("image", "tag", image, tag)
    need(inspect(tag)["Id"] == image, "标签回读不一致，请保留现场")


def manage(command):
    # Printed follow-ups remain scoped even when the management tag was
    # supplied only to one invocation of the launcher.
    return ("CCBOX_IMAGE=" + DEFAULT + " " if DEFAULT != "ccbox:latest" else "") + "ccbox image " + command


def parse_agents(value):
    names = tuple(part.strip() for part in value.split(","))
    if len(set(names)) != len(names) or any(name not in VOLUMES for name in names):
        raise argparse.ArgumentTypeError("请用逗号分隔客户端名，不可重复或留空。可选 " + ", ".join(VOLUMES))
    return names


def build_base():
    with locked() as (_, state):
        need(not state["pending"], "切换未完成。用 ccbox image use 继续，或 ccbox image rollback 撤回")
        base = inspect(DEFAULT)
        need(not state["history"] or state["history"][-1]["new"] == base["Id"],
             "正式镜像发生外部变化，请先核对")
    return state, base


def offers(base, before):
    def latest(name):
        try:
            v = sources.latest(name, base["Architecture"])
            return v if sources.valid_version(name, v) else None
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return None

    names = [k for k in VOLUMES if k in before]
    with ThreadPoolExecutor(max_workers=4) as pool:
        upstream = dict(zip(names, pool.map(latest, names)))
    rows = {}
    for name in VOLUMES:
        if name not in before:
            rows[name] = ("-", "-", "未安装")
        else:
            old = before[name][0]
            new = upstream[name]
            rows[name] = (old, new or "-", classify(name, old, new))
    return rows


def cached_choices(state, base, before, upgrades):
    """Only reuse an unambiguous, verified, exact batch. No superset matches."""
    choices = {}
    for iid, record in state["images"].items():
        if record.get("base") != base["Id"] or not record.get("tag") or released(state, iid):
            continue
        after = record["versions"]
        if before.keys() != after.keys():
            continue
        names = frozenset(k for k in before if after[k] != before[k])
        if (names and names == set(record.get("agent", "").split(","))
                and all(upgrades.get(k) == after[k][0] for k in names)):
            try:
                tagged = inspect(record["tag"])
            except RuntimeError:
                # The user may have pruned this tag. Fall back to a new build.
                continue
            need(tagged["Id"] == iid, "候选标签已变化，拒绝自动启用，请核对 image status --offline")
            choices[names] = iid if names not in choices else None
    return {k: v for k, v in choices.items() if v}


def update():
    interactive()
    from image_ui import choose
    print("正在检查客户端版本…", flush=True)
    state, base = build_base()
    before = probe(base, True)
    rows = offers(base, before)
    upgrades = {k: v for k, (_, v, status) in rows.items() if status == "可升级"}
    cached = cached_choices(state, base, before, upgrades)
    with recovery_refs() as refs:
        pass
    running = containers()
    impact = "现有容器 %d 个，恢复引用 %d 条。请暂停新派工。" % (len(running), len(refs))
    current(state, base["Id"])
    action, names = choose(rows, cached, bool(state["history"]), DEFAULT, impact)
    if action == "cancel":
        print("已取消，未切换镜像")
        return
    if action == "rollback":
        return switch(None, rollback=True)
    need(action == "apply" and names and all(rows[k][2] == "可升级" for k in names), "未选择可升级的客户端")
    updates = {k: rows[k][1] for k in names}
    for name in updates:
        print(name, before[name][0], "→", updates[name])
    return construct(state, base, before, updates, True, cached=cached)


def build(args):
    if args.all or len(args.only) > 1:
        need(args.version is None and args.sha256 is None and args.agy_build is None,
             "--version、--sha256 和 --agy-build 仅适用于 --only 指定单个客户端")
    need((args.sha256 is None and args.agy_build is None) or args.version, "提供摘要或构建号时须指定版本")
    need(args.agy_build is None or args.only == ("agy",), "--agy-build 仅适用于 agy")
    state, base = build_base()
    installed = clients(base)
    selected = [name for name in VOLUMES if name in installed] if args.all else args.only
    missing = [name for name in selected if name not in installed]
    need(not missing, "仅更新已安装客户端。请先在初装镜像中启用 " + ", ".join(missing))
    arch = base["Architecture"]
    before = probe(base, True)
    updates = {}
    for agent in selected:
        wanted = sources.latest(agent, arch) if args.version is None else args.version
        need(sources.valid_version(agent, wanted), agent + " 客户端版本无效")
        prior = before[agent][0]
        if prior == wanted:
            print(agent, wanted, "已安装，跳过")
            continue
        if args.version is None:
            need(classify(agent, prior, wanted) == "可升级",
                 agent + " 上游不是明确的新版本。请复核后用 --only 单独指定 --version")
        updates[agent] = wanted
        print(agent, prior, "→", wanted)
    if not updates:
        print("没有需要更新的客户端，未改动镜像")
        return
    auto = not args.candidate_only and sys.stdin.isatty() and sys.stdout.isatty()
    cached = cached_choices(state, base, before, updates) if auto and args.version is None else {}
    construct(state, base, before, updates, auto, args.sha256, args.agy_build, cached=cached)


def construct(state, base, before, updates, auto, sha256=None, agy_build=None, *, cached):
    iid = cached.get(frozenset(updates))
    if auto and iid:
        print("正在复核已有候选，无需重建…", flush=True)
        return activate(state, base["Id"], iid)
    arch = base["Architecture"]
    print("正在构建，校验通过后自动启用。请暂停新派工。" if auto else "正在构建候选，正式标签保持不变。", flush=True)
    tag = "ccbox:base-" + secrets.token_hex(12)
    if len(updates) == 1:
        name, wanted = next(iter(updates.items()))
        recipe = sources.dockerfile(name, arch, wanted, tag, sha256=sha256, agy_build=agy_build)
    else:
        recipe = sources.batch_dockerfile(updates, arch, tag)
    current(state, base["Id"])
    pin(base["Id"], tag)
    try:
        # The build output digest can identify an OCI index rather than the local image.
        staging = "ccbox:checking-" + secrets.token_hex(12)
        docker("build", "--builder", state["engine"][0], "--load", "--pull=false", "--quiet",
               "--tag", staging, "-", data=recipe.encode(), timeout=1800)
        candidate = inspect(staging)
        result = candidate["Id"]
        from image_layers import verify_batch_layers, verify_layers
        prefix = base["RootFS"]["Layers"]
        layers = candidate["RootFS"]["Layers"]
        need(layers[:len(prefix)] == prefix and len(layers) > len(prefix), "候选基础层不一致")
        scopes = [sources.ROOTS[name] for name in updates]
        if len(scopes) == 1:
            verify_layers(result, layers[len(prefix):], scopes[0])
        else:
            verify_batch_layers(result, layers[len(prefix):], scopes)
        after = probe(candidate, True)
        verify_candidate(base, candidate, before, after, updates)
        current(state, base["Id"])
        need(inspect(staging)["Id"] == result, "临时构建标签已变化")
        with locked() as (folder, fresh):
            need(not fresh["pending"] and fresh["history"] == state["history"]
                 and fresh["engine"] == state["engine"], "构建过程中发生切换，请重新核对")
            current(fresh, base["Id"])
            state = fresh
            candidate_tag = "ccbox:candidate-" + secrets.token_hex(12)
            pin(result, candidate_tag)
            state["images"].setdefault(base["Id"], dict(versions=before, layers=base["RootFS"]["Layers"]))
            state["images"][result] = dict(base=base["Id"], agent=",".join(updates), versions=after,
                                           layers=candidate["RootFS"]["Layers"], tag=candidate_tag)
            save(folder, state)
        if (engine() == state["engine"] and inspect(candidate_tag)["Id"] == result
                and inspect(staging)["Id"] == result):
            docker("image", "rm", "--no-prune", staging)
    finally:
        # Remove only this run's base alias while the original tag still protects the ID.
        if (engine() == state["engine"] and inspect(DEFAULT)["Id"] == base["Id"]
                and inspect(tag)["Id"] == base["Id"]):
            docker("image", "rm", "--no-prune", tag)
    if auto:
        return activate(state, base["Id"], result)
    print("已验证候选", candidate_tag, result, "正式标签未变")
    print("启用候选  ", manage("use"))
    print("临时试用  ", manage("try --agent"), next(iter(updates)))


def activate(state, base_id, target):
    try:
        switch(target, prepared=(base_id, state))
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError, KeyboardInterrupt):
        print("自动启用未确认，请先核对", manage("status --offline"), "。已验证的候选可用", manage("use"), "复核。", file=sys.stderr)
        raise


def tracked_volumes(agent):
    prefix = VOLUMES[agent][0]
    output = docker("volume", "ls", "-q", "--filter", "name=" + prefix)
    return sorted(name for name in output.splitlines() if profile_name(agent, name))


def profile_name(agent, name):
    prefix = VOLUMES[agent][0]
    return name == prefix or re.fullmatch(prefix + r"-[a-z0-9-]{1,24}-[0-9a-f]{6}", name)


def volume_key(name):
    raw = docker("volume", "inspect", "--format",
                 "{{.Name}}|{{.Driver}}|{{.CreatedAt}}|{{.Mountpoint}}|{{json .Options}}", name)
    fields = raw.split("|")
    need(len(fields) == 5 and fields[:2] == [name, "local"] and fields[2] not in ("", "-", "null")
         and fields[3] and fields[4] in ("null", "{}"), "配置卷缺失、身份未知或包含额外挂载参数")
    return hashlib.sha256(raw.encode()).hexdigest()


def isolated_name(agent, project):
    # Same bytes as lib/project.sh slug_of + PHASH (including basename's newline).
    slug = re.sub(rb"[^a-z0-9]+", b"-", os.fsencode(project.name).lower() + b"\n")[:24]
    stamp = hashlib.sha256(os.fsencode(project)).hexdigest()[:6]
    return VOLUMES[agent][0] + "-" + (slug.decode().strip("-") or "proj") + "-" + stamp


def pending_volumes(s, image, agent):
    result = []
    for name in tracked_volumes(agent):
        if s["confirmed"].get(name) != [image, volume_key(name)]:
            result.append(name)
    return result


@contextmanager
def recovery_refs():
    # Share the existing lock, never initialize a registry or run a loss scan.
    import org_state
    from worktree_host import Refused
    try:
        with org_state.read_window(), org_state.locked() as registry:
            rows = []
            for sid, row in registry["sessions"].items():
                rec = row.get("recovery") or {}
                if (not rec or row.get("status") == "closed" or rec.get("handedTo")
                        or rec.get("exitCode") in (0, 130, 143)):
                    continue
                resumed = registry["sessions"].get(rec.get("resumedBy"), {}).get("recovery", {})
                if resumed.get("outcome") == "confirmed":
                    continue
                image = rec.get("image")
                if rec.get("source") != "container" and image is None:
                    continue
                need(isinstance(image, str) and re.fullmatch(ID, image), "存在未核实的历史镜像")
                need(re.fullmatch("[0-9a-f]{32}", sid), "会话编号异常")
                lost = (row.get("status") == "lost" and rec.get("source") == "container"
                        and rec.get("verified") is True and "exitCode" in rec
                        and row.get("agent") in ("codex", "claude")
                        and not any(rec.get(k) for k in ("resumedBy", "claim", "unconfirmed", "handoff"))
                        and not any(row.get(k) for k in ("native", "custody", "busy", "pending")))
                rows.append((image, sid, lost))
            yield sorted(rows)
    except Refused as exc:
        raise ValueError("无法只读核对恢复登记") from exc


def containers():
    ids = docker("ps", "--all", "--no-trunc", "--quiet", "--filter", "label=ccbox=1").splitlines()
    rows = []
    fmt = '{{.Id}} {{.Image}} {{.State.Status}} {{index .Config.Labels "ccbox.mode"}}'
    for cid in ids:
        need(re.fullmatch(HEX, cid), "容器编号异常")
        info = docker("container", "inspect", "--format", fmt, cid).split()
        need(len(info) >= 3 and info[0] == cid and re.fullmatch(ID, info[1])
             and re.fullmatch("[a-z]+", info[2]), "容器状态不明")
        rows.append((cid, info[1], info[2], info[3:4] == ["serve"]))
    return sorted(rows)


def show_impact(refs, running, target):
    for cid, image, status, serve in running:
        flag = "同一镜像" if image == target else "仍用其他镜像"
        note = "serve 须显式重建才会换版" if serve and image != target else "serve" if serve else ""
        print("保留容器", cid[:12], status, flag, image, note)
    for image, sid, lost in refs:
        print("保留恢复依赖", sid, image)
        if lost:
            print("  仅在原会话可恢复且卷兼容时使用  CCBOX_IMAGE=" + image, "ccbox lead recover", sid)
    if not refs and not running:
        print("未见 ccbox 容器或已登记的恢复引用")


def status(offline):
    state = load(state_dir())
    base = inspect(DEFAULT)
    active = base["Id"]
    print("当前", DEFAULT, active)
    if state["history"]:
        print("上次切换前", state["history"][-1]["old"])
    if state["history"] and state["history"][-1]["new"] != active:
        print("标签与上次切换记录不一致，请核对")
    if state["pending"]:
        print("切换中断。请核对原镜像和目标后重新执行 image use", state["pending"])
    versions = probe(base)
    def check(agent):
        if offline:
            return "离线"
        try:
            result = sources.latest(agent, base["Architecture"])
            return result if sources.valid_version(agent, result) else "查询失败"
        except (OSError, RuntimeError, ValueError, KeyError):
            return "查询失败"
    lineage, seen = active, set()
    while state["images"].get(lineage, {}).get("base"):
        need(lineage not in seen, "镜像派生记录成环")
        seen.add(lineage)
        lineage = state["images"][lineage]["base"]
    print("已记录的连续派生代数", len(seen))
    if len(seen) >= 5:
        print("请安排在新标签上完整构建，派生更新不会升级 Node 和系统库")
    print("客户端   镜像实装   上游   状态")
    with ThreadPoolExecutor(max_workers=4) as pool:
        for agent, upstream in zip(VOLUMES, pool.map(check, VOLUMES)):
            installed = versions.get(agent)
            value = installed[0] if installed else ("未安装" if agent not in versions else "核验失败")
            if not installed:
                result = value
            elif upstream in ("离线", "查询失败"):
                result = upstream
            else:
                result = classify(agent, value, upstream)
            print(agent, value, upstream, result, sep="  ")
    for iid, record in state["images"].items():
        if iid != active:
            print("已记录", iid, record.get("tag", "原镜像"), record.get("agent", ""))
    for agent, (tag, iid, separate) in sorted(state.get("native", {}).items()):
        print("Orca 启动器登记", agent, tag, iid, "独立卷" if separate else "共享卷")
    for agent in state.get("required", []):
        for name in pending_volumes(state, active, agent):
            print("仅受管恢复、非交互或新建后台服务前待确认", name, manage("confirm --agent"), agent,
                  "--isolated（在原项目运行）" if name != VOLUMES[agent][0] else "")
    with recovery_refs() as refs:
        pass
    show_impact(refs, containers(), active)
    current(state, active)


def interactive():
    need(sys.stdin.isatty() and sys.stdout.isatty(), "需要本人使用交互终端")


def ask(prompt, expected):
    interactive()
    if expected == "y":
        need(input(prompt + " [y/N] ").strip().lower() in ("y", "yes"), "已取消")
    else:
        need(input(prompt + "  输入 " + expected + " 确认，其他输入取消\n> ") == expected, "已取消")


def transition(s, old, new):
    need(new in s["images"] and old in s["images"], "只能使用已验证的候选或原镜像")
    if s["pending"]:
        pair = s["pending"]
        need(old in pair and new in pair, "上次切换未结束，只能确认原镜像或目标")
        return pair
    need(not s["history"] or s["history"][-1]["new"] == old, "正式镜像发生外部变化，拒绝切换")
    need(new != old, "目标已生效")
    need(s["images"][new].get("base") == old or any(
        new in (e["old"], e["new"]) for e in s["history"]), "候选基底已变化，请按当前版本重建")
    return [old, new]


def choose_candidate(s, old, agent=None):
    candidates = []
    for iid, proof in s["images"].items():
        if proof.get("base") != old or iid == old or released(s, iid):
            continue
        names = proof.get("agent", "").split(",")
        if agent is not None and agent not in names:
            continue
        need(re.fullmatch(ID, iid) and all(k in VOLUMES for k in names), "候选记录异常")
        candidates.append((iid, ", ".join(k + " " + proof["versions"][k][0] for k in names)))
    need(candidates, "当前版本没有匹配的待启用候选。请用 ccbox update 检查更新")
    if len(candidates) == 1:
        return candidates[0][0]
    for n, (iid, summary) in enumerate(candidates, 1):
        print(n, summary, "(" + iid[7:15] + ")")
    choice = input("输入候选序号，直接回车取消 > ").strip()
    need(choice in {str(i) for i in range(1, len(candidates) + 1)}, "已取消")
    return candidates[int(choice) - 1][0]


def switch(target, *, rollback=False, prepared=None):
    if prepared is None:
        interactive()
    with locked() as (folder, s):
        old = inspect(DEFAULT)["Id"]
        if prepared is not None:
            base_id, snapshot = prepared
            need(not s["pending"] and s["engine"] == snapshot["engine"]
                 and s["history"] == snapshot["history"] and old == base_id
                 and s["images"].get(target) == snapshot["images"][target]
                 and s["images"].get(old) == snapshot["images"][old]
                 and s["images"][target].get("base") == old,
                 "引擎、基底或候选记录已变化，已停止自动启用")
            current(s, old)
            need(inspect(s["images"][target]["tag"])["Id"] == target, "候选标签已变化")
        elif rollback:
            need(s["pending"] or s["history"], "暂无回退记录")
            target = s["pending"][0] if s["pending"] else s["history"][-1]["old"]
        elif target is None:
            target = s["pending"][1] if s["pending"] else choose_candidate(s, old)
        need(re.fullmatch(ID, target), "目标镜像编号异常")
        pair = transition(s, old, target)
        source, _ = pair
        for image in set(pair):
            row = inspect(image)
            proof = s["images"][image]
            need(row["RootFS"]["Layers"] == proof["layers"], "镜像层证据不符")
            need(probe(row, True) == proof["versions"], "镜像客户端证据不符")
        left, right = (s["images"][i]["versions"] for i in pair)
        changed = sorted(k for k in VOLUMES if left.get(k) != right.get(k))
        need(set(left) == set(right) and changed, "客户端清单或差异异常")
        with recovery_refs() as refs:
            pass
        running = containers()
        affected = {a: tracked_volumes(a) for a in changed}
        count = sum(len(names) for names in affected.values())
        if prepared is None:
            for agent in changed:
                print(agent, s["images"][old]["versions"][agent][0], "→",
                      s["images"][target]["versions"][agent][0])
            print("保留 %d 个容器和 %d 条恢复引用，涉及 %d 个配置卷。" % (len(running), len(refs), count))
            prompt = "回退到上一版" if rollback or target == source else "切换到所选版本"
            ask(prompt + "？请暂停新派工，镜像切换不会还原卷数据。", "y")
        with recovery_refs() as fresh:
            need(fresh == refs and containers() == running, "会话或容器已变化，请重新核对")
            need(all(tracked_volumes(a) == affected[a] for a in changed), "配置卷清单发生变化")
            current(s, old)
            if prepared is not None:
                need(inspect(s["images"][target]["tag"])["Id"] == target, "候选标签已变化")
            if not s["pending"]:
                fallback = "ccbox:rollback-" + secrets.token_hex(12)
                pin(old, fallback)
                s["images"][old]["rollback"] = fallback
                s["pending"] = pair
                save(folder, s)
            if old != target:
                current(s, old)
                pin(target, DEFAULT)
            current(s, target)
            if target == source:
                # The original ID was restored. Never replace the last real
                # rollback point by a synthetic B -> B entry.
                s["pending"] = None
                s["lastCancelled"] = dict(source=source, candidate=pair[1], time=int(time.time()))
                save(folder, s)
                print("已撤销未完成的切换，保留原回退记录", source)
                return
            # Carry forward confirmations only when the exact program did not change.
            for name, proof in list(s["confirmed"].items()):
                if any(name == VOLUMES[a][0] or name.startswith(VOLUMES[a][0] + "-") for a in changed):
                    del s["confirmed"][name]
                elif proof[0] == source:
                    proof[0] = target
            s["required"] = sorted(set(s.get("required", [])) | set(changed))
            s["history"].append(dict(old=source, new=target, time=int(time.time())))
            s["pending"] = None
            save(folder, s)
        print("已回退" if rollback else "已启用", DEFAULT, "·", "、".join(changed))
        if running or refs:
            print("保留 %d 个原容器和 %d 条恢复引用。现有会话不换版。" % (len(running), len(refs)))
        print("手动启动和自动派工可直接使用当前版本，无需逐卷确认。")
        if count:
            print("受管恢复、非交互或新建后台服务按需确认，详见", manage("status --offline"))
        print("回退  ", manage("rollback"))


def run_client(image, agent, name=None):
    # No project, Git metadata, bridge, host path or other client's login is mounted.
    target = "/home/dev/" + VOLUMES[agent][1]
    mount = "type=volume,target=" + target
    if name:
        mount += ",source=" + name
    need(docker("network", "inspect", "--format", "{{.Name}} {{.Driver}}", "ccbox-net")
         == "ccbox-net bridge", "需要已核实的 ccbox-net 本地桥接网络")
    command = ["docker", "run", "--rm", "-it", "--init", "--network=ccbox-net",
               "--cap-drop=ALL", "--security-opt=no-new-privileges=true",
               "--memory=" + (os.getenv("CCBOX_MEMORY") or "8g"),
               "--pids-limit=" + (os.getenv("CCBOX_PIDS") or "1024"),
               "--cpus=" + (os.getenv("CCBOX_CPUS") or "10"),
               "--label=ccbox=1", "--label=ccbox.mode=image-check", "--mount", mount,
               "-e", "CCBOX_NET=strict", "-e", "CCBOX_CLAUDE_TRUST=0",
               "-e", "CCBOX_AGENT=" + agent, "-e", "CCBOX_CODEX_ISOLATION=on",
               "-w", "/home/dev"]
    for cap in ("NET_ADMIN", "NET_RAW", "SETUID", "SETGID", "SETPCAP", "KILL"):
        command.append("--cap-add=" + cap)
    command.extend([image, "cursor-agent" if agent == "cursor" else agent])
    need(subprocess.run(command).returncode == 0, "客户端未正常退出，未记录确认")


def trial(args):
    interactive()
    s = load(state_dir())
    if args.image is None:
        need(not s["pending"], "请先复核未完成的切换")
        args.image = choose_candidate(s, inspect(DEFAULT)["Id"], args.agent)
    need(not s["pending"] and args.image in s["images"]
         and args.agent in s["images"][args.image].get("agent", "").split(","), "请指定候选及更新的客户端")
    row = inspect(args.image)
    proof = s["images"][args.image]
    need(row["RootFS"]["Layers"] == proof["layers"] and probe(row, True) == proof["versions"],
         "候选不一致")
    print("使用临时配置卷，不挂载业务项目或已有登录卷")
    run_client(args.image, args.agent)


def idle_volume(name):
    need(not docker("ps", "--no-trunc", "--quiet", "--filter", "volume=" + name),
         "该配置卷仍有容器使用，请先由用户核实并正常退出")


def confirm(args):
    interactive()
    agent = args.agent
    name = isolated_name(agent, Path.cwd()) if args.isolated else VOLUMES[agent][0]
    with locked() as (folder, s):
        active = inspect(DEFAULT)["Id"]
        need(not s["pending"] and s["history"] and s["history"][-1]["new"] == active
             and agent in s["required"], "不是当前需要确认的客户端")
        image = args.image or active
        if args.native:
            need(image == active, "原生启动器只能登记当前生效的镜像")
            print("请核实 Orca 中", agent, "的目标启动器。将登记", DEFAULT, image,
                  "独立卷" if args.isolated else "共享卷", "，替换此引擎上该客户端的原生派工设置。")
        if image != active:
            need(released(s, image), "只能确认当前镜像或同一标签已切换过的完整镜像 ID")
            row = inspect(image)
            proof = s["images"][image]
            need(row["RootFS"]["Layers"] == proof["layers"] and probe(row, True) == proof["versions"],
                 "历史镜像不一致")
            print("确认历史镜像", image, "会替换该卷的当前确认。请先核实数据兼容性和备份。")
        key = volume_key(name)
        idle_volume(name)
        ask("打开现有卷 " + name + "？请先关闭该卷的其他写入者并核对备份。", "y")
        current(s, active)
        need(volume_key(name) == key, "卷已变化")
        idle_volume(name)
        # A client may change the profile before failing or being cancelled.
        if s["confirmed"].pop(name, None) is not None:
            save(folder, s)
        run_client(image, agent, name)
        ask("已处理首次提示并正常退出", "OK")
        current(s, active)
        need(volume_key(name) == key, "卷已变化")
        idle_volume(name)
        if args.native:
            ask("已核实该客户端的 Orca 启动器和卷模式，确认登记？", "y")
            current(s, active)
            need(volume_key(name) == key, "卷已变化")
            idle_volume(name)
            s.setdefault("native", {})[agent] = [DEFAULT, image, args.isolated]
        s["confirmed"][name] = [image, key]
        save(folder, s)
        print("已确认", name, image)


def released(state, image):
    return any(image in (entry["old"], entry["new"]) for entry in state["history"])


def gate_state(state, image, agent, name, selected, *, foreground=False, dispatch=False):
    """Return True only when the caller must verify the dispatch volume."""
    pending = state["pending"]
    need(not pending or (not selected and image not in pending), "镜像切换未结，请先核对 image status")
    history = state["history"]
    active = history[-1]["new"] if history else None
    if selected and active:
        need(image == active, "正式镜像发生外部变化，请先核对")
    if image != active and not released(state, image):
        record = state["images"].get(image, {})
        need(not record.get("agent"), "候选尚未切换，请先使用 ccbox image try")
        return
    if agent in state.get("required", ()):
        # Only the active release, never an old image or an unfinished switch.
        # This exception is per launch and does not approve a profile.
        if foreground and image == active and not pending:
            return
        need(name is not None, "尚无目标目录可核对独立卷。请先单独建树并在目标目录登录，再指定该工作树派发")
        if dispatch and image == active and not pending:
            need(profile_name(agent, name), "派工配置卷名称与客户端不符")
            return True
        proof = state["confirmed"].get(name)
        need(proof and proof[0] == image and proof == [image, volume_key(name)],
             "请先运行 ccbox image confirm --agent " + agent +
             (" --isolated" if name != VOLUMES[agent][0] else "") +
             (" --image " + image if image != active else "") + "（使用原管理标签）")


def known_release(states, image, agent):
    # A fully-qualified ID is not, on its own, proof of a reviewed release.
    if any(agent in s.get("required", ()) or s["pending"] for s in states):
        need(any(image in (entry["old"], entry["new"]) for s in states for entry in s["history"]),
             "该客户端使用的镜像尚未登记切换，请先在原标签核实 image status")


def native_target(book, agent, project, reference):
    """The caller's image and profile mode need not match the worker launcher."""
    binding = book["native"].get(agent)
    if binding:
        tag, reference, separate = binding
        entry = book["tags"][tag]
        need(type(separate) is bool and re.fullmatch(ID, reference)
             and not entry["pending"] and entry["history"][-1]["new"] == reference
             and inspect(tag)["Id"] == reference, "员工启动器登记已过期，请核实后使用 image confirm --native")
    else:
        separate = bool(os.environ.get("CCBOX_TEAM_ISOLATED"))
    if not separate:
        return reference, VOLUMES[agent][0]
    return reference, isolated_name(agent, Path(project)) if project is not None else None


def check_native_launch(book, agent, image, name):
    if book["native"].get(agent):
        expected, _ = native_target(book, agent, None, image)
        separate = book["native"][agent][2]
        need(image == expected and separate == (name != VOLUMES[agent][0]),
             "实际启动器的镜像或卷模式与登记不符，请重新核对 Orca 启动器")


def orca_foreground():
    """True for a manual terminal, False for a verified worker, None otherwise."""
    handle = os.getenv("ORCA_TERMINAL_HANDLE")
    if not handle or os.getenv("CCBOX_TEAM_BOOT") or not sys.stdin.isatty():
        return None
    from lead_sessions import is_unassigned_terminal
    return is_unassigned_terminal(handle)


def launch_lock(fd, mode, dispatch):
    # First-time dispatches may briefly compete to record different volumes.
    # Never wait on a long-running update or an interactive confirmation.
    until = time.monotonic() + (3 if dispatch else 0)
    while True:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            need(time.monotonic() < until, "镜像记录正在更新，请稍后重试")
            time.sleep(.05)


def dispatch_profile(folder, fd, identity, book, name):
    """Bind an existing local volume, without opening a client or granting recovery."""
    try:
        key = volume_key(name)
    except RuntimeError as exc:
        raise ValueError("无法读取派工配置卷，请核对 Docker、目标目录和客户端登录卷") from exc
    keys = book.get("dispatchKeys", {})
    proof = book["confirmed"].get(name)
    need(keys.get(name, key) == key and (proof is None or proof[1] == key),
         "派工配置卷已更换，请先核实原卷及备份，确认新卷后再派工")
    if name in keys:
        return
    # Drop our reader lock before waiting for other readers. Merge only new
    # fingerprints, rejecting races with a switch, confirmation or replacement.
    fcntl.flock(fd, fcntl.LOCK_UN)
    launch_lock(fd, fcntl.LOCK_EX, True)
    fresh = read_book(folder, identity)
    bound = fresh.get("dispatchKeys", {})
    need(dict(fresh, dispatchKeys=keys) == dict(book, dispatchKeys=keys)
         and keys.items() <= bound.items() and bound.get(name, key) == key
         and engine() == identity and volume_key(name) == key,
         "首次核对时镜像记录、引擎或配置卷变化，请核实后再派工")
    if name not in bound:
        fresh.setdefault("dispatchKeys", {})[name] = key
        write_book(folder, fresh)


def gated_image(agent, name, reference, *, native=False, project=None, launch=False, defer_unknown=False,
                foreground=False, dispatch=False):
    # Resolve both labels and full IDs against all tags on the current engine.
    need(not reference.startswith(("ccbox:checking-", "ccbox:candidate-", "ccbox:base-", "ccbox:initial-")),
         "请使用 image try 试用候选，正式切换请使用 image use")
    folder = state_dir()
    if folder is None:
        return reference
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        launch_lock(fd, fcntl.LOCK_SH, dispatch)
        identity = engine()
        book = read_book(folder, identity)
        if native:
            reference, name = native_target(book, agent, project, reference)
            if name is None and defer_unknown:
                # Only the initial check for an unresolved precise selector
                # or implicit retry may defer. The issue path always rechecks.
                return None
        states = []
        image = None
        bind_profile = False
        for tag, entry in book["tags"].items():
            if not entry["images"] and not entry["history"] and not entry["pending"]:
                continue
            if image is None:
                image = inspect(reference)["Id"]
            state = tag_state(book, tag, identity)
            states.append(state)
            if gate_state(state, image, agent, name, tag == reference,
                          foreground=foreground, dispatch=dispatch):
                # Independent launches carry the full ID pinned at preflight.
                need(tag == reference or inspect(tag)["Id"] == image, "派工镜像标签已变化，请核对 image status")
                bind_profile = True
        if launch and not foreground:
            check_native_launch(book, agent, image, name)
        known_release(states, image, agent)
        if bind_profile:
            dispatch_profile(folder, fd, identity, book, name)
        return image or reference
    finally:
        os.close(fd)


def preflight(agent, project=None, reference=None, *, native=False, defer_unknown=False, dispatch=False):
    """Check before reserving a launch. The actual launcher checks again."""
    if agent == "antigravity":
        agent = "agy"
    need(agent in VOLUMES, "客户端未知")
    name = isolated_name(agent, Path(project)) if project is not None else VOLUMES[agent][0]
    try:
        ref = reference or os.getenv("CCBOX_IMAGE") or DEFAULT
        if native:
            return gated_image(agent, name, ref, native=True, project=project, defer_unknown=defer_unknown,
                               dispatch=True)
        return gated_image(agent, name, ref, dispatch=dispatch)
    except (OSError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        raise ValueError("无法核实镜像和配置卷，请先核对 image status") from exc


def initial(staging=None):
    """Only publish an actual full build to a still unoccupied local tag."""
    need(re.fullmatch(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*(?::[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127})?", DEFAULT)
         and not DEFAULT.startswith(("ccbox:initial-", "ccbox:base-", "ccbox:rollback-",
                                     "ccbox:candidate-", "ccbox:checking-")), "请使用本地空闲镜像名称")
    with locked() as (folder, state):
        need(not state["pending"] and not state["history"] and not state["images"], "已有镜像维护记录，请复核原标签")
        tokens = state.setdefault("initial", {})
        if staging is None:
            need(not docker("image", "ls", "--quiet", "--no-trunc", "--", DEFAULT),
                 "标签已有镜像，请使用 image build --only 或另选空闲标签")
            staging = "ccbox:initial-" + secrets.token_hex(12)
            need(not docker("image", "ls", "--quiet", "--no-trunc", "--", staging),
                 "临时标签已占用，请重新构建")
            tokens[staging] = state["engine"]
            save(folder, state)
            print(staging)
            return
        need(re.fullmatch("ccbox:initial-[a-f0-9]{24}", staging) and tokens.get(staging) == state["engine"],
             "临时构建不属于本引擎和目标标签")
        row = inspect(staging)
        clients(row)
        need(engine() == state["engine"] and not docker("image", "ls", "--quiet", "--no-trunc", "--", DEFAULT),
             "引擎已改变或目标标签被占用，未覆盖")
        pin(row["Id"], DEFAULT)
        tokens.clear()
        save(folder, state)
        current(state, row["Id"])
        if inspect(staging)["Id"] == row["Id"]:
            docker("image", "rm", "--no-prune", staging)


def check_volumes():
    with recovery_refs() as refs:
        need(not refs and not containers(), "存在未结恢复记录或容器，保留全部配置卷")


def check_removal():
    # A destructive uninstall is not an update. Refuse before it stops anything.
    inspect(DEFAULT)
    with recovery_refs() as refs:
        need(not refs, "存在未结恢复依赖，保留镜像、网络和卷")
        need(not containers(), "卸载会影响所有 ccbox 容器，请先核实并正常退出，未执行卸载")


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error("参数只能指定一次 " + option_string)
        setattr(namespace, self.dest, True if self.nargs == 0 else values)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ccbox image", allow_abbrev=False,
                                     description="ccbox update 勾选更新。交互式构建校验通过后自动启用，非交互构建仅保存候选")
    commands = parser.add_subparsers(dest="action", required=True)
    def sub(name, help_text):
        return commands.add_parser(name, help=help_text, allow_abbrev=False)
    sub("status", "版本、旧容器、恢复依赖和待确认的卷").add_argument("--offline", action="store_true")
    picker = sub("update", "勾选客户端，回车更新并启用")
    picker.prog = "ccbox update"
    picker.description = "↑↓ 移动，空格勾选，A 全选或清空，Enter 更新并启用，R 回退，Esc 取消。"
    make = sub("build", "更新已安装客户端，交互式构建自动启用")
    make.add_argument("--candidate-only", action="store_true", help="仅保存已验证候选，不切换（非交互构建默认）")
    selection = make.add_mutually_exclusive_group(required=True)
    selection.add_argument("--only", action=Once, type=parse_agents, metavar="AGENT[,AGENT...]",
                           help="逗号分隔，支持 " + ", ".join(VOLUMES))
    selection.add_argument("--all", action=Once, nargs=0, help="选择全部已安装客户端，跳过已是最新版的客户端")
    make.add_argument("--version", action=Once, help="仅限 --only 指定单个客户端时使用钉版参数")
    make.add_argument("--sha256", action=Once)
    make.add_argument("--agy-build", action=Once)
    trial_parser = sub("try", "临时卷试用，不挂载项目")
    trial_parser.add_argument("image", nargs="?", help="默认选择匹配候选")
    trial_parser.add_argument("--agent", action=Once, choices=VOLUMES, required=True)
    sub("use", "启用已验证候选或完成中断的切换").add_argument("image", nargs="?", help="省略时按版本选择")
    sub("rollback", "整批回退到上一个版本")
    ready = sub("confirm", "打开配置卷，处理并确认首次提示")
    ready.add_argument("--agent", action=Once, required=True, choices=VOLUMES)
    ready.add_argument("--image", action=Once, help="同一标签已切换过的完整镜像 ID，默认用当前镜像")
    ready.add_argument("--isolated", action="store_true")
    ready.add_argument("--native", action="store_true", help="将已核实的镜像 ID 和卷模式登记为本客户端 Orca 启动目标")
    check = sub("check-volume", "检查无人值守启动使用的配置卷")
    check.add_argument("agent", choices=VOLUMES)
    check.add_argument("volume")
    check.add_argument("--native", action="store_true")
    check.add_argument("--orca-tty", action="store_true", help=argparse.SUPPRESS)
    sub("new-tag", "为全新构建准备临时标签")
    sub("publish-initial", "仅在目标标签仍为空时完成初装").add_argument("staging")
    sub("check-volumes", "删卷前核对全部未结恢复依赖")
    sub("check-removal", "卸载前核对容器和恢复依赖")
    args = parser.parse_args(argv)
    need(not os.getenv("CCBOX_DRYRUN"), "image 不执行 dry-run，请查看 ccbox image --help")
    if args.action == "check-volumes":
        return check_volumes()
    if args.action in ("new-tag", "publish-initial"):
        return initial(getattr(args, "staging", None))
    if args.action == "check-removal":
        return check_removal()
    if args.action == "check-volume":
        manual = orca_foreground() if args.native and args.orca_tty else None
        team_start = (not args.native and os.getenv("CCBOX_TEAM_BOOT")
                      and os.getenv("CCBOX_TEAM_DISPATCH") == "1" and os.getenv("ORCA_TERMINAL_HANDLE")
                      and sys.stdin.isatty())
        image = gated_image(args.agent, args.volume, DEFAULT, launch=args.native, foreground=manual is True,
                            dispatch=manual is False or bool(team_start))
        return print(("foreground:" if manual and re.fullmatch(ID, image) else "") + image)
    need(re.fullmatch("ccbox:[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", DEFAULT)
         and not DEFAULT.startswith(("ccbox:initial-", "ccbox:base-", "ccbox:rollback-", "ccbox:checking-", "ccbox:candidate-")),
         "请指定 ccbox:标签（或取消 CCBOX_IMAGE 覆盖）后管理镜像")
    if getattr(args, "image", None) is not None:
        need(re.fullmatch(ID, args.image), "请输入 sha256: 和完整的 64 位小写摘要")
    if args.action == "status":
        status(args.offline)
    elif args.action == "update":
        update()
    elif args.action == "rollback":
        switch(None, rollback=True)
    elif args.action == "build":
        build(args)
    elif args.action == "use":
        switch(args.image)
    elif args.action == "try":
        trial(args)
    elif args.action == "confirm":
        confirm(args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError, EOFError,
            subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print("ccbox image:", str(exc) or "已中断。请核对 image status", file=sys.stderr)
        sys.exit(1)
