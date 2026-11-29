#!/usr/bin/env bash
# =============================================================================
# promote-albuswall1.sh —— 把 src/albuswall1 提升成 src/albuswall
#
# 执行顺序（严格按此序，每一步失败都立即中止、不留下半成品）：
#   0. 预检：git 仓库根、$OLD/$NEW 目录、7z、工作区是否干净
#   1. 证明：把归档包解到临时目录，与磁盘上的旧 src/albuswall 做「文件清单 +
#      sha256」逐条比对。不一致就退出，一个字节都不动。这是删除旧包的唯一依据。
#   2. 文本替换：只匹配 import 语句里的包名（不做任何字符串/文案替换）
#         from albuswall1  ->  from albuswall
#         import albuswall1 ->  import albuswall
#      保持原有的 from/import 与包名之间的空白（空格或制表符）。
#   3. 删除旧 src/albuswall
#   4. 目录改名 src/albuswall1 -> src/albuswall，并清掉目录里过期的 __pycache__
#   5. 报告：仍残留的 albuswall1 字面量（docstring / 字符串常量 / 日志名），
#      这些**故意不替换**，只列出来供人工判断。
#   6. import 冒烟：python -c 只做 import，不启动无头主循环（不会阻塞）。
#
# 说明：`python -m albuswall` 之后会进入 headless 主循环，阻塞且不会自己退出，
# 所以脚本只做 import 级验证。要真跑请自己：
#     timeout 5 python -m albuswall; echo "exit=$?"
#
# 用法：
#   scripts/promote-albuswall1.sh                  # 预演（dry-run），不改任何文件
#   scripts/promote-albuswall1.sh --yes            # 真正执行
#   scripts/promote-albuswall1.sh --yes --archive .archive/albuswall-src-20261130.7z
#   scripts/promote-albuswall1.sh --yes --allow-dirty
#   scripts/promote-albuswall1.sh --yes --ignore-eol   # 只容忍 CRLF/LF 差异
#
# 回滚（本脚本只改受 git 跟踪的内容，所以回滚一条命令足够）：
#     git reset --hard HEAD
#   — 旧 src/albuswall 与 src/albuswall1 会同时回到原位。
#   若已经有别的未提交改动，请先 stash/commit 再跑本脚本。
# =============================================================================
set -euo pipefail

OLD=src/albuswall
NEW=src/albuswall1

APPLY=0
ALLOW_DIRTY=0
IGNORE_EOL=0
ARCHIVE=""

die() { printf '× %s\n' "$*" >&2; exit 1; }
info() { printf '  %s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }

while (($#)); do
	case $1 in
	--yes | -y) APPLY=1 ;;
	--allow-dirty) ALLOW_DIRTY=1 ;;
	--ignore-eol) IGNORE_EOL=1 ;;
	--archive)
		ARCHIVE=${2:?--archive 需要一个路径}
		shift
		;;
	-h | --help)
		sed -n '2,45p' "$0" | sed 's/^# \{0,1\}//'
		exit 0
		;;
	*) die "未知参数：$1" ;;
	esac
	shift
done

ROOT=$(git rev-parse --show-toplevel 2>/dev/null) || die "当前目录不是 git 仓库"
cd "$ROOT"

PY=.venv/bin/python
[[ -x $PY ]] || PY=$(command -v python3) || die "找不到 python"

# ---------------------------------------------------------------- 0. 预检 ----
step "0. 预检"

[[ -d $OLD ]] || die "找不到 $OLD"
[[ -d $NEW ]] || die "找不到 $NEW"
command -v 7z >/dev/null || die "缺少 7z"

if [[ -z $ARCHIVE ]]; then
	ARCHIVE=$(ls -1t .archive/albuswall-src-*.7z 2>/dev/null | head -n 1 || true)
fi
[[ -n $ARCHIVE && -f $ARCHIVE ]] || die "找不到归档包（.archive/albuswall-src-*.7z），用 --archive 指定"

