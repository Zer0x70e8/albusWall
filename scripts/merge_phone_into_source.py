#!/usr/bin/env python3
"""把「相册库 phone」源并进「相册库 source」源：一棵树、一个 ``ingest_source``。

为什么合
========
两个源的**结构完全一样**（都是单层 ``YYYY-MM-DD/<文件>``、同一份后缀白名单、
同一条 ``date-from-folder`` 规则 ``taken_at = 父目录日期``），差别只在内容来源。
合起来省掉一层"这个文件属于哪个源"的切换，也让**跨源的重复**第一次进得了
去重服务（它按 ``source_id`` 分组找重复）。

判定三档（与 ``clean_duplicate_album_leftovers.py`` 同一套口径）
---------------------------------------------------------------
同名文件落在同一个日期目录里时，先判断"它是不是同一张图"：

1. **字节相同**（sha256）→ 同一份文件，真重复；
2. **像素相同**（尺寸一致 + 32x32 灰度平均差 <= 3）→ 同一张图被重新压过
   （PNG 原图 vs 微信转存的 JPEG），也算重复；
3. 其它 → **不同的图**，只是文件名撞了（两个设备的相机计数各自从 1 数）。

第 3 档是绝大多数（实测 67 对全是这一档，MAD 34.9~213.9）。默认**两份都留**，
把 phone 那一份改名成 ``名字 (2).后缀``（对齐 ``reorganize_phone_album.py`` 与
``common/constants/dedupe.py`` 的「（数字）尾缀 = 副本」口径）；真重复的那两档
默认也**只改不改删**，交给 ``albuswall dedupe.run`` 重新算（合并后它们终于同源，
去重服务按需打 ``__system__/duplicate`` / ``__system__/keep``），要立刻移走就加
``--quarantine-duplicates``（移到 ``<库>/_merge_duplicates/``，可回滚）。

做什么
------
* 磁盘：``phone/*`` 逐个 ``rename`` 进 ``source/*``（同文件系统，瞬时、可逆）；
  目标日期目录不存在的整目录搬；同名不同图的改成 `` (2)``；``_manifest/`` 挪到
  ``<库>/_manifest/``（不是媒体，别混进树里）；空目录删掉；
* 主库：改名的那几条 ``assets.file_path`` / ``original_name`` 跟着改，
  然后**整个源** ``source_id`` 改成目标源，最后删掉 ``ingest_source`` 那一行；
* 缓存库：``asset_candidate_cache`` 的 ``source_id`` / ``path`` 同步（那张表的
  ``(source_id, path)`` 唯一索引不能撞，所以先改名再改源）；
* 全程写一份 manifest（``<库>/_manifest/merge_<ts>.json``）：每个文件的
  动作、旧路径、新路径、判定依据 —— 回滚就照它反着搬。

默认 **只打印计划、不动任何东西**；``--apply`` 才真做。真做之前先备份主库，
并在应用还在跑（``/api/health`` 有应答）时拒绝执行（先停实例再合，否则边扫边搬）。

用法::

    # 看计划（不动）
    python3 scripts/merge_phone_into_source.py

    # 真合
    python3 scripts/merge_phone_into_source.py --apply

    # 顺手把判断为"重复"的那些挪进隔离目录
    python3 scripts/merge_phone_into_source.py --apply --quarantine-duplicates

合完之后：``albuswall dedupe.run`` 重算一轮（分组 / 打标签），再在 Web 里看一眼
源列表（应该只剩 ``__manual__`` 与 ``相册库 source`` 两行）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from PIL import Image, ImageChops, ImageStat

#: 与去重常量同口径的「副本尾缀」（``common/constants/dedupe.py``）。
COPY_SUFFIX = " ({n})"
#: 像素判重阈值（32x32 灰度平均差）—— 与 ``clean_duplicate_album_leftovers.py`` 一致。
MAD_MAX = 3.0
IMAGE_EXT = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".gif", ".webp", ".bmp",
             ".tif", ".tiff", ".avif", ".apng", ".ico"}

DB = Path(os.path.expanduser(
    "~/.local/share/Zer0x70e8/AlbusWall/db.db"))
CACHE_DB = Path(os.path.expanduser(
    "~/.cache/Zer0x70e8/AlbusWall/cache.db"))
LIBRARY = Path("/media/data/album/library")
HEALTH = "http://127.0.0.1:8730/api/health"


# ===========================================================================
# 数据模型
# ===========================================================================
@dataclass
class Plan:
    """一份合并计划：磁盘动作 + 库动作，全部先算清楚再动手。"""

    #: 整目录搬：(旧相对目录, 新相对目录)
    move_dirs: list[tuple[str, str, str]] = field(default_factory=list)
    #: 单文件搬：(旧相对路径, 新相对路径, 判定)
    move_files: list[tuple[str, str, str]] = field(default_factory=list)
    #: 判为重复（字节 / 像素）需要隔离的：(旧相对路径, 隔离后的相对路径, 判定)
    quarantine: list[tuple[str, str, str]] = field(default_factory=list)
    #: 备注（没库行、非媒体、跳过等）
    notes: list[str] = field(default_factory=list)


# ===========================================================================
# 工具
# ===========================================================================
def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def mad32(a: Path, b: Path) -> Optional[float]:
    """32x32 灰度平均差；不是图片 / 打不开就返回 ``None``。"""
    try:
        with Image.open(a) as x, Image.open(b) as y:
            if x.size != y.size:
                return None
            u = x.convert("L").resize((32, 32))
            v = y.convert("L").resize((32, 32))
            return ImageStat.Stat(ImageChops.difference(u, v)).mean[0]
    except Exception:
        return None


def classify(a: Path, b: Path) -> tuple[str, str]:
    """同名两份文件的关系：``("identical", …)`` / ``("repacked", …)`` / ``("distinct", …)``。"""
    sa, sb = a.stat().st_size, b.stat().st_size
    if sa == sb and sha256(a) == sha256(b):
        return "identical", f"字节相同 ({sa} B)"
    if a.suffix.lower() in IMAGE_EXT and b.suffix.lower() in IMAGE_EXT:
        diff = mad32(a, b)
        if diff is not None and diff <= MAD_MAX:
            return "repacked", f"像素相同 (MAD32={diff:.1f}, {sa} B / {sb} B)"
        if diff is not None:
            return "distinct", f"不同图 (MAD32={diff:.1f})"
    return "distinct", f"不同内容 ({sa} B / {sb} B)"


def free_name(directory: Path, name: str, taken: set[str]) -> str:
    """在 ``directory`` 里给 ``name`` 找一个没被占用的 ``名字 (n).后缀``。"""
    stem, suffix = os.path.splitext(name)
    n = 2
    while True:
        candidate = f"{stem}{COPY_SUFFIX.format(n=n)}{suffix}"
        if candidate not in taken and not (directory / candidate).exists():
            return candidate
        n += 1


def app_is_up() -> bool:
    try:
        with urllib.request.urlopen(HEALTH, timeout=2):
            return True
    except Exception:
        return False


# ===========================================================================
# 计划
# ===========================================================================
def build_plan(from_root: Path, into_root: Path) -> Plan:
    """扫描 ``from_root``，算出每个文件该搬去哪、怎么搬。"""
    plan = Plan()
    for entry in sorted(from_root.iterdir()):
        if entry.name.startswith("."):
            continue
        if not entry.is_dir():
            plan.notes.append(f"跳过非目录项：{entry.name}")
            continue
        if entry.name.startswith("_"):
            # ``_manifest`` 这类盘点目录不是媒体，由 main() 单独挪出树外
            plan.notes.append(f"跳过盘点目录：{entry.name}")
            continue
        target_dir = into_root / entry.name
        if not target_dir.exists():
            # 目标日期目录不存在 → 整目录搬（瞬时）
            plan.move_dirs.append((entry.name, entry.name, "目录搬入"))
            continue
        taken = {f.name for f in target_dir.iterdir()}
        for src in sorted(entry.iterdir()):
            if not src.is_file():
                continue
            dest = target_dir / src.name
            if not dest.exists():
                plan.move_files.append(
                    (f"{entry.name}/{src.name}", f"{entry.name}/{src.name}", "搬入"))
                taken.add(src.name)
                continue
            verdict, why = classify(dest, src)
            if verdict in ("identical", "repacked"):
                plan.quarantine.append(
                    (f"{entry.name}/{src.name}",
                     f"{entry.name}/{src.name}", f"{verdict} {why}"))
                plan.notes.append(
                    f"重复：phone/{entry.name}/{src.name} ∵ {why}")
            else:
                new_name = free_name(target_dir, src.name, taken)
                taken.add(new_name)
                plan.move_files.append(
                    (f"{entry.name}/{src.name}",
                     f"{entry.name}/{new_name}", f"改名 {why}"))
    return plan


def report(plan: Plan, from_root: Path, into_root: Path) -> None:
    print(f"源：{from_root}")
    print(f"并进：{into_root}")
    print(f"  整目录搬入        : {len(plan.move_dirs)}")
    print(f"  单文件搬入（含改名）: {len(plan.move_files)}")
    renamed = [m for m in plan.move_files if m[0] != m[1]]
    print(f"    其中改名        : {len(renamed)}")
    print(f"  判为重复          : {len(plan.quarantine)}")
    if plan.move_dirs:
        print("\n整目录搬入：")
        for old, new, _ in plan.move_dirs:
            print(f"  {old} → {new}")
    if renamed:
        print(f"\n同名不同图（改名，两份都留）—— 共 {len(renamed)} 条：")
        for old, new, why in renamed:
            print(f"  {old}\n    → {new}   [{why}]")
    if plan.quarantine:
        print(f"\n判为重复 —— 共 {len(plan.quarantine)} 条：")
        for old, _, why in plan.quarantine:
            print(f"  phone/{old}   [{why}]")
    if plan.notes:
        print(f"\n备注（{len(plan.notes)} 条，节选前 10）：")
        for note in plan.notes[:10]:
            print("  ", note)


# ===========================================================================
# 执行
# ===========================================================================
def apply_plan(
        plan: Plan,
        from_root: Path,
        into_root: Path,
        from_id: int,
        into_id: int,
        manifest_path: Path,
        quarantine_root: Optional[Path],
) -> None:
    """真动：先写 manifest（回滚依据），再搬文件，最后改库。"""
    # --- 回滚依据（搬之前就把 old → new 全列出来） ------------------------
    recorded: list[dict[str, str]] = []
    for old, new, why in plan.move_files:
        recorded.append({"from": old, "to": new, "why": why})
    for old, new, _ in plan.move_dirs:
        dir_from = from_root / old
        for item in sorted(dir_from.rglob("*")):
            if item.is_file():
                recorded.append({
                    "from": fps(item.relative_to(from_root)),
                    "to": fps(Path(new) / item.relative_to(dir_from)),
                    "why": "目录搬入",
                })
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(
        {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "from_id": from_id,
         "into_id": into_id, "from_root": str(from_root),
         "into_root": str(into_root), "files": recorded,
         "quarantined": [{"from": o, "to": n, "why": w}
                         for o, n, w in plan.quarantine]},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"manifest → {manifest_path}（{len(recorded)} 个文件）")

    # --- 备份主库 -------------------------------------------------------
    backup = DB.with_name(f"{DB.name}.pre-merge-{time.strftime('%Y%m%d-%H%M%S')}")
    print(f"备份主库 → {backup}")
    shutil.copy2(DB, backup)

    # --- 磁盘 -----------------------------------------------------------
    for old, new, _ in plan.move_dirs:
        os.rename(from_root / old, into_root / new)
    for old, new, _ in plan.move_files:
        src, dest = from_root / old, into_root / new
        if dest.exists():
            raise SystemExit(f"目标已存在，拒绝覆盖：{dest}")
        os.rename(src, dest)
    if quarantine_root is not None:
        for old, new, _ in plan.quarantine:
            dest = quarantine_root / new
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.rename(from_root / old, dest)
    print(f"磁盘：整目录 {len(plan.move_dirs)} 个、单文件 "
          f"{len(plan.move_files)} 个、隔离 {len(plan.quarantine)} 个")

    # --- 主库 -----------------------------------------------------------
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        renamed = 0
        for old, new, _ in plan.move_files:
            if old == new:
                continue
            row = conn.execute(
                "SELECT id FROM assets WHERE source_id = ? AND file_path = ?",
                (from_id, old)).fetchone()
            if row is None:
                continue
            conn.execute(
                "UPDATE assets SET file_path = ?, original_name = ? WHERE id = ?",
                (new, os.path.basename(new), row["id"]))
            renamed += 1
        removed = 0
        if quarantine_root is not None:
            for old, _, _ in plan.quarantine:
                row = conn.execute(
                    "SELECT id FROM assets WHERE source_id = ? AND file_path = ?",
                    (from_id, old)).fetchone()
                if row is not None:
                    conn.execute("DELETE FROM assets WHERE id = ?", (row["id"],))
                    removed += 1
        moved = conn.execute(
            "UPDATE assets SET source_id = ? WHERE source_id = ?",
            (into_id, from_id)).rowcount
        conn.execute("DELETE FROM ingest_source WHERE id = ?", (from_id,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    print(f"主库：改名 {renamed} 行、隔离删行 {removed} 行、"
          f"换源 {moved} 行、删掉源 {from_id}")

    conn = sqlite3.connect(DB)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        print("foreign_key_check:", conn.execute("PRAGMA foreign_key_check").fetchall() or "clean")
        print("integrity:", conn.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        conn.close()

    # --- 缓存库（派生数据；source_id / path 同步，避免孤儿候选） -----------
    if CACHE_DB.exists():
        conn = sqlite3.connect(CACHE_DB)
        try:
            conn.execute("BEGIN IMMEDIATE")
            for old, new, _ in plan.move_files:
                if old != new:
                    conn.execute(
                        "UPDATE asset_candidate_cache SET path = ? "
                        "WHERE source_id = ? AND path = ?", (new, from_id, old))
            if quarantine_root is not None:
                for old, _, _ in plan.quarantine:
                    conn.execute(
                        "DELETE FROM asset_candidate_cache "
                        "WHERE source_id = ? AND path = ?", (from_id, old))
            n = conn.execute(
                "UPDATE asset_candidate_cache SET source_id = ? "
                "WHERE source_id = ?", (into_id, from_id)).rowcount
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        print(f"缓存库：候选换源 {n} 行")


def fps(path: Path) -> str:
    return path.as_posix()


def cleanup_empty(from_root: Path, manifest_dir: Path) -> None:
    """清掉搬空的目录（``_manifest`` 挪走之后再删根目录）。"""
    for entry in sorted(from_root.iterdir()):
        if entry.is_dir() and not any(entry.iterdir()):
            entry.rmdir()
            print(f"删除空目录：{entry.name}")
    if not any(from_root.iterdir()):
        from_root.rmdir()
        print(f"删除已空的源目录：{from_root}")
    else:
        print("源目录还有残留：", [p.name for p in from_root.iterdir()])
    if manifest_dir.exists():
        print(f"清单目录留在：{manifest_dir}")


# ===========================================================================
# 入口
# ===========================================================================
def main(argv: Optional[list[str]] = None) -> int:
    global DB
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=str(DB))
    parser.add_argument("--into", default="1", type=int, help="目标源 id（默认 1）")
    parser.add_argument("--from", dest="frm", default="2", type=int,
                        help="被合并的源 id（默认 2）")
    parser.add_argument("--apply", action="store_true", help="真做（默认只看）")
    parser.add_argument("--quarantine-duplicates", action="store_true",
                        help="把判为重复的文件移到隔离目录（默认两份都留）")
    args = parser.parse_args(argv)
    DB = Path(args.db)

    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = {r["id"]: r for r in conn.execute(
            "SELECT id, title, source_path FROM ingest_source WHERE id IN (?, ?)",
            (args.frm, args.into))}
    finally:
        conn.close()
    if args.frm not in rows or args.into not in rows:
        print(f"找不到源：--from {args.frm} / --into {args.into}；"
              f"现有 ids={sorted(rows)}", file=sys.stderr)
        return 2
    from_root = Path(rows[args.frm]["source_path"])
    into_root = Path(rows[args.into]["source_path"])
    print(f"合并：{rows[args.frm]['title']}（id {args.frm}, {from_root}）")
    print(f"   → {rows[args.into]['title']}（id {args.into}, {into_root}）")
    if not from_root.is_dir() or not into_root.is_dir():
        print("两个源目录必须都存在", file=sys.stderr)
        return 2
    if from_root == into_root:
        print("两个源的目录相同，没什么可合", file=sys.stderr)
        return 2

    plan = build_plan(from_root, into_root)
    report(plan, from_root, into_root)

    if not args.apply:
        print("\n（这是 dry-run；加 --apply 才真的搬）")
        return 0
    if app_is_up():
        print("\n应用还在跑（/api/health 有应答）：先停实例再合并，"
              "否则边扫边搬。", file=sys.stderr)
        return 3

    manifest_dir = LIBRARY / "_manifest"
    manifest_path = manifest_dir / f"merge_{time.strftime('%Y%m%d-%H%M%S')}.json"
    # _manifest（导出工具的盘点清单）不是媒体，别混进合并后的树
    src_manifest = from_root / "_manifest"
    if src_manifest.is_dir() and not manifest_dir.exists():
        manifest_dir.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src_manifest, manifest_dir)
        print(f"盘点清单挪出：{src_manifest} → {manifest_dir}")
    quarantine_root = (LIBRARY / "_merge_duplicates") \
        if args.quarantine_duplicates else None
    apply_plan(plan, from_root, into_root, args.frm, args.into,
               manifest_path, quarantine_root)
    cleanup_empty(from_root, manifest_dir)
    print("\n合并完成。下一步：")
    print("  1) 起实例：bash scripts/albuswall-web.sh start")
    print("  2) 重算去重：python -m albuswall dedupe.run")
    print("  3) 看一眼源列表 / 相册总数")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
