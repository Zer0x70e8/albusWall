#!/usr/bin/env bash
# albuswall-termux.sh: 在**手机（Termux）**上跑的连接脚本 —— 开一条 SSH 隧道，
# 然后把手机浏览器指到那条隧道上。
#
# 为什么是隧道
# ============
# 桌面那台的 nftables 把局域网入站挡了（只有 lo / DHCP / 已建立 / ICMP / ssh 放行），
# 所以手机**直连不了** 8730（会得到 "No route to host"）。ssh 是通的，所以：
#
#     手机浏览器 → 127.0.0.1:8730（手机上的端口）
#                    └─ SSH 隧道 ─→ 桌面 sshd ─→ 桌面 127.0.0.1:8730（Web 界面）
#
# 桌面那侧的 Web 界面只监听回环、也不用改任何防火墙规则。而且请求在桌面看起来是从
# 回环进来的，所以**访问令牌都不用输**（Web 界面的 [web] trust_loopback 默认 true）。
#
# 前置
# ====
# 1. 桌面在跑 Web 界面：`scripts/albuswall-web.sh start`；
# 2. 这台手机的 ssh 公钥已经装给桌面的 ssh 账户（桌面 sshd 写的是 AllowUsers sshadm）：
#
#        # 在 Termux 里
#        ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519    # 还没有钥匙才需要
#        cat ~/.ssh/id_ed25519.pub
#        # 在桌面上（公钥整行粘进去）
#        scripts/albuswall-web.sh add-key
#
# 用法
# ====
#   ./albuswall-termux.sh -H <桌面地址> [-u sshadm] [-p 8730] [-r 8730]
#   ./albuswall-termux.sh -H 10.27.0.117              # 通常只要给地址
#   ./albuswall-termux.sh -H 10.27.0.117 --check      # 只探活，不开隧道
#   ./albuswall-termux.sh -H 10.27.0.117 --no-open    # 不开浏览器，只打 URL
#
# 环境变量 ALBUSWALL_SSH_USER / ALBUSWALL_SSH_HOST 可以代替 -u / -H。
# Ctrl-C 结束隧道（浏览器那页刷新一下就断，属正常）。
set -euo pipefail

SSH_USER="${ALBUSWALL_SSH_USER:-sshadm}"
SSH_HOST="${ALBUSWALL_SSH_HOST:-}"
LOCAL_PORT=8730          # 手机这一端监听哪个端口（浏览器就开这个）
REMOTE_PORT=8730         # 桌面那台 Web 界面听哪个端口
DO_CHECK=0
DO_OPEN=1
SSH_EXTRA=()

usage() { sed -n '2,30p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
die() { printf 'albuswall-termux: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        -u|--user)  SSH_USER=${2:?缺参数}; shift 2 ;;
        -H|--host)  SSH_HOST=${2:?缺参数}; shift 2 ;;
        -p|--port)  LOCAL_PORT=${2:?缺参数}; shift 2 ;;
        -r|--remote-port) REMOTE_PORT=${2:?缺参数}; shift 2 ;;
        --check)    DO_CHECK=1; shift ;;
        --no-open)  DO_OPEN=0; shift ;;
        -h|--help)  usage; exit 0 ;;
        *) SSH_EXTRA+=("$1"); shift ;;    # 其余参数原样交给 ssh（比如 -i / -p 22）
    esac
done

URL="http://127.0.0.1:$LOCAL_PORT/"
have() { command -v "$1" >/dev/null 2>&1; }

# 本机这一端有没有东西在答（不看 ssh 状态，直接探端口上的 Web 界面）
local_up() {
    if have curl; then
        curl -fsS -m 2 "http://127.0.0.1:$LOCAL_PORT/api/health" >/dev/null 2>&1
    else
        (exec 3<>"/dev/tcp/127.0.0.1/$LOCAL_PORT") >/dev/null 2>&1
    fi
}

open_browser() {
    local url=$1
    if [ "$DO_OPEN" -eq 0 ]; then
        echo "在手机浏览器里打开：$url"
        return 0
    fi
    if have termux-open-url; then
        termux-open-url "$url"
    elif have am; then
        am start -a android.intent.action.VIEW -d "$url" >/dev/null 2>&1 \
            || echo "自己打开：$url"
    else
        echo "自己打开：$url"
    fi
}

if [ "$DO_CHECK" -eq 1 ]; then
    if local_up; then
        echo "隧道是通的：http://127.0.0.1:$LOCAL_PORT/api/health 有应答"
        if have curl; then
            curl -fsS -m 3 "http://127.0.0.1:$LOCAL_PORT/api/health"; echo
            curl -fsS -m 3 "http://127.0.0.1:$LOCAL_PORT/api/auth/status"; echo
        fi
        exit 0
    fi
    echo "隧道没通（127.0.0.1:$LOCAL_PORT 没应答）—— 隧道没开，或者桌面那边 Web 界面没起。"
    exit 1
fi

[ -n "$SSH_HOST" ] || die "要给桌面地址：-H 10.27.0.117（或设 ALBUSWALL_SSH_HOST）"
have ssh || die "没有 ssh 客户端：pkg install openssh"

# 已经在转发了（脚本重复跑 / 隧道还在）→ 直接把浏览器指过去
if local_up; then
    echo "隧道已经通了（127.0.0.1:$LOCAL_PORT）。"
    open_browser "$URL"
    exit 0
fi

echo "开隧道：本机 127.0.0.1:$LOCAL_PORT → $SSH_USER@$SSH_HOST → 127.0.0.1:$REMOTE_PORT"
ssh -N \
    -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=15 \
    -o ServerAliveCountMax=3 \
    -o StrictHostKeyChecking=accept-new \
    -L "127.0.0.1:$LOCAL_PORT:127.0.0.1:$REMOTE_PORT" \
    ${SSH_EXTRA[@]+"${SSH_EXTRA[@]}"} \
    "$SSH_USER@$SSH_HOST" &
SSH_PID=$!
trap 'kill "$SSH_PID" 2>/dev/null || true; wait "$SSH_PID" 2>/dev/null || true' INT TERM

# 等隧道那端真的通（ssh 起来了不等于桌面那边的 Web 界面在跑）
waited=0
while [ "$waited" -lt 30 ]; do
    if local_up; then
        echo
        echo "通了：$URL"
        echo "（桌面 Web 界面若没在跑，就开不了；桌面跑 scripts/albuswall-web.sh start）"
        open_browser "$URL"
        echo
        echo "隧道开着（Ctrl-C 结束）…"
        wait "$SSH_PID"
        exit 0
    fi
    if ! kill -0 "$SSH_PID" 2>/dev/null; then
        wait "$SSH_PID" || true
        die "ssh 退出了：登录失败（公钥没装给 $SSH_USER？）/ 端口被占 / 网络不通。看上面 ssh 的报错"
    fi
    sleep 0.5
    waited=$((waited + 1))
done

kill "$SSH_PID" 2>/dev/null || true
die "隧道 15 秒内没通：桌面那台的 Web 界面没在跑（桌面跑 scripts/albuswall-web.sh start）？"
