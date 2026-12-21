"""The only model fields a manager can supply. No provider, speed, prompts or free-form config."""
import re
import time

from worktree_host import Refused, decode, require

MODEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/@+\[\]-]{0,119}", re.ASCII)
COMMON = ("low", "medium", "high", "xhigh", "max")
LEVELS = {"codex": ("minimal", *COMMON, "ultra"), "claude": COMMON,
          "antigravity": ("none", *COMMON), "cursor": ()}
HANDOVER = ("保留会话。核实原任务和回执，交接文件，验收并逐级释放后，"
            "明确选择原工作树启动新员工。新会话不继承原对话、任命或目录授权。")
SELECT = ("--model", "--effort", "--model-control")
CONFLICT = "启动参数重复或与既有选型冲突。请去掉重复项，不覆盖原 profile"


def valid(value):
    return isinstance(value, str) and MODEL.fullmatch(value) and ".." not in value.split("/")


def choice(agent, model, effort, *, native=False, single=False):
    require(agent in LEVELS)
    require(model is None or valid(model), "模型 ID 无效，请从 team model list 选择")
    if effort is not None:
        require(single or model, "无法核实启动默认模型，请同时明确指定 --model")
        require(effort in LEVELS[agent], "客户端不支持此独立 --effort，不能切换 fast 或 persistent")
        if agent == "antigravity":
            require(not native or effort in ("low", "medium", "high"), "原生 Antigravity 档位未确认")
            suffix = re.search("[-:](none|minimal|low|medium|high|xhigh|max)$", model or "")
            require(not suffix or suffix[1] == effort, "模型自带档位与 --effort 冲突")
    return dict(model=model, effort=effort)


def selected(opts, *, native=False, default=None):
    agent = opts["--agent"]
    if "--model-control" in opts:
        require(agent == "codex" and opts["--model-control"] == "session"
                and "--codex-isolation" not in opts,
                "仅 Codex 支持 --model-control session（专属容器内后台），不能叠加后台覆盖")
    return choice(agent, opts.get("--model", default), opts.get("--effort"), native=native)


def profile(agent, args):
    """Parse trusted startup defaults only for collision checks, never replay their config."""
    result = {}
    it = iter(args)
    for raw in it:
        key, eq, value = raw.partition("=")
        require(key not in ("--", "--fallback-model", "--profile", "-p", "--remote", "--cloud",
                            "--config-file", "--settings", "--resume", "resume", "fork"), CONFLICT)
        if key in ("--model", "-m", "-model", "--effort", "-effort", "--reasoning-effort"):
            field = "effort" if "effort" in key else "model"
            value = value if eq else next(it, None)
        elif agent == "codex" and (key in ("--config", "-c") or raw.startswith("-c")):
            cfg = (value if eq else next(it, "")) if key in ("--config", "-c") else raw[2:]
            name, sep, value = cfg.partition("=")
            field = name.strip().strip("\"'")
            require(sep and field not in ("profile", "model_provider"), CONFLICT)
            if field not in ("model", "model_reasoning_effort"):
                continue
            field = "model" if field == "model" else "effort"
            value = value.strip().strip("\"'")
        else:
            require(not raw.startswith(("-m", "-p")), CONFLICT)
            continue
        require(value and field not in result, CONFLICT)
        result[field] = value
    return result


def independent(opts, defaults):
    agent = opts["--agent"]
    if not any(k in opts for k in SELECT):
        return list(defaults)
    pins = profile(agent, defaults)
    require(not any("--" + k in opts for k in pins), CONFLICT)
    model = opts.get("--model", pins.get("model"))
    effort = opts.get("--effort", pins.get("effort"))
    choice(agent, model, effort)
    args = list(defaults)
    if "--model" in opts:
        args += ["--model", model]
    if "--effort" in opts:
        args += ["-c", f'model_reasoning_effort="{effort}"'] if agent == "codex" else ["--effort", effort]
    return args


def match_launch(rec, request, effective=None, *, session=False):
    for name in ("model", "effort"):
        wanted = request.get(name)
        actual = rec.get(name)
        resolved = effective.get(name) if effective is not None else actual
        require(not rec.get("duplicateSelection") and
                (not wanted or wanted == resolved) and (not resolved or actual == resolved), CONFLICT)
    if session:
        require(not any(rec.get(k) for k in ("sessionId", "explicitNoDaemon", "custom", "duplicateSelection")),
                "此启动配置不能绑定专属 Codex 会话。请保留普通启动或检查 profile")


