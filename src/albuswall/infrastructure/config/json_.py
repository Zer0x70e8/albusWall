#
"""JSON codec：文本 ⇄ 结构树。

源自 ``configue/backends/json.py``，拆成两个纯函数（``parse_text`` /
``render_text``）后去掉「自己读写文件」的部分——文件那层由 ``textstore``
统一负责（BOM / EOL / 权限 / fsync / 陈旧检测）。

文件形状固定为「两层」::

    {
      "core": {"debug": true, "port": 1234},
      "recent": {"paths": ["/a.png", "/b.png"]}
    }

即 **顶层对象 = section，二级对象 = key → 值**。键序稳定（``sort_keys=True``）
是为了 diff 不产生满屏噪音；值是 JSON 原生类型，``True`` 就写 ``true``，
``None`` 写 ``null``——codec 不做任何类型归一，保真即可。

删除标记按契约识别（``DELETE`` 是 falsy 单例，见 ``ports.DeleteType``）：
本层不能 import ``configue.ports``，所以不按身份判断。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .resolve import resolve_candidates
from .textstore import ConfigEncodingError

__all__ = ["JsonBackend", "is_delete", "parse_text", "render_text"]

_SUFFIX = ".json"

_NATIVE_LEAVES = (str, bytes, bool, int, float, complex, type(None), Path)


def is_delete(value: Any) -> bool:
    """识别 ``DELETE`` 哨兵（falsy 单例，非 None / 标量 / 容器）。"""
    if value is None or isinstance(
            value, (*_NATIVE_LEAVES, Mapping, list, tuple, set, frozenset)
    ):
        return False
    return not bool(value)


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------

def parse_text(text: str) -> dict[str, Any]:
    """JSON 文本 → 结构树；空文本 → ``{}``。

    ``text`` 为空白（文件刚被创建）时返回空树，不把「空文件」当语法错误。
    """
    if not (text or "").strip():
        return {}

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigEncodingError(f"invalid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigEncodingError(
            f"JSON root must be an object, got {type(data).__name__}"
        )

    tree: dict[str, Any] = {}
    for section, body in data.items():
        name = str(section)
        if not isinstance(body, dict):
            raise ConfigEncodingError(
                f"JSON section {name!r} must be an object, "
                f"got {type(body).__name__}"
            )
        tree[name] = {str(key): value for key, value in body.items()}
    return tree


def _strip_deletes(body: Mapping[str, Any]) -> dict[str, Any]:
    """删掉删除标记对应的键；嵌套的 section 变空则整段去掉。"""
    out: dict[str, Any] = {}
    for key, value in body.items():
        if is_delete(value):
            continue
        if isinstance(value, Mapping):
            nested = _strip_deletes(value)
            if nested or not value:
                out[str(key)] = nested
            continue
        out[str(key)] = value
    return out


def render_text(tree: Mapping[str, Any]) -> str:
    """编辑树 → JSON 文本（``DELETE`` 删除对应键，空 section 顺手清理）。

    与旧后端的差别：旧 ``write()`` 是「读全量 → 改 → 整体写回」，这里收到
    的已经是完整结构树，所以直接序列化；删除标记在这一步被消费掉。
    """
    data: dict[str, Any] = {}
    for raw_section, body in tree.items():
        section = str(raw_section)
        if not isinstance(body, Mapping):
            raise ConfigEncodingError(
                f"section {section!r} must be a mapping, got {type(body).__name__}"
            )
        cleaned = _strip_deletes(body)
        if cleaned or not body:
            # 原本就空的 section 保留（可能是用户手写的占位）；
            # 非空但被删除标记清空的 section 顺手去掉——留着只剩一个 `{}`，
            # 下次读取会在 merge 里变成「空目录」，没意义。
            data[section] = cleaned

    try:
        return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    except (TypeError, ValueError) as exc:
        raise ConfigEncodingError(f"cannot render JSON tree: {exc}") from exc


# ---------------------------------------------------------------------------
# 后端
# ---------------------------------------------------------------------------

class JsonBackend:
    """``.json`` 的 codec：``parse_text`` / ``render_text`` / ``resolve``。"""

    name = "json"

    def parse_text(self, text: str) -> dict[str, Any]:
        return parse_text(text)

    def render_text(
            self,
            tree: Mapping[str, Any],
            *,
            original: str | None = None,
    ) -> str:
        """``original`` 被接受但忽略：JSON 没有注释 / 排版可保留。"""
        return render_text(tree)

    def resolve(self, base: Path) -> Path:
        return resolve_candidates(base, _SUFFIX)

    def __repr__(self) -> str:
        return "JsonBackend()"
