

# --------------------------------------------------------------------------- #
# 详情页预览图（原图缩到显示尺寸）
# --------------------------------------------------------------------------- #
def test_preview_renders_a_smaller_jpeg_and_caches_it(tmp_path):
    """``/preview`` 给的是**缩过的** JPEG，而且第二次直接命中缓存。"""
    from albuswall.service.thumbnail.preview import (
        DEFAULT_MAX_EDGE,
        render_preview_file,
    )

    from PIL import Image

    src = tmp_path / "big.png"
    Image.new("RGB", (4000, 3000), (10, 120, 200)).save(src)

    root = tmp_path / "preview"
    first = render_preview_file(str(src), root, max_edge=2560)
    assert first is not None and first.is_file()
    with Image.open(first) as out:
        assert out.format == "JPEG"
        assert max(out.size) == 2560            # 长边被压到上限
        assert out.size == (2560, 1920)         # 比例保持
    # 源文件 ~180 KB，预览比它小
    assert first.stat().st_size < src.stat().st_size

    # 第二次是文件直读（同一个路径、同一次 stat）
    again = render_preview_file(str(src), root, max_edge=2560)
    assert again == first

    # 上限夹逼：离谱的值不会把内存打爆
    huge = render_preview_file(str(src), root, max_edge=10 ** 9)
    assert huge is not None
    assert huge.parent.name == "8192"


def test_preview_falls_back_to_none_for_a_broken_file(tmp_path):
    """解不开的源文件返回 ``None``（调用方退回原文件，不让详情页 500）。"""
    from albuswall.service.thumbnail.preview import render_preview_file

    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image at all")
    assert render_preview_file(str(broken), tmp_path / "preview") is None
