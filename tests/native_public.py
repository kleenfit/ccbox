"""Pure identity checks for synthetic paired observations."""
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orca/lib"))
from worktree_host import Refused, require


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def validate(sample, expected, nonce, now):
    start, end = sample["started"], sample["ended"]
    require(sample["nonce"] == nonce and now-60 <= start <= end <= now, "采样过旧或顺序不符")
    require(len(sample["observations"]) == 2, "缺少前后两次现场核验")
    first, last = sample["observations"]
    require(digest(first) == digest(last), "采样中归属或现场发生变化")
    runtime, run, did = expected
    require((first["runtime"], first["run"], first["dispatch"]) == expected
            and first["endpoint"] == runtime and first["owner"] == did
            and first["coordinator"] == first["manager"] and first["generation"] == first["reader"]
            and type(first["generation"]) is int and first["generation"] > 0
            and first["instance"] == first["workerInstance"]
            and first["container"] == first["original"] and first["resource"] == first["recorded"]
            and first["live"] is True and first["owned"] is True
            and first["count"] >= 1 and first["version"], "归属、资源或容器不符")
    for k in ("coordinator", "worker", "instance", "container", "engine", "resource", "tree",
              "start", "image", "task", "managerInstance", "registry", "list", "version"):
        require(isinstance(first[k], str) and first[k], "缺少现场字段 " + k)
    return first