# The bundled Codex command has a local-only mode. Never ask a client, Orca
# preflight or a credential helper for an account-scoped/network listing.
CATALOG = r"""
import json, os, subprocess, sys, tempfile
from pathlib import Path
binary = "/usr/local/bin/" + sys.argv[1]
path = Path(binary).resolve(strict=True)
allowed = path.is_relative_to("/usr/local") or (
    sys.argv[1] == "cursor-agent" and path.is_relative_to("/opt/cursor-agent"))
if os.getuid() != 1000 or not allowed or any(
        p.stat().st_uid != 0 or p.stat().st_mode & 0o022 for p in [path,*path.parents,*Path(binary).parents]):
    sys.exit(1)
with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
    env = dict(PATH="/usr/local/bin:/usr/bin:/bin", HOME=tmp, LANG="C.UTF-8",
               CODEX_HOME=tmp, TMPDIR=tmp, XDG_CONFIG_HOME=tmp, XDG_CACHE_HOME=tmp,
               AGY_CLI_DISABLE_AUTO_UPDATE="1",CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    def run(*args):
        return subprocess.run([binary,*args], env=env, cwd=tmp, stdin=subprocess.DEVNULL,
            timeout=3, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout
    version = run("--version").decode().strip()
    data = []
    if sys.argv[1] == "codex":
        for item in json.loads(run("debug","models","--bundled"))["models"]:
            if item["visibility"] == "list":
                data.append([item["slug"], [r["effort"] for r in item["supported_reasoning_levels"]],
                    item.get("additional_speed_tiers",[])])
    print(json.dumps([version,data]))
"""


def catalog(host, row, agent):
    from worktree_dispatch import docker
    from org_recovery import CLIENT
    require(agent in CLIENT, "客户端须为 claude、codex、antigravity 或 cursor")
    base = dict(agent=agent, source="container", observedAt=time.time(), accountAccess="unknown",
                models=[], effort=list(LEVELS[agent]), inPlace=agent == "codex",
                nativeEffort=["low","medium","high"] if agent == "antigravity" else list(LEVELS[agent]))
    try:
        raw = docker(host, "exec", "-u", "dev", "-w", "/home/dev", row["cid"],
                     "/usr/bin/python3", "-ISB", "-c", CATALOG, CLIENT[agent])
        version, entries = decode(raw.encode())
        require(re.fullmatch(r"(codex-cli )?[A-Za-z0-9._+-]{1,64}( \(Claude Code\))?", version))
        base["version"] = version
        if agent == "codex":
            rows = {}
            for model, levels, tiers in entries:
                require(valid(model) and model not in rows and isinstance(levels, list) and isinstance(tiers,list))
                rows[model] = dict(model=model, effort=[v for v in levels if v in LEVELS[agent]],
                                   preservesFast="fast" in tiers, preservesPersistent="persistent" in levels)
            require(rows and len(rows) <= 256)
            base.update(source="codex debug models --bundled", models=list(rows.values()),
                        note="仅为当前容器内置能力。原地变更须在目标容器重查，派工需 --model-control session")
        elif agent == "claude" and version == "2.1.346 (Claude Code)":
            base.update(source="offline SDK initialize · aliases", models=[
                dict(model=m, effort=list(COMMON)) for m in ("opus","sonnet","haiku","fable")],
                note="同版无凭据 SDK 观测的别名，实际模型由客户端解析。交互终端不接受 SDK 控制帧")
        else:
            base.update(source="CLI flags only", note="无可信离线清单。请用已核实的实际 ID，不自动联网或猜档位")
    except (OSError, KeyError, TypeError, ValueError, Refused, AttributeError):
        base.update(source="unavailable", inPlace=False, note="容器内客户端或目录未确认，请核对镜像和完整 ID")
    return base


def preflight(host, row, agent, rec, control):
    if agent == "codex" and (control or rec.get("effort")):
        data = catalog(host, row, agent)
        require(data["inPlace"], "缺少本地 Codex 内置目录，不能核实档位或独立控制通道")
        if rec.get("model"):
            available(data, rec["model"], rec.get("effort"), fast=bool(rec.get("fast")))


def available(data, model, effort, *, fast=False):
    item = next((entry for entry in data["models"] if entry["model"] == model), None)
    require(item, "目标容器未列出此模型，不能验证兼容性。请查 team model list codex")
    require(not effort or effort in item["effort"] or effort == "persistent" and item["preservesPersistent"],
            "该模型不支持所需档位，拒绝自动降档")
    require(not fast or item["preservesFast"], "不能证实目标保留 fast，已拒绝")
