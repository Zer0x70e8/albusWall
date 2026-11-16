#
"""Step 5 验收：``coercion`` 拆包（纯结构，行为零变化）。

钉死的语义（改实现前先看这里）：

* 对外只有一个名字：``configue.coercion.IniValueCodec``（门面）；内部模块
  ``_trace`` / ``text_safety`` / ``scalars`` / ``unions`` / ``json_io`` /
  ``containers`` / ``primitives`` / ``codec`` 都是实现细节，不进 ``__all__``；
* 拆分前后**行为零差异**（拆分当场用 6789 组「声明类型 × 输入 × 三个级别 ×
  读/写/native」矩阵对拍过；这里保留一组代表用例作为回归）；
* 依赖自下而上无环：每个子模块都能被单独 import（回边只在函数体内延迟 import）；
* 重复定义已消除：``_CONTAINER_ORIGINS`` / ``_OBJECT_REPR_RE`` 各只有一处；
* 没有未注解的 def（``mypy --disallow-untyped-defs`` 的最小替代检查）。
"""

from __future__ import annotations

import ast
import importlib
import subprocess
import sys
from pathlib import Path
from typing import Literal, Optional, Union

import pytest

import albuswall1.configue.coercion as coercion
from albuswall1.configue.coercion import IniValueCodec
from albuswall1.configue.strictness import Strictness

PACKAGE_DIR = Path(coercion.__file__).resolve().parent
SUBMODULES = (
    "_trace", "text_safety", "scalars", "unions",
    "json_io", "containers", "primitives", "codec",
)


# ---------------------------------------------------------------------------
# 门面 / 布局
# ---------------------------------------------------------------------------

def test_package_facade_exposes_only_the_codec() -> None:
    assert coercion.__all__ == ["IniValueCodec"]
    assert PACKAGE_DIR.is_dir()
    assert PACKAGE_DIR.name == "coercion"
    for name in SUBMODULES:
        assert (PACKAGE_DIR / f"{name}.py").is_file(), name


def test_submodules_import_standalone() -> None:
    """每个子模块都能被**单独** import：模块级没有环。"""
    for name in SUBMODULES:
        module = importlib.import_module(f"albuswall1.configue.coercion.{name}")
        assert module.__name__.endswith(name)

    # 真正在**干净的解释器**里逐个 import，排除「已被别的 import 顺带加载」
    for name in SUBMODULES:
        result = subprocess.run(
            [sys.executable, "-c",
             f"import albuswall1.configue.coercion.{name}"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, (name, result.stderr)


def test_legacy_single_module_is_gone() -> None:
    assert not (PACKAGE_DIR.parent / "coercion.py").exists()


# ---------------------------------------------------------------------------
# 重复定义消除
# ---------------------------------------------------------------------------

def test_no_duplicate_definitions() -> None:
    """``_CONTAINER_ORIGINS`` / ``_OBJECT_REPR_RE`` 各只有一处定义。"""
    definitions: dict[str, list[str]] = {}
    for path in PACKAGE_DIR.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            names: list[str] = []
            if isinstance(node, ast.Assign):
                names = [
                    t.id for t in node.targets if isinstance(t, ast.Name)
                ]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names = [node.target.id]
            for name in names:
                definitions.setdefault(name, []).append(f"{path.name}:{node.lineno}")

    for wanted in ("_CONTAINER_ORIGINS", "_OBJECT_REPR_RE", "_TRUE_STRINGS"):
        assert len(definitions[wanted]) == 1, definitions[wanted]


# ---------------------------------------------------------------------------
# 行为回归（对拍过整张矩阵，这里固化代表用例）
# ---------------------------------------------------------------------------

def test_behaviour_is_unchanged() -> None:
    codec = IniValueCodec()

    # 读写对称
    assert codec.to_typed("true", bool) is True
    assert codec.to_text(True, bool) == "true"
    assert codec.to_typed("dark", Literal["dark", "light"]) == "dark"
    assert codec.to_typed("1, 2, 3", list[int]) == [1, 2, 3]
    assert codec.to_text([1, 2, 3], list[int]) == "1, 2, 3"
    # 装不下逗号分隔时改走 JSON（QKeySequence("Ctrl+,") 的经典场景）
    assert codec.to_text(["Ctrl+,"], list[str]) == '["Ctrl+,"]'
    assert codec.to_typed('["Ctrl+,"]', list[str]) == ["Ctrl+,"]
    assert codec.to_typed('{"a": 1}', dict[str, int]) == {"a": 1}
    assert codec.to_text({"a": 1}, dict[str, int]) == '{"a": 1}'

    # 读方向三个级别
    assert codec.to_typed("abc", Optional[int]) is None
    assert IniValueCodec(
        strictness=Strictness.TOLERANT,
    ).to_typed("abc", Optional[int]) is None
    with pytest.raises(ValueError):
        IniValueCodec(strictness=Strictness.STRICT).to_typed("abc", Optional[int])
    with pytest.raises(ValueError):
        IniValueCodec(strictness=Strictness.TOLERANT).to_typed(
            "abc", Union[int, float],
        )

    # 写方向永远 fail-fast（默认 repr 写出去必然读不回来）
    with pytest.raises(ValueError):
        codec.to_text(object(), object)


# ---------------------------------------------------------------------------
# 注解完整度（mypy --disallow-untyped-defs 的最小替代）
# ---------------------------------------------------------------------------

def test_every_def_is_fully_annotated() -> None:
    offenders: list[str] = []
    for path in PACKAGE_DIR.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.returns is None:
                offenders.append(f"{path.name}:{node.lineno} {node.name} (return)")
            for arg in (
                    list(node.args.posonlyargs)
                    + list(node.args.args)
                    + list(node.args.kwonlyargs)
            ):
                if arg.arg in ("self", "cls"):
                    continue
                if arg.annotation is None:
                    offenders.append(f"{path.name}:{node.lineno} {node.name} ({arg.arg})")
            if node.args.vararg and node.args.vararg.annotation is None:
                offenders.append(f"{path.name}:{node.lineno} {node.name} (*)")
            if node.args.kwarg and node.args.kwarg.annotation is None:
                offenders.append(f"{path.name}:{node.lineno} {node.name} (**)")
    assert offenders == []
