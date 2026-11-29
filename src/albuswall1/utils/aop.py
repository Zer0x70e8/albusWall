# -*- coding: utf-8 -*-
"""Minimal AOP: pointcut 声明 + advice 织入。

对外只导出两个函数：

    from aop import pointcut, advice

所有状态集中在模块内单例 ``_registry`` 中；同一进程内所有 import
都指向同一个 registry，因此"固定导入路径"即天然单例。
"""

from __future__ import annotations

from typing import Any, Callable, Optional

__all__ = ["pointcut", "advice"]

_MISSING = object()


# --------------------------------------------------------------------------
# 单例数据存储
# --------------------------------------------------------------------------
class _Registry:
    """pointcut / advice 的集中存储。模块内实例化一次即单例。"""

    __slots__ = ("advices", "pointcuts")

    def __init__(self) -> None:
        self.advices: dict[str, Callable] = {}
        self.pointcuts: dict[str, list["_PointcutDescriptor"]] = {}

    def add_pointcut(self, name: str, desc: "_PointcutDescriptor") -> None:
        self.pointcuts.setdefault(name, []).append(desc)

    def add_advice(
            self,
            name: str,
            wrapper: Callable[[Callable], Callable],
            *,
            override: bool,
    ) -> None:
        if name in self.advices and not override:
            raise ValueError(
                f"advice {name!r} is already registered; "
                f"pass override=True to replace it"
            )
        self.advices[name] = wrapper
        # 使已有 pointcut 的缓存失效，下一次属性访问时重新织入
        for desc in self.pointcuts.get(name, ()):
            desc._wrapped = _MISSING

    def get_advice(self, name: str) -> Optional[Callable]:
        return self.advices.get(name)

    def clear(self) -> None:
        """清空全部注册（方便单测）。"""
        self.advices.clear()
        self.pointcuts.clear()


_registry = _Registry()


# --------------------------------------------------------------------------
# 惰性代理描述符
# --------------------------------------------------------------------------
class _PointcutDescriptor:
    """代理类命名空间里的一次属性查找。

    - advice 注册前：``_resolve()`` 返回原函数（行为等同"没代理"）；
    - advice 注册后：返回包装结果，并缓存；
    - advice 被覆盖时：缓存被置为 ``_MISSING``，下次访问重新织入。
    """

    __slots__ = ("name", "func", "attrname", "_wrapped")

    def __init__(self, name: str, func: Callable) -> None:
        self.name = name
        self.func = func
        self.attrname: Optional[str] = None
        self._wrapped: Any = _MISSING

    def __set_name__(self, owner: type, name: str) -> None:
        self.attrname = name

    def __repr__(self) -> str:  # pragma: no cover
        return f"<pointcut {self.name!r} for {self.attrname!r}>"

    def _resolve(self) -> Callable:
        if self._wrapped is _MISSING:
            adv = _registry.get_advice(self.name)
            self._wrapped = adv(self.func) if adv is not None else self.func
        return self._wrapped

    def __get__(self, obj, objtype=None):
        target = self._resolve()

        if obj is None:
            return target

        get = getattr(target, "__get__", None)
        if get is not None:
            get: Callable
            return get(obj, objtype)

        # advice 返回非描述符可调用对象（partial / 可调用实例）时的兜底
        return lambda *args, **kwargs: target(obj, *args, **kwargs)


# --------------------------------------------------------------------------
# 公开 API
# --------------------------------------------------------------------------
def pointcut(name: str) -> Callable[[Callable], _PointcutDescriptor]:
    """把一个方法标记为切点 ``name`` 的联结点。"""

    def decorator(func: Callable) -> _PointcutDescriptor:
        desc = _PointcutDescriptor(name, func)
        _registry.add_pointcut(name, desc)
        return desc

    return decorator


def advice(
        name: str,
        *,
        override: bool = False,
) -> Callable[[Callable[[Callable], Callable]], Callable[[Callable], Callable]]:
    """为切点 ``name`` 注册环绕通知（around advice）。

    wrapper 的签名应为 ``wrapper(func) -> func_like``。
    """

    def decorator(wrapper: Callable[[Callable], Callable]):
        _registry.add_advice(name, wrapper, override=override)
        return wrapper

    return decorator
