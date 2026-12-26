#!/usr/bin/env python3
"""/mnt/sdb3/saves 的重复清理：与库里已有资产同内容的，移到隔离目录。

判定三档（全部只读比对，move 之前不改任何东西）：

1. **字节相同**（sha256 与库里某条资产一致）——就是同一份文件，直接判重；
2. **像素相同**（同名 + 32x32 灰度平均差 <= 3）——同一张图被重新压过
   （PNG 重存 / JPEG 重编码），也算重复；实测这一档与"同名不同图"之间有
   100 倍以上的间隔（0.2~0.4 vs 100+），阈值取 3 很安全；
3. 其它（库里没同名 / 同名但内容不同）——**保留**，那是独有内容。

保持原相对路径移到 ``<saves>/_duplicates/`` 下，写一份 manifest 便于回滚。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

MEDIA = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".gif", ".webp", ".bmp",
         ".tif", ".tiff", ".heic", ".heif", ".avif", ".apng", ".ico", ".psd",
         ".svg", ".mp4", ".mov", ".m4v", ".mkv", ".avi", ".wmv", ".flv",
         ".webm", ".mpg", ".mpeg", ".mpe", ".qt", ".mk3d", ".3gp"}
IMAGE = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".gif", ".webp", ".bmp",
         ".tif", ".tiff", ".avif", ".apng", ".ico"}
DB = "/home/skyline/.local/share/Zer0x70e8/AlbusWall/db.db"
BASE = Path("/mnt/sdb3/saves")
QUARANTINE = BASE / "_duplicates"
MAD_MAX = 3.0


def mad_and_size(p: Path, q: str):
    with Image.open(p) as a, Image.open(q) as b:
        x = a.convert("L").resize((32, 32))
        y = b.convert("L").resize((32, 32))
        return (ImageStat.Stat(ImageChops.difference(x, y)).mean[0],
                a.size, b.size)


def main() -> int:
    apply = "--apply" in sys.argv
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    roots = {r["id"]: r["source_path"]
             for r in conn.execute("SELECT id, source_path FROM ingest_source")}
    hashes: dict[str, str] = {}
    by_name: dict[str, list[str]] = defaultdict(list)
    for r in conn.execute("SELECT file_path, source_id, file_hash FROM assets"):
        abs_path = str(Path(roots.get(r["source_id"], "")) / r["file_path"])
        hashes[r["file_hash"]] = abs_path
        by_name[os.path.basename(r["file_path"]).lower()].append(abs_path)

    files = [p for p in sorted(BASE.rglob("*"))
             if p.is_file() and p.suffix.lower() in MEDIA
             and "_duplicates" not in p.parts]
    print(f"扫描 {len(files)} 个媒体文件")

    dup: list[tuple[Path, str, str]] = []          # (path, 判据, 库里的对照)
    keep: list[tuple[Path, str]] = []
    for f in files:
        data = f.read_bytes()
        h = hashlib.sha256(data).hexdigest()
        if h in hashes:
            dup.append((f, "byte", hashes[h]))
            continue
        libs = by_name.get(f.name.lower())
        if not libs:
            keep.append((f, "库里无同名"))
            continue
        if f.suffix.lower() not in IMAGE:
            keep.append((f, "同名视频（不做像素判定）"))
            continue
        best = None
        for lib in libs:
            try:
                m, sa, sb = mad_and_size(f, lib)
            except Exception:       # noqa: BLE001 - 坏图 / 文件没了
                continue
            if best is None or m < best[0]:
                best = (m, lib, sa, sb)
        if best is None:
            keep.append((f, "同名但解码失败"))
        elif best[0] <= MAD_MAX:
            dup.append((f, f"pixel:{best[0]:.2f}", best[1]))
        else:
            keep.append((f, f"同名不同图(差{best[0]:.0f})"))

    reasons = Counter(k.split(":")[0] for _p, k, _l in dup)
    keeps = Counter(k.split("(")[0] for _p, k in keep)
    size = sum(f.stat().st_size for f, _k, _l in dup)
    print(f"\n判重 {len(dup)} 个 / {size/2**30:.2f}G   {dict(reasons)}")
    print(f"保留 {len(keep)} 个   {dict(keeps)}")

    for f, why in keep[:12]:
        print(f"  KEEP {f.relative_to(BASE)}  [{why}]")

    if not apply:
        print("\ndry-run（加 --apply 才移动）")
        return 0

    rows = []
    moved = 0
    skipped_missing = 0
    for f, why, lib in dup:
        if not Path(lib).exists():
            # 库里那份文件不在盘上（离线 / 被删）→ 这份副本是唯一的一份，别动
            skipped_missing += 1
            continue
        rel = f.relative_to(BASE)
        target = QUARANTINE / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(f), str(target))
        except OSError as exc:
            print(f"  MOVE FAILED {f}: {exc}", flush=True)
            continue
        moved += 1
        rows.append(f"{rel}\t{f.stat().st_size if f.exists() else ''}\t{why}\t{lib}\n")

    QUARANTINE.mkdir(parents=True, exist_ok=True)
    with (QUARANTINE / "manifest.tsv").open("w", encoding="utf-8") as fh:
        fh.write("relative_path\treason\tlibrary_copy\n")
        fh.writelines(rows)
    print(f"\nmoved to {QUARANTINE}: {moved} 个"
          f"   skipped (library copy missing on disk): {skipped_missing}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
