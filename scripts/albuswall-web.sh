#!/usr/bin/env bash
# albuswall-web.sh — Web 界面管理：start / stop / restart / status / tunnel-cmd / add-key
set -euo pipefail

PROJECT_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)

APP_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/Zer0x70e8/AlbusWall"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/Zer0x70e8/AlbusWall"
CONFIG_FILE="$APP_DIR/config.ini"

die() { printf 'albuswall-web: %s\n' "$*" >&2; exit 1; }
usage() {
    cat <<'EOF'
usage: albuswall-web.sh <command>

  start        起 Web 界面（前台）
  stop         让主实例退出
  restart      stop + start
  status       探活 / 谁在听 / 令牌 / 隧道命令
  tunnel-cmd   打印手机端那条 ssh 命令
  add-key      给 ssh 隧道账户装公钥
               add-key < 公钥文件 | add-key 'ssh-ed25519 …' | add-key ~/phone.pub
EOF
}

# ---------------------------------------------------------------- 读配置 ----
config_row() {
    local key=$1 fallback=$2 value
    [ -f "$CONFIG_FILE" ] || { printf '%s' "$fallback"; return; }
    value=$(awk -v key="$key" '
        /^[[:space:]]*\[/ { section = $0 }
        section ~ /^[[:space:]]*\[web\]/ && $0 ~ "^[[:space:]]*" key "[[:space:]]*=" {
            sub("^[^=]*=[[:space:]]*", ""); gsub(/[[:space:]]*$/, ""); print; exit
        }' "$CONFIG_FILE")
    printf '%s' "${value:-$fallback}"
}

PORT=$(config_row port 8730)
HOST=$(config_row host 127.0.0.1)
BASE="http://127.0.0.1:$PORT"

# ---------------------------------------------------------------- 小工具 ----
have() { command -v "$1" >/dev/null 2>&1; }

healthy() {
    if have curl; then
        curl -fsS -m 2 "$BASE/api/health" >/dev/null 2>&1
    else
        python3 - "$BASE/api/health" <<'PY' >/dev/null 2>&1
import sys, urllib.request
urllib.request.urlopen(sys.argv[1], timeout=2).read()
PY
    fi
}

json_get() {
    python3 - "$1" "$2" <<'PY'
import json, sys
data = json.loads(sys.argv[1])
for part in sys.argv[2].split("."):
    data = data[int(part)] if isinstance(data, list) else data[part]
print(data)
PY
}

ssh_account() {
    local allowed
    allowed=$(awk '/^[[:space:]]*AllowUsers[[:space:]]/ { print $2; exit }' \
        /etc/ssh/sshd_config 2>/dev/null || true)
    printf '%s' "${allowed:-$USER}"
}

lan_addresses() {
    ip -4 -o addr show scope global 2>/dev/null \
        | awk '{ split($4, a, "/"); print a[1] }' \
        | grep -v '^127\.' || true
}

launcher() {
    if [ -x "$PROJECT_ROOT/.venv/bin/python" ]; then
        printf '%s\0%s\0%s\0' "$PROJECT_ROOT/.venv/bin/python" "-m" "albuswall"
    elif have albuswall; then
        printf '%s\0' "$(command -v albuswall)"
    else
        die "没找到 albuswall（既没有 $PROJECT_ROOT/.venv，也不在 PATH 里）"
    fi
}

wait_down() {
    local waited=0
    while healthy && [ "$waited" -lt 60 ]; do
        sleep 0.5
        waited=$((waited + 1))
    done
}

print_tunnel_cmd() {
    local account address
    account=$(ssh_account)
    while read -r address; do
        [ -n "$address" ] || continue
        printf '%s/scripts/albuswall-termux.sh -u %s -H %s -p %s\n' \
            "$PROJECT_ROOT" "$account" "$address" "$PORT"
        printf 'ssh -N -L %s:127.0.0.1:%s %s@%s\n' \
            "$PORT" "$PORT" "$account" "$address"
    done < <(lan_addresses)
    echo "隧道起来后，手机浏览器开 http://127.0.0.1:$PORT/"
}

print_info() {
    local link token source
    echo "本机：$BASE/    （监听 $HOST:$PORT）"
    if healthy && have curl; then
        link=$(curl -fsS -m 3 "$BASE/api/auth/link" 2>/dev/null || true)
        if [ -n "$link" ]; then
            token=$(json_get "$link" token 2>/dev/null || true)
            source=$(json_get "$link" token_source 2>/dev/null || true)
            echo "访问令牌（$source）：$token"
        fi
    fi
    echo
    print_tunnel_cmd
}

# ---------------------------------------------------------------- 子命令 ----
cmd_start() {
    if healthy; then
        echo "Web 界面已经在 $BASE/ 上跑着了。"
        print_info
        return 0
    fi
    mapfile -d '' -t launch < <(launcher)
    echo "起主实例…"

    CMD=("${launch[@]}" "--main-loop" "web")
    "${CMD[@]}" &
    APP_PID=$!
    trap 'kill -TERM "$APP_PID" 2>/dev/null || true; wait "$APP_PID" 2>/dev/null || true' INT TERM

    local waited=0
    while [ "$waited" -lt 60 ]; do
        if healthy; then break; fi
        if ! kill -0 "$APP_PID" 2>/dev/null; then
            wait "$APP_PID" || true
            die "主实例没能起来（看上面日志；端口被占？跑一下 $0 status）"
        fi
        sleep 0.5
        waited=$((waited + 1))
    done
    healthy || die "等了 30 秒还是探不到 $BASE/api/health"

    echo
    print_info
    echo
    echo "（Ctrl-C 结束主实例）"
    wait "$APP_PID"
}

cmd_stop() {
    if ! healthy; then
        echo "没有在跑的 Web 界面可停。"
        return 0
    fi
    have curl || die "需要 curl 才能发退出请求"
    curl -fsS -m 5 -X POST "$BASE/api/app/quit" >/dev/null \
        || die "退出请求失败（$BASE/api/app/quit）"
    echo "已请求主实例退出。"
    wait_down
}

cmd_restart() {
    cmd_stop
    cmd_start
}

cmd_status() {
    if healthy; then
        echo "探活：OK（$BASE/api/health 应答）"
    else
        echo "探活：没有应答（Web 界面没在跑？）"
    fi
    echo
    echo "谁在听 $PORT："
    ss -ltn 2>/dev/null | awk -v p=":$PORT" '$4 ~ p "$" { print "  " $4 }' \
        || echo "  （ss 不可用）"
    echo
    print_info
}

cmd_add_key() {
    local account key_home key_file key
    account=$(ssh_account)
    key_home=$(getent passwd "$account" | cut -d: -f6)
    [ -n "$key_home" ] || die "找不到账户 $account"
    key_file="$key_home/.ssh/authorized_keys"

    if [ $# -gt 0 ]; then
        if [ -f "$1" ]; then key=$(cat "$1"); else key=$1; fi
    else
        key=$(cat)
    fi
    case "$key" in
        ssh-*|ecdsa-*|sk-*) : ;;
        *) die "不像一个公钥：得到的是 '${key:0:40}'" ;;
    esac
    key=$(printf '%s\n' "$key" | head -n 1)

    sudo install -d -m 700 -o "$account" -g "$account" "$key_home/.ssh"
    if sudo grep -qxF "$key" "$key_file" 2>/dev/null; then
        echo "这个公钥已经在 $account 的 authorized_keys 里了。"
        return 0
    fi
    printf '%s\n' "$key" | sudo tee -a "$key_file" >/dev/null
    sudo chown "$account:$account" "$key_file"
    sudo chmod 600 "$key_file"
    echo "已把公钥装给 $account（$key_file）。"
}

case "${1:-start}" in
    start)       shift || true; cmd_start "$@" ;;
    stop)        shift || true; cmd_stop "$@" ;;
    restart)     shift || true; cmd_restart "$@" ;;
    status)      shift || true; cmd_status "$@" ;;
    tunnel-cmd)  shift || true; print_tunnel_cmd "$@" ;;
    add-key)     shift || true; cmd_add_key "$@" ;;
    -h|--help|help) usage ;;
    *) usage; exit 64 ;;
esac
