#!/usr/bin/env bash
# run_test_dir.sh: 用 `test_dir/` 里那份配置启动主实例（隔离运行）。
#
# 一条命令就够：直接跑本脚本，缺测试目录它会自己搭（调 setup_test_dir.sh）。
#
#   scripts/run_test_dir.sh                  # 有窗口
#   scripts/run_test_dir.sh --headless       # 装配界面但不显示（无桌面 / 自动化）
#   scripts/run_test_dir.sh --path data=/x   # 额外参数原样透传给 albuswall
#
# 它实际执行的就是这一条（脚本只是把路径补齐）：
#
#   env -C src uv run -m albuswall --main \
#       --config ../test_dir/config.ini \
#       --path data=../test_dir/data --path cache=../test_dir/cache \
#       --path state=../test_dir/state --path log=../test_dir/log \
#       --path runtime=../test_dir/runtime --path temp=../test_dir/temp \
#       --path preference=../test_dir/preference
#
# * `cd` 到仓库根是**必须的**：`uv run` 要从项目根找 `pyproject.toml`；`env -C src`
#   再切到 src，于是命令行里的相对路径都相对 `src/`（所以写成 `../test_dir/...`）；
# * `--config` 让主配置文件改用测试目录里那份（它的目录同时成为配置目录，
#   `ui.ini` / `log_config.ini` 也跟着走）；
# * 剩下的 `--path` 把另外 7 个目录也搬进测试目录，真用户目录不会被写。
#
# 两处**不**受这 8 个目录控制（这是架构上的既有事实，不是本脚本漏了）：
#
# * IPC 端点（`ipc.sock` / authkey）由平台 runtime 目录算出来，不走 `[path]`
#   配置项——所以真实例在跑时，这个测试实例照样会被 `--main` 拒绝启动（撞端点）；
# * 缩略图缓存看 `[thumbnail]` 段：这份配置开了 `xdg_enabled`，走的是 XDG 共享
#   缩略图缓存（其它程序也看得见），不在测试目录里。
set -euo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
TEST_DIR="$REPO_ROOT/test_dir"
CONFIG_FILE="$TEST_DIR/config.ini"
# 进程的 cwd 是 src/（`env -C src`），所以测试目录按相对 src 的说法写。
TEST_REL="../test_dir"
DIR_NAMES=(data cache state log runtime temp preference)

die() { printf 'run_test_dir: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,30p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

quiet=0
extra=()
while (($#)); do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        -q|--quiet) quiet=1 ;;
        *) extra+=("$1") ;;
    esac
    shift
done

# 没搭过就先搭：直接跑本脚本就能测，不用记住另一条命令。
if [[ ! -f $CONFIG_FILE ]]; then
    printf 'run_test_dir: 没有 %s，先搭测试目录：\n' "$CONFIG_FILE" >&2
    "$REPO_ROOT/scripts/setup_test_dir.sh" >&2
fi

for name in "${DIR_NAMES[@]}"; do
    mkdir -p -- "$TEST_DIR/$name"
done

dir_args=()
for name in "${DIR_NAMES[@]}"; do
    dir_args+=(--path "$name=$TEST_REL/$name")
done

# cd 到仓库根（uv 从这里找项目）→ env -C src（相对路径的基准）→ uv run -m albuswall。
cd "$REPO_ROOT"
launch=(env -C src uv run -m albuswall --main
        --config "$TEST_REL/config.ini" "${dir_args[@]}" "${extra[@]}")

(( quiet )) || printf '+ %s\n' "${launch[*]}" >&2
exec "${launch[@]}"
