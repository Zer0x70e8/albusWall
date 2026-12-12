#!/usr/bin/env bash
# setup_test_dir.sh: 建一个自包含的测试目录，用「你现在的配置」跑一份隔离的实例。
#
# 做什么
# ======
# 把**用户配置目录**里的配置文件抄进仓库根的 `test_dir/`（主题目录
# `preference/` 除外——那是用户资源，可能很大，也不该被复制来做测试），再把 8 个
# 平台目录在测试目录里建好，于是 `run_test_dir.sh` 启动的实例：
#
#   * 读 / 写 `test_dir/config.ini`（退出时的 `[window]` 状态也写这里，
#     真配置一个字节都不动）；
#   * 读 `test_dir/ui.ini`、`test_dir/log_config.ini`；
#   * 数据库 `test_dir/data/db.db`（空的）、缓存、状态、日志、runtime、temp
#     全在测试目录里；
#   * 主题回落随包资源（`albuswall/resources/themes/`）——测试目录里没有主题。
#
# 一般不用直接跑它
# ================
# `run_test_dir.sh` 发现 `test_dir/config.ini` 不在时会自己调本脚本，所以「跑测试
# 脚本就能测」。想重新抄一份配置（比如真配置改过、想在副本里也跟上）时再单独跑。
#
# 用法
# ====
#   scripts/setup_test_dir.sh              # 补缺失的文件（已有文件不覆盖）
#   scripts/setup_test_dir.sh --force      # 整目录重建（会删掉 test_dir/）
#   scripts/setup_test_dir.sh --source DIR # 从别的用户配置目录抄
#   scripts/setup_test_dir.sh --dry-run    # 只说做什么，不动文件
#
# 只抄**顶层**的 `*.ini` 与 `resource.version`：`preference/` 子目录（主题）
# 不抄，这正是「主题除外」的落地方式。
set -euo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)

# 测试目录：仓库根下，与 run_test_dir.sh 用的是同一个（那边按 src 的相对说法
# 写成 ../test_dir，因为 `env -C src` 之后 cwd 是 src）。
TEST_DIR="$REPO_ROOT/test_dir"

# 8 个平台目录（与 configue.bootstrap.PATH_BUILDERS 同名）。
DIR_NAMES=(data cache state log runtime temp preference)

force=0
dry=0
source_dir=""

die() { printf 'setup_test_dir: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*"; }
run() {
    if (( dry )); then
        printf '  [dry-run] %s\n' "$*"
    else
        "$@"
    fi
}

usage() {
    sed -n '2,30p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while (($#)); do
    case "$1" in
        -f|--force) force=1 ;;
        -n|--dry-run) dry=1 ;;
        -s|--source) shift; (($#)) || die "--source 需要目录"; source_dir=$1 ;;
        --source=*) source_dir=${1#*=} ;;
        -h|--help) usage; exit 0 ;;
        *) die "未知参数：$1（--help 看用法）" ;;
    esac
    shift
done

# ---------------------------------------------------------------------------
# 用户配置目录：问应用自己，别在这里抄一份身份 / 平台规则
# ---------------------------------------------------------------------------
resolve_source_dir() {
    local resolved
    resolved=$(
        cd "$REPO_ROOT" &&
        uv run --quiet python - <<'PY' 2>/dev/null
from albuswall.__about__ import __author__, __title__
from albuswall.utils import platform_path

print(platform_path.config_dir(__title__, __author__))
PY
    ) || resolved=""
    printf '%s' "$resolved"
}

if [[ -z $source_dir ]]; then
    source_dir=$(resolve_source_dir)
    [[ -n $source_dir ]] ||
        source_dir="${XDG_CONFIG_HOME:-$HOME/.config}/Zer0x70e8/AlbusWall"
fi

[[ -d $source_dir ]] || die "用户配置目录不存在：$source_dir"
source_dir=$(cd "$source_dir" && pwd)

say "用户配置目录：$source_dir"
say "测试目录    ：$TEST_DIR"

if (( force )); then
    say "重建：删掉 $TEST_DIR"
    run rm -rf -- "$TEST_DIR"
fi

run mkdir -p -- "$TEST_DIR"
for name in "${DIR_NAMES[@]}"; do
    run mkdir -p -- "$TEST_DIR/$name"
done

# 顶层配置文件（主题在 preference/ 子目录里，不抄）。
copied=0
skipped=0
while IFS= read -r -d '' path; do
    name=$(basename -- "$path")
    if [[ -e $TEST_DIR/$name && $force -eq 0 ]]; then
        say "  跳过（已存在）：$name"
        skipped=$((skipped + 1))
        continue
    fi
    say "  复制：$name"
    run cp -f -- "$path" "$TEST_DIR/$name"
    copied=$((copied + 1))
done < <(find "$source_dir" -maxdepth 1 -type f \
    \( -name '*.ini' -o -name 'resource.version' \) -print0)

say ""
say "完成：复制 $copied 个文件，跳过 $skipped 个；目录 ${DIR_NAMES[*]} 已就位。"
say "数据库从空开始（test_dir/data/db.db），主题用随包默认。"
say "启动：scripts/run_test_dir.sh（缺这个目录时它也会自己搭）"
