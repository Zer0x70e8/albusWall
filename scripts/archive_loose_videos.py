#!/usr/bin/env python3
"""把散落的（未归档的）视频归进相册库：按日期建目录，交给导入规则。

背景
====
相册库的约定是 ``<源根>/YYYY-MM-DD/<文件>``，由导入规则
``set_from: {"taken_at": "parent_date"}`` 把目录日期写进 ``taken_at``。
散在外面的视频没这个结构，所以先把它们按日期摆好 —— 与
``reorganize_phone_album.py`` 同一套做法，只是来源更杂（目录 / zip）。

日期从哪来（优先级，逐条往下掉）
--------------------------------
1. **视频自己的时间** —— ffprobe 的 ``creation_time`` / ``creationdate``
   （与导入链路同一套解析：``repositories/utils/exif.py``）；
2. **文件名里的日期** —— 常见几种：
   * ``VID20241105143216`` / ``mv_20241102210502`` / ``lv_0_20250308132436``
     → 8 位 ``YYYYMMDD``；
   * ``Screenrecorder-2025-02-03-18-57-39-212`` / ``HnVideoEditor_2024_08_24_…``
     → ``YYYY-MM-DD`` / ``YYYY_MM_DD``；
   * ``1732424083100`` / ``mmexport1726360208994`` / ``Video_1727921714684``
     → 13 位毫秒时间戳（10 位秒级也收）；
3. **文件的 mtime** —— 最后的兜底，``date_source`` 记 ``mtime``。这类日期只是
   "这个文件什么时候到这儿的"，不是拍摄时间，manifest 里可以据此复查。

做了什么
--------
* 来源可以是**目录**（递归）或 **zip / 7z**（7z 走外部命令，解到临时目录）；
* 只搬**视频**（按 ``common.media.SUFFIX_INDEX`` 判大类型），zip 里的
  pdf / docx / 图片一律跳过；
* 目标 ``<target>/<YYYY-MM-DD>/<原名>``；重名加 `` (2)`` 后缀；
* 先复制、校验大小、再删源（跨文件系统），失败时源文件原地保留；
* 追加一份 TSV manifest：``<target>/_manifest/loose_videos.tsv``
  （``target_rel / date_source / size / source``），便于复查与回滚；
* **幂等**：目标已有同名同大小的文件就跳过。

用法::

    python3 scripts/archive_loose_videos.py \
        --target /media/data/album/library/source_phone \
        /mnt/sdb3/saves/videos /mnt/sdb2/a /data/Videos/z /mnt/sdb2/newv.zip

    ... --apply

搬完之后在 albuswall 里对该源跑一次 ``source refresh <id>``（或 scan），
新文件就会带着 ``taken_at = 目录日期`` 入库。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from albuswall.common.media import MediaKind, format_for_path  # noqa: E402

_ARCHIVE_SUFFIXES = {".zip", ".7z"}

#: 文件名里的日期形态（按可信度排序）。优先级：完整日期 > 8 位紧凑 > 时间戳。
_RE_DASHED = re.compile(r"(20\d{2})[-_.](\d{2})[-_.](\d{2})")
_RE_COMPACT = re.compile(r"(20\d{2})(\d{2})(\d{2})")
_RE_EPOCH = re.compile(r"(?<!\d)(1[0-9]{12}|1[0-9]{9})(?!\d)")


def _valid(year: int, month: int, day: int) -> bool:
    if not 1990 <= year <= 2035:
        return False
    try:
        _dt.date(year, month, day)
    except ValueError:
        return False
    return True


def day_from_name(name: str) -> tuple[str, str] | None:
    """文件名 → ``(YYYY-MM-DD, 依据)``；读不出 → ``None``。"""
    for pattern, kind in ((_RE_DASHED, "filename-dashed"),
                          (_RE_COMPACT, "filename-compact")):
        match = pattern.search(name)
        if match:
            year, month, day = (int(match.group(i)) for i in (1, 2, 3))
            if _valid(year, month, day):
                return f"{year:04d}-{month:02d}-{day:02d}", kind
    match = _RE_EPOCH.search(name)
    if match:
        raw = int(match.group(1))
        stamp = raw / 1000 if raw > 10**11 else raw
        try:
            when = _dt.datetime.fromtimestamp(stamp)
        except (OverflowError, OSError, ValueError):
            return None
        if 1990 <= when.year <= 2035:
            return when.strftime("%Y-%m-%d"), "filename-epoch"
    return None


def _container_day(path: Path) -> str | None:
    """视频容器里的拍摄日（ffprobe）；拿不到 → ``None``。"""
    from albuswall.repositories.utils.exif import extract_video_metadata

    try:
        meta = extract_video_metadata(path) or {}
    except Exception:  # noqa: BLE001 - 单个坏文件不拖垮整批
        return None
    taken = meta.get("taken_at")
    return str(taken)[:10] if taken else None


def _mtime_day(path: Path) -> str | None:
    try:
        return _dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    except OSError:
        return None


def _day_for(path: Path) -> tuple[str | None, str]:
    day = _container_day(path)
    if day:
        return day, "container"
    found = day_from_name(path.name)
    if found:
        return found
    day = _mtime_day(path)
    return (day, "mtime") if day else (None, "none")


def _is_video(path: Path) -> bool:
    fmt = format_for_path(path)
    return fmt is not None and fmt.kind is MediaKind.VIDEO


def _collect(sources: list[Path], tmp_root: Path) -> tuple[list[tuple[Path, str]], list[Path]]:
    """(待搬文件 + 来源标签, 需要事后清理的临时目录)。"""
    found: list[tuple[Path, str]] = []
    temps: list[Path] = []
    for source in sources:
        if source.is_dir():
            for path in sorted(source.rglob("*")):
                if path.is_file() and _is_video(path):
                    found.append((path, str(source)))
        elif source.suffix.lower() == ".zip":
            out = tmp_root / Path(source).stem
            out.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(source) as archive:
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    if not _is_video(Path(info.filename)):
                        continue
                    archive.extract(info, out)
                    dest = out / info.filename
                    # zip 里的条目自带时间戳；extract() 会把它写成"现在"，
                    # 这里按条目的 date_time 还原，mtime 兜底才有意义。
                    try:
                        import time
                        stamp = time.mktime((*info.date_time, 0, 0, -1))
                        os.utime(dest, (stamp, stamp))
                    except (OSError, ValueError, OverflowError):
                        pass
                    found.append((dest, str(source)))
            temps.append(out)
        elif source.suffix.lower() == ".7z":
            out = tmp_root / Path(source).stem
            out.mkdir(parents=True, exist_ok=True)
            subprocess.run(["7z", "x", "-y", f"-o{out}", str(source)],
                           check=True, stdout=subprocess.DEVNULL)
            for path in out.rglob("*"):
                if path.is_file() and _is_video(path):
                    found.append((path, str(source)))
            temps.append(out)
    return found, temps


def _unique_target(directory: Path, name: str) -> Path:
    target = directory / name
    if not target.exists():
        return target
    stem, suffix = Path(name).stem, Path(name).suffix
    index = 2
    while (directory / f"{stem} ({index}){suffix}").exists():
        index += 1
    return directory / f"{stem} ({index}){suffix}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="archive loose videos into the album tree by date")
    parser.add_argument("sources", nargs="+", type=Path,
                        help="目录（递归）或 zip / 7z 压缩包")
    parser.add_argument("--target", type=Path, required=True,
                        help="目标源根（如 .../library/source_phone）")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--manifest", type=Path, default=None)
    args = parser.parse_args()

    manifest = args.manifest or (args.target / "_manifest" / "loose_videos.tsv")
    tmp_root = Path(tempfile.mkdtemp(prefix="loose-videos-"))
    try:
        found, _temps = _collect(args.sources, tmp_root)
        print(f"videos found: {len(found)}")
        if not found:
            return 0

        def plan(item):
            path, source = item
            day, why = _day_for(path)
            return path, source, day, why

        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            planned = list(pool.map(plan, found))

        by_source = Counter(why for _p, _s, _d, why in planned)
        no_date = [(p, s) for p, s, d, _w in planned if not d]
        months = Counter(d[:7] for _p, _s, d, _w in planned if d)
        print(f"date source: {dict(by_source)}")
        print(f"date range: {min(months)} … {max(months)}  ({len(months)} month(s))")
        for p, s, d, why in planned[:10]:
            print(f"  {p.name[:56]:56s} -> {d}  [{why}]")
        if no_date:
            print(f"no date ({len(no_date)}): {[p.name for p, _s in no_date[:5]]}")

        if not args.apply:
            print("\ndry-run: nothing moved (add --apply)")
            return 0

        moved = skipped = failed = 0
        rows: list[str] = []
        for path, source, day, why in planned:
            if not day:
                continue
            directory = args.target / day
            existing = directory / path.name
            if existing.exists() and existing.stat().st_size == path.stat().st_size:
                skipped += 1
                continue
            target = _unique_target(directory, path.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(path, target)
                if target.stat().st_size != path.stat().st_size:
                    raise OSError("size mismatch after copy")
                path.unlink()
            except OSError as exc:
                failed += 1
                print(f"  FAILED {path}: {exc}", flush=True)
                continue
            moved += 1
            rows.append(f"{target.relative_to(args.target).as_posix()}\t{why}\t"
                        f"{target.stat().st_size}\t{source}\n")

        manifest.parent.mkdir(parents=True, exist_ok=True)
        new_file = not manifest.exists()
        with manifest.open("a", encoding="utf-8") as handle:
            if new_file:
                handle.write("target_rel\tdate_source\tsize\tsource\n")
            handle.writelines(rows)
        print(f"\nmoved: {moved}   skipped(already there): {skipped}   "
              f"failed: {failed}")
        print(f"manifest: {manifest}")
        return 1 if failed else 0
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
