#!/usr/bin/env python3
# build_i18n: 从源码重生成 resources/i18n/ 的 .ts（提取）+ .qm（编译）。
"""把翻译资源**生成**出来，而不是靠手改。

``resources/i18n/`` 里两种文件的分工：

* ``albuswall_<code>.ts`` —— ``lupdate`` 从源码提取出的**可编辑源**（保留已有译文；
  ``-no-obsolete`` 顺手丢掉已删模块的旧条目）；
* ``albuswall_<code>.qm`` —— ``lrelease`` 编译出的**运行期文件**（``QTranslator``
  只读它）。

所以"源码里改了文案 / 加了控件"之后要跑一次本脚本，否则 ``.qm`` 与代码脱节：
界面会静默退回源文（找不到条目）。用法：

.. code-block:: bash

    python scripts/build_i18n.py                # 重提取 + 重编译全部语言
    python scripts/build_i18n.py --no-extract   # 只重编译（.ts 刚手改过）
    python scripts/build_i18n.py --check        # CI：资源与源码/语言表是否一致
    python scripts/build_i18n.py --new ko_KR    # 新建一门语言（.ts 骨架 + 编译）

新建语言还需要在 ``albuswall/ui/languages.py`` 的 ``LANGUAGES`` 里加一行（候选值
与展示名），并在 ``resources/i18n/keys.ini`` 里加一段 ``[<code>]``（动态文案的
**纯 key** 补充译文，见 ``albuswall/ui/i18n_keys.py``）。

``lupdate`` 只提取**字面量** ``tr("...")``：``tr(SOME_TABLE[key])`` 这类动态文案
不会被提取，它们走 ``keys.ini`` 那条通道 —— 那门语言没有某个 key 时界面就显示
源文，不会炸。
"""

from __future__ import annotations

import argparse
import configparser
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC = REPO_ROOT / "src"
I18N_DIR = SRC / "albuswall" / "resources" / "i18n"

#: 提取范围：出现 ``self.tr(`` 的源文件（与 i18n/README.md 的约定一致）。
TR_PATTERN = re.compile(r"self\.tr\(")

#: 源码语言：它的 ``.ts`` 是**模板**，译文留空（``lrelease`` 忽略未译条目，
#: 运行期 ``tr()`` 直接显示源文）。
SOURCE_LANGUAGE = "en_US"


def find_tool(name: str) -> str:
    """``pyside6-lupdate`` / ``pyside6-lrelease`` 的路径（先看当前解释器的 bin）。"""
    local = Path(sys.executable).parent / name
    if local.is_file():
        return str(local)
    found = shutil.which(name)
    if found is None:
        raise SystemExit(
            f"找不到 {name}：装 PySide6 时它和 pyside6-linguist 一起进来，"
            "确认当前解释器与打包用的是同一个环境")
    return found


def translations() -> list[Path]:
    """``resources/i18n/`` 里已有的 ``.ts``（按语言代码排序）。"""
    return sorted(I18N_DIR.glob("albuswall_*.ts"))


def source_files() -> list[str]:
    """``lupdate`` 的输入：出现 ``self.tr(`` 的源文件，仓库相对路径。"""
    return sorted(
        str(path.relative_to(REPO_ROOT))
        for path in SRC.rglob("*.py")
        if TR_PATTERN.search(path.read_text(encoding="utf-8", errors="ignore"))
    )


def extract(files: list[str], target: Path, *, language: str | None = None) -> None:
    """``lupdate``：把源码里的字面量源文并进 ``target``（保留已有译文）。"""
    command = [find_tool("pyside6-lupdate"), *files, "-ts", str(target),
               "-no-obsolete"]
    if language is not None:
        command[-1:-1] = ["-target-language", language]
    print(f"  lupdate {target.name}")
    subprocess.run(command, cwd=REPO_ROOT, check=True,
                   stdout=subprocess.DEVNULL)


def compile_(target: Path) -> None:
    """``lrelease``：``.ts`` → ``.qm``（运行期读的就是它）。"""
    qm = target.with_suffix(".qm")
    print(f"  lrelease {qm.name}")
    result = subprocess.run(
        [find_tool("pyside6-lrelease"), str(target), "-qm", str(qm)],
        cwd=REPO_ROOT, check=True, capture_output=True, text=True)
    for line in result.stdout.splitlines():
        if "translation(s)" in line or "Ignored" in line:
            print(f"    {line.strip()}")


def report(target: Path) -> None:
    """数一下还剩多少未译条目（源码语言永远"未译"= 正常）。"""
    text = target.read_text(encoding="utf-8")
    total = text.count("<message>")
    unfinished = text.count('type="unfinished"')
    note = "（源码语言：未译即源文）" if target.stem.endswith(SOURCE_LANGUAGE) \
        else ""
    print(f"  {target.name}: {total - unfinished}/{total} 条已译{note}")
    if unfinished and not note:
        print("    ⚠ 还有未译条目：补完再编译，否则界面对这些字符串显示源文")


