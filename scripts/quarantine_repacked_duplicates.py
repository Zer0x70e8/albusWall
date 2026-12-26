#!/usr/bin/env python3
"""把「同一张图被重存成 JPEG」的那份挪去隔离区，留下 PNG 原件。

为什么只处理这一档
==================
``albuswall dedupe.run`` 按 ``(file_hash, file_size)`` 判重 —— 只有**逐字节相同**
的才算重复。一张 PNG 截图被微信/聊天工具转存成 JPEG（尺寸不变、像素几乎不变、
字节数差好几倍）在它眼里是两张毫不相干的图，于是一个画面在库里躺了两条。

像素相似度又**不能**单独拿来删数据：这套库里有 812 组"32x32 灰度差 <= 3"的
其实是不同的图（同一天连拍、同一角色的不同插画）。所以这里的判据收得很紧，
四条全部满足才动手：

1. **尺寸完全一致**（宽高逐像素相同）；
2. 一份是 **PNG**、一份是 **JPEG**（换了格式才叫"转存"，同格式同尺寸更可能是
   连拍）；
3. **大小差 4 倍以上**（PNG 原件 / JPEG 转存件）—— 压缩比本身是证据；
4. 256x256 灰度平均差 **<= 1.5**，且**明显优于次佳匹配**（间隔 >= 1.5）：
   这一条把"像而已"和"就是它"分开。实测这批 35 张截图的最佳匹配 MAD 全是
   0.66~0.67，次佳 3.0~4.0 —— 一刀切得很干净，并且是一对一的（35 JPEG ↔ 35 PNG，
   没有一对多）。

判为重复之后：**JPEG 那份**移进 ``<库>/_merge_duplicates/``（保持原相对路径），
它身上挂的标签 / 收藏 / 相册成员**先搬到 PNG 原件上**（用户是按看到的文件名打的
标签，删之前得把这份账转过去）；``assets`` 与候选缓存里那几行删掉。PNG 原件
一字不动。

默认只打印清单、不动任何东西；``--apply`` 才真做（先备份主库，要求应用已停）。

用法::

    # 看清单（不动）
    python3 scripts/quarantine_repacked_duplicates.py

    # 真做
    python3 scripts/quarantine_repacked_duplicates.py --apply
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from multiprocessing import Pool
from pathlib import Path
from typing import Optional

from PIL import Image, ImageChops, ImageStat

DB = Path(os.path.expanduser("~/.local/share/Zer0x70e8/AlbusWall/db.db"))
CACHE_DB = Path(os.path.expanduser("~/.cache/Zer0x70e8/AlbusWall/cache.db"))
LIBRARY = Path("/media/data/album/library")
ROOT = LIBRARY / "source"
QUARANTINE = LIBRARY / "_merge_duplicates"
MANIFEST_DIR = LIBRARY / "_manifest"
HEALTH = "http://127.0.0.1:8730/api/health"

#: 判据阈值（见模块文档）。
MAD_MAX = 1.5          # 256x256 灰度平均差上限
MARGIN_MIN = 1.5       # 与次佳匹配的最小间隔
SIZE_RATIO = 4.0       # PNG 原件 / JPEG 转存件的最小字节比
#: 第一遍（64x64）的放水阈值：只用来筛掉明显无关的，真正的判据是上面的 256 复核。
COARSE_MAX = 4.0
COARSE_MARGIN = 0.5


@dataclass(frozen=True)
class Pair:
    png: str            # 留下的原件（相对源根）
    jpeg: str           # 要隔离的那份
    dims: tuple[int, int]
    png_bytes: int
    jpeg_bytes: int
    mad: float
    margin: float


def _mad(a: Path, b: Path, size: tuple[int, int] = (256, 256)) -> float:
    with Image.open(a) as x, Image.open(b) as y:
        u = x.convert("L").resize(size)
        v = y.convert("L").resize(size)
        return ImageStat.Stat(ImageChops.difference(u, v)).mean[0]


#: 第一遍用的缩小尺寸：够分"像"和"不像"，又不占内存（每张 4 KB）。
_COARSE = (64, 64)


def _coarse(rel: str) -> tuple[str, Optional[tuple[int, int]], Optional[bytes]]:
    """读一张图，返回 (相对路径, 原始尺寸, 64x64 灰度字节)。读不了的返回 None。"""
    try:
        with Image.open(ROOT / rel) as im:
            size = im.size
            gray = im.convert("L").resize(_COARSE)
        return rel, size, gray.tobytes()
    except Exception:
        return rel, None, None


def _coarse_mad(a: bytes, b: bytes) -> float:
    x = Image.frombytes("L", _COARSE, a)
    y = Image.frombytes("L", _COARSE, b)
    return ImageStat.Stat(ImageChops.difference(x, y)).mean[0]


def derive(db: Path) -> list[Pair]:
    """扫全库找「PNG 原件 + JPEG 转存件」的一对一关系。

    两遍走，别一上来就开图：先给每张图算一张 64x64 灰度（一次解码，8 进程），
    同尺寸桶里只用这些 4 KB 的灰度图比（147k 对也只是几秒），挑出最像的候选，
    再对候选做 256x256 的复核（那一步才重新开原文件）。
    """
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT file_path, ext, width, height, file_size FROM assets "
            "WHERE is_deleted = 0 AND lower(ext) IN ('.png', '.jpg', '.jpeg') "
            "AND width > 0 AND height > 0").fetchall()
    finally:
        conn.close()
    if not rows:
        return []
    size_of = {rel: int(size) for rel, _ext, _w, _h, size in rows}
    buckets: dict[tuple[int, int], dict[str, list[str]]] = defaultdict(
        lambda: {"png": [], "jpeg": []})
    for rel, ext, w, h, _size in rows:
        kind = "png" if ext.lower() == ".png" else "jpeg"
        buckets[(w, h)][kind].append(rel)
    jobs = [rel for group in buckets.values() if group["png"] and group["jpeg"]
            for kind in ("png", "jpeg") for rel in group[kind]]
    sys.stderr.write(f"64x64 灰度：{len(jobs)} 张…\n")
    coarse: dict[str, bytes] = {}
    dims_of: dict[str, tuple[int, int]] = {}
    with Pool(min(8, os.cpu_count() or 1)) as pool:
        for rel, size, gray in pool.imap_unordered(_coarse, jobs, chunksize=128):
            if gray is None:
                continue
            coarse[rel] = gray
            if size is not None:
                dims_of[rel] = size

    sys.stderr.write("同尺寸桶内比对…\n")
    out: list[Pair] = []
    for dims, group in buckets.items():
        pngs = [r for r in group["png"] if r in coarse]
        jpegs = [r for r in group["jpeg"] if r in coarse]
        if not pngs or not jpegs:
            continue
        for jpeg in jpegs:
            jsize = size_of[jpeg]
            ranked: list[tuple[float, str]] = []
            for png in pngs:
                if size_of[png] / max(jsize, 1) < SIZE_RATIO:
                    continue
                ranked.append((_coarse_mad(coarse[png], coarse[jpeg]), png))
            if not ranked:
                continue
            ranked.sort()
            best_coarse, best_png = ranked[0]
            if best_coarse > COARSE_MAX:
                continue
            second_coarse = ranked[1][0] if len(ranked) > 1 else float("inf")
            if second_coarse - best_coarse < COARSE_MARGIN:
                continue
            # 复核：256x256 的 MAD 与"明显更优"的间隔
            try:
                mad256 = _mad(ROOT / best_png, ROOT / jpeg)
                second256 = (_mad(ROOT / ranked[1][1], ROOT / jpeg)
                             if len(ranked) > 1 else float("inf"))
            except Exception:
                continue
            margin = second256 - mad256
            if mad256 > MAD_MAX or margin < MARGIN_MIN:
                continue
            out.append(Pair(
                png=best_png, jpeg=jpeg, dims=dims,
                png_bytes=size_of[best_png], jpeg_bytes=jsize,
                mad=mad256, margin=margin))
    # 同一张 PNG 只留给最像它的那张 JPEG
    by_png: dict[str, Pair] = {}
    for pair in out:
        cur = by_png.get(pair.png)
        if cur is None or pair.mad < cur.mad:
            by_png[pair.png] = pair
    return sorted(by_png.values(), key=lambda p: p.jpeg)


def app_is_up() -> bool:
    try:
        with urllib.request.urlopen(HEALTH, timeout=2):
            return True
    except Exception:
        return False


def report(pairs: list[Pair]) -> None:
    print(f"判为「PNG 原件 + JPEG 转存件」: {len(pairs)} 对")
    print(f"  隔离区: {QUARANTINE}")
    total = sum(p.jpeg_bytes for p in pairs)
    print(f"  JPEG 合计: {total // 1024} KB（PNG 原件合计 "
          f"{sum(p.png_bytes for p in pairs) // 1024} KB，原件不动）")
    for p in pairs:
        print(f"  隔离 {p.jpeg}  ({p.jpeg_bytes // 1024}K, MAD256={p.mad:.2f}, "
              f"间隔 {p.margin:.2f})\n"
              f"     ← 原件 {p.png} ({p.png_bytes // 1024}K, {p.dims[0]}x{p.dims[1]})")


def apply(pairs: list[Pair], db: Path) -> None:
    backup = db.with_name(f"{db.name}.pre-quarantine-{time.strftime('%Y%m%d-%H%M%S')}")
    print(f"备份主库 → {backup}")
    shutil.copy2(db, backup)

    # --- 磁盘：JPEG 移进隔离区（保持原相对路径） ------------------------
    for pair in pairs:
        src = ROOT / pair.jpeg
        dest = QUARANTINE / pair.jpeg
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            raise SystemExit(f"隔离区已有同名文件，拒绝覆盖：{dest}")
        os.rename(src, dest)
    print(f"磁盘：{len(pairs)} 个 JPEG 已移入隔离区")

    # --- 主库：搬元数据 → 删行 ------------------------------------------
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        moved_tags = moved_fav = moved_albums = deleted = 0
        manifest = []
        for pair in pairs:
            jrow = conn.execute(
                "SELECT id, uuid, is_favorite FROM assets WHERE file_path = ?",
                (pair.jpeg,)).fetchone()
            prow = conn.execute(
                "SELECT id, uuid FROM assets WHERE file_path = ?", (pair.png,)).fetchone()
            if jrow is None or prow is None:
                print(f"  跳过（库里没有对应行）：{pair.jpeg}", file=sys.stderr)
                continue
            tags = conn.execute(
                "SELECT tag_uuid, created_at FROM asset_tags WHERE asset_id = ?",
                (jrow["id"],)).fetchall()
            for tag in tags:
                conn.execute(
                    "INSERT OR IGNORE INTO asset_tags (asset_id, tag_uuid, created_at) "
                    "VALUES (?, ?, ?)", (prow["id"], tag["tag_uuid"], tag["created_at"]))
                moved_tags += 1
            albums = conn.execute(
                "SELECT album_id, asset_taken_at, added_at, sort_order "
                "FROM album_assets WHERE asset_id = ?", (jrow["id"],)).fetchall()
            for album in albums:
                conn.execute(
                    "INSERT OR IGNORE INTO album_assets "
                    "(album_id, asset_id, asset_taken_at, added_at, sort_order) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (album["album_id"], prow["id"], album["asset_taken_at"],
                     album["added_at"], album["sort_order"]))
                moved_albums += 1
            if jrow["is_favorite"] and not conn.execute(
                    "SELECT is_favorite FROM assets WHERE id = ?",
                    (prow["id"],)).fetchone()["is_favorite"]:
                conn.execute("UPDATE assets SET is_favorite = ? WHERE id = ?",
                             (jrow["is_favorite"], prow["id"]))
                moved_fav += 1
            conn.execute("DELETE FROM assets WHERE id = ?", (jrow["id"],))
            deleted += 1
            manifest.append({
                "quarantined": pair.jpeg, "kept": pair.png,
                "moved_to": str(QUARANTINE / pair.jpeg),
                "dims": list(pair.dims), "mad256": round(pair.mad, 2),
                "margin": round(pair.margin, 2),
                "tags_moved": [t["tag_uuid"] for t in tags],
            })
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    print(f"主库：删行 {deleted}，标签迁移 {moved_tags}，相册成员迁移 {moved_albums}，"
          f"收藏迁移 {moved_fav}")

    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        print("foreign_key_check:", conn.execute("PRAGMA foreign_key_check").fetchall() or "clean")
        print("integrity:", conn.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        conn.close()

    # --- 缓存库：删掉那几条候选 -----------------------------------------
    if CACHE_DB.exists():
        conn = sqlite3.connect(CACHE_DB)
        try:
            conn.execute("BEGIN IMMEDIATE")
            n = 0
            for pair in pairs:
                n += conn.execute(
                    "DELETE FROM asset_candidate_cache WHERE path = ?",
                    (pair.jpeg,)).rowcount
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        print(f"缓存库：删掉候选 {n} 行")

    MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
    path = MANIFEST_DIR / f"quarantine_repacked_{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps({
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "rule": {"mad256": MAD_MAX, "margin": MARGIN_MIN, "size_ratio": SIZE_RATIO},
        "pairs": manifest,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"manifest → {path}")


def main(argv: Optional[list[str]] = None) -> int:
    global DB
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=str(DB))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    DB = Path(args.db)

    pairs = derive(DB)
    if not pairs:
        print("没找到「PNG 原件 + JPEG 转存件」的重复。")
        return 0
    report(pairs)
    if not args.apply:
        print("\n（dry-run；加 --apply 才真的挪）")
        return 0
    if app_is_up():
        print("\n应用还在跑（/api/health 有应答）：先停实例再动。", file=sys.stderr)
        return 3
    apply(pairs, DB)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
