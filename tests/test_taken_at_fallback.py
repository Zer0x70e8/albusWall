# test_taken_at_fallback: ``taken_at`` 的两个来源（Exif 子 IFD + 目录日期）。

"""背景（都是真实踩到的）

* 老版本 ``parse_image_exif`` 只遍历 IFD0，``DateTimeOriginal(36867)`` 住在
  Exif 子 IFD(0x8769) 里 —— 20,731 张的库里 ``taken_at`` 只有 434 行非空，
  默认排序（``taken_at IS NULL`` 打头）退化成按 id 排；
* 截图 / 下载 / 被剥掉 Exif 的导出根本没有时间，但相册按天分目录
  （``2024-02-04/IMG_0001.PNG``）—— 日期就写在路径上。

这一组押三件事：

1. 子 IFD 里的拍摄时间读得出来；
2. 读不到时用目录日期兜底，**只认日级**、只认真实日期、年份有上下界；
3. 兜底接在 ``process_candidate`` 上（不是只躺在函数里没人调用）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from albuswall.dto.import_ import AssetCandidateCache
from albuswall.repositories.utils.exif import (
    extract_image_metadata,
    parse_image_exif,
)
from albuswall.service.importer.processing import (
    _taken_at_from_path,
    process_candidate,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

HAS_PILLOW = True
try:
    from PIL import Image
except ImportError:  # pragma: no cover - 环境缺 Pillow 时的降级
    HAS_PILLOW = False


# --------------------------------------------------------------------------- #
# 1. Exif 子 IFD
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(not HAS_PILLOW, reason="needs Pillow")
def test_datetime_original_in_the_exif_sub_ifd_is_read(tmp_path: Path):
    """``DateTimeOriginal`` 只存在于子 IFD —— 它必须能被读出来。"""
    path = tmp_path / "sub_ifd.jpg"
    exif = Image.Exif()
    exif.get_ifd(0x8769)[36867] = "2024:02:04 11:22:33"
    Image.new("RGB", (32, 32), "red").save(path, exif=exif)

    meta = parse_image_exif(path)

    assert meta["DateTimeOriginal"] == "2024:02:04 11:22:33"
    assert extract_image_metadata(path)["taken_at"] == "2024-02-04T11:22:33"


@pytest.mark.skipif(not HAS_PILLOW, reason="needs Pillow")
def test_an_image_without_exif_still_parses(tmp_path: Path):
    """没有 Exif 的图照旧出宽高，``taken_at`` 为 None（不抛）。"""
    path = tmp_path / "plain.png"
    Image.new("RGB", (16, 8), "blue").save(path)

    meta = extract_image_metadata(path)

    assert meta["width"] == 16 and meta["height"] == 8
    assert meta["taken_at"] is None


# --------------------------------------------------------------------------- #
# 2. 目录日期兜底（纯函数）
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("rel", "expected"), [
    ("2024-02-04/IMG_0001.PNG", "2024-02-04T00:00:00"),
    ("2024-02-04/iphone24.2.4/IMG_0001.PNG", "2024-02-04T00:00:00"),
    ("deep/2023-05-21/sub/a.mp4", "2023-05-21T00:00:00"),
    ("2024_2_4/a.jpg", "2024-02-04T00:00:00"),
    ("2024.2.4/a.jpg", "2024-02-04T00:00:00"),
    # 最深的一段优先
    ("2019-01-01/2022-07-18/a.jpg", "2022-07-18T00:00:00"),
])
def test_a_day_directory_becomes_taken_at(rel: str, expected: str):
    assert _taken_at_from_path(rel) == expected


@pytest.mark.parametrize("rel", [
    "plain/a.jpg",            # 没有日期目录
    "a.jpg",                  # 没有目录段
    "2024-13-45/a.jpg",       # 不是真实日期
    "1860-01-01/a.jpg",       # 年份超界（打包工具写的假日期）
    "2099-01-01/a.jpg",
    "2024-02/a.jpg",          # 只有年月：不猜日
    "2024/a.jpg",
])
def test_no_date_is_invented(rel: str):
    assert _taken_at_from_path(rel) is None


def test_the_filename_is_not_used_as_the_day():
    """日期要来自**目录**；文件名里的日期不属于这条兜底（另有规则/标签那一路）。"""
    assert _taken_at_from_path("album/IMG_20240204_112233.jpg") is None


def test_the_fallback_is_the_shared_primitive_the_rules_use():
    """兜底与规则的 ``set_from`` 必须同源 —— 同一个文件不能算出两个日子。

    口径的唯一实现在 ``rule_match.day_taken_at``；``process_candidate`` 的兜底
    是它的旧名字，所以两边逐字相等（不是"两份实现恰好一致"）。
    """
    from albuswall.service.rule_match import day_taken_at

    for rel in ("2024-02-04/a.png", "deep/2023-05-21/sub/a.mp4", "plain/a.jpg"):
        assert _taken_at_from_path(rel) == day_taken_at(rel)


# --------------------------------------------------------------------------- #
# 3. 接在 process_candidate 上
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(not HAS_PILLOW, reason="needs Pillow")
def test_process_candidate_falls_back_to_the_path_date(tmp_path: Path):
    """截图没有 Exif 时间 → 用目录日期，且宽高照旧算出来。"""
    day = tmp_path / "2024-02-04"
    day.mkdir()
    Image.new("RGB", (24, 12), "green").save(day / "shot.png")
    candidate = AssetCandidateCache(
        uuid="c-1", path="2024-02-04/shot.png", source_id=1,
        mime_type="image/png",
    )

    result = process_candidate(candidate, str(tmp_path))

    assert result.status == "ok"
    assert result.dto is not None
    assert result.dto.taken_at == "2024-02-04T00:00:00"
    assert (result.dto.width, result.dto.height) == (24, 12)


@pytest.mark.skipif(not HAS_PILLOW, reason="needs Pillow")
def test_file_metadata_wins_over_the_path_date(tmp_path: Path):
    """文件自己说了算：Exif 时间优先，目录日期只是兜底。"""
    day = tmp_path / "2021-01-01"
    day.mkdir()
    exif = Image.Exif()
    exif.get_ifd(0x8769)[36867] = "2024:02:04 11:22:33"
    Image.new("RGB", (24, 12), "green").save(day / "shot.jpg", exif=exif)
    candidate = AssetCandidateCache(
        uuid="c-2", path="2021-01-01/shot.jpg", source_id=1,
        mime_type="image/jpeg",
    )

    result = process_candidate(candidate, str(tmp_path))

    assert result.dto is not None
    assert result.dto.taken_at == "2024-02-04T11:22:33"
