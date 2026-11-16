#
"""配置器 utils。

* ``annotation.resolve_annotation`` —— 把字符串注解还原成真实类型（
  ``@configclass`` 装饰期用）。

原本还挂着 ``ini_parser``（INI 文本 ⇄ typed 值的转换原语 + 两套
``configparser`` 子类）。那个模块已删除：转换原语搬进
``configue/coercion.py``（``IniValueCodec``，按 ``ports.ValueCodec`` 协议由
装配层注入），格式解析归 ``infrastructure.config.ini``。这里不再有它。
"""

from __future__ import annotations

from .annotation import resolve_annotation

__all__ = ["resolve_annotation"]
