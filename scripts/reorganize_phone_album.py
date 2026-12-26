#!/usr/bin/env python3
"""把手机相册导出（``YYYY-MM/`` 月级目录）重排成 ``YYYY-MM-DD/`` 日级目录。

为什么需要它
============
手机相册是导出工具按**月**分的（``2026-11/1188.jpg``），而导入规则的
``set_from: {"taken_at": "parent_date"}`` 只认**日**级目录
（``service/rule_match.day_taken_at``）—— 月级目录取不到日期，规则就什么都不
写，那批文件的 ``taken_at`` 只能靠 Exif，而没有 Exif 的（截图 / 下载 / 转存）
会留 NULL，默认排序（``taken_at IS NULL`` 打头）就退化。

所以先把目录重排成日级，再让规则照常生效。**日期怎么算**是这里唯一要拿主意
的地方，见下。

日期从哪来（优先级，逐条往下掉）
--------------------------------
1. **文件自己的时间** —— 图片走 Exif（含子 IFD 的 ``DateTimeOriginal``）、视频走
   ffprobe，与导入链路同一套解析（``repositories/utils/exif.py``）。有就用它：
   实测两份相册 10,082 个文件里 8,761 个有（87%）。
2. **月份目录** —— 导出工具已经把文件按月分好了，没有 Exif 的那批只能退到它，
   归到该月 **1 日**（``2026-11/…`` → ``2026-11-01/…``），manifest 里记
   ``date_source=month-dir``，将来要挑出来重判就靠这一列。
3. 两个都没有 → **跳过并记 ``no-date``**，不猜。

为什么不用 ``mtime``：这两份相册是导出的，**所有文件 mtime 都是导出当天**
（``2026-12-2x``），拿它归日等于把 5,000 个文件全塞进一个目录。文件名里也没有
日期（``IMG_0021.JPG`` / ``1188.jpg`` / 随机哈希），所以没有第 4 档。导出附带的
``f02a4737….db`` 是加密二进制（不是 SQLite），里面取不出东西。

做了什么
--------
* 只搬**图片 / 视频**（按 ``common.media.SUFFIX_INDEX`` 判大类型，与导入的
  文件类型口径同源）；``.db`` / ``.db-journal`` 这些原地不动；
* 目标 ``<target>/<YYYY-MM-DD>/<原名>``；**重名**加 `` (2)`` / `` (3)`` 后缀
  （不覆盖任何已有文件）；
* 搬动是**先复制、校验大小一致、再删源**（跨文件系统，目标是 NTFS）——
  复制失败 / 大小对不上时源文件原地保留，并计入 ``failed``；
* 记一份 TSV manifest（默认 ``<target>/_manifest/phone_album.tsv``），一行一个
  文件：日期、日期来源、目标相对路径、大小、来源相册、原始相对路径；
* **幂等**：目标是"里面已经有同名同大小的文件"时不重复搬（跳过），源文件也没了
  就没得搬 —— 中断后重跑不会产生副本。

用法::

    # 先看统计（不动文件）
    python3 scripts/reorganize_phone_album.py \\
        --target /media/data/album/library/source_phone \\
        "/data/Pictures/my_phone_photos/iPhone 12 Pro的相册/最近项目" \\
        "/data/Pictures/phone26-12-5/iPhone 16 Pro的相册/最近项目"

    # 真搬
    ... --apply

搬完之后：在 albuswall 里建一个指向 ``<target>`` 的导入源，给它同一个
``date-from-folder`` 规则，然后扫一遍即可。
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from albuswall.common.media import MediaKind, format_for_path  # noqa: E402

#: 导出工具的月级目录名（``2026-11`` / ``2024_7`` 这种）。
_MONTH_DIR = re.compile(r"^(\d{4})[-_.](\d{1,2})$")

#: manifest 的列与 ``/media/data/album/library/_manifest/files.tsv`` 对齐（多一列
#: ``source_album``，因为这次有两份来源）。
_MANIFEST_HEADER = (
    "date\tdate_source\ttarget_rel\tsize\tsource_album\toriginal_rel\n")


def _month_day(directory: str) -> tuple[str, str] | None:
    """``2026-11`` → ``("2026-11-01", "month-dir")``；不是月级目录 → ``None``。"""
    match = _MONTH_DIR.match(directory.strip())
    if not match:
        return None
    year, month = int(match.group(1)), int(match.group(2))
    if not 1990 <= year <= 2035 or not 1 <= month <= 12:
        return None
    return f"{year:04d}-{month:02d}-01", "month-dir"


def _file_day(path: Path) -> str | None:
    """文件自己的拍摄日（Exif / ffprobe）；读不到 → ``None``。

    与导入链路同一个入口，所以这里的判断不会和导入后的 ``taken_at`` 打架。
    """
    from albuswall.repositories.utils.exif import (
        extract_image_metadata,
        extract_video_metadata,
    )

    fmt = format_for_path(path)
    try:
        if fmt is not None and fmt.kind is MediaKind.VIDEO:
            meta = extract_video_metadata(path)
        else:
            meta = extract_image_metadata(path)
    except Exception:  # noqa: BLE001 - 单个坏文件不该中断整批
        return None
    taken = (meta or {}).get("taken_at")
    return str(taken)[:10] if taken else None


def _plan(root: Path) -> list[tuple[Path, str, str]]:
    """相册里待搬的文件 → ``[(path, date, date_source)]``（跳过非媒体 / 已知日级）。"""
    planned: list[tuple[Path, str, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.parent.name.startswith("20") and len(path.parent.name) == 10:
            continue                     # 已经在 YYYY-MM-DD 里了：不重复处理
        fmt = format_for_path(path)
        if fmt is None or fmt.kind not in (MediaKind.IMAGE, MediaKind.VIDEO):
            continue                     # .db / .db-journal / 其它非媒体
        day = _file_day(path)
        source = "exif"
        if day is None:
            fallback = _month_day(path.parent.name)
            if fallback is None:
                planned.append((path, "", "no-date"))
                continue
            day, source = fallback
        planned.append((path, day, source))
    return planned


def _unique_target(directory: Path, name: str) -> Path:
    """``directory/name`` 已被占用时依次试 ``name (2)``、``name (3)`` …（不覆盖）。"""
    target = directory / name
    if not target.exists():
        return target
    stem, suffix = Path(name).stem, Path(name).suffix
    index = 2
    while True:
        candidate = directory / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _move(source: Path, target: Path) -> None:
    """复制 → 校验大小 → 删源。跨文件系统（/data → NTFS）时不能直接 rename。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    if target.stat().st_size != source.stat().st_size:
        raise OSError(f"size mismatch after copy: {target}")
    source.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="reorganize phone album exports into day folders")
    parser.add_argument("albums", nargs="+", type=Path,
                        help="相册导出目录（含 YYYY-MM 月级子目录的那一层）")
    parser.add_argument("--target", type=Path, required=True,
                        help="重排后的目标目录（源根）")
    parser.add_argument("--apply", action="store_true", help="真的搬（默认只看）")
    parser.add_argument("--workers", type=int, default=8, help="并行度")
    parser.add_argument("--manifest", type=Path, default=None,
                        help="TSV 记录（默认 <target>/_manifest/phone_album.tsv）")
    parser.add_argument("--sample", type=int, default=12, help="打印几个例子")
    args = parser.parse_args()

    manifest = args.manifest or (args.target / "_manifest" / "phone_album.tsv")
    roots = [album for album in args.albums if album.is_dir()]
    if not roots:
        print("no album directory given", file=sys.stderr)
        return 2

    plan: list[tuple[Path, Path, str, str]] = []      # (src, album_root, day, src_kind)
    kinds: Counter[str] = Counter()
    for root in roots:
        print(f"scanning {root}")
        for path, day, source in _plan(root):
            kinds[source] += 1
            if source == "no-date":
                print(f"  SKIP (no date): {path}")
                continue
            plan.append((path, root, day, source))

    print(f"\nfiles to move: {len(plan)}   by date source:")
    for source, count in sorted(kinds.items()):
        print(f"  {source:10s} {count:8d}")

    months = Counter(day[:7] for _p, _r, day, _s in plan)
    print(f"date range: {min(months)} … {max(months)}   ({len(months)} month(s))")
    print("per month:", ", ".join(f"{m}:{n}" for m, n in sorted(months.items())))

    for path, root, day, source in plan[: args.sample]:
        print(f"  {path.relative_to(root)}  ->  {day}/{path.name}   [{source}]")
    if len(plan) > args.sample:
        print(f"  … and {len(plan) - args.sample} more")

    if not args.apply:
        print("\ndry-run: nothing moved (add --apply)")
        return 0

    moved = skipped = 0
    failed: list[tuple[Path, str]] = []
    rows: list[str] = []

    def work(item):
        path, root, day, source = item
        directory = args.target / day
        target = _unique_target(directory, path.name)
        # 目标已有一份同名同大小的文件 = 之前搬过（中断后重跑），不重复搬。
        existing = directory / path.name
        if existing.exists() and existing.stat().st_size == path.stat().st_size:
            return item, existing, "skipped"
        try:
            _move(path, target)
        except OSError as exc:
            return item, target, f"failed: {exc}"
        return item, target, "moved"

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        results = list(pool.map(work, plan))

    for (path, root, day, source), target, outcome in results:
        if outcome == "moved":
            moved += 1
            rows.append("\t".join((
                day, source,
                str(target.relative_to(args.target)).replace("\\", "/"),
                str(target.stat().st_size),
                root.parent.name,
                str(path.relative_to(root)).replace("\\", "/"),
            )) + "\n")
        elif outcome == "skipped":
            skipped += 1
        else:
            failed.append((path, outcome))

    manifest.parent.mkdir(parents=True, exist_ok=True)
    new_file = not manifest.exists()
    with manifest.open("a", encoding="utf-8") as handle:
        if new_file:
            handle.write(_MANIFEST_HEADER)
        handle.writelines(rows)

    print(f"\nmoved: {moved}   skipped(already there): {skipped}   "
          f"failed: {len(failed)}")
    for path, reason in failed[:10]:
        print(f"  FAILED {path}: {reason}")
    print(f"manifest: {manifest}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
