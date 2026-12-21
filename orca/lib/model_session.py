"""Compare the three distinct authorities: launcher, authorized setting and observed turn."""
import hashlib
import json
import re
import time

from grant_dispatch import cid_for
import model_choices as choices
from model_rpc import CONTROL
import org_recovery as recovery
from worktree_dispatch import docker
from worktree_host import decode, require

PINS = ("sessionId", "version", "isolated", "process", "writer", "channel")
CHANGED = "原生会话、进程、模型、档位或安全设置发生变化。保留原会话，先核实变更"
NO_PROOF = "尚未证实 Codex 前台和完整首轮。先核对原启动、交互或授权提示，切勿断言登录失败或重派"


def pair(record):
    return {k:record.get(k) for k in ("model", "effort")}


def configured(row):
    return row["agent"] == "codex" and (
        (row.get("recovery") or {}).get("selection") or {}).get("control") == "session"


def pin(host, row):
    from org_spawn import launch_data
    rec = row["recovery"]
    launch = launch_data(row["priv"])
    require(launch["terminal"] == row["term"] and launch["project"] == row["project"]
            and launch["common"] == row["common"] and launch["agent"] == "codex"
            and launch["mode"] == "run" and all(launch["recovery"].get(k) == rec.get(k)
            for k in ("selection","approvalOverride","daemonPreference","mounts","delegated","volume",
                      "model","effort","custom","tierOverride","fast","explicitNoDaemon")), CHANGED)
    require(rec["verified"] and rec.get("sessionId") and rec.get("initialTurn")
            and rec.get("initialObserved") and rec.get("channel") and not rec.get("unconfirmed")
            and not rec.get("custom") and not rec.get("explicitNoDaemon")
            and not rec.get("duplicateSelection") and cid_for(host, row["term"]) == row["cid"], NO_PROOF)
    recovery.match_runtime(host, row)
    require(all(rec[k] == v for k,v in recovery.container(host,row,rec["volume"]).items()), CHANGED)


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def safe_pair(data):
    return choices.valid(data["model"]) and data["effort"] in (*choices.LEVELS["codex"],"persistent")


def proof(rec, result):
    require(isinstance(result, dict) and result.get("verified") is True
            and all(result.get(k) == rec.get(k) and rec.get(k) for k in PINS)
            and result["process"]["bypass"] == bool(rec.get("approvalOverride"))
            and result["process"]["noDaemon"] is False, CHANGED)
    seen = result.get("observed") or {}
    config = result["settings"]
    require(seen and safe_pair(seen) and safe_pair(config)
            and type(seen["answered"]) is bool and type(config["idle"]) is bool
            and all(re.fullmatch("[a-f0-9]{64}", d) for d in
                    (result["turn"],seen["policy"],seen["id"],config["provider"])), NO_PROOF)
    initial = rec["initialObserved"]
    require(seen["policy"] == initial["policy"] and all(not rec.get(k) or rec[k] == initial[k]
            for k in ("model","effort")), CHANGED)
    return result


def invoke(host, row, **decision):
    rec = row["recovery"]
    now = time.time()
    ttl = min(4, host.deadline-time.monotonic()-1)
    require(ttl > .5, "终端核验已超时")
    data = json.dumps(dict(decision,expires=now+ttl),separators=(",",":"))
    raw = docker(host,"exec","-u","dev",row["cid"],"/usr/bin/python3","-ISB","-X","utf8",
                 "-c",CONTROL,"codex",row["project"],rec["sessionId"],"continuation",data)
    result = decode(raw.encode())
    if decision and result.get("failure") is True:
        return dict(outcome="unknown" if result.get("outcome") != "refused" else "refused",
                    ack=result.get("ack") is True)
    return proof(rec, result)


def authorized(row, current, *, continuing=False):
    """Retain the immutable original digest. Only a checked, same-thread amendment may supersede it."""
    rec = row["recovery"]
    observed, settings = current["observed"], current["settings"]
    basis = rec.get("modelBasis")
    if basis is None:
        require(current["turn"] == rec["initialTurn"] and pair(observed) == pair(settings), CHANGED)
        return
    require(basis["session"] == rec["sessionId"] and basis["authority"] == digest([rec[k] for k in PINS])
            and basis["policy"] == observed["policy"] and basis["provider"] == settings["provider"]
            and basis["desired"] == pair(settings), CHANGED)
    if basis.get("confirmedTurn"):
        require(current["turn"] == basis["confirmedTurn"] and pair(observed) == basis["desired"], CHANGED)
    elif continuing and basis["ack"] and observed["id"] == basis["priorId"]:
        require(current["turn"] == basis["priorTurn"], CHANGED)
    else:
        require(basis["ack"] and observed["id"] != basis["priorId"]
                and pair(observed) == basis["desired"], CHANGED)


def continuation(host, row, *, accepting=False):
    require(not row.get("modelQueued") and not row["recovery"].get("modelUncertain"),
            "有待核验的选型请求，请先 team model check 或撤销未发出的请求")
    pin(host,row)
    current = invoke(host,row)
    authorized(row,current,continuing=True)
    if accepting:
        require(current["settings"]["idle"], "客户端忙或有排队输入，请稍后续单")
    # Normalize only transient turn IDs and busy status. The first turn of
    # the new Dispatch can already be running during receipt reconciliation.
    return {**{k:current[k] for k in PINS},
            "policy":current["observed"]["policy"],
            "provider":current["settings"]["provider"],
            "selection":pair(current["settings"]),
            "amendment":digest(row["recovery"].get("modelBasis"))}
