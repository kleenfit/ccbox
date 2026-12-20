#!/bin/bash
# ccbox 容器入口：以 root 身份装好防火墙，然后降成 dev、清空全部特权，再运行命令。
set -euo pipefail

/opt/ccbox/init-firewall.sh "${CCBOX_NET:-web}"

export HOME=/home/dev USER=dev LOGNAME=dev
umask 022

# --reuid/--regid        换成 dev 用户
# --inh-caps/--bounding-set -all  清空能力集，之后谁也拿不回 root 特权（包括改防火墙）
# --no-new-privs         禁止再通过 setuid 程序提权
exec setpriv --reuid=dev --regid=dev --init-groups \
  --inh-caps=-all --bounding-set=-all --no-new-privs \
  -- /opt/ccbox/dev-init.sh "$@"
