#!/usr/bin/env python3
"""检查 mac-check2.sh 日志与真实的 Orca JSON，独立调用暂存版 jget。只读测试产物。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

# 只运行这次审阅过的函数。改动 jget 后须重新审阅再更新本校验值。
JGET_SHA = "0367f4a0c7ac40b9e2b05b860e2699c610fdf5727314e95f14b0bb2228b3f553"
CTX = r"ctx_[a-f0-9]+"
TERM = r"term_[a-zA-Z0-9_.:-]+"


class Invalid(Exception):
    pass


def require(ok, why):
    if not ok:
        raise Invalid(why)


def read(path):
    require(not path.is_symlink() and path.is_file(), "缺少常规输入文件或遇到符号链接")
    require(0 < path.stat().st_size <= 32 * 1024 * 1024, "输入文件为空或过大")
    return path.read_text(encoding="utf-8")


def result(path):
    data = json.loads(read(path))
    require(isinstance(data, dict) and data.get("ok") is True and
            isinstance(data.get("result"), dict) and not data.get("error"), "Orca JSON 不是成功回执")
    return data["result"]


def extract(tests):
    src = read(tests.parent / "orca" / "bridge")
    parts = re.findall(r"^jget\(\) \{.*?^\}\n", src, re.M | re.S)
    require(len(parts) == 1 and hashlib.sha256(parts[0].encode()).hexdigest() == JGET_SHA,
            "jget 不完整或已变更，需重新审阅")
    return parts[0] + 'jget "$1" "$2"\n'


def check_value(fn, file, key, expected):
    # 路径、键均作为单独位置参数，JSON 仅作为数据。
    p = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c", fn,
                        "check-jget", str(file), key],
                       env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=12)
    expected_rc = 0 if isinstance(expected, str) and expected else 1
    output = b"" if expected_rc else expected.encode()
    require((p.returncode, p.stdout) == (expected_rc, output), "jget 读取异常，键 " + key)


def obj(d, key):
    v = d.get(key)
    require(isinstance(v, dict), "结构异常，缺少对象 " + key)
    return v


def field(d, key, pattern=r"[A-Za-z0-9_.:-]+"):
    v = d.get(key)
    require(isinstance(v, str) and re.fullmatch(pattern, v), "缺少或无效的字段 " + key)
    return v


def verify(tests, run):
    require(sys.platform == "darwin", "必须在 Mac 上调用系统 osascript")
    require(re.fullmatch(r"run_[a-zA-Z0-9_-]+", run), "Run 编号格式错误")
    tests = tests.resolve()
    fn = extract(tests)
    log = read(tests / "mac-check2.out")
    require(log.rstrip().endswith("== 完成") and "== B." in log and "== C." in log,
            "mac-check2.out 不完整")
    require(not re.search(r"(?im)jget 没加载上|不该取到|syntax error|command not found|^\s*(?:parse |runtime )?error[: ]", log),
            "日志中存在脚本或数据库错误")
    for cmd in ("worker-list", "run-show"):
        require(re.findall(r"(?m)^\s*" + cmd + r" 退出码 (\d+)\s*$", log) == ["0"],
                cmd + " 退出码不为零或缺失")
    calls = re.findall(r"(?m)^\s*worker-show (\S+) 退出码 (\d+)\s*$", log)
    require(calls and all(code == "0" for _, code in calls), "worker-show 退出码异常或无样本")
    out = tests / "out"
    require(not out.is_symlink(), "拒绝符号链接输出目录")
    workers = result(out / "worker-list.json").get("workers")
    require(isinstance(workers, list) and workers and all(isinstance(w, dict) for w in workers),
            "worker-list 缺少 workers 样本")
    dispatches = {field(w, "dispatchId", CTX) for w in workers}
    require(len(calls) == len(set(calls)) and all(d in dispatches for d, _ in calls),
            "worker-show 编号重复或不属于本次 worker-list")
    runfile = out / "run-show.json"
    meta = obj(result(runfile), "run")
    require(meta.get("id") == run, "run-show 编号与目标不符")
    require("coordinator_handle" in meta, "完整 Run 缺少 coordinator_handle 字段")
    coord = meta["coordinator_handle"]
    if coord is None:
        require("历史 Run 当前未绑定协调者，已在副本中核实。" in log, "未核实空协调者记录")
    else:
        field(meta, "coordinator_handle", TERM)
    check_value(fn, runfile, "result.run.id", run)
    check_value(fn, runfile, "result.run.coordinator_handle", coord)
    require(re.search(r"(?m)^\s*result\.run\.coordinator_handle\s+" + re.escape(coord or "<null>") + r"\s*$", log),
            "日志中没有匹配的 coordinator_handle")
    matched = 0
    for d, _ in calls:
        file = out / ("worker-show-" + d + ".json")
        data = result(file)
        dispatch = obj(data, "dispatch")
        require(dispatch.get("id") == d and dispatch.get("runId") == run,
                "worker-show 的派发或 Run 不匹配")
        check_value(fn, file, "result.dispatch.runId", run)
        res = data.get("terminalResource")
        if res is None:
            continue  # 旧派发可能已将终端交给后续派发
        require(isinstance(res, dict), "terminalResource 类型错误")
        owner = field(res, "ownerDispatchId", CTX)
        term = field(res, "terminalHandle", TERM)
        field(res, "ownershipState")
        state = field(res, "releaseState")
        reason = res.get("retainedReason")
        if state == "retained" or reason is not None:
            field(res, "retainedReason")
        for key in ("ownerDispatchId", "terminalHandle", "ownershipState", "releaseState", "retainedReason"):
            check_value(fn, file, "result.terminalResource." + key, res.get(key))
        if owner != d:
            continue
        worker = obj(data, "worker")
        for key in ("state", "agentTerminalHandle"):
            if key == "state":
                field(worker, key)
            elif worker.get(key) is not None:
                require(field(worker, key, TERM) == term, "终端归属不一致")
            check_value(fn, file, "result.worker." + key, worker.get(key))
        status = field(obj(data, "observation"), "status")
        check_value(fn, file, "result.observation.status", status)
        matched += 1
    require(matched, "样本中没有实际持有终端的派发，请补采 owner 的 worker-show 记录")
    with tempfile.TemporaryDirectory(prefix="ccbox-jget-") as td:
        file = Path(td) / "controls.json"
        file.write_text('{"marker":"ok","nullKey":null}', encoding="utf-8")
        for key, expected in (("marker", "ok"), ("nullKey", None), ("missingKey", None)):
            check_value(fn, file, key, expected)
    print(f"PASS  Mac jget 与输入 JSON 一致，派发样本 {len(calls)}，实际持有终端 {matched}，空值和缺键均正确拒绝。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tests", type=Path, nargs="?", default=Path(__file__).resolve().parent)
    parser.add_argument("--run", required=True)
    args = parser.parse_args()
    try:
        verify(args.tests, args.run)
    except Invalid as exc:
        print("FAIL  " + str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print("FAIL  文件、JSON 或系统命令异常（" + type(exc).__name__ + "）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