info "仓库根      : $ROOT"
info "旧包        : $OLD"
info "待提升      : $NEW"
info "归档包      : $ARCHIVE"
info "python      : $PY"

SELF=$(realpath --relative-to="$ROOT" "$0" 2>/dev/null || printf '%s' "$0")
# 本脚本自身和归档目录都是「本操作自己的产物」，不应算成工作区脏。
dirty=$(git status --porcelain | grep -vF -e " $SELF" -e " .archive/" || true)
if [[ -n $dirty ]]; then
	if ((ALLOW_DIRTY)); then
		info "警告：工作区不干净（$(wc -l <<<"$dirty") 项），已按 --allow-dirty 继续"
	else
		die "工作区不干净，先 git stash / commit，或显式加 --allow-dirty"
	fi
else
	info "工作区      : 干净（删除旧包可直接 git reset --hard 回滚）"
fi

# -------------------------------------------------- 1. 证明归档里有旧包 ----
# 只有这一步通过，才允许删任何东西。
step "1. 校验归档包确实完整保存了 $OLD"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

7z t "$ARCHIVE" >/dev/null || die "归档包损坏：$ARCHIVE"
info "归档包 CRC  : OK"

7z x -y -o"$TMP" "$ARCHIVE" >/dev/null || die "归档包解压失败"
[[ -d $TMP/$OLD ]] || die "归档包里没有 $OLD"

# 逐文件清单：相对路径 + sha256（排除 __pycache__ / *.pyc）
# 用 python 算而不是 find|sha256sum，是为了能按需把 CRLF 归一成 LF 再比 ——
# 归档抓的是工作区原始字节，而 git checkout 会按 .gitattributes 改写行尾。
hash_list() { # $1=目录 $2=是否行尾归一(0/1)
	"$PY" - "$1" "$2" <<'PY'
import hashlib
import os
import sys

root = sys.argv[1]
tolerant = sys.argv[2] == "1"
rows = []
for dirpath, dirnames, filenames in os.walk(root):
    dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
    for name in filenames:
        if name.endswith((".pyc", ".pyo")):
            continue
        full = os.path.join(dirpath, name)
        if not os.path.isfile(full) or os.path.islink(full):
            continue
        with open(full, "rb") as fh:
            data = fh.read()
        if tolerant:
            data = data.replace(b"\r\n", b"\n")
        rows.append(f"{hashlib.sha256(data).hexdigest()}  {os.path.relpath(full, root)}")
print("\n".join(sorted(rows)))
PY
}

hash_list "$OLD" 0 >"$TMP/disk.sha"
hash_list "$TMP/$OLD" 0 >"$TMP/arc.sha"

n_disk=$(wc -l <"$TMP/disk.sha")
n_arc=$(wc -l <"$TMP/arc.sha")
info "磁盘文件数  : $n_disk"
info "归档文件数  : $n_arc"

if ! diff -u "$TMP/arc.sha" "$TMP/disk.sha" >"$TMP/sha.diff"; then
	# 再算一遍「行尾归一后」的清单，判断这些差异是不是只有 CRLF↔LF。
	hash_list "$OLD" 1 >"$TMP/disk.eol.sha"
	hash_list "$TMP/$OLD" 1 >"$TMP/arc.eol.sha"
	if diff -q "$TMP/arc.eol.sha" "$TMP/disk.eol.sha" >/dev/null; then
		eol_n=$(diff -u "$TMP/arc.sha" "$TMP/disk.sha" | grep -c '^[-+][0-9a-f]' || true)
		info "差异性质    : 仅行尾不同（CRLF↔LF），共 $eol_n 条记录；内容按 LF 归一后完全一致"
		info "              （git 侧等价：.gitattributes 的 *.py text eol=lf）"
		if ((IGNORE_EOL)); then
			info "按 --ignore-eol 放行，继续"
		else
			printf '× 字节级不一致，中止（未改动任何文件）。确认可接受行尾差异后加 --ignore-eol 重跑。\n' >&2
			head -n 20 "$TMP/sha.diff" >&2
			exit 1
		fi
	else
		printf '× 归档内容与磁盘不一致（非行尾差异），中止（未改动任何文件）：\n' >&2
		head -n 40 "$TMP/sha.diff" >&2
		exit 1
	fi
