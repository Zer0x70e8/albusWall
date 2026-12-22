#
"""无图占位的**外观口径**（视图 / presenter 共用，不认识业务、不读配置）。

"这类资产没有预览"这件事由 :mod:`albuswall.service.media` 判定（**不可配置**：
视频就是不能按图预览，不会因为改了配置就能预览）。本模块只管**长什么样**：

* :class:`PlaceholderStyle` —— 一个不可变值：图标文件 + 文案模板；
* :func:`label_for` —— 模板 ``{kind}`` 换成大类（``image`` / ``video`` / …）；
* ``ui/presenter/media_placeholder.py`` 负责把 ``[ui]`` 的两条设置与主题图标
  链拼成这个值（**读配置在 presenter 层**，视图只接这个值）。

为什么是"值"而不是"让它自己去读配置"
==================================

视图层（``ui/widgets`` / ``ui/delegate``）不读配置、不认识服务（见
``tests/test_ui/test_layering.py`` 与 ``ui/presenter/base.py`` 的分层表）。
所以配置由 presenter 读出来、拼成一个不可变值，**推**给委托 / 视图；改配置时
presenter 再推一次。绘制路径上因此没有任何配置查询，也没有任何分支去判断
"这条资产是不是有预览" —— 那个结论在 :class:`MediaPlan` 里。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "DEFAULT_PLACEHOLDER_STYLE",
    "DEFAULT_TEXT_TEMPLATE",
    "KIND_TOKEN",
    "PlaceholderStyle",
]

#: 文案模板里代表"资产大类"的占位符。
#:
#: 用单花括号而不是配置器的 ``${...}``：后者是**路径插值**的语法，写在模板里
#: 会被配置器提前展开（缺节点就是 ``KeyError``），而且模板是"要显示什么字"，
#: 不是"从哪儿取值"。
KIND_TOKEN = "{kind}"

#: 文案模板的默认值（与 ``[ui] unsupported_media_text`` 的声明默认值一致）。
DEFAULT_TEXT_TEMPLATE = KIND_TOKEN


@dataclass(frozen=True, slots=True)
class PlaceholderStyle:
    """无预览占位的**外观**：一张图标 + 一句文案。

    Attributes:
        icon: 图标文件的绝对路径；``""`` = 不画图标。
        text: 文案模板；``""`` = 不画文案。``{kind}`` 换成大类名，其余原样画。

    两条都为空时 :attr:`enabled` 为 ``False`` —— 那就**什么都不画**（改造前的
    行为：那里是一片空白）。"关掉占位"就是这么表达的，不需要第三个开关。
    """

    icon: str = ""
    text: str = DEFAULT_TEXT_TEMPLATE

    @property
    def enabled(self) -> bool:
        """图标或文案有一个非空才需要画。"""
        return bool(self.icon) or bool(self.text)

    def label_for(self, kind: object) -> str:
        """把文案模板渲染成这一格要显示的字符串。

        ``kind`` 接受字符串或枚举（``getattr(kind, "value", kind)``），空值返回
        空串（没有大类就不画文案）。**模板写坏了大括号占位**（``{nope}`` /
        ``{``）时不抛异常、退回 :data:`KIND_TOKEN` 的渲染结果 —— 绘制路径上不
        允许因为一行配置把整个视图炸掉。
        """
        key = str(getattr(kind, "value", kind) or "").strip().lower()
        if not key:
            return ""
        template = self.text
        if not template:
            return ""
        try:
            return template.format(kind=key)
        except (KeyError, IndexError, ValueError):
            return key


#: 默认外观：没有图标，文案就是大类名（与配置不可用时的降级一致）。
#:
#: 真正的图标由 presenter 从主题解析后推进来（``[ui] unsupported_media_icon``
#: 默认指向随包那张 ``unsupported_media_icon.svg``：一个哭脸的媒体文件）。
DEFAULT_PLACEHOLDER_STYLE = PlaceholderStyle()
