#
"""资产类型域：**唯一**回答"这个格式该怎么处理"的地方。

为什么单独一个包
----------------
"这是个什么文件"曾经散落在六处后缀集合里（exif 的 ``SUPPORTED_*_EXT``、
导入的魔数表、界面下拉候选、垃圾桶图标集合、扫描的 glob 归一、导入规则的
后缀归一），"是不是图片"则是各处的 ``mime_type.startswith("image/")``。
于是同一条视频可以同时是：导入路径认得、缩略图路径要炸一次才知道、界面
预览一片空白。

本包把判断收成一处，消费者有三个，各自只取自己需要的那一半：

=====================  ================================================
消费者                  取什么
=====================  ================================================
缩略图链路              ``plan.can_thumbnail``（能不能交给 Pillow）
界面预览 / 网格 / 详情  ``plan.can_preview`` + ``plan.placeholder``
导入源表单 / 规则        ``service.suffixes(...)``（后缀候选）
=====================  ================================================

边界
----
* 本包**不做**文件处理：不解码、不抽帧、不写盘、不读缩略图 —— 那是
  ``service/thumbnail``（Pillow 渲染）与界面（``QImageReader``）的事；
* 本包**不 import Qt**：服务层要能在进程池 / 非界面进程里跑，Qt 被限制在
  UI 层；
* 本包**不认识 DTO**：``plan_for_asset`` 按鸭子类型取字段，传 dict 也行。

格式与魔数的定义在 :mod:`albuswall.common.media`（枚举是纯数据，放在共享
内核里）；这里是"拿着它做决定"的那一层。

用法::

    media = container.get("media_type_service")
    plan = media.plan_for_asset(asset)      # mime_type 优先，后缀兜底
    plan.can_thumbnail                      # 缩略图链路用
    plan.can_preview, plan.placeholder       # 界面用

    # 进程池里（不经过服务实例）：
    from albuswall.service.media import plan_for_file
    plan_for_file(src)                      # 读文件头，魔术判断
"""

from .service import (
    OCTET_STREAM,
    MediaPlan,
    MediaTypeService,
    plan_for_asset,
    plan_for_file,
    plan_for_head,
    plan_for_mime,
    plan_for_path,
    plan_for_suffix,
)

__all__ = [
    "OCTET_STREAM",
    "MediaPlan",
    "MediaTypeService",
    "plan_for_asset",
    "plan_for_file",
    "plan_for_head",
    "plan_for_mime",
    "plan_for_path",
    "plan_for_suffix",
]
