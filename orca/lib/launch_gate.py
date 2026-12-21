"""One-shot container entrypoint. Only host-selected gates, never client options."""
import os
import re
import sys
import time


def wait(grant, registration):
    if not (grant or registration) or (grant and not re.fullmatch(r"[0-9a-f-]{36}", grant)) or (
            registration and not re.fullmatch(r"[0-9a-f]{32}", registration)):
        sys.exit("ccbox: Invalid launch key. Not started. 放行编号异常，未启动。")
    permit = "/tmp/ccbox-grant-" + grant
    reply = "/tmp/.ccbox-orca.J" + registration
    until = time.monotonic() + 30
    while time.monotonic() < until:
        if registration and os.path.lexists(reply):
            if os.path.islink(reply) or not os.path.isfile(reply):
                break
            with open(reply, "rb") as receipt:
                line = receipt.read(202)
            os.unlink(reply)
            if not line.endswith(b"\n") or not line.isascii():
                break
            status = line[:-1].decode("ascii")
            if re.fullmatch(r"term_[A-Za-z0-9_.-]{1,195}", status):
                sys.exit(f"ccbox: Claude is starting or running on this profile and session. Not started. Check {status}.\n"
                         f"同一配置卷的 Claude 会话正在启动或运行，未重复恢复。请核对原终端 {status}。")
            if status != "registered":
                break
            registration = ""
        if not registration and (not grant or (os.path.isfile(permit) and not os.path.islink(permit))):
            if grant:
                os.unlink(permit)
            return
        time.sleep(.1)
    if registration:
        sys.exit("ccbox: Registration not confirmed. Client not started. Check the worktree and ccbox lead.\n"
                 "未确认宿主登记，客户端未启动。请核对工作树和 ccbox lead，勿重复派工。")
    sys.exit("ccbox: Host grant not confirmed. Not started. 未收到宿主放行确认，未启动。")


if __name__ == "__main__":
    wait(*sys.argv[1:3])
    entry = "/opt/ccbox/entrypoint.sh"
    os.execv(entry, [entry, *sys.argv[3:]])