def _sources_of(ts: Path) -> list[str]:
    """一个 ``.ts`` 里的源文集合（排序后），用于"是否与源码脱节"的比较。"""
    text = ts.read_text(encoding="utf-8")
    return sorted(re.findall(r"<source>(.*?)</source>", text, re.S))


def _key_sections() -> dict[str, set[str]]:
    """``keys.ini`` 的 ``{语言代码: 键集合}``（只用标准库，不 import 包）。"""
    parser = configparser.ConfigParser(
        interpolation=None, delimiters=("=",), comment_prefixes=("#", ";"))
    parser.optionxform = str
    path = I18N_DIR / "keys.ini"
    if not path.is_file():
        return {}
    parser.read(path, encoding="utf-8")
    return {section.strip(): set(parser[section]) for section in parser.sections()}


def check(files: list[str]) -> int:
    """CI 检查：语言表 / 资源 / 源码三者是否还对得上。返回进程退出码。"""
    problems: list[str] = []
    codes = _language_codes()

    registered = set(codes)
    for target in translations():
        code = target.stem.removeprefix("albuswall_")
        if code not in registered:
            problems.append(
                f"{target.name}: 不在 albuswall/ui/languages.py 的 LANGUAGES 里")

    for code in codes:
        ts = I18N_DIR / f"albuswall_{code}.ts"
        qm = I18N_DIR / f"albuswall_{code}.qm"
        if not ts.is_file():
            problems.append(f"{code}: 没有 .ts（跑本脚本生成）")
            continue
        if not qm.is_file():
            problems.append(f"{code}: 没有 .qm（跑本脚本编译）")
        text = ts.read_text(encoding="utf-8")
        unfinished = text.count('type="unfinished"')
        if code != SOURCE_LANGUAGE and unfinished:
            problems.append(f"{code}: {unfinished} 条未译（补完再编译）")

        # 与源码脱节？把 lupdate 跑进临时副本，比较源文集合。
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / ts.name
            shutil.copy(ts, probe)
            subprocess.run(
                [find_tool("pyside6-lupdate"), *files,
                 "-ts", str(probe), "-no-obsolete"],
                           check=True, stdout=subprocess.DEVNULL)
            if _sources_of(probe) != _sources_of(ts):
                added = set(_sources_of(probe)) - set(_sources_of(ts))
                removed = set(_sources_of(ts)) - set(_sources_of(probe))
                problems.append(
                    f"{code}: .ts 与源码脱节（新增 {len(added)} / 删除 "
                    f"{len(removed)} 条，跑本脚本重生成）")

    sections = _key_sections()
    base = sections.get(SOURCE_LANGUAGE, set())
    for code in codes:
        keys = sections.get(code)
        if keys is None:
            problems.append(f"keys.ini: 少了 [{code}] 段")
        elif keys != base:
            problems.append(
                f"keys.ini: [{code}] 与 [{SOURCE_LANGUAGE}] 的键不一致"
                f"（多 {sorted(keys - base)} / 少 {sorted(base - keys)}）")

    for problem in problems:
        print(f"✗ {problem}")
    if problems:
        return 1
    print(f"✓ {len(codes)} 种语言：.ts 与源码一致、无未译、keys.ini 键齐全")
    return 0


def _language_codes() -> tuple[str, ...]:
    """``albuswall.ui.languages.LANGUAGE_CODES``（不 import 整套 UI 也能读）。"""
    sys.path.insert(0, str(SRC))
    try:
        from albuswall.ui.languages import LANGUAGE_CODES  # noqa: PLC0415

        return LANGUAGE_CODES
    finally:
        sys.path.remove(str(SRC))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--new", metavar="CODE",
                        help="新建一门语言的 .ts 骨架（例如 ko_KR）")
    parser.add_argument("--no-extract", action="store_true",
                        help="跳过 lupdate，只重编译（.ts 刚手改过时用）")
    parser.add_argument("--check", action="store_true",
                        help="只检查（CI）：不改任何文件，不一致就退出码 1")
    args = parser.parse_args(argv)

    I18N_DIR.mkdir(parents=True, exist_ok=True)
    files = source_files()

    if args.check:
        return check(files)

    print(f"提取范围：{len(files)} 个源文件")

    if args.new:
        code = args.new.strip()
        target = I18N_DIR / f"albuswall_{code}.ts"
        if target.exists():
            raise SystemExit(f"{target} 已存在：直接改它，再跑 --no-extract")
        extract(files, target, language=code)
        compile_(target)
        report(target)
        print(f"\n新语言 {code}：.ts 里 0 条译文（界面暂时显示源文）。"
              "用 pyside6-linguist 补译文，或让 AI 按源文翻译整份 .ts；"
              "补完再跑 `python scripts/build_i18n.py --no-extract`。")
        print(f"别忘了两处登记：albuswall/ui/languages.py 的 LANGUAGES 与 "
              f"resources/i18n/keys.ini 的 [{code}] 段。")
        return 0

    targets = translations()
    if not targets:
        raise SystemExit(f"{I18N_DIR} 里没有 albuswall_*.ts")

    if not args.no_extract:
        for target in targets:
            extract(files, target)
    for target in targets:
        compile_(target)
        report(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

