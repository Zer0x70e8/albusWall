#
"""``albuswall1.configue`` 验收测试用的最小替身。

刻意**不**依赖 ``infrastructure.config``（那是 Step 3 之后装配层的事）：
Step 1 / 2 的验收只关心「声明快照能否独立喂给两个 ``Configue``」与「描述符
路由到哪个 Resolver」，用假实现就够，也让用例失败时定位不到别层去。
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any


class FakeBackend:
    """格式 codec 替身：``parse_text`` 永远给空树，``render_text`` 记文本。"""

    name = "ini"

    def __init__(self) -> None:
        self.rendered: list[tuple[dict[str, Any], str | None]] = []

    def parse_text(self, text: str) -> dict[str, Any]:
        return {}

    def render_text(
            self,
            tree: dict[str, Any],
            *,
            original: str | None = None,
    ) -> str:
        self.rendered.append((tree, original))
        return "# rendered"

    def resolve(self, base: Path) -> Path:
        return base

    def __repr__(self) -> str:
        return "FakeBackend()"


class FakeSerializer:
    """typed ⇄ 结构树替身：读方向只做默认值合并，写方向原样透传。"""

    def __init__(self) -> None:
        self.serialized: list[Any] = []

    def deserialize(
            self,
            str_tree: Mapping[str, Any],
            *,
            schema: Mapping[tuple[str, ...], type] | None = None,
            defaults: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return _merge(deepcopy(dict(defaults or {})), str_tree or {})

    def serialize(
            self,
            typed_tree: Mapping[str, Any],
            *,
            schema: Mapping[tuple[str, ...], type] | None = None,
    ) -> dict[str, Any]:
        self.serialized.append((typed_tree, schema))
        return deepcopy(dict(typed_tree))

    def __repr__(self) -> str:
        return "FakeSerializer()"


class MissingTextStore:
    """TextStore 替身：所有文件都「不存在」，写入只记账。"""

    def __init__(self) -> None:
        self.written: dict[Path, str] = {}

    def exists(self, path: Path) -> bool:
        return path in self.written

    def read_text(self, path: Path) -> str:
        return self.written.get(path, "")

    def write_text(self, path: Path, text: str) -> None:
        self.written[path] = text

    def __repr__(self) -> str:
        return f"MissingTextStore(written={list(self.written)})"


def _merge(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """深合并（override 胜）；与 ``DefaultSerializer`` 的合并语义一致。"""
    out: dict[str, Any] = dict(base)
    for key, value in override.items():
        current = out.get(key)
        if isinstance(value, Mapping) and isinstance(current, dict):
            out[key] = _merge(current, value)
        else:
            out[key] = deepcopy(value)
    return out


class StaticTextStore:
    """TextStore 替身：所有路径都「已存在」，读出来的是同一份文本。

    「文件里有值」的用例需要它——``MissingTextStore`` 永远报不存在，会让
    ``load()`` 走 optional 占位分支（只剩默认值）。
    """

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.written: dict[Path, str] = {}

    def exists(self, path: Path) -> bool:
        return True

    def read_text(self, path: Path) -> str:
        return self.text

    def write_text(self, path: Path, text: str) -> None:
        self.written[path] = text
        self.text = text

    def __repr__(self) -> str:
        return f"StaticTextStore({self.text!r})"
