#
"""``ValueCodec`` 的默认实现：文本 ⇄ typed 值（类型转换原语）。

本包是 ``configue`` 的类型语义层，**只**回答「这段文本是什么类型」：
不做 IO、不认文件、不认格式排版（那是 ``infrastructure.config`` 的 codec），
也不做默认值合并 / schema 推断（那是 ``serializer``）。

对外只有一个名字：:class:`IniValueCodec`（``ports.ValueCodec`` 的默认实现）。
``Serializer`` 只按协议调用它，装配层（``configue.bootstrap``）负责选择并注入。

布局（依赖自下而上，无环）：

==================  ==========================================================
``_trace``          TRACE 垫片（不 import ``albuswall1.log``）
``text_safety``     文本形态的可回读性：逗号分隔装不装得下、默认 repr 认不认
``scalars``         标量判定 + 标量 ⇄ JSON 原生值的还原
``unions``          ``Optional`` / ``Union`` / ``Literal``，容错策略的唯一决策点
``json_io``         ``dict`` ⇄ JSON 对象、JSON 数组探测
``containers``      泛型容器的双向递归（对分发器做函数体内延迟 import 断环）
``primitives``      ``_convert`` / ``_deconvert`` 两个分发器（严格配对）
``codec``           ``IniValueCodec`` 门面（持有 ``strictness``）
==================  ==========================================================

约定与旧实现一致（读写严格对称，``_convert`` ⇄ ``_deconvert``）：

* ``None`` ⇄ ``""``；``bool`` ⇄ ``"true"`` / ``"false"``；
* ``Enum`` ⇄ ``value``（不是成员名）；``Path`` ⇄ ``str``；
* 序列 ⇄ ``", ".join``；装不下（元素是容器 / 含逗号 / 首尾空白 / 空串 /
  以 ``[`` 开头）时改用 JSON 数组；
* ``dict`` ⇄ JSON 对象（键排序）；
* ``Optional`` / ``Union`` / ``Literal`` / 泛型容器：逐层递归；
* 类型自带 ``from_ini`` / ``to_ini`` 时优先用它；
* 写出去却读不回来的值（默认 repr、含换行）**宁可报错**。

读方向的容错级别（``strictness``）见 ``configue.strictness``；写方向没有档位。
"""

from __future__ import annotations

from .codec import IniValueCodec

__all__ = ["IniValueCodec"]