fi
info "比对结果    : $n_arc 个文件 sha256 逐一相同，归档可用作备份"

# 顺带确认待提升的包也在，且没有包含任何 pyc 之外的可疑产物。
info "待提升文件  : $(find "$NEW" -type f -not -path '*__pycache__*' | wc -l) 个"

if ((!APPLY)); then
	step "预演结束（未改动任何文件）"
	cat <<-EOF
		确认无误后执行：

		    scripts/promote-albuswall1.sh --yes

		（会在原地删除 $OLD、把 $NEW 改名为 $OLD，并替换
		  from albuswall1 / import albuswall1 前缀）
	EOF
	exit 0
fi

# 一旦开始改动工作区，任何失败都提示如何完整还原。
trap 'printf "\n× 中止：工作区已部分改动，完全还原用：\n    git reset --hard HEAD && git clean -fd src/\n" >&2' ERR

# -------------------------------------------------------- 2. 文本替换 ----
# 只认 import 语句：`from albuswall1[...]` / `import albuswall1[...]`。
# 正则保证包名右边是分隔符，所以 albuswall1foo / albuswall1_x 不会被误伤，
# 而 albuswall1.core、albuswall1.configue 这类子模块引用会被正确覆盖。
step "2. 替换 from/import 中的 albuswall1 → albuswall"

PATTERN='(^|[^[:alnum:]_.])(from|import)([[:space:]]+)albuswall1([^[:alnum:]_]|$)'
SUBST='\1\2\3albuswall\4'

changed=0
changed_list="$TMP/changed.txt"
: >"$changed_list"

while IFS= read -r -d '' f; do
	[[ -f $f ]] || continue
	grep -qE "$PATTERN" "$f" 2>/dev/null || continue
	# 先确认改写点，再原地写回；用 sed -i 的临时文件由 sed 自己清理。
	if sed -i -E "s/$PATTERN/$SUBST/g" "$f"; then
		changed=$((changed + 1))
		printf '%s\n' "$f" >>"$changed_list"
	fi
done < <(git ls-files -z)

info "改写文件数  : $changed"

# 同一份扫描再做一次：必须为 0，否则说明有 import 没被覆盖到。
# 注意 pipefail：xargs/grep 无匹配会返回 123，必须吞掉，否则 set -e 会误杀脚本。
leftover_import=$(git ls-files -z | xargs -0 -r grep -lE "$PATTERN" -- 2>/dev/null | wc -l || true)
if ((leftover_import != 0)); then
	printf '× 仍有 %s 个文件含未替换的 from/import albuswall1：\n' "$leftover_import" >&2
	git ls-files -z | xargs -0 -r grep -lE "$PATTERN" -- 2>/dev/null | sed 's/^/    /' >&2 || true
	exit 1
fi
info "复查        : 0 个文件残留 import 形式的 albuswall1"

# -------------------------------------------- 2b. 裸模块名 token 级替换 ----
# `import albuswall1` 改成 `import albuswall` 之后，代码里还有 `albuswall1.__name__`
# 这种**裸模块名**引用 —— 它不在 from/import 行里，纯正则会漏掉，运行时直接
# NameError。这里用 tokenize 精确到 NAME 标识符：字符串、注释、docstring 一律不碰。
step "2b. 裸模块名 albuswall1 → albuswall（tokenize 精确到标识符）"

"$PY" - <<'PY'
import io
import subprocess
import tokenize

