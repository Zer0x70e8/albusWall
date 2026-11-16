#
"""``albuswall1`` 配置系统的验收测试夹具。

与 ``tests/conftest.py``（``albuswall`` 旧树）无关：这里只给
``albuswall1.configue`` 用，并且**不**假设模块级 ``_FILES`` / ``_CLASSES``
是运行时唯一的表——每个用例自己建 ``DeclarationRegistry``（或 ``fork()``
一份），跑完把默认实例与「当前配置器」都还原。
"""

from __future__ import annotations

from typing import Iterator

import pytest

from albuswall1.configue import Configue
from albuswall1.configue.registry import current_config, default_registry


@pytest.fixture(autouse=True)
def clean_registry() -> Iterator[None]:
    """用例前后清空默认登记表 + 解除当前配置器（不动用例自己的隔离表）。"""
    default_registry().clear()
    previous = current_config()
    if isinstance(previous, Configue):
        previous.close()
    try:
        yield
    finally:
        default_registry().clear()
        bound = current_config()
        if isinstance(bound, Configue):
            bound.close()
