#!/bin/bash
# ccbox 防火墙。容器启动时以 root 运行一次；之后 CC 以 dev 身份运行，改不了这些规则。
#
#   web     默认。放行公网的 80/443；拒绝局域网、宿主机（host.docker.internal）、
#           其他容器，以及其余所有端口和协议。
#   strict  只放行 Anthropic 的 443（API、Remote Control、登录令牌续期）。启动时先把域名解析好、写进 /etc/hosts，
#           然后把 DNS 也关掉，防止数据藏在 DNS 查询里被带出去。
#           要额外放行域名：在宿主机设置 CCBOX_STRICT_EXTRA="api.example.invalid assets.example.invalid" 再运行 ccbox。
#
# 只改 filter 表，不碰 nat 表：Docker 的内置 DNS（127.0.0.11）靠 nat 表里的规则工作。
set -euo pipefail

MODE="${1:-web}"

# 不许连的目标：本机和保留地址、局域网、宿主机、容器网段、组播
BLOCKED_NETS="0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12
192.0.0.0/24 192.168.0.0/16 198.18.0.0/15 224.0.0.0/4 240.0.0.0/4"

# strict 模式放行的域名（据 Claude Code 官方网络要求文档）：
#   api.anthropic.com    模型 API、Remote Control
#   claude.ai            Claude 账号认证
#   platform.claude.com  OAuth 令牌交换和续期
STRICT_DOMAINS="${CCBOX_STRICT_DOMAINS:-api.anthropic.com claude.ai platform.claude.com}"
STRICT_EXTRA="${CCBOX_STRICT_EXTRA:-}"

log() { printf 'ccbox 防火墙: %s\n' "$*" >&2; }

case "$MODE" in
  web|strict) ;;
  *) log "未知模式：$MODE"; exit 1 ;;
esac

# ---- strict：先解析域名（这时还没加规则）
ALLOW=""
if [ "$MODE" = strict ]; then
  for name in $STRICT_DOMAINS $STRICT_EXTRA; do
    if [[ "$name" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}(/[0-9]{1,2})?$ ]]; then
      ALLOW="$ALLOW $name"
      continue
    fi
    ips="$(getent ahostsv4 "$name" | awk '{print $1}' | sort -u || true)"
    if [ -z "$ips" ]; then
      log "解析不了 ${name}，跳过"
      continue
    fi
    for ip in $ips; do
      ALLOW="$ALLOW $ip"
      line="$(printf '%s\t%s' "$ip" "$name")"
      grep -qxF "$line" /etc/hosts || printf '%s\n' "$line" >> /etc/hosts
    done
  done
  if [ -z "$ALLOW" ]; then
    log "strict 模式一个地址都没解析出来，拒绝启动"
    exit 1
  fi
fi

# ---- IPv4 规则
iptables -F
iptables -X
iptables -P INPUT DROP
iptables -P FORWARD DROP
iptables -P OUTPUT DROP

if [ "$MODE" = strict ]; then
  iptables -A OUTPUT -d 127.0.0.11 -j REJECT        # 关掉 DNS（Docker 内置 DNS 只在这个地址上）
fi
iptables -A INPUT  -i lo -j ACCEPT
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A INPUT  -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT

for net in $BLOCKED_NETS; do
  iptables -A OUTPUT -d "$net" -j REJECT --reject-with icmp-admin-prohibited
done

if [ "$MODE" = web ]; then
  iptables -A OUTPUT -p tcp --dport 443 -j ACCEPT
  iptables -A OUTPUT -p tcp --dport 80 -j ACCEPT
else
  for ip in $ALLOW; do
    iptables -A OUTPUT -p tcp -d "$ip" --dport 443 -j ACCEPT
  done
fi

# 其余一律拒绝（用 REJECT 而不是静默丢弃，程序会马上报错，不会卡住）
iptables -A OUTPUT -p tcp -j REJECT --reject-with tcp-reset
iptables -A OUTPUT -j REJECT --reject-with icmp-admin-prohibited

# ---- IPv6：只留本机回环（这个网络本来就没开 IPv6，这里是兜底）
if ip6tables -S >/dev/null 2>&1; then
  ip6tables -F
  ip6tables -X
  ip6tables -P INPUT DROP
  ip6tables -P FORWARD DROP
  ip6tables -P OUTPUT DROP
  ip6tables -A INPUT -i lo -j ACCEPT
  ip6tables -A OUTPUT -o lo -j ACCEPT
fi

# ---- 自检：规则没生效就不让容器启动
if ! iptables -S OUTPUT | grep -qx -- '-P OUTPUT DROP'; then
  log "自检失败：出站默认策略不是 DROP"
  exit 1
fi
if ! iptables -C OUTPUT -d 192.168.0.0/16 -j REJECT --reject-with icmp-admin-prohibited 2>/dev/null; then
  log "自检失败：缺少屏蔽局域网和宿主机的规则"
  exit 1
fi

if [ "$MODE" = web ]; then
  log "web 模式（公网 80/443 放行；局域网、宿主机、其他端口拒绝）"
else
  log "strict 模式（只放行 ${STRICT_DOMAINS} ${STRICT_EXTRA} 的 443；DNS 已关闭）"
fi