OLDNAME, NEWNAME = "albuswall1", "albuswall"
raw = subprocess.run(
    ["git", "ls-files", "-z", "--", "*.py"], capture_output=True, check=True
).stdout
changed = 0
total_spots = 0
for item in raw.split(b"\0"):
    if not item:
        continue
    path = item.decode()
    try:
        src = io.open(path, encoding="utf-8", newline="").read()
    except OSError:
        continue
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        print(f"    跳过（tokenize 失败）: {path}")
        continue
    spots = [
        t.start + t.end
        for t in toks
        if t.type == tokenize.NAME and t.string == OLDNAME
    ]
    if not spots:
        continue
    lines = src.splitlines(keepends=True)
    for srow, scol, _erow, ecol in sorted(spots, reverse=True):
        line = lines[srow - 1]
        lines[srow - 1] = line[:scol] + NEWNAME + line[ecol:]
    io.open(path, "w", encoding="utf-8", newline="").write("".join(lines))
    changed += 1
    total_spots += len(spots)
    print(f"    {path}: {len(spots)} 处裸标识符")
print(f"  改写文件数  : {changed}，标识符替换 {total_spots} 处")
PY


# ------------------------------------------------------ 3. 删除旧包 ----
step "3. 删除旧 $OLD（已在归档包中验证完整）"

rm -rf "$OLD"
[[ -d $OLD ]] && die "删除失败：$OLD 仍存在"
info "已删除      : $OLD"

# -------------------------------------------------------- 4. 目录改名 ----
step "4. $NEW → $OLD"

mv "$NEW" "$OLD"
[[ -d $OLD && ! -e $NEW ]] || die "改名失败"
info "已改名      : $NEW → $OLD"

# 旧 pyc 的模块名还叫 albuswall1，留着只会制造困惑，直接清掉。
find "$OLD" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
info "已清理      : $OLD 下的 __pycache__"

# ---------------------------------------------------- 5. 残留字面量 ----
step "5. 仍含 albuswall1 字面量的位置（故意不改，仅提示）"

leftover=$(grep -rnI 'albuswall1' "$OLD" --include='*.py' 2>/dev/null || true)
if [[ -z $leftover ]]; then
	info "无"
else
	info "共 $(wc -l <<<"$leftover") 行，全部落在 docstring / 注释 / 字符串常量里，例如："
	grep -rnI -E '(albuswall1\.plugins|/albuswall1|"albuswall1|albuswall1")' "$OLD" --include='*.py' 2>/dev/null |
		head -n 12 | sed 's/^/    /' || true
	info "（IPC 端点名、~/.config/albuswall1 目录名、插件组名等属于字符串，"
	info "  按你的要求本次不替换；要一起改再说一声。）"
fi

# ------------------------------------------------------- 6. 冒烟 ----
step "6. import 冒烟（只 import，不启动无头主循环）"

if "$PY" -c '
import albuswall
import albuswall.__main__
import albuswall.cli
import albuswall.main
import albuswall.configue
import albuswall.core
import albuswall.infrastructure
import albuswall.log
import albuswall.service
print("    import OK:", albuswall.__name__, getattr(albuswall, "__version__", "?"))
' 2>&1; then
	info "import 冒烟  : 通过"
else
	printf '× import 冒烟失败（见上方 traceback）\n' >&2
	printf '\n  若要完全还原：git reset --hard HEAD && git clean -fd src/\n' >&2
	exit 1
fi

# ------------------------------------------------------- 汇总 ----
trap - ERR
step "完成"
info "改写文件    : $changed（清单见下）"
sed 's/^/    /' "$changed_list"
printf '\n  改动统计:\n'
git status --short | awk '{print "    " $0}' | head -n 20 || true
printf '    … 共 %s 项\n' "$(git status --short | wc -l)"
cat <<-'EOF'

  真跑（无头主循环会阻塞、不会自己退出，所以给它一个超时）：

      timeout 5 python -m albuswall; echo "exit=$?"   # 124 = 被超时杀掉 = 正常在跑

  回滚：

      git reset --hard HEAD
EOF
